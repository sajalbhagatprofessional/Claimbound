from __future__ import annotations

import asyncio
import json
from decimal import Decimal

from claimbound.budget import Budget, ModelPrice
from claimbound.engine import PipelineServices, RoleModel, run_quick
from claimbound.evidence.quotes import match_quote
from claimbound.store.database import Store
from claimbound.store.pages import read_page_text
from claimbound.types import FetchedPage, ModelReply, SearchHit

QUESTION = "What maintenance do Apache Iceberg tables need?"
SUBQUESTION = "What maintenance do Apache Iceberg tables need?"
QUERY = "iceberg table maintenance"

PAGE_TEXT = (
    "Upkeep guide\n\n"
    "Apache Iceberg tables need regular compaction to stay fast and small. "
    "Small files slow down planning, so teams compact them into larger files each day. "
    "Regular maintenance keeps queries predictable and metadata small for growing tables.\n"
)
QUOTE_ONE = "Apache Iceberg tables need regular compaction to stay fast and small."
QUOTE_TWO = "Small files slow down planning, so teams compact them into larger files each day."
CLAIM_ONE = "Apache Iceberg tables need regular compaction to stay fast and small."
CLAIM_TWO = "Small files slow down planning, so teams compact them into larger files each day."

HITS = [
    SearchHit("https://example.org/upkeep", "Upkeep guide", "Compaction guide", None),
    SearchHit("https://example.com/other", "Other page", "", None),
    SearchHit("https://sample.net/x", "Another page", "", None),
]

PLAN_REPLY = {
    "kind": "lookup",
    "depth": "quick",
    "subquestions": [
        {
            "text": SUBQUESTION,
            "importance": 3,
            "queries": [QUERY],
        }
    ],
}
READ_REPLY = {
    "claims": [
        {"claim": CLAIM_ONE, "quote": QUOTE_ONE, "item": None},
        {"claim": CLAIM_TWO, "quote": QUOTE_TWO, "item": None},
    ]
}
CHECK_REPLY = {
    "judgments": [
        {"number": 1, "reason": "The text states compaction is needed.", "judgment": "supports"},
        {
            "number": 2,
            "reason": "The text is about planning, not the claim.",
            "judgment": "unrelated",
        },
    ]
}


class ScriptedProvider:
    def __init__(self, replies: list[dict | str]):
        self.replies = [reply if isinstance(reply, str) else json.dumps(reply) for reply in replies]
        self.requests = []

    async def complete(self, model, request):
        self.requests.append(request)
        if not self.replies:
            raise AssertionError("scripted provider ran out of replies")
        return ModelReply(
            text=self.replies.pop(0),
            input_tokens=10,
            output_tokens=5,
            cost_micros=None,
            served_model="test/model",
        )


class FakeSearch:
    service_name = "fake-search"
    price_micros = 2500

    def __init__(self, hits: list[SearchHit]):
        self.hits = list(hits)
        self.calls = []

    async def search(self, query, limit, language):
        self.calls.append((query, limit, language))
        return list(self.hits)


class FakeFetcher:
    def __init__(self, pages: dict[str, bytes]):
        self.pages = pages
        self.calls = []

    async def fetch(self, url, timeout_seconds):
        self.calls.append((url, timeout_seconds))
        if url in self.pages:
            return FetchedPage("ok", url, 200, "text/plain; charset=utf-8", self.pages[url], None)
        return FetchedPage("failed", url, 404, None, b"", "HTTP 404")


def _services(replies: list[dict | str], *, pages: dict[str, bytes] | None = None):
    provider = ScriptedProvider(replies)
    price = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))
    role = RoleModel(
        provider=provider,
        model_id="test/model",
        price=price,
        max_output_tokens=500,
        timeout_seconds=5.0,
        account="test-account",
    )
    search = FakeSearch(HITS)
    fetcher = FakeFetcher(
        pages if pages is not None else {"https://example.org/upkeep": PAGE_TEXT.encode()}
    )
    services = PipelineServices(
        planner=role,
        reader=role,
        checker=role,
        search=search,
        fetcher=fetcher,
        search_limit=5,
        fetch_timeout_seconds=20.0,
        extract_timeout_seconds=30.0,
        today="2027-01-01",
    )
    return services, provider, search, fetcher


