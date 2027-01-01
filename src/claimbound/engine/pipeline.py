"""Join plan, search, fetch, read and check into one quick run."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

from tldextract import TLDExtract

from claimbound.budget import Budget, BudgetError, ModelPrice
from claimbound.engine.prompts import (
    CHECK_PROMPT_VERSION,
    CHECK_SCHEMA,
    PLAN_PROMPT_VERSION,
    PLAN_SCHEMA,
    READ_SCHEMA,
    check_prompt,
    plan_prompt,
    read_prompt,
)
from claimbound.engine.text import select_sections
from claimbound.errors import ProviderError
from claimbound.evidence.numbers import number_gate
from claimbound.evidence.quotes import QuoteMatch, match_quote
from claimbound.extract import (
    ExtractionError,
    ExtractionTooShort,
    UnsupportedContent,
    extract_page,
)
from claimbound.fetch.netguard import UnsafeUrl, clean_url
from claimbound.providers.structured import (
    MethodMemory,
    StructuredError,
    StructuredReply,
    complete_json,
)
from claimbound.search.base import SearchError
from claimbound.store.database import Store, utc_now
from claimbound.store.pages import read_page_text, write_page_text
from claimbound.types import (
    ClaimVerdict,
    EvidenceJudgment,
    FetchedPage,
    ModelRequest,
    SearchHit,
    SubquestionStatus,
)

RRF_K = 60
QUICK_PAGES = 3
QUICK_SECTIONS = 2
MAX_SITE_PAGES = 2
MAX_CLAIMS_PER_SECTION = 5
CONTEXT_CHARS = 500

_TLD = TLDExtract(cache_dir=False, suffix_list_urls=())


@dataclass(frozen=True)
class RoleModel:
    """One model role with its own price, output cap and account name."""

    provider: Any
    model_id: str
    price: ModelPrice | None
    max_output_tokens: int
    timeout_seconds: float = 90.0
    account: str = "default"


@dataclass(frozen=True)
class PipelineServices:
    """Everything one quick run needs from the outside world."""

    planner: RoleModel
    reader: RoleModel
    checker: RoleModel
    search: Any
    fetcher: Any
    search_limit: int = 5
    fetch_timeout_seconds: float = 20.0
    extract_timeout_seconds: float = 30.0
    today: str | date | None = None


def _error_text(exc: BaseException, limit: int = 300) -> str:
    message = " ".join(str(exc).split())
    if not message:
        message = type(exc).__name__
    if len(message) > limit:
        message = message[: limit - 3] + "..."
    return message


def _request_prompt_bytes(request: ModelRequest) -> int:
    schema = json.dumps(request.schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return len(request.system.encode("utf-8")) + len(request.user.encode("utf-8")) + len(schema)


class _BudgetedModel:
    """Reserve money before each provider call and settle it after the call."""

    def __init__(self, role: RoleModel, budget: Budget, run_id: str, job_id: int) -> None:
        self._role = role
        self._budget = budget
        self._run_id = run_id
        self._job_id = job_id
        sender = getattr(role.provider, "complete_with_format", None)
        if callable(sender):
            self.complete_with_format = lambda model, request, output_format: self._call(
                sender, model, request, output_format
            )

    @property
    def supported_formats(self) -> tuple[str, ...]:
        formats = tuple(getattr(self._role.provider, "supported_formats", ()) or ())
        return formats or ("plain",)

    async def complete(self, model: str, request: ModelRequest):
        return await self._call(self._role.provider.complete, model, request)

    async def _call(self, sender, model: str, request: ModelRequest, *extra: Any):
        reservation = self._budget.reserve_model(
            run_id=self._run_id,
            model=self._role.model_id,
            price=self._role.price,
            prompt_bytes=_request_prompt_bytes(request),
            max_output_tokens=request.max_output_tokens,
            service=self._role.account,
            job_id=self._job_id,
        )
        try:
            reply = await sender(model, request, *extra)
        except BaseException:
            try:
                self._budget.settle_model(reservation)
            except Exception:
                pass
            raise
        self._budget.settle_model(
            reservation,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cost_micros=reply.cost_micros,
        )
        return reply


async def ask_structured(
    role: RoleModel,
    budget: Budget,
    run_id: str,
    job_id: int,
    memory: MethodMemory,
    system: str,
    user: str,
    schema: dict,
) -> StructuredReply:
    request = ModelRequest(
        system=system,
        user=user,
        schema=schema,
        max_output_tokens=role.max_output_tokens,
        timeout_seconds=role.timeout_seconds,
    )
    model = _BudgetedModel(role, budget, run_id, job_id)
    return await complete_json(model, role.model_id, request, memory=memory)


def _claim_job(store: Store, run_id: str, kind: str, key: str, data: dict) -> int:
    job_id = store.add_job(run_id, kind, key, data)
    if not store.claim_job(job_id):
        raise RuntimeError(f"job {kind} {key!r} is not ready")
    return job_id


def _fail_job(store: Store, job_id: int, message: str) -> None:
    with store.transaction() as db:
        db.execute(
            "UPDATE jobs SET status = 'failed', error = ? WHERE id = ? AND status = 'running'",
            (message, job_id),
        )


def _finish_run(store: Store, run_id: str, *, status: str, stop_reason: str, active: float) -> None:
    with store.transaction() as db:
        db.execute(
            """
            UPDATE runs
            SET status = ?, stop_reason = ?, finished_at = ?, active_seconds = ?
            WHERE id = ?
            """,
            (status, stop_reason, utc_now(), active, run_id),
        )


def _registered_site(url: str) -> str:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    host = host.lower()
    if not host:
        return ""
    try:
        extracted = _TLD(host)
    except Exception:
        return host
    if extracted.suffix and extracted.domain:
        return f"{extracted.domain}.{extracted.suffix}"
    return host


def _clean(url: str) -> str:
    try:
        return clean_url(url)
    except UnsafeUrl:
        return url


def _select_pages(
    result_lists: list[list[SearchHit]], limit: int = QUICK_PAGES
) -> list[tuple[str, SearchHit]]:
    scores: dict[str, float] = {}
    hits: dict[str, SearchHit] = {}
    order: dict[str, int] = {}
    for hits_list in result_lists:
        seen: set[str] = set()
        for rank, hit in enumerate(hits_list, start=1):
            url = _clean(hit.url)
            if url in seen:
                continue
            seen.add(url)
            if url not in hits:
                hits[url] = hit
                order[url] = len(order)
            scores[url] = scores.get(url, 0.0) + 1.0 / (RRF_K + rank)
    ranked = sorted(hits, key=lambda item: (-scores[item], order[item]))
    selected: list[tuple[str, SearchHit]] = []
    per_site: dict[str, int] = {}
    for url in ranked:
        site = _registered_site(url)
        if per_site.get(site, 0) >= MAX_SITE_PAGES:
            continue
        per_site[site] = per_site.get(site, 0) + 1
        selected.append((url, hits[url]))
        if len(selected) >= limit:
            break
    return selected


def _insert_search(
    store: Store,
    run_id: str,
    subquestion_id: int,
    service: str,
    query: str,
    hits: list[SearchHit],
) -> None:
    results = [[hit.url, hit.title, hit.snippet, hit.published_at] for hit in hits]
    with store.transaction() as db:
        db.execute(
            """
            INSERT INTO searches (run_id, subquestion_id, service, query, results_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                subquestion_id,
                service,
                query,
                json.dumps(results, ensure_ascii=False),
                utc_now(),
            ),
        )


