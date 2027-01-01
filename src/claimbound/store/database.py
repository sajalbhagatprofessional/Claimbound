"""SQLite access, short transactions, and numbered schema upgrades."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from claimbound.types import Depth, JobKind, JobStatus, RunStatus

from .paths import home_dir

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
UPGRADES_DIR = Path(__file__).with_name("upgrades")
BASE_SCHEMA_VERSION = 1
_UPGRADE_NAME = re.compile(r"^(\d{4})_.+\.sql$")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def split_statements(sql: str) -> list[str]:
    """Split a SQL script into complete statements without breaking strings or triggers."""
    statements: list[str] = []
    chars: list[str] = []
    for char in sql:
        chars.append(char)
        if char == ";" and sqlite3.complete_statement("".join(chars)):
            statement = "".join(chars).strip()
            if statement:
                statements.append(statement)
            chars = []
    if "".join(chars).strip():
        raise ValueError("SQL script ends with an incomplete statement")
    return statements


def _load_upgrades(folder: Path) -> list[tuple[int, Path]]:
    if not folder.exists():
        return []
    found: dict[int, Path] = {}
    for path in sorted(folder.glob("*.sql")):
        match = _UPGRADE_NAME.fullmatch(path.name)
        if not match:
            raise ValueError(f"upgrade file must be named NNNN_name.sql: {path.name}")
        number = int(match.group(1))
        if number <= BASE_SCHEMA_VERSION:
            raise ValueError(f"upgrade number must be greater than {BASE_SCHEMA_VERSION}")
        if number in found:
            raise ValueError(f"duplicate upgrade number {number}")
        found[number] = path
    return sorted(found.items())


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run one short write transaction and hold the write lock from the start."""
    if connection.in_transaction:
        raise RuntimeError("transactions cannot be nested")
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    else:
        connection.execute("COMMIT")


def apply_migrations(
    connection: sqlite3.Connection,
    *,
    schema_path: Path = SCHEMA_PATH,
    upgrades_dir: Path = UPGRADES_DIR,
) -> int:
    """Apply the base schema and numbered upgrades in order. Return the new version."""
    upgrades = _load_upgrades(upgrades_dir)
    latest = max([BASE_SCHEMA_VERSION, *(number for number, _ in upgrades)])
    schema_sql = schema_path.read_text(encoding="utf-8")

    with transaction(connection):
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > latest:
            raise RuntimeError(
                f"database schema version {version} is newer than this code supports ({latest})"
            )
        if version == 0:
            for statement in split_statements(schema_sql):
                connection.execute(statement)
            version = BASE_SCHEMA_VERSION
            connection.execute(f"PRAGMA user_version = {version}")
        for number, path in upgrades:
            if number <= version:
                continue
            for statement in split_statements(path.read_text(encoding="utf-8")):
                connection.execute(statement)
            version = number
            connection.execute(f"PRAGMA user_version = {version}")
    return version


def _enable_wal(connection: sqlite3.Connection) -> None:
    """Switch to WAL, retrying because a new database can be locked during another open."""
    deadline = time.monotonic() + 10.0
    while True:
        try:
            mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        except sqlite3.OperationalError as error:
            message = str(error).lower()
            if ("locked" not in message and "busy" not in message) or time.monotonic() >= deadline:
                raise
        else:
            if str(mode).lower() == "wal":
                return
            raise RuntimeError(f"could not enable WAL mode, got {mode!r}")
        time.sleep(0.05)