def _create_run(store: Store) -> str:
    return store.create_run(
        question=QUESTION,
        request={"context": "data team", "preferences": {"languages": ["en"]}},
        config={},
        limit_micros=1_000_000,
        limit_seconds=60,
        limit_requests=10,
    )


def test_quick_run_produces_supported_claim_with_recheckable_quote(tmp_path):
    with Store(tmp_path) as store:
        run_id = _create_run(store)
        services, provider, search, fetcher = _services([PLAN_REPLY, READ_REPLY, CHECK_REPLY])
        asyncio.run(run_quick(store, run_id, services))

        run = store.connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert run["status"] == "done"
        assert run["kind"] == "lookup"
        assert run["depth"] == "quick"
        assert run["stop_reason"] == "main question answered"
        assert run["round"] == 1
        assert run["finished_at"]
        assert run["active_seconds"] >= 0

        subs = store.connection.execute(
            "SELECT * FROM subquestions WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert len(subs) == 1
        assert subs[0]["text"] == SUBQUESTION
        assert subs[0]["status"] == "answered"

        searches = store.connection.execute(
            "SELECT * FROM searches WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert len(searches) == 1
        assert searches[0]["service"] == "fake-search"
        assert searches[0]["query"] == QUERY
        hits = json.loads(searches[0]["results_json"])
        assert len(hits) == 3
        assert hits[0][0] == "https://example.org/upkeep"
        assert search.calls == [(QUERY, 5, "en")]

        sources = store.connection.execute(
            "SELECT * FROM sources WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert len(sources) == 1
        source = sources[0]
        assert source["status"] == "ok"
        assert source["url"] == "https://example.org/upkeep"
        assert source["site"] == "example.org"
        saved = read_page_text(store.home, source["text_sha256"])
        assert saved == PAGE_TEXT
        assert fetcher.calls == [("https://example.org/upkeep", 20.0)]

        claims = store.connection.execute(
            "SELECT * FROM claims WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        assert [claim["verdict"] for claim in claims] == ["supported", "unverified"]
        assert [claim["text"] for claim in claims] == [CLAIM_ONE, CLAIM_TWO]

        evidence = store.connection.execute(
            "SELECT * FROM evidence WHERE claim_id = ? ORDER BY id", (claims[0]["id"],)
        ).fetchall()
        evidence += store.connection.execute(
            "SELECT * FROM evidence WHERE claim_id = ? ORDER BY id", (claims[1]["id"],)
        ).fetchall()
        assert len(evidence) == 2
        assert [row["judgment"] for row in evidence] == ["supports", "unrelated"]
        assert evidence[0]["checker"] == "test/model check-v1"
        assert evidence[1]["checker"] == "test/model check-v1"
        assert evidence[0]["reason"] == "The text states compaction is needed."
        assert [row["quote"] for row in evidence] == [QUOTE_ONE, QUOTE_TWO]

        for row in evidence:
            match = match_quote(saved, row["quote"])
            assert match is not None
            assert saved[match.start : match.end] == row["quote"]
            assert (match.start, match.end) == (row["start"], row["end"])
        for claim in claims:
            rows = store.connection.execute(
                "SELECT judgment FROM evidence WHERE claim_id = ?", (claim["id"],)
            ).fetchall()
            judgments = [row["judgment"] for row in rows]
            if claim["verdict"] == "supported":
                assert "supports" in judgments
                assert "contradicts" not in judgments
            else:
                assert "supports" not in judgments

        jobs = store.connection.execute(
            "SELECT kind, status, result_json FROM jobs WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        assert [job["kind"] for job in jobs] == ["plan", "search", "fetch", "read", "check"]
        assert all(job["status"] == "done" for job in jobs)
        assert json.loads(jobs[0]["result_json"])["prompt_version"] == "plan-v1"

        events = store.connection.execute(
            "SELECT kind, data_json FROM events WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        plan_events = [
            json.loads(event["data_json"]) for event in events if event["kind"] == "plan_created"
        ]
        assert plan_events
        assert plan_events[0]["prompt_version"] == "plan-v1"

        budget = Budget(store)
        assert budget.model_requests(run_id) == 3
        assert budget.counted_micros(run_id) == 2500 + 3 * 15
        spending = store.connection.execute(
            "SELECT * FROM spending WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        assert len(spending) == 4
        assert [row["service"] for row in spending] == [
            "test-account",
            "fake-search",
            "test-account",
            "test-account",
        ]
        assert all(row["state"] == "settled" for row in spending)
        assert spending[1]["actual_micros"] == 2500
        assert [row["actual_micros"] for row in spending if row["model"]] == [15, 15, 15]
        assert len(provider.requests) == 3


def test_quick_run_drops_a_quote_that_is_not_in_the_saved_page(tmp_path):
    bad_read = {
        "claims": [
            {
                "claim": CLAIM_ONE,
                "quote": "Apache Iceberg tables need regular compaction every single hour.",
                "item": None,
            }
        ]
    }
    with Store(tmp_path) as store:
        run_id = _create_run(store)
        services, _, _, _ = _services([PLAN_REPLY, bad_read])
        asyncio.run(run_quick(store, run_id, services))

        run = store.connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert run["status"] == "done"
        assert run["stop_reason"] == "quick run complete"
        sub = store.connection.execute(
            "SELECT * FROM subquestions WHERE run_id = ?", (run_id,)
        ).fetchone()
        assert sub["status"] == "open"
        assert store.connection.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 0
        assert store.connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 0
        jobs = store.connection.execute(
            "SELECT kind, status FROM jobs WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        assert [job["kind"] for job in jobs] == [
            "plan",
            "search",
            "fetch",
            "read",
            "fetch",
            "fetch",
        ]
        assert all(job["status"] == "done" for job in jobs)
        events = store.connection.execute(
            "SELECT kind FROM events WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert "quote_rejected" in {event["kind"] for event in events}
        assert Budget(store).model_requests(run_id) == 2


def test_quick_run_marks_a_missing_number_not_sure_without_a_check_call(tmp_path):
    numbered_read = {
        "claims": [
            {
                "claim": "Apache Iceberg tables need 5 compactions every day to stay fast.",
                "quote": QUOTE_ONE,
                "item": None,
            }
        ]
    }
    with Store(tmp_path) as store:
        run_id = _create_run(store)
        services, _, _, _ = _services([PLAN_REPLY, numbered_read])
        asyncio.run(run_quick(store, run_id, services))

        run = store.connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert run["status"] == "done"
        assert run["stop_reason"] == "quick run complete"
        claim = store.connection.execute(
            "SELECT * FROM claims WHERE run_id = ?", (run_id,)
        ).fetchone()
        assert claim["verdict"] == "unverified"
        evidence = store.connection.execute(
            "SELECT * FROM evidence WHERE claim_id = ?", (claim["id"],)
        ).fetchone()
        assert evidence["judgment"] == "not_sure"
        assert evidence["checker"] == "number_gate"
        jobs = store.connection.execute(
            "SELECT kind FROM jobs WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        assert [job["kind"] for job in jobs] == [
            "plan",
            "search",
            "fetch",
            "read",
            "fetch",
            "fetch",
        ]
        assert Budget(store).model_requests(run_id) == 2


def test_quick_run_fails_cleanly_when_the_plan_reply_stays_invalid(tmp_path):
    with Store(tmp_path) as store:
        run_id = _create_run(store)
        services, _, _, _ = _services(["not json", "still not json"])
        asyncio.run(run_quick(store, run_id, services))

        run = store.connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert run["status"] == "failed"
        assert run["stop_reason"]
        assert run["finished_at"]
        plan = store.connection.execute(
            "SELECT status, error FROM jobs WHERE run_id = ? AND kind = 'plan'", (run_id,)
        ).fetchone()
        assert plan["status"] == "failed"
        assert plan["error"]
        assert Budget(store).model_requests(run_id) == 2
