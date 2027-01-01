import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing

import pytest

from claimbound.store import (
    JobSpec,
    Store,
    apply_migrations,
    connect,
    read_page_text,
    write_page_text,
)
from claimbound.store.database import split_statements

TABLES = {
    "runs",
    "subquestions",
    "jobs",
    "searches",
    "sources",
    "claims",
    "evidence",
    "conflicts",
    "spending",
    "quotas",
    "events",
}

OPEN_AND_WRITE = """
import sys
from pathlib import Path
from claimbound.store import Store

home, question, start = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
store = Store(home)
run_id = store.create_run(
    question=question,
    request={"question": question},
    config={},
    limit_micros=1_000_000,
    limit_seconds=60,
)
for i in range(start, start + 25):
    store.add_event(run_id, "tick", {"i": i})
store.close()
"""

WRITE_EVENTS = """
import sys
from pathlib import Path
from claimbound.store import Store

home, run_id, start = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
store = Store(home)
for i in range(start, start + 25):
    store.add_event(run_id, "tick", {"i": i})
store.close()
"""


def make_run(store: Store, question: str = "What is true?") -> str:
    return store.create_run(
        question=question,
        request={"question": question},
        config={"model": "test"},
        limit_micros=1_000_000,
        limit_seconds=60,
    )


def test_schema_has_every_table_and_safe_settings(tmp_path):
    with Store(tmp_path / "home") as store:
        db = store.connection
        tables = {
            row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert TABLES <= tables
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 10_000


def test_home_and_page_files_are_private(tmp_path):
    home = tmp_path / "state"
    text = "line one\r\ncaf\u00e9 \U0001f600\nline three"
    digest = write_page_text(home, text)

    assert digest == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert read_page_text(home, digest) == text
    page = home / "pages" / f"{digest}.txt"
    assert page.read_bytes() == text.encode("utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(home.stat().st_mode) == 0o700
        assert stat.S_IMODE(page.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(page.stat().st_mode) == 0o600
    assert write_page_text(home, text) == digest


@pytest.mark.parametrize("bad", ["", "abc", "../secret", "A" * 64, "0" * 63, "0" * 65])
def test_page_text_name_must_be_a_sha256(tmp_path, bad):
    with pytest.raises(ValueError):
        read_page_text(tmp_path / "home", bad)


def test_store_uses_private_home(tmp_path):
    home = tmp_path / "nested" / "store"
    with Store(home) as store:
        assert store.home == home
        assert store.path == home / "claimbound.db"
    if os.name == "posix":
        assert stat.S_IMODE(home.stat().st_mode) == 0o700


def test_numbered_upgrades_apply_in_order_once(tmp_path):
    upgrades = tmp_path / "upgrades"
    upgrades.mkdir()
    (upgrades / "0002_notes.sql").write_text(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL);\n", encoding="utf-8"
    )
    (upgrades / "0003_seed.sql").write_text(
        "INSERT INTO notes (text) VALUES ('ready');\n", encoding="utf-8"
    )
    path = tmp_path / "db.sqlite"
    with closing(connect(path, upgrades_dir=upgrades)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert [row["text"] for row in db.execute("SELECT text FROM notes")] == ["ready"]
    with closing(connect(path, upgrades_dir=upgrades)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 1


def test_a_failed_upgrade_leaves_the_old_version_and_tables(tmp_path):
    home = tmp_path / "home"
    with Store(home):
        pass
    upgrades = tmp_path / "upgrades"
    upgrades.mkdir()
    (upgrades / "0002_notes.sql").write_text(
        "CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT NOT NULL);\n", encoding="utf-8"
    )
    (upgrades / "0003_broken.sql").write_text("INSERT INTO missing_table VALUES (1);\n")
    with pytest.raises(sqlite3.OperationalError):
        connect(home / "claimbound.db", upgrades_dir=upgrades)

    with closing(connect(home / "claimbound.db")) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'notes'"
            ).fetchone()[0]
            == 0
        )


def test_upgrade_files_need_numbered_names(tmp_path):
    upgrades = tmp_path / "upgrades"
    upgrades.mkdir()
    (upgrades / "notes.sql").write_text("SELECT 1;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="NNNN_name"):
        connect(tmp_path / "db.sqlite", upgrades_dir=upgrades)


def test_split_statements_keeps_semicolons_inside_strings():
    statements = split_statements("CREATE TABLE t (x TEXT); INSERT INTO t VALUES ('a;b');\n")
    assert len(statements) == 2
    with pytest.raises(ValueError, match="incomplete"):
        split_statements("CREATE TABLE t (x TEXT)")


def test_job_and_followups_are_saved_together(tmp_path):
    with Store(tmp_path / "home") as store:
        run_id = make_run(store)
        first = store.add_job(run_id, "plan", "plan", {"question": "Q"})
        assert store.add_job(run_id, "plan", "plan", {"question": "Q"}) == first
        assert store.claim_job(first) is True
        assert store.claim_job(first) is False

        followup = JobSpec(run_id, "search", "q1", {"query": "Q"})
        store.finish_job(first, {"ok": True}, [followup])

        rows = store.connection.execute("SELECT * FROM jobs ORDER BY id").fetchall()
        assert [(r["kind"], r["status"]) for r in rows] == [("plan", "done"), ("search", "ready")]
        assert json.loads(rows[0]["result_json"]) == {"ok": True}
        assert rows[0]["attempts"] == 1
        assert json.loads(rows[1]["input_json"]) == {"query": "Q"}


def test_a_failed_followup_rolls_back_the_job_and_earlier_followups(tmp_path):
    with Store(tmp_path / "home") as store:
        run_id = make_run(store)
        job = store.add_job(run_id, "read", "page-1", {})
        assert store.claim_job(job)
        good = JobSpec(run_id, "search", "good", {})
        bad = JobSpec(run_id, "not-a-kind", "bad", {})

        with pytest.raises(sqlite3.IntegrityError):
            store.finish_job(job, {"claims": []}, [good, bad])

        row = store.connection.execute("SELECT * FROM jobs WHERE id = ?", (job,)).fetchone()
        assert row["status"] == "running"
        assert row["result_json"] is None
        kinds = [
            r["kind"]
            for r in store.connection.execute("SELECT kind FROM jobs WHERE id != ?", (job,))
        ]
        assert kinds == []


def test_only_a_running_job_can_finish(tmp_path):
    with Store(tmp_path / "home") as store:
        run_id = make_run(store)
        job = store.add_job(run_id, "plan", "plan", {})
        with pytest.raises(ValueError, match="not running"):
            store.finish_job(job, {})
        assert not store.claim_job(999_999)


def test_two_processes_open_and_write_at_once(tmp_path):
    home = tmp_path / "home"
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", OPEN_AND_WRITE, str(home), f"Question {n}?", str(n * 100)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for n in range(2)
    ]
    for process in processes:
        out, err = process.communicate(timeout=60)
        assert process.returncode == 0, err or out

    with Store(home) as store:
        db = store.connection
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 50
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1


def test_two_processes_write_events_to_one_run(tmp_path):
    home = tmp_path / "home"
    with Store(home) as store:
        run_id = make_run(store)

    processes = [
        subprocess.Popen(
            [sys.executable, "-c", WRITE_EVENTS, str(home), run_id, str(n * 100)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for n in range(2)
    ]
    for process in processes:
        out, err = process.communicate(timeout=60)
        assert process.returncode == 0, err or out

    with Store(home) as store:
        db = store.connection
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 50


def test_apply_migrations_returns_version(tmp_path):
    with closing(connect(tmp_path / "db.sqlite")) as db:
        assert apply_migrations(db) == 1
