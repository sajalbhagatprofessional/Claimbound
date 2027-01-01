from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import pytest

from claimbound.budget import ModelPrice
from claimbound.engine.pipeline import RoleModel
from claimbound.report import check_draft, sanitize_report, split_draft_sentences, write_report
from claimbound.results import build_result
from claimbound.store.database import Store
from claimbound.types import ModelReply

QUOTE = "Tables need regular compaction to stay fast."
CLAIM_HIGH_SUPPORTED = "Apache Iceberg tables need regular compaction."
CLAIM_LOW_SUPPORTED = "Compaction happens every day."
CLAIM_HIGH_UNSUPPORTED = "Compaction costs a lot of money."
NOW = "2027-01-01T00:00:00Z"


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


def _role(provider) -> RoleModel:
    return RoleModel(
        provider=provider,
        model_id="test/model",
        price=ModelPrice(input_usd_per_million=Decimal("1"), output_usd_per_million=Decimal("1")),
        max_output_tokens=1000,
        timeout_seconds=5.0,
        account="test-account",
    )


def _seed(store: Store) -> dict:
    run_id = store.create_run(
        question="What maintenance do Apache Iceberg tables need?",
        request={"preferences": {"languages": ["en"]}},
        config={},
        limit_micros=1_000_000,
        limit_seconds=60,
        limit_requests=20,
        status="done",
    )
    quote_end = len(QUOTE)
    with store.transaction() as db:
        db.execute(
            "UPDATE runs SET stop_reason = 'main question answered', kind = 'lookup', "
            "depth = 'quick', round = 1, active_seconds = 1.5, finished_at = ? WHERE id = ?",
            (NOW, run_id),
        )
        high_sub = int(
            db.execute(
                "INSERT INTO subquestions (run_id, text, importance, status, added_in_round) "
                "VALUES (?, ?, 3, 'answered', 0)",
                (run_id, "What maintenance do Apache Iceberg tables need?"),
            ).lastrowid
        )
        low_sub = int(
            db.execute(
                "INSERT INTO subquestions (run_id, text, importance, status, added_in_round) "
                "VALUES (?, ?, 1, 'partial', 0)",
                (run_id, "What else is useful?"),
            ).lastrowid
        )
        ok_source = int(
            db.execute(
                "INSERT INTO sources (run_id, url, final_url, status, http_status, detail, "
                "title, published_at, fetched_at, text_sha256, site) "
                "VALUES (?, ?, ?, 'ok', 200, NULL, 'Upkeep guide', NULL, ?, NULL, 'example.org')",
                (
                    run_id,
                    "https://example.org/upkeep",
                    "https://example.org/upkeep",
                    NOW,
                ),
            ).lastrowid
        )
        db.execute(
            "INSERT INTO sources (run_id, url, final_url, status, http_status, detail, "
            "fetched_at, site) VALUES (?, ?, ?, 'blocked', 403, 'access blocked (HTTP 403)', ?, "
            "'example.com')",
            (
                run_id,
                "https://example.com/blocked",
                "https://example.com/blocked",
                NOW,
            ),
        )
        high_supported = int(
            db.execute(
                "INSERT INTO claims (run_id, subquestion_id, text, verdict) VALUES (?, ?, ?, ?)",
                (run_id, high_sub, CLAIM_HIGH_SUPPORTED, "supported"),
            ).lastrowid
        )
        low_supported = int(
            db.execute(
                "INSERT INTO claims (run_id, subquestion_id, text, verdict) VALUES (?, ?, ?, ?)",
                (run_id, low_sub, CLAIM_LOW_SUPPORTED, "supported"),
            ).lastrowid
        )
        high_unsupported = int(
            db.execute(
                "INSERT INTO claims (run_id, subquestion_id, text, verdict) VALUES (?, ?, ?, ?)",
                (run_id, high_sub, CLAIM_HIGH_UNSUPPORTED, "unverified"),
            ).lastrowid
        )
        evidence_one = int(
            db.execute(
                "INSERT INTO evidence (claim_id, source_id, quote, start, end, judgment, reason, "
                "checker) VALUES (?, ?, ?, 0, ?, 'supports', 'states it', 'test/model check-v1')",
                (high_supported, ok_source, QUOTE, quote_end),
            ).lastrowid
        )
        evidence_two = int(
            db.execute(
                "INSERT INTO evidence (claim_id, source_id, quote, start, end, judgment, reason, "
                "checker) VALUES (?, ?, ?, 0, ?, 'supports', 'states it', 'test/model check-v1')",
                (low_supported, ok_source, QUOTE, quote_end),
            ).lastrowid
        )
        db.execute(
            "INSERT INTO searches (run_id, subquestion_id, service, query, results_json, "
            "created_at) VALUES (?, ?, 'fake-search', 'q', '[]', ?)",
            (run_id, high_sub, NOW),
        )
        read_job = int(
            db.execute(
                "INSERT INTO jobs (run_id, kind, key, input_json, status) "
                "VALUES (?, 'read', 'read-seed', '{}', 'done')",
                (run_id,),
            ).lastrowid
        )
        check_job = int(
            db.execute(
                "INSERT INTO jobs (run_id, kind, key, input_json, status) "
                "VALUES (?, 'check', 'check-seed', '{}', 'done')",
                (run_id,),
            ).lastrowid
        )
        for job_id, model, actual in (
            (read_job, "m-read", 10),
            (check_job, "m-check", 20),
        ):
            db.execute(
                "INSERT INTO spending (run_id, job_id, service, model, reserved_micros, "
                "actual_micros, input_tokens, output_tokens, state, created_at) "
                "VALUES (?, ?, 'test-account', ?, ?, ?, 1, 1, 'settled', ?)",
                (run_id, job_id, model, actual, actual, NOW),
            )
        db.execute(
            "INSERT INTO spending (run_id, job_id, service, model, reserved_micros, "
            "actual_micros, state, created_at) VALUES (?, NULL, 'fake-search', NULL, 30, 30, "
            "'settled', ?)",
            (run_id, NOW),
        )
    return {
        "run_id": run_id,
        "high_supported": high_supported,
        "low_supported": low_supported,
        "high_unsupported": high_unsupported,
        "evidence_one": evidence_one,
        "evidence_two": evidence_two,
    }


