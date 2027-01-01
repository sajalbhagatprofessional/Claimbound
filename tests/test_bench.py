import csv
import json
import socket
import sys

import httpx
import pytest

from claimbound.bench import cli
from claimbound.bench.citations import _is_public, check_url, cited_sentences, find_urls
from claimbound.bench.compare import paired_difference, summarize
from claimbound.bench.grade import NoVerdict, grade, read_verdict, score
from claimbound.bench.model import ChatModel, ModelError, QuotaReached
from claimbound.bench.tasks import Criterion, development_set, load_tasks


def record(id="t1", domain="Law", weights=(10, 5, -20)):
    criteria = [
        {"id": f"c{i}", "weight": w, "requirement": f"rule {i}"} for i, w in enumerate(weights)
    ]
    rubric = {"id": "r", "sections": [{"id": "factual-accuracy", "criteria": criteria}]}
    return {"id": id, "domain": domain, "problem": f"question {id}?", "answer": json.dumps(rubric)}


def write_tasks(path, *records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def reply(text):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def model(tmp_path, handler, **options):
    return ChatModel(
        "m",
        "https://api.test/v1",
        "k",
        tmp_path,
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
        **options,
    )


def test_loads_draco_records_and_questions_without_criteria(tmp_path):
    plain = {"id": "q", "domain": "Law", "problem": "why?\u2028really"}
    path = tmp_path / "t.jsonl"
    path.write_text(json.dumps(record()) + "\n" + json.dumps(plain, ensure_ascii=False) + "\n")
    first, second = load_tasks(path)
    assert first.max_score == 15 and len(first.criteria) == 3
    assert second.criteria == () and second.question == "why?\u2028really"


def test_shipped_questions_load():
    from pathlib import Path

    assert len(load_tasks(Path("bench/tasks/questions.jsonl"))) == 8


def test_development_set_ignores_file_order(tmp_path):
    rows = [record(f"t{i}", f"d{i % 3}") for i in range(15)]
    a = load_tasks(write_tasks(tmp_path / "a", *rows))
    b = load_tasks(write_tasks(tmp_path / "b", *reversed(rows)))
    assert development_set(a) == development_set(b)
    assert [t.domain for t in development_set(a)] == ["d0", "d0", "d1", "d1", "d2", "d2"]


CRITERIA = tuple(Criterion(f"c{i}", "s", w, "") for i, w in enumerate((10, 5, -20)))


@pytest.mark.parametrize(
    ("met", "expected"),
    [
        ([True, True, False], (100, 100)),
        ([True, False, False], (200 / 3, 200 / 3)),
        ([True, True, True], (0, 200 / 3)),  # the penalty takes it below zero, so it is clipped
        ([False, False, False], (0, 100 / 3)),
    ],
)
def test_draco_formula(met, expected):
    assert score(CRITERIA, met) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Good.\nVERDICT: MET", True),
        ("Bad.\n**VERDICT: UNMET**", False),
        ("VERDICT: MET\nActually, no.", None),
        ("It is MET", None),
        ("", None),
    ],
)
def test_only_a_clear_final_verdict_counts(text, expected):
    assert read_verdict(text) is expected


def test_unreadable_verdict_is_asked_again_then_refused(tmp_path):
    task = load_tasks(write_tasks(tmp_path / "t", record(weights=(1,))))[0]

    class Judge:
        def __init__(self, *replies):
            self.replies = list(replies)

        def ask(self, system, user, **options):
            return self.replies.pop(0)

    assert grade(task, "r", Judge("hmm", "VERDICT: MET")).score == 100
    with pytest.raises(NoVerdict):
        grade(task, "r", Judge("hmm", "hmm"))


def test_replies_are_saved_but_repeats_are_independent(tmp_path):
    sent = []

    def handler(request):
        sent.append(request)
        return reply(f"answer {len(sent)}")

    m = model(tmp_path, handler)
    assert m.ask("s", "u") == m.ask("s", "u") == "answer 1"
    assert m.ask("s", "u", repeat=1) == "answer 2"
    assert model(tmp_path, handler).ask("s", "u", repeat=1) == "answer 2"
    assert len(sent) == 2


