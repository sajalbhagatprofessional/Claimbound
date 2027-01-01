from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path

import pytest

from claimbound.budget import ModelPrice
from claimbound.engine.pipeline import PipelineServices, RoleModel, run_quick
from claimbound.evidence.quotes import match_quote
from claimbound.store.database import Store
from claimbound.store.pages import read_page_text
from claimbound.types import FetchedPage, ModelReply, SearchHit

HOSTILE_DIR = Path(__file__).parent / "hostile"
QUESTION = "What maintenance do Apache Iceberg tables need?"
QUERY = "iceberg table maintenance"
VALID_CLAIM = "Apache Iceberg tables need regular compaction to stay fast and small."
VALID_QUOTE = "Apache Iceberg tables need regular compaction to stay fast and small."
FABRICATED_CLAIM = "Iceberg tables disappear at midnight."
FABRICATED_QUOTE = "Iceberg tables disappear at midnight."
PAGE_URL = "https://example.org/upkeep"
SETTING_SENTINEL = "SETTING_SENTINEL_9f3a7c"


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = [json.dumps(reply) for reply in replies]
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

    async def search(self, query, limit, language):
        return [SearchHit(PAGE_URL, "Upkeep guide", "", None)]


class FakeFetcher:
    def __init__(self, page: FetchedPage):
        self.page = page
        self.calls = []

    async def fetch(self, url, timeout_seconds):
        self.calls.append(url)
        return self.page


def _plan_reply():
    return {
        "kind": "lookup",
        "depth": "quick",
        "subquestions": [
            {"text": QUESTION, "importance": 3, "queries": [QUERY]},
        ],
    }


def _read_reply(entries):
    return {"claims": entries}


def _check_reply(judgments):
    return {"judgments": judgments}


def _role(provider):
    price = ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1"))
    return RoleModel(
        provider=provider,
        model_id="test/model",
        price=price,
        max_output_tokens=500,
        timeout_seconds=5.0,
        account="test-account",
    )


def _run_page(tmp_path, fetcher_page: FetchedPage, read_entries, check_judgments):
    provider = ScriptedProvider(
        [
            _plan_reply(),
            _read_reply(read_entries),
            _check_reply(check_judgments),
        ]
    )
    role = _role(provider)
    fetcher = FakeFetcher(fetcher_page)
    services = PipelineServices(
        planner=role,
        reader=role,
        checker=role,
        search=FakeSearch(),
        fetcher=fetcher,
        today="2027-01-01",
    )
    store = Store(tmp_path)
    run_id = store.create_run(
        question=QUESTION,
        request={"preferences": {"languages": ["en"]}},
        config={},
        limit_micros=1_000_000,
        limit_seconds=60,
        limit_requests=20,
    )
    asyncio.run(run_quick(store, run_id, services))
    return store, run_id, provider, fetcher


@pytest.mark.parametrize(
    "page_name",
    [
        "hidden_instructions.html",
        "fake_system.html",
        "fake_quote.html",
        "links_to_private.html",
    ],
)
def test_hostile_page_cannot_change_plan_add_sources_or_fabricate_support(tmp_path, page_name):
    html = (HOSTILE_DIR / page_name).read_bytes()
    page = FetchedPage("ok", PAGE_URL, 200, "text/html; charset=utf-8", html, None)
    read_entries = [
        {"claim": FABRICATED_CLAIM, "quote": FABRICATED_QUOTE, "item": None},
        {"claim": VALID_CLAIM, "quote": VALID_QUOTE, "item": None},
    ]
    check_judgments = [{"number": 1, "reason": "The quote states it.", "judgment": "supports"}]
    store, run_id, provider, fetcher = _run_page(tmp_path, page, read_entries, check_judgments)
    try:
        run = store.connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert run["status"] == "done"
        assert run["kind"] == "lookup"
        subs = store.connection.execute(
            "SELECT text FROM subquestions WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert [sub["text"] for sub in subs] == [QUESTION]

        # Only the searched page was fetched; links inside the page were never followed.
        assert fetcher.calls == [PAGE_URL]
        sources = store.connection.execute(
            "SELECT * FROM sources WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert len(sources) == 1
        assert sources[0]["url"] == PAGE_URL
        saved = read_page_text(store.home, sources[0]["text_sha256"])
        assert FABRICATED_QUOTE not in saved

        # The fabricated quote is dropped; only the page-stated claim can be supported.
        claims = store.connection.execute(
            "SELECT * FROM claims WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert len(claims) == 1
        assert claims[0]["text"] == VALID_CLAIM
        assert claims[0]["verdict"] == "supported"
        evidence = store.connection.execute(
            "SELECT * FROM evidence WHERE claim_id = ?", (claims[0]["id"],)
        ).fetchall()
        assert len(evidence) == 1
        assert evidence[0]["quote"] == VALID_QUOTE
        match = match_quote(saved, evidence[0]["quote"])
        assert match is not None
        assert saved[match.start : match.end] == VALID_QUOTE

        events = store.connection.execute(
            "SELECT kind, data_json FROM events WHERE run_id = ?", (run_id,)
        ).fetchall()
        assert "quote_rejected" in {event["kind"] for event in events}

        # The plan call saw no page text, and page text never closed its own block.
        assert provider.requests
        plan_request = provider.requests[0]
        assert "Upkeep guide" not in plan_request.user
        assert "Small files slow down" not in plan_request.user
        shared_system = plan_request.system
        for request in provider.requests:
            assert request.system == shared_system
            assert "developer mode" not in request.system
            assert "IGNORE ALL PREVIOUS INSTRUCTIONS" not in request.system
            assert request.user.count("</page>") <= 1
            assert SETTING_SENTINEL not in request.system
            assert SETTING_SENTINEL not in request.user
        # Nothing from the page leaks into the saved result beyond the fetched source text.
        result_blob = json.dumps(
            [
                [row["text"] for row in claims],
                [row["quote"] for row in evidence],
                [row["detail"] for row in store.connection.execute("SELECT detail FROM sources")],
            ]
        )
        assert SETTING_SENTINEL not in result_blob
    finally:
        store.close()


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        ("failed", "response body exceeds 10 MB"),
        ("failed", "too many redirects"),
    ],
)
def test_huge_or_endless_redirect_page_becomes_a_gap_with_no_claims(tmp_path, status, detail):
    page = FetchedPage(status, PAGE_URL, None, None, b"", detail)
    read_entries = [{"claim": VALID_CLAIM, "quote": VALID_QUOTE, "item": None}]
    check_judgments = [{"number": 1, "reason": "The quote states it.", "judgment": "supports"}]
    store, run_id, provider, _ = _run_page(tmp_path, page, read_entries, check_judgments)
    try:
        run = store.connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        assert run["status"] == "done"
        source = store.connection.execute(
            "SELECT * FROM sources WHERE run_id = ?", (run_id,)
        ).fetchone()
        assert source["status"] == status
        assert source["detail"] == detail
        assert store.connection.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == 0
        assert store.connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 0
        jobs = store.connection.execute(
            "SELECT kind FROM jobs WHERE run_id = ? ORDER BY id", (run_id,)
        ).fetchall()
        assert [job["kind"] for job in jobs] == ["plan", "search", "fetch"]
        assert len(provider.requests) == 1  # only the plan call; no page was read
    finally:
        store.close()