def connect(db_path: Path | str, *, upgrades_dir: Path = UPGRADES_DIR) -> sqlite3.Connection:
    """Open a database with safe defaults and bring its schema up to date."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA foreign_keys = ON")
        _enable_wal(connection)
        connection.execute("PRAGMA synchronous = NORMAL")
        apply_migrations(connection, upgrades_dir=upgrades_dir)
    except BaseException:
        connection.close()
        raise
    return connection


@dataclass(frozen=True)
class JobSpec:
    """A follow-up job saved in the same transaction as the job that caused it."""

    run_id: str
    kind: str
    key: str
    input: dict
    not_before: str | None = None


class Store:
    """One process's access to the local database and saved page files."""

    def __init__(
        self,
        home: Path | str | None = None,
        *,
        upgrades_dir: Path = UPGRADES_DIR,
    ) -> None:
        self.home = home_dir(home)
        self.path = self.home / "claimbound.db"
        self._connection = connect(self.path, upgrades_dir=upgrades_dir)

    @property
    def connection(self) -> sqlite3.Connection:
        return self._connection

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with transaction(self._connection) as db:
            yield db

    def create_run(
        self,
        *,
        question: str,
        request: dict,
        config: dict,
        limit_micros: int,
        limit_seconds: int,
        request_key: str | None = None,
        limit_requests: int | None = None,
        status: RunStatus | str = RunStatus.QUEUED,
        depth: Depth | str | None = None,
    ) -> str:
        if not question.strip():
            raise ValueError("question must not be empty")
        if limit_micros < 0:
            raise ValueError("limit_micros must not be negative")
        if limit_seconds < 0:
            raise ValueError("limit_seconds must not be negative")
        if limit_requests is not None and limit_requests < 0:
            raise ValueError("limit_requests must not be negative")
        run_id = "run_" + secrets.token_hex(8)
        with self.transaction() as db:
            db.execute(
                """
                INSERT INTO runs (
                  id, request_key, question, request_json, config_json, status,
                  depth, limit_micros, limit_seconds, limit_requests, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    request_key,
                    question,
                    _json(request),
                    _json(config),
                    str(status),
                    str(depth) if depth is not None else None,
                    limit_micros,
                    limit_seconds,
                    limit_requests,
                    utc_now(),
                ),
            )
        return run_id

    @staticmethod
    def _insert_job(
        db: sqlite3.Connection,
        run_id: str,
        kind: JobKind | str,
        key: str,
        input: dict,
        not_before: str | None = None,
    ) -> int:
        db.execute(
            """
            INSERT INTO jobs (run_id, kind, key, input_json, not_before)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (run_id, kind, key) DO NOTHING
            """,
            (run_id, str(kind), key, _json(input), not_before),
        )
        row = db.execute(
            "SELECT id FROM jobs WHERE run_id = ? AND kind = ? AND key = ?",
            (run_id, str(kind), key),
        ).fetchone()
        if row is None:
            raise LookupError(f"run {run_id!r} does not exist")
        return int(row["id"])

    def add_job(
        self,
        run_id: str,
        kind: JobKind | str,
        key: str,
        input: dict,
        *,
        not_before: str | None = None,
    ) -> int:
        """Add work once. The same run, kind, and key return the existing job id."""
        with self.transaction() as db:
            return self._insert_job(db, run_id, kind, key, input, not_before)

    def claim_job(self, job_id: int) -> bool:
        """Move a ready job to running. Return False if another worker has it."""
        with self.transaction() as db:
            cursor = db.execute(
                """
                UPDATE jobs SET status = 'running', attempts = attempts + 1
                WHERE id = ? AND status = 'ready'
                """,
                (job_id,),
            )
            return cursor.rowcount == 1

    def finish_job(
        self,
        job_id: int,
        result: dict | None,
        followups: Iterable[JobSpec] = (),
    ) -> None:
        """Save a job result and its follow-up jobs together, or save nothing."""
        with self.transaction() as db:
            row = db.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise LookupError(f"job {job_id} does not exist")
            if row["status"] != JobStatus.RUNNING:
                raise ValueError(f"job {job_id} is not running")
            db.execute(
                "UPDATE jobs SET status = 'done', result_json = ?, error = NULL WHERE id = ?",
                (_json(result) if result is not None else None, job_id),
            )
            for followup in followups:
                self._insert_job(
                    db,
                    followup.run_id,
                    followup.kind,
                    followup.key,
                    followup.input,
                    followup.not_before,
                )

    def add_event(self, run_id: str, kind: str, data: dict) -> None:
        with self.transaction() as db:
            db.execute(
                "INSERT INTO events (run_id, at, kind, data_json) VALUES (?, ?, ?, ?)",
                (run_id, utc_now(), kind, _json(data)),
            )
