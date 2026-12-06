"""Evaluation ledger (data-model "Evaluation ledger"; writer: the evaluator only).

``evaluation-state/evaluations.sqlite3``. Records move ``queued -> running -> pass | fail |
infrastructure_error`` and are immutable once finished: SQLite triggers refuse any UPDATE of a
finished row, any change of a row's subject/grader/expectation, and every DELETE. Subject
deletion is recorded separately in ``deleted_subjects`` (M9). ``not_checked`` and
``historical`` are never stored; the service computes them.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

TERMINAL = ("pass", "fail", "infrastructure_error")
SUBJECT_COLUMNS = ("project_id", "revision", "starter_commit", "run_id", "attempt", "job_id",
                   "draft_id", "artifact_hash", "mode")
FIXED_COLUMNS = ("evaluation_id", "check_id", "scope", "subject_kind", *SUBJECT_COLUMNS,
                 "grader_id", "grader_version", "grader_sha256", "expected", "created_at")

_FIXED_CHANGED = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in FIXED_COLUMNS)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS evaluations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluation_id TEXT NOT NULL UNIQUE CHECK (length(evaluation_id) = 16
        AND evaluation_id GLOB 'evl-*' AND substr(evaluation_id, 5) NOT GLOB '*[^0-9a-f]*'),
    check_id TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('presentation', 'behavior', 'safety')),
    subject_kind TEXT NOT NULL
        CHECK (subject_kind IN ('revision', 'run', 'fresh-control', 'stored-run-control')),
    project_id TEXT, revision TEXT, starter_commit TEXT,
    run_id TEXT, attempt INTEGER, job_id TEXT, draft_id TEXT, artifact_hash TEXT, mode TEXT,
    grader_id TEXT NOT NULL, grader_version TEXT NOT NULL, grader_sha256 TEXT NOT NULL,
    expected TEXT NOT NULL CHECK (expected IN ('pass', 'fail')),
    status TEXT NOT NULL
        CHECK (status IN ('queued', 'running', 'pass', 'fail', 'infrastructure_error')),
    reason_code TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS evaluations_revision ON evaluations (project_id, revision);
CREATE INDEX IF NOT EXISTS evaluations_run ON evaluations (run_id);
CREATE TRIGGER IF NOT EXISTS evaluations_finished_immutable BEFORE UPDATE ON evaluations
WHEN OLD.status IN ('pass', 'fail', 'infrastructure_error')
BEGIN SELECT RAISE(ABORT, 'evaluation records are immutable once finished'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_subject_immutable BEFORE UPDATE ON evaluations
WHEN {_FIXED_CHANGED}
BEGIN SELECT RAISE(ABORT, 'evaluation records are immutable: subject and grader are fixed'); END;
CREATE TRIGGER IF NOT EXISTS evaluations_no_delete BEFORE DELETE ON evaluations
BEGIN SELECT RAISE(ABORT, 'evaluation records are immutable: no delete'); END;
CREATE TABLE IF NOT EXISTS deleted_subjects (
    project_id TEXT PRIMARY KEY,
    deleted_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency (
    caller TEXT NOT NULL,
    key TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    status INTEGER NOT NULL,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (caller, key)
);
"""

_TRANSITIONS = {"queued": {"running", *TERMINAL}, "running": set(TERMINAL)}


class LedgerError(Exception):
    pass


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_evaluation_id() -> str:
    return "evl-" + uuid.uuid4().hex[:12]


class EvalLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    # ---- evaluations ----------------------------------------------------------------------
    def create(self, record: dict[str, Any]) -> dict[str, Any]:
        row = {c: record.get(c) for c in FIXED_COLUMNS}
        row["evaluation_id"] = row["evaluation_id"] or new_evaluation_id()
        row["created_at"] = row["created_at"] or now()
        cols = [*row, "status"]
        with self._lock, closing(self._connect()) as conn:
            conn.execute(f"INSERT INTO evaluations ({', '.join(cols)}) VALUES "
                         f"({', '.join('?' for _ in cols)})", (*row.values(), "queued"))
            conn.commit()
        return self.get(row["evaluation_id"])

    def get(self, evaluation_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM evaluations WHERE evaluation_id = ?",
                               (evaluation_id,)).fetchone()
        return dict(row) if row else None

    def _move(self, evaluation_id: str, new: str, reason: str | None) -> None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute("SELECT status FROM evaluations WHERE evaluation_id = ?",
                               (evaluation_id,)).fetchone()
            if row is None:
                raise LedgerError(f"unknown evaluation {evaluation_id}")
            if new not in _TRANSITIONS.get(row["status"], set()):
                raise LedgerError(f"{evaluation_id}: {row['status']} -> {new} not allowed")
            finished = now() if new in TERMINAL else None
            try:
                conn.execute("UPDATE evaluations SET status = ?, reason_code = ?, finished_at = ?"
                             " WHERE evaluation_id = ? AND status = ?",
                             (new, reason, finished, evaluation_id, row["status"]))
                conn.commit()
            except sqlite3.DatabaseError as exc:
                raise LedgerError(str(exc)) from None

    def start(self, evaluation_id: str) -> None:
        self._move(evaluation_id, "running", None)

    def finish(self, evaluation_id: str, status: str, reason_code: str) -> None:
        if status not in TERMINAL:
            raise LedgerError(f"not a terminal status: {status}")
        self._move(evaluation_id, status, reason_code)

    def unfinished(self) -> list[str]:
        with closing(self._connect()) as conn:
            return [r[0] for r in conn.execute(
                "SELECT evaluation_id FROM evaluations WHERE status IN ('queued', 'running')"
                " ORDER BY seq")]

    def query(self, where: str, args: tuple[Any, ...]) -> list[dict[str, Any]]:
        """Matching records, newest first."""
        with closing(self._connect()) as conn:
            return [dict(r) for r in conn.execute(
                f"SELECT * FROM evaluations WHERE {where} ORDER BY seq DESC", args)]

    # ---- deleted subjects -----------------------------------------------------------------
    def mark_deleted(self, project_id: str) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute("INSERT OR IGNORE INTO deleted_subjects (project_id, deleted_at)"
                         " VALUES (?, ?)", (project_id, now()))
            conn.commit()

    def is_deleted(self, project_id: str) -> bool:
        with closing(self._connect()) as conn:
            return conn.execute("SELECT 1 FROM deleted_subjects WHERE project_id = ?",
                                (project_id,)).fetchone() is not None

    # ---- idempotency ----------------------------------------------------------------------
    def idempotent(self, caller: str, key: str) -> tuple[str, int, dict[str, Any]] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT body_sha256, status, response FROM idempotency"
                               " WHERE caller = ? AND key = ?", (caller, key)).fetchone()
        return (row[0], row[1], json.loads(row[2])) if row else None

    def remember(self, caller: str, key: str, body_sha256: str, status: int,
                 response: dict[str, Any]) -> None:
        with self._lock, closing(self._connect()) as conn:
            conn.execute("INSERT OR IGNORE INTO idempotency VALUES (?, ?, ?, ?, ?, ?)",
                         (caller, key, body_sha256, status, json.dumps(response), now()))
            conn.commit()