def test_build_result_orders_claims_and_builds_the_receipt(tmp_path):
    with Store(tmp_path) as store:
        ids = _seed(store)
        result = build_result(store, ids["run_id"])
        assert result["run_id"] == ids["run_id"]
        assert result["status"] == "done"
        assert result["stop_reason"] == "main question answered"
        assert result["next_cursor"] is None

        assert [claim["text"] for claim in result["claims"]] == [
            CLAIM_HIGH_SUPPORTED,
            CLAIM_LOW_SUPPORTED,
            CLAIM_HIGH_UNSUPPORTED,
        ]
        first = result["claims"][0]
        assert first["id"] == f"C{ids['high_supported']}"
        assert first["verdict"] == "supported"
        assert first["independent_sources"] == 1
        assert first["only_user_generated"] is False
        assert first["subquestion"] == "What maintenance do Apache Iceberg tables need?"
        assert len(first["evidence"]) == 1
        evidence = first["evidence"][0]
        assert evidence["id"] == f"E{ids['evidence_one']}"
        assert evidence["quote"] == QUOTE
        assert evidence["judgment"] == "supports"
        assert evidence["url"] == "https://example.org/upkeep"
        assert evidence["title"] == "Upkeep guide"
        assert evidence["fetched_at"] == NOW

        assert result["conflicts"] == []
        assert result["gaps"] == [
            {
                "kind": "blocked",
                "detail": "https://example.com/blocked: access blocked (HTTP 403)",
            }
        ]
        receipt = result["receipt"]
        assert receipt["models"] == [
            {"role": "reader", "model": "m-read", "requests": 1},
            {"role": "checker", "model": "m-check", "requests": 1},
        ]
        assert receipt["searches"] == 1
        assert receipt["pages_read"] == 1
        assert receipt["pages_blocked"] == 1
        assert receipt["cost_usd"] == pytest.approx(0.00006)
        assert receipt["cost_is_exact"] is True
        assert receipt["seconds"] == 1.5
        assert receipt["same_model_read_and_checked"] is False
        assert receipt["switches"] == []