def test_an_unusable_reply_is_not_saved(tmp_path):
    answers = iter([reply("hmm"), reply("good")])
    m = model(tmp_path, lambda r: next(answers))
    assert m.ask("s", "u", usable=lambda r: r == "good") == "hmm"
    assert m.ask("s", "u", usable=lambda r: r == "good") == "good"


def test_retries_then_recovers_and_counts_every_request(tmp_path):
    answers = iter(
        [
            httpx.Response(429, headers={"retry-after": "7"}),
            httpx.Response(200, json={"error": {"message": "overloaded"}}),
            reply("ok"),
        ]
    )
    m = model(tmp_path, lambda r: next(answers), per_day=3)
    assert m.ask("s", "u") == "ok"
    with pytest.raises(QuotaReached):
        m.ask("s", "another")


def test_a_refused_request_is_not_retried(tmp_path):
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(401, text="bad key")

    with pytest.raises(ModelError, match="401"):
        model(tmp_path, handler).ask("s", "u")
    assert len(sent) == 1


def test_requests_are_spaced_out(tmp_path):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    m = ChatModel(
        "m",
        "https://api.test/v1",
        "k",
        tmp_path,
        per_minute=30,
        transport=httpx.MockTransport(lambda r: reply("ok")),
        sleep=sleep,
        clock=lambda: now[0],
    )
    for i in range(4):
        m.ask("s", str(i))
    assert now[0] == 6


def test_finds_links_in_markdown():
    text = (
        "See [a](https://a.com/x_(y)), <https://b.com/?q=1&r=2>, https://c.com/d. "
        "**https://e.com** and [a](https://a.com/x_(y))."
    )
    assert find_urls(text) == [
        "https://a.com/x_(y)",
        "https://b.com/?q=1&r=2",
        "https://c.com/d",
        "https://e.com",
    ]


def test_cited_sentences_skip_reference_lists():
    report = (
        "Costs fell by 3.5% in the last year ([src](https://a.com)). Nothing is cited here.\n"
        "- [Src](https://a.com)"
    )
    assert cited_sentences(report) == [
        ("Costs fell by 3.5% in the last year ([src](https://a.com)).", "https://a.com")
    ]


def public(url):
    return "10.0.0.1" not in url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://a.test/ok", "exists"),
        ("https://a.test/gone", "missing"),
        ("https://a.test/blocked", "unknown"),
        ("https://a.test/moved", "exists"),
        ("https://a.test/inward", "unknown"),
        ("https://a.test/loop", "unknown"),
        ("https://a.test/slow", "unknown"),
    ],
)
def test_link_check(url, expected):
    asked = []

    def handler(request):
        asked.append(str(request.url))
        match request.url.path:
            case "/ok":
                return httpx.Response(200)
            case "/gone":
                return httpx.Response(404)
            case "/moved":
                return httpx.Response(302, headers={"location": "/ok"})
            case "/inward":
                return httpx.Response(302, headers={"location": "http://10.0.0.1/ok"})
            case "/loop":
                return httpx.Response(302, headers={"location": "/loop"})
            case "/slow":
                raise httpx.ReadTimeout("slow")
        return httpx.Response(403)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert check_url(url, client, public) == expected
    assert not any("10.0.0.1" in u for u in asked)


def test_missing_host_and_private_addresses(monkeypatch):
    def nothing(*a, **k):
        raise socket.gaierror(socket.EAI_NONAME, "no such host")

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as client:
        monkeypatch.setattr(socket, "getaddrinfo", nothing)
        assert check_url("https://invented.example/x", client) == "missing"
    monkeypatch.undo()
    assert not _is_public("http://127.0.0.1:8091/")
    assert not _is_public("http://169.254.169.254/latest")
    assert not _is_public("file:///etc/passwd")