def _insert_source(
    store: Store,
    run_id: str,
    *,
    url: str,
    final_url: str,
    status: str,
    http_status: int | None,
    detail: str | None,
    title: str | None,
    published_at: str | None,
    text_sha256: str | None,
    site: str,
    canonical_url: str | None,
) -> int:
    with store.transaction() as db:
        cursor = db.execute(
            """
            INSERT INTO sources (
              run_id, url, final_url, status, http_status, detail, title, published_at,
              fetched_at, text_sha256, site, canonical_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                url,
                final_url,
                status,
                http_status,
                detail,
                title,
                published_at,
                utc_now(),
                text_sha256,
                site,
                canonical_url,
            ),
        )
        return int(cursor.lastrowid)


def _insert_claim_with_evidence(
    store: Store,
    run_id: str,
    subquestion_id: int,
    claim_text: str,
    item: str | None,
    source_id: int,
    matched: QuoteMatch,
) -> tuple[int, int]:
    with store.transaction() as db:
        cursor = db.execute(
            """
            INSERT INTO claims (run_id, subquestion_id, text, item, verdict)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                run_id,
                subquestion_id,
                claim_text,
                item,
                ClaimVerdict.UNVERIFIED.value,
            ),
        )
        claim_id = int(cursor.lastrowid)
        cursor = db.execute(
            """
            INSERT INTO evidence (claim_id, source_id, quote, start, end, judgment)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                claim_id,
                source_id,
                matched.quote,
                matched.start,
                matched.end,
                EvidenceJudgment.PENDING.value,
            ),
        )
        evidence_id = int(cursor.lastrowid)
    return claim_id, evidence_id


def _set_evidence_many(store: Store, updates: list[tuple[int, str, str, str]]) -> None:
    with store.transaction() as db:
        for evidence_id, judgment, reason, checker in updates:
            db.execute(
                "UPDATE evidence SET judgment = ?, reason = ?, checker = ? WHERE id = ?",
                (judgment, reason, checker, evidence_id),
            )


def _refresh_claim_verdicts(store: Store, claim_ids: list[int]) -> dict[int, str]:
    verdicts: dict[int, str] = {}
    if not claim_ids:
        return verdicts
    with store.transaction() as db:
        for claim_id in claim_ids:
            rows = db.execute(
                "SELECT judgment FROM evidence WHERE claim_id = ?", (claim_id,)
            ).fetchall()
            values = {row["judgment"] for row in rows}
            if "supports" in values and "contradicts" not in values:
                verdict = ClaimVerdict.SUPPORTED.value
            elif "supports" in values and "contradicts" in values:
                verdict = ClaimVerdict.DISPUTED.value
            else:
                verdict = ClaimVerdict.UNVERIFIED.value
            db.execute("UPDATE claims SET verdict = ? WHERE id = ?", (verdict, claim_id))
            verdicts[claim_id] = verdict
    return verdicts


def _preferred_language(preferences: dict) -> str:
    languages = preferences.get("languages")
    if isinstance(languages, list):
        for language in languages:
            if isinstance(language, str) and language.strip():
                return language.strip()
    return "en"


def _request_dict(raw: str) -> dict:
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def run_quick(store: Store, run_id: str, services: PipelineServices) -> None:
    """Run one quick lookup from plan to check, stopping at the first supported claim."""
    started = time.monotonic()
    row = store.connection.execute(
        "SELECT question, request_json FROM runs WHERE id = ?", (run_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"run {run_id!r} does not exist")
    question = row["question"]
    request = _request_dict(row["request_json"])
    preferences = request.get("preferences")
    if not isinstance(preferences, dict):
        preferences = {}
    language = _preferred_language(preferences)
    context = request.get("context")
    if isinstance(context, str) and context.strip():
        context_text = context.strip()
    elif context is not None:
        context_text = json.dumps(context, ensure_ascii=False)
    else:
        context_text = "none"
    if services.today is None:
        today_text = datetime.now(UTC).date().isoformat()
    elif isinstance(services.today, date):
        today_text = services.today.isoformat()
    else:
        today_text = str(services.today)

    budget = Budget(store)
    memory = MethodMemory()
    with store.transaction() as db:
        db.execute("UPDATE runs SET status = 'running', depth = 'quick' WHERE id = ?", (run_id,))

    def elapsed() -> float:
        return round(max(0.0, time.monotonic() - started), 3)

    def fail(message: str) -> None:
        _finish_run(store, run_id, status="failed", stop_reason=message, active=elapsed())
        store.add_event(run_id, "run_failed", {"error": message})

    # Plan: one sub-question, at most two queries.
    plan_job = _claim_job(
        store, run_id, "plan", "plan", {"question": question, "max_subquestions": 1}
    )
    system, user = plan_prompt(
        today=today_text,
        question=question,
        context=context_text,
        preferences=preferences,
        max_subquestions=1,
    )
    try:
        planned = await ask_structured(
            services.planner, budget, run_id, plan_job, memory, system, user, PLAN_SCHEMA
        )
    except (StructuredError, ProviderError, BudgetError) as exc:
        message = _error_text(exc)
        _fail_job(store, plan_job, message)
        fail(message)
        return

    value = planned.value
    kind = value["kind"]
    raw_subquestions = list(value["subquestions"])[:1]
    raw_subquestion = raw_subquestions[0]
    sub_text = raw_subquestion["text"].strip()
    queries = [
        query.strip()
        for query in raw_subquestion["queries"]
        if isinstance(query, str) and query.strip()
    ][:2]
    if not sub_text or not queries:
        message = "plan gave no usable sub-question or queries"
        _fail_job(store, plan_job, message)
        fail(message)
        return
    importance = int(raw_subquestion["importance"])
    with store.transaction() as db:
        cursor = db.execute(
            """
            INSERT INTO subquestions (run_id, text, importance, status, added_in_round)
            VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, sub_text, importance, SubquestionStatus.OPEN.value, 0),
        )
        subquestion_id = int(cursor.lastrowid)
        db.execute(
            "UPDATE runs SET kind = ?, depth = ?, round = 1 WHERE id = ?",
            (kind, "quick", run_id),
        )
    store.finish_job(
        plan_job,
        {
            "kind": kind,
            "depth": "quick",
            "subquestions": [{"text": sub_text, "importance": importance, "queries": queries}],
            "prompt_version": PLAN_PROMPT_VERSION,
        },
    )
    store.add_event(
        run_id,
        "plan_created",
        {
            "kind": kind,
            "depth": "quick",
            "subquestions": 1,
            "prompt_version": PLAN_PROMPT_VERSION,
        },
    )

    # Search every planned query.
    search_lists: list[list[SearchHit]] = []
    succeeded = 0
    service_name = str(getattr(services.search, "service_name", type(services.search).__name__))
    for query in queries:
        job_id = _claim_job(
            store, run_id, "search", query, {"query": query, "subquestion_id": subquestion_id}
        )
        try:
            reservation = budget.reserve_search(
                run_id=run_id,
                service=service_name,
                price_micros=services.search.price_micros,
                job_id=job_id,
            )
        except BudgetError as exc:
            message = _error_text(exc)
            _fail_job(store, job_id, message)
            store.add_event(run_id, "search_failed", {"query": query, "error": message})
            continue
        try:
            hits = list(await services.search.search(query, services.search_limit, language))
        except SearchError as exc:
            message = _error_text(exc)
            budget.settle_search(reservation)
            _fail_job(store, job_id, message)
            store.add_event(run_id, "search_failed", {"query": query, "error": message})
            continue
        except Exception as exc:
            message = _error_text(exc)
            budget.settle_search(reservation)
            _fail_job(store, job_id, message)
            store.add_event(run_id, "search_failed", {"query": query, "error": message})
            continue
        budget.settle_search(reservation)
        _insert_search(store, run_id, subquestion_id, service_name, query, hits)
        succeeded += 1
        search_lists.append(hits)
        store.finish_job(job_id, {"query": query, "hits": len(hits)})
        store.add_event(run_id, "search_done", {"query": query, "hits": len(hits)})

    if succeeded == 0:
        fail("all searches failed")
        return

    pages = _select_pages(search_lists, limit=QUICK_PAGES)
    quick_stop = False

    for url, hit in pages:
        fetch_job = _claim_job(store, run_id, "fetch", url, {"url": url, "title": hit.title})
        try:
            page = await services.fetcher.fetch(url, services.fetch_timeout_seconds)
        except Exception as exc:
            page = FetchedPage("failed", url, None, None, b"", _error_text(exc))
        site = _registered_site(url)

        if page.status != "ok":
            source_id = _insert_source(
                store,
                run_id,
                url=url,
                final_url=page.final_url,
                status=page.status,
                http_status=page.http_status,
                detail=page.detail,
                title=None,
                published_at=None,
                text_sha256=None,
                site=site,
                canonical_url=None,
            )
            store.finish_job(
                fetch_job,
                {"url": url, "source_id": source_id, "status": page.status},
            )
            store.add_event(run_id, "fetch_finished", {"url": url, "status": page.status})
            continue

        extracted = None
        status = "failed"
        detail = None
        try:
            extracted = extract_page(
                page.body,
                page.content_type,
                page.final_url,
                timeout_seconds=services.extract_timeout_seconds,
            )
        except UnsupportedContent as exc:
            status = "unsupported"
            detail = _error_text(exc)
        except ExtractionTooShort as exc:
            status = "unsupported"
            detail = _error_text(exc)
        except ExtractionError as exc:
            status = "failed"
            detail = _error_text(exc)
        except Exception as exc:
            status = "failed"
            detail = _error_text(exc)

        if extracted is None:
            source_id = _insert_source(
                store,
                run_id,
                url=url,
                final_url=page.final_url,
                status=status,
                http_status=page.http_status,
                detail=detail,
                title=None,
                published_at=None,
                text_sha256=None,
                site=site,
                canonical_url=None,
            )
            store.finish_job(
                fetch_job,
                {"url": url, "source_id": source_id, "status": status, "detail": detail},
            )
            store.add_event(run_id, "fetch_finished", {"url": url, "status": status})
            continue

        # Save the page text before any model sees it.
        digest = write_page_text(store.home, extracted.text)
        saved_text = read_page_text(store.home, digest)
        title = extracted.title or (hit.title.strip() if hit.title else None) or None
        published_at = extracted.published_at or hit.published_at
        source_id = _insert_source(
            store,
            run_id,
            url=url,
            final_url=page.final_url,
            status="ok",
            http_status=page.http_status,
            detail=None,
            title=title,
            published_at=published_at,
            text_sha256=digest,
            site=site,
            canonical_url=extracted.canonical_url,
        )
        store.finish_job(
            fetch_job,
            {"url": url, "source_id": source_id, "status": "ok", "text_sha256": digest},
        )
        store.add_event(run_id, "fetch_finished", {"url": url, "status": "ok"})

        sections = select_sections(saved_text, sub_text, limit=QUICK_SECTIONS)
        for index, section in enumerate(sections):
            read_job = _claim_job(
                store,
                run_id,
                "read",
                f"{source_id}:{index}",
                {"source_id": source_id, "section": index, "url": url},
            )
            system, user = read_prompt(
                question=question,
                subquestion=sub_text,
                title=title,
                published_at=published_at,
                section=section,
            )
            try:
                read_reply = await ask_structured(
                    services.reader, budget, run_id, read_job, memory, system, user, READ_SCHEMA
                )
            except (StructuredError, ProviderError, BudgetError) as exc:
                message = _error_text(exc)
                _fail_job(store, read_job, message)
                store.add_event(
                    run_id,
                    "read_failed",
                    {"source_id": source_id, "section": index, "error": message},
                )
                continue

            entries = list(read_reply.value["claims"])[:MAX_CLAIMS_PER_SECTION]
            store.finish_job(
                read_job,
                {"source_id": source_id, "section": index, "claims": len(entries)},
            )

            touched_claim_ids: list[int] = []
            batch: list[dict[str, Any]] = []
            for entry in entries:
                claim_text = entry["claim"].strip()
                if not claim_text:
                    continue
                matched = match_quote(saved_text, entry["quote"])
                if matched is None:
                    store.add_event(
                        run_id,
                        "quote_rejected",
                        {"source_id": source_id, "claim": claim_text[:200]},
                    )
                    continue
                item_value = entry.get("item")
                item = (
                    item_value.strip()
                    if isinstance(item_value, str) and item_value.strip()
                    else None
                )
                claim_id, evidence_id = _insert_claim_with_evidence(
                    store,
                    run_id,
                    subquestion_id,
                    claim_text,
                    item,
                    source_id,
                    matched,
                )
                touched_claim_ids.append(claim_id)
                around = saved_text[
                    max(0, matched.start - CONTEXT_CHARS) : min(
                        len(saved_text), matched.end + CONTEXT_CHARS
                    )
                ]
                if number_gate(claim_text, around) == EvidenceJudgment.NOT_SURE:
                    _set_evidence_many(
                        store,
                        [
                            (
                                evidence_id,
                                EvidenceJudgment.NOT_SURE.value,
                                "a number or date in the claim is not in the quote or its "
                                "surroundings",
                                "number_gate",
                            )
                        ],
                    )
                else:
                    batch.append(
                        {
                            "number": len(batch) + 1,
                            "evidence_id": evidence_id,
                            "claim": claim_text,
                            "quote": matched.quote,
                            "context": around,
                        }
                    )

            if batch:
                check_job = _claim_job(
                    store,
                    run_id,
                    "check",
                    f"{source_id}:{index}",
                    {
                        "source_id": source_id,
                        "section": index,
                        "evidence_ids": [item["evidence_id"] for item in batch],
                    },
                )
                lines = [
                    f"{item['number']}. Claim: {item['claim']}\n"
                    f'Quote: "{item["quote"]}"\n'
                    f"Text around the quote: {item['context']}"
                    for item in batch
                ]
                system, user = check_prompt(items="\n\n".join(lines))
                try:
                    checked = await ask_structured(
                        services.checker,
                        budget,
                        run_id,
                        check_job,
                        memory,
                        system,
                        user,
                        CHECK_SCHEMA,
                    )
                except (StructuredError, ProviderError, BudgetError) as exc:
                    message = _error_text(exc)
                    _set_evidence_many(
                        store,
                        [
                            (
                                item["evidence_id"],
                                EvidenceJudgment.NOT_SURE.value,
                                "checker failed: " + message,
                                "checker_error",
                            )
                            for item in batch
                        ],
                    )
                    _fail_job(store, check_job, message)
                    store.add_event(
                        run_id,
                        "check_failed",
                        {"source_id": source_id, "section": index, "error": message},
                    )
                else:
                    checker_label = f"{checked.reply.served_model} {CHECK_PROMPT_VERSION}"
                    by_number: dict[int, list[dict[str, Any]]] = {}
                    for judgment in checked.value["judgments"]:
                        by_number.setdefault(int(judgment["number"]), []).append(judgment)
                    updates: list[tuple[int, str, str, str]] = []
                    for item in batch:
                        found = by_number.get(item["number"], [])
                        if len(found) == 1:
                            judgment = found[0]
                            updates.append(
                                (
                                    item["evidence_id"],
                                    judgment["judgment"],
                                    judgment["reason"],
                                    checker_label,
                                )
                            )
                        elif not found:
                            updates.append(
                                (
                                    item["evidence_id"],
                                    EvidenceJudgment.NOT_SURE.value,
                                    "checker gave no judgment for this claim",
                                    checker_label,
                                )
                            )
                        else:
                            updates.append(
                                (
                                    item["evidence_id"],
                                    EvidenceJudgment.NOT_SURE.value,
                                    "checker gave more than one judgment for this claim",
                                    checker_label,
                                )
                            )
                    _set_evidence_many(store, updates)
                    store.finish_job(
                        check_job,
                        {
                            "source_id": source_id,
                            "section": index,
                            "judgments": len(checked.value["judgments"]),
                        },
                    )
                    store.add_event(
                        run_id,
                        "check_done",
                        {
                            "source_id": source_id,
                            "section": index,
                            "judgments": len(checked.value["judgments"]),
                        },
                    )

            verdicts = _refresh_claim_verdicts(store, touched_claim_ids)
            supported_ids = [
                claim_id
                for claim_id, verdict in verdicts.items()
                if verdict == ClaimVerdict.SUPPORTED.value
            ]
            if supported_ids:
                quick_stop = True
                store.add_event(run_id, "claim_supported", {"claim_ids": supported_ids})
                break
        if quick_stop:
            break

    claim_rows = store.connection.execute(
        "SELECT verdict FROM claims WHERE subquestion_id = ?", (subquestion_id,)
    ).fetchall()
    if any(item["verdict"] == ClaimVerdict.SUPPORTED.value for item in claim_rows):
        sub_status = SubquestionStatus.ANSWERED.value
    elif claim_rows:
        sub_status = SubquestionStatus.PARTIAL.value
    else:
        sub_status = SubquestionStatus.OPEN.value
    with store.transaction() as db:
        db.execute("UPDATE subquestions SET status = ? WHERE id = ?", (sub_status, subquestion_id))
    stop_reason = "main question answered" if quick_stop else "quick run complete"
    _finish_run(store, run_id, status="done", stop_reason=stop_reason, active=elapsed())
    store.add_event(run_id, "run_done", {"stop_reason": stop_reason, "round": 1})


__all__ = ["PipelineServices", "RoleModel", "ask_structured", "run_quick"]
