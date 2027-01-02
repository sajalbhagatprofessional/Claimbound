"""Command line for the test bench. See bench/README.md for a walkthrough."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import httpx

from .citations import check_url, cited_sentences, find_urls, sample
from .compare import paired_difference, summarize
from .grade import SYSTEM, NoVerdict, grade
from .model import ChatModel, ModelError, QuotaReached, write_json
from .tasks import development_set, load_tasks


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _runs(results: Path) -> list[dict]:
    runs = [_read(p) for p in sorted((results / "runs").glob("*.json"))]
    if not runs:
        raise SystemExit(f"no runs found in {results}")
    return runs


def _filename(task_id: str) -> str:
    return hashlib.sha256(task_id.encode()).hexdigest()[:16] + ".json"


def _run_adapter(command: list[str], request: dict, timeout: float) -> dict:
    """Run one tool in its own process group, so a timeout also stops its children."""
    with tempfile.TemporaryDirectory() as folder:
        asked, answered = Path(folder, "request.json"), Path(folder, "result.json")
        write_json(asked, request)
        started = time.monotonic()
        process = subprocess.Popen(
            [*command, str(asked), str(answered)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        error = None
        try:
            _, stderr = process.communicate(timeout=timeout)
            if process.returncode:
                tail = stderr.decode(errors="replace").strip()[-800:]
                error = f"exit code {process.returncode}: {tail}"
        except subprocess.TimeoutExpired:
            error = f"stopped after {timeout:g} seconds"
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        seconds = time.monotonic() - started
        result = {}
        if error is None:
            try:
                result = _read(answered)
            except (OSError, ValueError) as problem:
                error = f"no readable result: {problem!r}"
        if error is None and not str(result.get("report") or "").strip():
            error = "empty report"
        return {**result, "seconds": round(seconds, 1), "error": error}


def cmd_devset(args: argparse.Namespace) -> None:
    keep = {t.id for t in development_set(load_tasks(args.source))}
    lines = [x for x in args.source.read_text(encoding="utf-8").split("\n") if x.strip()]
    chosen = [x for x in lines if json.loads(x)["id"] in keep]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(chosen) + "\n", encoding="utf-8")
    print(f"wrote {len(chosen)} tasks to {args.out}")


def cmd_run(args: argparse.Namespace) -> None:
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise SystemExit("add the adapter command after --")
    settings = {
        "tool": args.tool,
        "model": args.model,
        "max_seconds": args.max_seconds,
        "command": command,
        "tasks_sha256": hashlib.sha256(args.tasks.read_bytes()).hexdigest(),
    }
    saved = args.results / "settings.json"
    if saved.exists() and _read(saved) != settings:
        raise SystemExit(f"{saved} has different settings; use a new results folder")
    write_json(saved, settings)
    for task in load_tasks(args.tasks)[: args.limit]:
        path = args.results / "runs" / _filename(task.id)
        if path.exists() and not (args.retry_failed and _read(path)["error"]):
            continue
        request = {
            "question": task.question,
            "model": args.model,
            "max_seconds": args.max_seconds,
        }
        # The extra minute lets a tool that respects the limit finish and save its result.
        result = _run_adapter(command, request, args.max_seconds + 60)
        write_json(path, {**result, "task_id": task.id, "question": task.question})
        print(f"{task.id}: {result['error'] or 'ok'} ({result['seconds']}s)", flush=True)


def cmd_grade(args: argparse.Namespace) -> None:
    key = os.environ.get("CLAIMBOUND_JUDGE_KEY")
    if not key:
        raise SystemExit("set CLAIMBOUND_JUDGE_KEY to the judge provider's API key")
    tasks = {t.id: t for t in load_tasks(args.tasks)}
    judge = ChatModel(
        args.judge,
        args.base_url,
        key,
        args.state,
        per_minute=args.per_minute,
        per_day=args.per_day,
    )
    runs = [
        r for r in _runs(args.results) if r["task_id"] in tasks and tasks[r["task_id"]].criteria
    ]
    if not runs:
        raise SystemExit("none of these runs has scoring criteria")
    grades: dict[str, list[dict]] = {}
    for run in runs:
        grades[run["task_id"]] = []
        for repeat in range(args.repeats):
            if run["error"]:  # a tool that gives no report scores zero, not "skipped"
                entry = {"score": 0.0, "pass_rate": 0.0, "verdicts": {}}
            else:
                entry = vars(grade(tasks[run["task_id"]], run["report"], judge, repeat))
            grades[run["task_id"]].append(entry)
        print(f"{run['task_id']}: {[round(g['score'], 1) for g in grades[run['task_id']]]}")
    scores = {t: [g["score"] for g in gs] for t, gs in grades.items()}
    summary = summarize(scores) | {"failed_runs": sum(bool(r["error"]) for r in runs)}
    judge_id = {
        "model": args.judge,
        "base_url": args.base_url,
        "prompt_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
    }
    write_json(
        args.results / "grades.json", {"judge": judge_id, "summary": summary, "tasks": grades}
    )
    print(json.dumps(summary, indent=2))


def cmd_links(args: argparse.Namespace) -> None:
    found: dict[str, str] = {}
    with httpx.Client(
        timeout=20, trust_env=False, headers={"User-Agent": "claimbound-bench"}
    ) as client:
        for run in _runs(args.results):
            for url in find_urls(run.get("report") or ""):
                if url not in found:
                    found[url] = check_url(url, client)
    counts = {k: sum(v == k for v in found.values()) for k in ("exists", "missing", "unknown")}
    write_json(args.results / "links.json", {"counts": counts, "links": found})
    print(json.dumps(counts, indent=2))


def cmd_sample(args: argparse.Namespace) -> None:
    rows = [
        {"task_id": run["task_id"], "sentence": sentence, "url": url, "supported": ""}
        for run in _runs(args.results)
        for sentence, url in cited_sentences(run.get("report") or "")
    ]
    if not rows:
        raise SystemExit("no sentence in these reports contains a link")
    out = args.results / "hand-check.csv"
    with out.open("x", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(sample(rows, args.size))
    print(f"wrote {min(args.size, len(rows))} of {len(rows)} cited sentences to {out}")
    print('fill in "supported" with yes, no or unsure, then run: claimbound-bench tally')


def cmd_tally(args: argparse.Namespace) -> None:
    counts: dict[str, int] = defaultdict(int)
    with (args.results / "hand-check.csv").open(newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            answer = row["supported"].strip().lower()
            counts[answer if answer in ("yes", "no", "unsure") else "blank"] += 1
    decided = counts["yes"] + counts["no"]
    accuracy = 100 * counts["yes"] / decided if decided else None
    print(json.dumps({**counts, "accuracy_percent": accuracy}, indent=2))


def cmd_compare(args: argparse.Namespace) -> None:
    a, b = (_read(folder / "grades.json") for folder in (args.a, args.b))
    if a["judge"] != b["judge"]:
        raise SystemExit("these runs were graded by different judges and can't be compared")
    first, second = (_read(folder / "settings.json") for folder in (args.a, args.b))
    for name in ("model", "max_seconds", "tasks_sha256"):
        if first[name] != second[name]:
            print(f"warning: {name} differs, so this is not a like-for-like test", file=sys.stderr)
    scores = [{t: [g["score"] for g in gs] for t, gs in x["tasks"].items()} for x in (a, b)]
    difference = paired_difference(*scores)
    print(json.dumps({"a": a["summary"], "b": b["summary"], "a_minus_b": difference}, indent=2))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claimbound-bench", description=__doc__)
    commands = parser.add_subparsers(required=True)

    p = commands.add_parser("devset", help="pick the fixed 20-task development set from DRACO")
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.set_defaults(run=cmd_devset)

    p = commands.add_parser("run", help="run one tool on every task, continuing where it stopped")
    p.add_argument("--tasks", type=Path, required=True)
    p.add_argument("--results", type=Path, required=True)
    p.add_argument("--tool", required=True, help="name and version of the tool")
    p.add_argument("--model", required=True)
    p.add_argument("--max-seconds", type=float, default=1200)
    p.add_argument("--limit", type=int, help="only run the first N tasks")
    p.add_argument("--retry-failed", action="store_true")
    p.add_argument("command", nargs=argparse.REMAINDER, help="-- adapter command")
    p.set_defaults(run=cmd_run)

    p = commands.add_parser("grade", help="score the reports, continuing where it stopped")
    p.add_argument("--tasks", type=Path, required=True)
    p.add_argument("--results", type=Path, required=True)
    p.add_argument("--judge", required=True, help="judge model")
    p.add_argument("--base-url", default="https://openrouter.ai/api/v1")
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--per-minute", type=int, default=20)
    p.add_argument("--per-day", type=int, help="stop before passing this many requests a day")
    p.add_argument("--state", type=Path, default=Path("bench/results/judge"))
    p.set_defaults(run=cmd_grade)

    for name, function, text in (
        ("links", cmd_links, "test whether every link in the reports exists"),
        ("sample", cmd_sample, "pick cited sentences to check by hand"),
        ("tally", cmd_tally, "work out citation accuracy from the hand-checked file"),
    ):
        p = commands.add_parser(name, help=text)
        p.add_argument("--results", type=Path, required=True)
        if name == "sample":
            p.add_argument("--size", type=int, default=100)
        p.set_defaults(run=function)

    p = commands.add_parser("compare", help="compare two graded results folders")
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p.set_defaults(run=cmd_compare)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    for name in ("repeats", "per_minute", "size"):
        if getattr(args, name, 1) < 1:
            raise SystemExit(f"--{name.replace('_', '-')} must be at least 1")
    try:
        args.run(args)
    except (ModelError, NoVerdict, QuotaReached) as error:
        raise SystemExit(
            f"stopped: {error}\nfinished work is saved; run it again to go on"
        ) from None


if __name__ == "__main__":
    main()