def test_comparison_separates_a_clear_gap_from_noise():
    a = {str(i): [60.0 + i, 62.0 + i] for i in range(10)}
    better = {t: [s - 20 for s in v] for t, v in a.items()}
    noisy = {t: [s + (15 if i % 2 else -15) for s in v] for i, (t, v) in enumerate(a.items())}
    assert paired_difference(a, better)["clear"]
    assert not paired_difference(a, noisy)["clear"]
    summary = summarize(a)
    assert summary["largest_task_spread"] == 2 and summary["sd_between_gradings"] > 0


ADAPTER = """
import json, sys, time
q = json.load(open(sys.argv[1]))["question"]
open(sys.argv[3], "a").write("x")
if "t2" in q: sys.exit("broken tool")
if "t3" in q: time.sleep(60)
text = "Rates rose by four percent last year (https://a.test/ok)."
json.dump({"report": text}, open(sys.argv[2], "w"))
"""


def test_the_whole_bench(tmp_path, monkeypatch, capsys):
    tasks = write_tasks(tmp_path / "tasks.jsonl", record("t1"), record("t2"), record("t3"))
    results = tmp_path / "results"
    # A command gets the two paths last, so a wrapper passes the call counter after them.
    script = tmp_path / "adapter.py"
    counter = tmp_path / "calls"
    script.write_text(f"import sys\nsys.argv.append({str(counter)!r})\n" + ADAPTER)
    monkeypatch.setattr(
        cli, "_run_adapter", lambda c, r, t, f=cli._run_adapter: f(c, r, 5), raising=True
    )
    run = ["run", "--tasks", str(tasks), "--results", str(results), "--tool", "x", "--model", "m"]
    cli.main([*run, "--", sys.executable, str(script)])
    cli.main([*run, "--", sys.executable, str(script)])
    assert counter.read_text() == "xxx"  # finished runs are not repeated
    with pytest.raises(SystemExit, match="different settings"):
        cli.main([*run, "--max-seconds", "5", "--", sys.executable, str(script)])
    errors = {r["task_id"]: r["error"] for r in cli._runs(results)}
    assert errors["t1"] is None and "broken tool" in errors["t2"] and "stopped" in errors["t3"]

    class Judge(ChatModel):
        def __init__(self, *args, **options):
            def handler(request):
                text = json.loads(request.content)["messages"][1]["content"]
                return reply("VERDICT: " + ("MET" if "rule 0" in text else "UNMET"))

            super().__init__(
                *args, **options, transport=httpx.MockTransport(handler), sleep=lambda s: None
            )

    monkeypatch.setattr(cli, "ChatModel", Judge)
    monkeypatch.setenv("CLAIMBOUND_JUDGE_KEY", "k")
    grading = ["grade", "--tasks", str(tasks), "--results", str(results), "--judge", "j"]
    grading += ["--state", str(tmp_path / "state")]
    with pytest.raises(SystemExit, match="run it again"):
        cli.main([*grading, "--per-day", "4"])
    cli.main([*grading, "--per-day", "6"])  # two gradings of three criteria, none sent twice
    grades = json.loads((results / "grades.json").read_text())
    assert grades["summary"]["failed_runs"] == 2
    assert [g["score"] for g in grades["tasks"]["t1"]] == pytest.approx([200 / 3, 200 / 3])
    assert [g["score"] for g in grades["tasks"]["t2"]] == [0, 0]

    capsys.readouterr()
    cli.main(["compare", str(results), str(results)])
    assert not json.loads(capsys.readouterr().out)["a_minus_b"]["clear"]

    cli.main(["sample", "--results", str(results)])
    sheet = results / "hand-check.csv"
    with sheet.open(newline="") as file:
        rows = list(csv.DictReader(file))
    assert [r["url"] for r in rows] == ["https://a.test/ok"]
    with pytest.raises(FileExistsError):  # never overwrite someone's hand checking
        cli.main(["sample", "--results", str(results)])
    sheet.write_text(sheet.read_text().rstrip() + "yes\n")
    capsys.readouterr()
    cli.main(["tally", "--results", str(results)])
    assert json.loads(capsys.readouterr().out)["accuracy_percent"] == 100
