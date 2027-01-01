"""Build the evidence package returned to callers from saved store rows."""

from __future__ import annotations

from typing import Any

from claimbound.budget import Budget
from claimbound.store.database import Store

ROLE_BY_JOB = {
    "plan": "planner",
    "review": "planner",
    "read": "reader",
    "check": "checker",
    "draft": "checker",
    "write": "writer",
}


def _same_source(left: Any, right: Any) -> bool:
    if left["site"] and left["site"] == right["site"]:
        return True
    if left["canonical_url"] and left["canonical_url"] == right["canonical_url"]:
        return True
    return bool(left["text_sha256"] and left["text_sha256"] == right["text_sha256"])


def _independent_group_count(rows: list[Any]) -> int:
    count = len(rows)
    if count == 0:
        return 0
    parent = list(range(count))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left in range(count):
        for right in range(left + 1, count):
            if _same_source(rows[left], rows[right]):
                root_left = find(left)
                root_right = find(right)
                if root_left != root_right:
                    parent[root_right] = root_left
    return len({find(index) for index in range(count)})


def build_result(store: Store, run_id: str) -> dict:
    """Return the full result dict for one run, even while it is still running."""
    db = store.connection
    run = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise LookupError(f"run {run_id!r} does not exist")

    claim_rows = db.execute(
        """
        SELECT c.id, c.subquestion_id, c.text, c.verdict, c.merged_into,
               s.importance AS importance, s.text AS subquestion_text
        FROM claims c
        JOIN subquestions s ON s.id = c.subquestion_id
        WHERE c.run_id = ? AND c.merged_into IS NULL
        """,
        (run_id,),
    ).fetchall()

    evidence_rows = db.execute(
        """
        SELECT e.id, e.claim_id, e.quote, e.judgment, e.reason, e.checker,
               s.id AS source_id, s.url, s.final_url, s.title, s.published_at,
               s.fetched_at, s.text_sha256, s.site, s.user_generated, s.canonical_url
        FROM evidence e
        JOIN sources s ON s.id = e.source_id
        WHERE s.run_id = ?
        ORDER BY e.id
        """,
        (run_id,),
    ).fetchall()
    evidence_by_claim: dict[int, list[Any]] = {}
    for row in evidence_rows:
        evidence_by_claim.setdefault(row["claim_id"], []).append(row)

    verdict_rank = {"supported": 0, "disputed": 1, "unverified": 2}
    ordered_claims = sorted(
        claim_rows,
        key=lambda row: (
            verdict_rank.get(row["verdict"], 3),
            -row["importance"],
            row["id"],
        ),
    )

    claims: list[dict] = []
    for claim in ordered_claims:
        rows = evidence_by_claim.get(claim["id"], [])
        supporting = [row for row in rows if row["judgment"] == "supports"]
        groups = _independent_group_count(supporting)
        only_user_generated = bool(supporting) and all(
            bool(row["user_generated"]) for row in supporting
        )
        claims.append(
            {
                "id": f"C{claim['id']}",
                "subquestion": claim["subquestion_text"],
                "text": claim["text"],
                "verdict": claim["verdict"],
                "independent_sources": groups,
                "only_user_generated": only_user_generated,
                "evidence": [
                    {
                        "id": f"E{row['id']}",
                        "quote": row["quote"],
                        "judgment": row["judgment"],
                        "url": row["final_url"] or row["url"],
                        "title": row["title"],
                        "published_at": row["published_at"],
                        "fetched_at": row["fetched_at"],
                        "text_sha256": row["text_sha256"],
                    }
                    for row in rows
                ],
            }
        )

    conflict_rows = db.execute(
        """
        SELECT c.claim_a, c.claim_b, c.about
        FROM conflicts c
        WHERE c.run_id = ?
        ORDER BY c.id
        """,
        (run_id,),
    ).fetchall()
    conflicts = [
        {
            "claims": [f"C{row['claim_a']}", f"C{row['claim_b']}"],
            "about": row["about"],
        }
        for row in conflict_rows
    ]

    gap_rows = db.execute(
        "SELECT url, status, detail FROM sources WHERE run_id = ? AND status != 'ok' ORDER BY id",
        (run_id,),
    ).fetchall()
    gaps = []
    for row in gap_rows:
        detail = row["detail"]
        gaps.append(
            {
                "kind": row["status"],
                "detail": f"{row['url']}: {detail}" if detail else row["url"],
            }
        )

    spending_rows = db.execute(
        """
        SELECT sp.service, sp.model, sp.state, sp.actual_micros, j.kind AS job_kind
        FROM spending sp
        LEFT JOIN jobs j ON j.id = sp.job_id
        WHERE sp.run_id = ?
        ORDER BY sp.id
        """,
        (run_id,),
    ).fetchall()

    model_counts: dict[tuple[str, str], int] = {}
    model_order: list[tuple[str, str]] = []
    read_models: set[str] = set()
    check_models: set[str] = set()
    for row in spending_rows:
        kind = row["job_kind"] or ""
        if row["model"]:
            role = ROLE_BY_JOB.get(kind, kind or "unknown")
            key = (role, row["model"])
            if key not in model_counts:
                model_counts[key] = 0
                model_order.append(key)
            model_counts[key] += 1
            if kind == "read":
                read_models.add(row["model"])
            elif kind == "check":
                check_models.add(row["model"])
    models = [
        {"role": role, "model": model, "requests": model_counts[(role, model)]}
        for role, model in model_order
    ]

    active_spending = [row for row in spending_rows if row["state"] != "released"]
    cost_is_exact = all(
        row["state"] == "settled" and row["actual_micros"] is not None for row in active_spending
    )
    counted = Budget(store).counted_micros(run_id)

    searches = db.execute(
        "SELECT COUNT(*) AS total FROM searches WHERE run_id = ?", (run_id,)
    ).fetchone()["total"]
    pages_read = db.execute(
        "SELECT COUNT(*) AS total FROM sources WHERE run_id = ? AND status = 'ok'",
        (run_id,),
    ).fetchone()["total"]
    pages_blocked = db.execute(
        "SELECT COUNT(*) AS total FROM sources WHERE run_id = ? AND status = 'blocked'",
        (run_id,),
    ).fetchone()["total"]

    receipt = {
        "models": models,
        "searches": searches,
        "pages_read": pages_read,
        "pages_blocked": pages_blocked,
        "cost_usd": round(counted / 1_000_000, 6),
        "cost_is_exact": cost_is_exact,
        "seconds": run["active_seconds"],
        "same_model_read_and_checked": bool(read_models)
        and bool(check_models)
        and read_models == check_models,
        "switches": [],
    }

    return {
        "run_id": run["id"],
        "status": run["status"],
        "stop_reason": run["stop_reason"],
        "question": run["question"],
        "claims": claims,
        "conflicts": conflicts,
        "gaps": gaps,
        "receipt": receipt,
        "next_cursor": None,
    }


__all__ = ["build_result"]
