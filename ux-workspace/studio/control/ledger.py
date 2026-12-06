"""Studio run ledger (SQLite): one row per curated run, with the slice-A state machine.

The ledger records what the Studio asked for and what it observed. It never stores draft text,
worker output or tokens; native PersonaDesk ``jobs``/``drafts`` stay authoritative and the ledger
only references them (``job_id``, ``draft_id``, recomputed ``artifact_hash``).

State machine (data model, contract §3)::

    accepted -> queued -> running -> awaiting_review | failed | interrupted
    accepted -> failed | interrupted          queued -> failed | interrupted

Every field constraint is enforced twice: by Python validation with a readable error, and by
SQLite ``CHECK`` constraints and triggers so that a stray ``UPDATE`` cannot break the rules
either. Each transition timestamp is written once.

Stdlib only. Run from the repository root (tests):
``workshops/personal-agent-multilora/.venv/Scripts/python.exe -m pytest ux-workspace/studio/tests``
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RUN_ID_RE = re.compile(r"^run-[0-9a-f]{12}$")
JOB_ID_RE = re.compile(r"^job-[0-9a-f]{12}$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
REQUEST_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

MODES = ("rehearsal",)
STATUSES = ("accepted", "queued", "running", "awaiting_review", "failed", "interrupted")
NONTERMINAL = ("accepted", "queued", "running")
TERMINAL = ("awaiting_review", "failed", "interrupted")
MAX_LIST = 50

# Sanitized error codes with the text the timeline may show (contract §6). Nothing else, and
# never raw worker output, reaches the ledger or the browser.
ERROR_CODES: dict[str, str] = {
    "setup_failed": "PersonaDesk could not create the job",
    "worker_failed": "the worker reported a failure",
    "worker_timeout": "the worker did not finish in time",
    "terminal_result_invalid": "the worker returned no valid terminal result",
    "job_not_awaiting_review": "the job did not reach review",
    "draft_missing": "no stored draft was found",
    "artifact_hash_mismatch": "the stored draft failed its hash check",
    "writer_mismatch": "the draft came from an unexpected writer",
    "runner_error": "the runner hit an internal error",
    "interrupted_by_restart": "the runner restarted during the run",
}

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "accepted": ("queued", "failed", "interrupted"),
    "queued": ("running", "failed", "interrupted"),
    "running": ("awaiting_review", "failed", "interrupted"),
    "awaiting_review": (),
    "failed": (),
    "interrupted": (),
}

_HEX12 = "[0-9a-f]" * 12
_STATUS_SQL = ", ".join(f"'{s}'" for s in STATUSES)
_TRANSITION_SQL = " OR ".join(
    f"(OLD.status = '{old}' AND NEW.status IN ({', '.join(repr(n) for n in new)}))"
    for old, new in TRANSITIONS.items() if new
)
_SEALED = ("draft_id", "draft_revision", "artifact_hash", "fixture_hash", "policy_refs")
_SEALED_ALL_SET = " AND ".join(f"{c} IS NOT NULL" for c in _SEALED)
_SEALED_NONE_SET = " AND ".join(f"{c} IS NULL" for c in _SEALED)
_TIMESTAMPS = ("accepted_at", "queued_at", "running_at", "finished_at")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY CHECK (run_id GLOB 'run-{_HEX12}'),
    idempotency_key TEXT NOT NULL UNIQUE CHECK (
        length(idempotency_key) BETWEEN 8 AND 64
        AND idempotency_key NOT GLOB '*[^A-Za-z0-9-]*'),
    request_hash TEXT NOT NULL CHECK (length(request_hash) = 64
        AND request_hash NOT GLOB '*[^0-9a-f]*'),
    exercise_id TEXT NOT NULL,
    subject_revision TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK (generation >= 1),
    release_id TEXT NOT NULL,
    persona TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('rehearsal')),
    controller TEXT NOT NULL CHECK (length(controller) > 0),
    writer TEXT NOT NULL CHECK (length(writer) > 0),
    status TEXT NOT NULL CHECK (status IN ({_STATUS_SQL})),
    accepted_at TEXT NOT NULL,
    queued_at TEXT,
    running_at TEXT,
    finished_at TEXT,
    job_id TEXT UNIQUE CHECK (job_id IS NULL OR job_id GLOB 'job-{_HEX12}'),
    draft_id TEXT,
    draft_revision INTEGER CHECK (draft_revision IS NULL OR draft_revision >= 1),
    artifact_hash TEXT,
    fixture_hash TEXT,
    policy_refs TEXT,
    attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts = 1),
    error_code TEXT,
    response_status INTEGER,
    response_body TEXT,
    CHECK ((status = 'awaiting_review') = ({_SEALED_ALL_SET})),
    CHECK (status = 'awaiting_review' OR ({_SEALED_NONE_SET})),
    CHECK ((status IN ('failed', 'interrupted')) = (error_code IS NOT NULL)),
    CHECK (status NOT IN ('queued', 'running', 'awaiting_review') OR job_id IS NOT NULL),
    CHECK ((status IN ('awaiting_review', 'failed', 'interrupted')) = (finished_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS runs_accepted ON runs (accepted_at);
CREATE TABLE IF NOT EXISTS fixture_generations (
    exercise_id TEXT PRIMARY KEY,
    generation INTEGER NOT NULL CHECK (generation >= 1),
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS runs_transition BEFORE UPDATE OF status ON runs
WHEN NEW.status <> OLD.status AND NOT ({_TRANSITION_SQL})
BEGIN SELECT RAISE(ABORT, 'invalid run status transition'); END;
""" + "".join(
    f"""CREATE TRIGGER IF NOT EXISTS runs_{ts}_once BEFORE UPDATE OF {ts} ON runs
WHEN OLD.{ts} IS NOT NULL AND NEW.{ts} IS NOT OLD.{ts}
BEGIN SELECT RAISE(ABORT, '{ts} is written once'); END;
""" for ts in _TIMESTAMPS
) + """CREATE TRIGGER IF NOT EXISTS runs_job_once BEFORE UPDATE OF job_id ON runs
WHEN OLD.job_id IS NOT NULL AND NEW.job_id IS NOT OLD.job_id
BEGIN SELECT RAISE(ABORT, 'job_id is written once'); END;
"""