def test_sanitize_report_removes_invented_urls_and_evidence_ids():
    text = (
        "Compaction helps [E1](https://evil.example/x), see [E99], "
        "and read https://invented.example/page. Valid [E1]."
    )
    cleaned = sanitize_report(text, {"E1": "https://example.org/upkeep"})
    assert "evil.example" not in cleaned
    assert "invented.example" not in cleaned
    assert "E99" not in cleaned
    assert "[E1](https://example.org/upkeep)" in cleaned
    assert cleaned.count("[E1](https://example.org/upkeep)") == 2


def test_write_report_never_returns_model_written_urls_or_bad_ids(tmp_path):
    with Store(tmp_path) as store:
        ids = _seed(store)
        ev = f"E{ids['evidence_one']}"
        provider = ScriptedProvider(
            [
                {
                    "report": (
                        f"Compaction helps {ev} see https://invented.example/page "
                        f"and [E999]. Keep tables fast [{ev}](https://evil.example/x)."
                    )
                }
            ]
        )
        payload = asyncio.run(
            write_report(store, ids["run_id"], writer=_role(provider), checker=None)
        )
        report = payload["report"]
        assert "invented.example" not in report
        assert "evil.example" not in report
        assert "E999" not in report
        assert f"[{ev}](https://example.org/upkeep)" in report
        assert payload["prompt_version"] == "write-v1"
        assert payload["writer_model"] == "test/model"

        sent = provider.requests[0].user
        assert "https://" not in sent
        assert "http://" not in sent
        assert ev in sent
        assert QUOTE in sent
        assert "C" in sent

        job = store.connection.execute(
            "SELECT status, result_json FROM jobs WHERE run_id = ? AND kind = 'write'",
            (ids["run_id"],),
        ).fetchone()
        assert job["status"] == "done"
        assert json.loads(job["result_json"])["report"] == report


def test_check_draft_classifies_sentences_and_skips_headings_and_questions(tmp_path):
    with Store(tmp_path) as store:
        ids = _seed(store)
        ev = f"E{ids['evidence_one']}"
        provider = ScriptedProvider(
            [
                {
                    "judgments": [
                        {
                            "number": 1,
                            "reason": "The quote states it.",
                            "judgment": "supports",
                        }
                    ]
                }
            ]
        )
        draft = (
            f"Compaction keeps tables fast [{ev}].\n\n"
            "# Heading\n\n"
            "Is this a question?\n\n"
            "Unrelated words xyzzy.\n\n"
            "Read https://invented.example/page for details."
        )
        checks = asyncio.run(check_draft(store, ids["run_id"], draft, checker=_role(provider)))
        assert [item["judgment"] for item in checks] == [
            "supported",
            "no_evidence",
            "unknown_source",
        ]
        assert checks[0]["evidence_ids"] == [ev]
        assert checks[1]["evidence_ids"] == []
        assert checks[2]["evidence_ids"] == []
        assert "Compaction keeps tables fast" in checks[0]["sentence"]

        sent = provider.requests[0].user
        assert "Compaction keeps tables fast" in sent
        assert QUOTE in sent
        assert "Heading" not in sent
        assert "Is this a question" not in sent

        job = store.connection.execute(
            "SELECT status FROM jobs WHERE run_id = ? AND kind = 'draft'",
            (ids["run_id"],),
        ).fetchone()
        assert job["status"] == "done"


def test_split_draft_sentences_ignores_headings_questions_and_bullets():
    draft = "# Title\nFirst sentence. Second one!\n- A bullet item?\n- A bullet fact "
    assert split_draft_sentences(draft) == [
        "First sentence.",
        "Second one!",
        "A bullet fact",
    ]
