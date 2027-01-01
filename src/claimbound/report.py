"""Optional report writing and draft checking from saved evidence."""

from __future__ import annotations

import hashlib
import json
import re

from claimbound.budget import Budget, BudgetError
from claimbound.engine.pipeline import RoleModel, ask_structured
from claimbound.engine.prompts import (
    DRAFT_PROMPT_VERSION,
    DRAFT_SCHEMA,
    WRITE_PROMPT_VERSION,
    WRITE_SCHEMA,
    draft_prompt,
    write_prompt,
)
from claimbound.errors import ProviderError
from claimbound.providers.structured import MethodMemory, StructuredError
from claimbound.results import build_result
from claimbound.store.database import Store
from claimbound.store.pages import read_page_text

CONTEXT_CHARS = 500
CLOSEST_CLAIMS = 5

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]*)\)")
_URL_RE = re.compile(r"https?://[^\s<>()\[\]{}\"']+", re.IGNORECASE)
_MARKER_RE = re.compile(r"\[E(\d+)\]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_BULLET_RE = re.compile(r"^[-*+]\s+")
_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _error_text(exc: BaseException, limit: int = 300) -> str:
    message = " ".join(str(exc).split())
    if not message:
        message = type(exc).__name__
    if len(message) > limit:
        message = message[: limit - 3] + "..."
    return message


def _strip_url_punctuation(url: str) -> tuple[str, str]:
    trailing = ""
    while url and url[-1] in ".,;:!?":
        trailing = url[-1] + trailing
        url = url[:-1]
    return url, trailing


def sanitize_report(text: str, evidence_links: dict[str, str]) -> str:
    """Remove model-written URLs and unknown evidence IDs, then add trusted links."""

    def drop_model_link(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2).strip()
        if target.lower().startswith(("http://", "https://", "www.", "//")):
            if re.fullmatch(r"E\d+", label):
                return f"[{label}]"
            return label
        return match.group(0)

    cleaned = _MARKDOWN_LINK_RE.sub(drop_model_link, text)

    def drop_url(match: re.Match[str]) -> str:
        _, trailing = _strip_url_punctuation(match.group(0))
        return trailing

    cleaned = _URL_RE.sub(drop_url, cleaned)

    def replace_marker(match: re.Match[str]) -> str:
        key = f"E{match.group(1)}"
        url = evidence_links.get(key)
        if url is None:
            return ""
        return f"[{key}]({url})"

    cleaned = _MARKER_RE.sub(replace_marker, cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+([.,;:!?])", r"\1", cleaned)
    return cleaned.strip()


def _writer_claims(result: dict) -> str:
    lines: list[str] = []
    for claim in result["claims"]:
        if claim["verdict"] not in ("supported", "disputed"):
            continue
        lines.append(
            f"{claim['id']} ({claim['verdict']}, "
            f"{claim['independent_sources']} independent sources): {claim['text']}"
        )
        for evidence in claim["evidence"]:
            page_date = evidence["published_at"] or "unknown"
            lines.append(
                f"  {evidence['id']} [{evidence['judgment']}] "
                f'"{evidence["quote"]}" (page date: {page_date})'
            )
    return "\n".join(lines) if lines else "No supported or disputed claims."


def _evidence_links(result: dict) -> dict[str, str]:
    links: dict[str, str] = {}
    for claim in result["claims"]:
        for evidence in claim["evidence"]:
            if evidence["url"]:
                links[evidence["id"]] = evidence["url"]
    return links


def split_draft_sentences(draft: str) -> list[str]:
    """Split a draft into checkable sentences, skipping headings and questions."""
    sentences: list[str] = []
    for raw_line in draft.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("|") and set(line) <= set("|-: "):
            continue
        line = _BULLET_RE.sub("", line)
        for part in _SENTENCE_SPLIT_RE.split(line):
            sentence = part.strip()
            if not sentence or sentence.endswith("?"):
                continue
            sentences.append(sentence)
    return sentences


def _words(text: str) -> set[str]:
    return {word.casefold() for word in _WORD_RE.findall(text) if len(word) > 1}


def _normalize_url(url: str) -> str:
    return url.strip().rstrip("/")


def _read_context(store: Store, sha: str | None, start: int, end: int, quote: str) -> str:
    if not sha:
        return quote
    try:
        saved = read_page_text(store.home, sha)
    except OSError:
        return quote
    return saved[max(0, start - CONTEXT_CHARS) : min(len(saved), end + CONTEXT_CHARS)]


async def check_draft(
    store: Store,
    run_id: str,
    draft: str,
    *,
    checker: RoleModel,
    style: str | None = None,
) -> list[dict]:
    """Check each sentence of a draft against the run's evidence."""
    run = store.connection.execute("SELECT id FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise LookupError(f"run {run_id!r} does not exist")
    source_rows = store.connection.execute(
        "SELECT id, url, final_url, canonical_url FROM sources WHERE run_id = ?", (run_id,)
    ).fetchall()
    evidence_rows = store.connection.execute(
        """
        SELECT e.id, e.claim_id, e.quote, e.start, e.end, s.id AS source_id,
               s.text_sha256, s.final_url, s.url
        FROM evidence e
        JOIN sources s ON s.id = e.source_id
        WHERE s.run_id = ?
        ORDER BY e.id
        """,
        (run_id,),
    ).fetchall()
    claim_rows = store.connection.execute(
        "SELECT id, text FROM claims WHERE run_id = ? AND merged_into IS NULL ORDER BY id",
        (run_id,),
    ).fetchall()

    known_urls: set[str] = set()
    for row in source_rows:
        for value in (row["url"], row["final_url"], row["canonical_url"]):
            if value:
                known_urls.add(_normalize_url(value))
    evidence_by_key = {f"E{row['id']}": row for row in evidence_rows}
    evidence_by_source: dict[int, list[str]] = {}
    for row in evidence_rows:
        evidence_by_source.setdefault(row["source_id"], []).append(f"E{row['id']}")
    claim_by_id = {row["id"]: row["text"] for row in claim_rows}
    evidence_by_claim: dict[int, list[str]] = {}
    for row in evidence_rows:
        evidence_by_claim.setdefault(row["claim_id"], []).append(f"E{row['id']}")

    digest = hashlib.sha256(draft.encode("utf-8")).hexdigest()
    job_id = store.add_job(run_id, "draft", f"draft-{digest[:24]}", {"draft_sha256": digest})
    if not store.claim_job(job_id):
        row = store.connection.execute(
            "SELECT status, result_json, error FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row["status"] == "done" and row["result_json"]:
            return json.loads(row["result_json"])["checks"]
        raise RuntimeError(row["error"] or "draft job is not ready")

    sentences = split_draft_sentences(draft)
    results: list[dict | None] = [None] * len(sentences)
    pending: dict[int, list[str]] = {}
    item_lines: list[str] = []
    item_owner: list[int] = []

    for index, sentence in enumerate(sentences):
        urls = [match.group(0) for match in _URL_RE.finditer(sentence)]
        unknown_urls = [
            url for url in urls if _normalize_url(_strip_url_punctuation(url)[0]) not in known_urls
        ]
        if unknown_urls:
            results[index] = {
                "sentence": sentence,
                "judgment": "unknown_source",
                "evidence_ids": [],
            }
            continue

        cited: list[str] = []
        for match in _MARKER_RE.finditer(sentence):
            key = f"E{match.group(1)}"
            if key in evidence_by_key and key not in cited:
                cited.append(key)
        for url in urls:
            normalized = _normalize_url(_strip_url_punctuation(url)[0])
            for row in source_rows:
                values = (row["url"], row["final_url"], row["canonical_url"])
                if normalized in {_normalize_url(value) for value in values if value}:
                    for key in evidence_by_source.get(row["id"], []):
                        if key not in cited:
                            cited.append(key)

        if not cited:
            sentence_words = _words(sentence)
            scored = []
            for claim_id, text in claim_by_id.items():
                shared = len(sentence_words & _words(text))
                if shared > 0:
                    scored.append((-shared, claim_id))
            scored.sort()
            for _, claim_id in scored[:CLOSEST_CLAIMS]:
                for key in evidence_by_claim.get(claim_id, []):
                    if key not in cited:
                        cited.append(key)

        cited = [key for key in cited if key in evidence_by_key]
        if not cited:
            results[index] = {
                "sentence": sentence,
                "judgment": "no_evidence",
                "evidence_ids": [],
            }
            continue

        pending[index] = cited
        for key in cited:
            row = evidence_by_key[key]
            context = _read_context(
                store, row["text_sha256"], row["start"], row["end"], row["quote"]
            )
            number = len(item_owner) + 1
            item_owner.append(index)
            item_lines.append(
                f'{number}. Claim: {sentence}\nQuote: "{row["quote"]}"\n'
                f"Text around the quote: {context}"
            )

    if item_owner:
        system, user = draft_prompt(items="\n\n".join(item_lines))
        budget = Budget(store)
        memory = MethodMemory()
        try:
            checked = await ask_structured(
                checker, budget, run_id, job_id, memory, system, user, DRAFT_SCHEMA
            )
        except (StructuredError, ProviderError, BudgetError) as exc:
            message = _error_text(exc)
            with store.transaction() as db:
                db.execute(
                    "UPDATE jobs SET status = 'failed', error = ? "
                    "WHERE id = ? AND status = 'running'",
                    (message, job_id),
                )
            raise
        judgments_by_number: dict[int, list[str]] = {}
        for judgment in checked.value["judgments"]:
            number = int(judgment["number"])
            judgments_by_number.setdefault(number, []).append(judgment["judgment"])
        values_by_sentence: dict[int, list[str]] = {}
        for number, owner in enumerate(item_owner, start=1):
            values_by_sentence.setdefault(owner, []).extend(judgments_by_number.get(number, []))
        for index, cited in pending.items():
            values = values_by_sentence.get(index, [])
            if "contradicts" in values:
                judgment = "contradicted"
            elif "supports" in values:
                judgment = "supported"
            elif values and all(value == "opinion" for value in values):
                judgment = "opinion"
            else:
                judgment = "not_sure"
            results[index] = {
                "sentence": sentences[index],
                "judgment": judgment,
                "evidence_ids": sorted(cited, key=lambda key: int(key[1:])),
            }
    else:
        checked = None

    final = [item for item in results if item is not None]
    store.finish_job(
        job_id,
        {
            "checks": final,
            "prompt_version": DRAFT_PROMPT_VERSION,
            "model": checked.reply.served_model if checked is not None else None,
        },
    )
    return final


async def write_report(
    store: Store,
    run_id: str,
    *,
    writer: RoleModel,
    checker: RoleModel | None = None,
    style: str | None = None,
    check: bool = True,
) -> dict:
    """Write the optional report, sanitize it, and check its sentences when asked."""
    run = store.connection.execute("SELECT question FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise LookupError(f"run {run_id!r} does not exist")
    result = build_result(store, run_id)
    job_id = store.add_job(run_id, "write", "report", {"style": style})
    if not store.claim_job(job_id):
        row = store.connection.execute(
            "SELECT status, result_json, error FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row["status"] == "done" and row["result_json"]:
            return json.loads(row["result_json"])
        raise RuntimeError(row["error"] or "write job is not ready")

    style_text = (
        style.strip()
        if isinstance(style, str) and style.strip()
        else "clear and direct, for a general reader"
    )
    gaps_text = "\n".join(f"- {gap['kind']}: {gap['detail']}" for gap in result["gaps"])
    gaps_text = _URL_RE.sub("", gaps_text).strip() or "none"
    system, user = write_prompt(
        question=run["question"],
        style=style_text,
        gaps=gaps_text,
        claims=_writer_claims(result),
    )
    budget = Budget(store)
    memory = MethodMemory()
    try:
        written = await ask_structured(
            writer, budget, run_id, job_id, memory, system, user, WRITE_SCHEMA
        )
    except (StructuredError, ProviderError, BudgetError) as exc:
        message = _error_text(exc)
        with store.transaction() as db:
            db.execute(
                "UPDATE jobs SET status = 'failed', error = ? WHERE id = ? AND status = 'running'",
                (message, job_id),
            )
        raise

    report_text = sanitize_report(written.value["report"], _evidence_links(result))
    checks: list[dict] = []
    if checker is not None and check:
        try:
            checks = await check_draft(store, run_id, report_text, checker=checker)
        except (StructuredError, ProviderError, BudgetError):
            checks = []
    payload = {
        "report": report_text,
        "checks": checks,
        "writer_model": written.reply.served_model,
        "prompt_version": WRITE_PROMPT_VERSION,
    }
    store.finish_job(job_id, payload)
    return payload


__all__ = ["check_draft", "sanitize_report", "split_draft_sentences", "write_report"]