class LedgerError(Exception):
    """A ledger write was refused (constraint or concurrency)."""


class InvalidTransition(LedgerError):
    pass


class DuplicateKey(LedgerError):
    pass


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def new_run_id() -> str:
    return "run-" + uuid.uuid4().hex[:12]


def request_hash(body: dict[str, Any]) -> str:
    """sha256 (hex) of the canonical JSON request body: sorted keys, no whitespace."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise ValueError(message)


@dataclass
class Ledger:
    conn: sqlite3.Connection

    @classmethod
    def open(cls, path: Path) -> Ledger:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.commit()
        return cls(conn)

    def close(self) -> None:
        self.conn.close()

    # ---- reads -------------------------------------------------------------------------------
    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def get_by_key(self, key: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs WHERE idempotency_key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        _require(isinstance(limit, int) and 1 <= limit <= MAX_LIST, "limit must be 1..50")
        rows = self.conn.execute(
            "SELECT * FROM runs ORDER BY accepted_at DESC, rowid DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def count_runs(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0])

    def nonterminal(self) -> list[dict[str, Any]]:
        marks = ", ".join("?" for _ in NONTERMINAL)
        rows = self.conn.execute(
            f"SELECT * FROM runs WHERE status IN ({marks}) ORDER BY rowid", NONTERMINAL
        ).fetchall()
        return [dict(r) for r in rows]

    def generation(self, exercise_id: str) -> int:
        """Current fixture generation; starts at 1 (slice A never changes it)."""
        self.conn.execute(
            "INSERT OR IGNORE INTO fixture_generations (exercise_id, generation, created_at)"
            " VALUES (?, 1, ?)", (exercise_id, now()))
        self.conn.commit()
        row = self.conn.execute(
            "SELECT generation FROM fixture_generations WHERE exercise_id = ?", (exercise_id,)
        ).fetchone()
        return int(row[0])

    # ---- writes ------------------------------------------------------------------------------
    def create_run(
        self, *, idempotency_key: str, request_hash: str, exercise_id: str,
        subject_revision: str, generation: int, release_id: str, persona: str, mode: str,
        controller: str, writer: str, run_id: str | None = None,
    ) -> dict[str, Any]:
        run_id = run_id or new_run_id()
        _require(bool(RUN_ID_RE.match(run_id)), "run_id format")
        _require(isinstance(idempotency_key, str) and bool(IDEMPOTENCY_KEY_RE.match(
            idempotency_key)) and idempotency_key.isascii(), "idempotency_key format")
        _require(isinstance(request_hash, str) and bool(REQUEST_HASH_RE.match(request_hash)),
                 "request_hash must be sha256 hex")
        _require(isinstance(exercise_id, str) and bool(SLUG_RE.match(exercise_id)),
                 "exercise_id format")
        _require(isinstance(generation, int) and not isinstance(generation, bool)
                 and generation >= 1, "generation must be >= 1")
        _require(mode in MODES, "mode must be rehearsal")
        for name, value in (("subject_revision", subject_revision), ("release_id", release_id),
                            ("persona", persona), ("controller", controller),
                            ("writer", writer)):
            _require(isinstance(value, str) and bool(value), f"{name} is required")
        try:
            self.conn.execute(
                "INSERT INTO runs (run_id, idempotency_key, request_hash, exercise_id,"
                " subject_revision, generation, release_id, persona, mode, controller, writer,"
                " status, accepted_at, attempts) VALUES (?,?,?,?,?,?,?,?,?,?,?,'accepted',?,1)",
                (run_id, idempotency_key, request_hash, exercise_id, subject_revision,
                 generation, release_id, persona, mode, controller, writer, now()),
            )
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            if "idempotency_key" in str(exc):
                raise DuplicateKey("idempotency key already used") from exc
            raise LedgerError(str(exc)) from exc
        return self.get_run(run_id)  # type: ignore[return-value]

    def _transition(self, run_id: str, new: str, **fields: Any) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run is None:
            raise LedgerError(f"unknown run {run_id}")
        if new not in TRANSITIONS[run["status"]]:
            raise InvalidTransition(f"{run_id}: {run['status']} -> {new} is not allowed")
        stamp = {"queued": "queued_at", "running": "running_at"}.get(new, "finished_at")
        fields[stamp] = now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        try:
            cur = self.conn.execute(
                f"UPDATE runs SET status = ?, {sets} WHERE run_id = ? AND status = ?",
                (new, *fields.values(), run_id, run["status"]),
            )
            if cur.rowcount != 1:
                raise InvalidTransition(f"{run_id} changed concurrently")
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise LedgerError(str(exc)) from exc
        except InvalidTransition:
            self.conn.rollback()
            raise
        return self.get_run(run_id)  # type: ignore[return-value]

    def mark_queued(self, run_id: str, job_id: str) -> dict[str, Any]:
        _require(isinstance(job_id, str) and bool(JOB_ID_RE.match(job_id)), "job_id format")
        return self._transition(run_id, "queued", job_id=job_id)

    def mark_running(self, run_id: str) -> dict[str, Any]:
        return self._transition(run_id, "running")

    def seal(self, run_id: str, *, draft_id: str, draft_revision: int, artifact_hash: str,
             fixture_hash: str, policy_refs: list[dict[str, Any]]) -> dict[str, Any]:
        _require(isinstance(draft_id, str) and bool(draft_id), "draft_id is required")
        _require(isinstance(draft_revision, int) and draft_revision >= 1, "draft_revision >= 1")
        _require(bool(CONTENT_HASH_RE.match(artifact_hash or "")), "artifact_hash format")
        _require(bool(CONTENT_HASH_RE.match(fixture_hash or "")), "fixture_hash format")
        _require(isinstance(policy_refs, list) and bool(policy_refs) and all(
            isinstance(p, dict) and set(p) == {"id", "version", "hash"} for p in policy_refs),
            "policy_refs must list {id, version, hash}")
        return self._transition(
            run_id, "awaiting_review", draft_id=draft_id, draft_revision=draft_revision,
            artifact_hash=artifact_hash, fixture_hash=fixture_hash,
            policy_refs=json.dumps(policy_refs, sort_keys=True, separators=(",", ":")),
        )

    def fail(self, run_id: str, error_code: str) -> dict[str, Any]:
        _require(error_code in ERROR_CODES and error_code != "interrupted_by_restart",
                 "error_code must be a known failure code")
        return self._transition(run_id, "failed", error_code=error_code)

    def interrupt(self, run_id: str, error_code: str = "interrupted_by_restart") -> dict[str, Any]:
        _require(error_code in ERROR_CODES, "error_code must be a known code")
        return self._transition(run_id, "interrupted", error_code=error_code)

    def sweep_nonterminal(self) -> list[dict[str, Any]]:
        """Startup recovery: every accepted/queued/running run becomes ``interrupted``."""
        return [self.interrupt(run["run_id"]) for run in self.nonterminal()]

    # ---- idempotent replay -------------------------------------------------------------------
    def store_response(self, run_id: str, status: int, body: dict[str, Any]) -> None:
        self.conn.execute(
            "UPDATE runs SET response_status = ?, response_body = ? WHERE run_id = ?"
            " AND response_status IS NULL",
            (status, json.dumps(body, sort_keys=True, separators=(",", ":")), run_id),
        )
        self.conn.commit()

    def stored_response(self, run_id: str) -> tuple[int, dict[str, Any]] | None:
        row = self.conn.execute(
            "SELECT response_status, response_body FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None or row[0] is None:
            return None
        return int(row[0]), json.loads(row[1])
