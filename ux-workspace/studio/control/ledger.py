"""Studio run ledger (SQLite): one row per curated run, its attempts, fixture generations and
sealed-run exports.

The ledger records what the Studio asked for and what it observed. It never stores draft text,
worker output or tokens; native PersonaDesk ``jobs``/``drafts`` stay authoritative and the ledger
only references them (``job_id``, ``draft_id``, recomputed ``artifact_hash``).

State machine (data model, contract §3)::

    accepted -> queued -> running -> awaiting_review | failed | interrupted
    accepted -> failed | interrupted          queued -> failed | interrupted
    failed | interrupted -> accepted          (retry: a new attempt, slice B)

Slice B (contracts §13, data model "Run ledger additions"): a run may carry an immutable
``project_id``/``project_revision`` association; every attempt has its own row in ``attempts``
(own source key, native job, status, error code and timestamps) that is frozen once terminal, so
a retry never loses earlier evidence; the run's sealed fields come only from the attempt that
succeeded. A confirmed reset increments the exercise's fixture generation and appends a history
row. Nothing in this ledger is ever deleted: runs, attempts, generations, history, exports and
write requests all refuse ``DELETE``.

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
PROJECT_ID_RE = re.compile(r"^prj-[0-9a-f]{12}$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SCHEMA_VERSION = 2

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
    "stopped_by_learner": "the learner stopped the run",
}
INTERRUPT_CODES = ("interrupted_by_restart", "stopped_by_learner")
WRITE_OPS = ("stop", "retry", "reset")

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

_RETRY_SQL = ("(OLD.status IN ('failed', 'interrupted') AND NEW.status = 'accepted'"
              " AND NEW.attempts = OLD.attempts + 1)")
_ATTEMPT_TRANSITION_SQL = _TRANSITION_SQL
_TERMINAL_SQL = ", ".join(f"'{s}'" for s in TERMINAL)
_SHA40 = "[0-9a-f]" * 40


def _no_delete(table: str) -> str:
    return (f"CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table}\n"
            f"BEGIN SELECT RAISE(ABORT, '{table} rows are never deleted'); END;\n")


def _no_update(table: str) -> str:
    return (f"CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table}\n"
            f"BEGIN SELECT RAISE(ABORT, '{table} rows are immutable'); END;\n")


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
    attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts >= 1),
    error_code TEXT,
    response_status INTEGER,
    response_body TEXT,
    project_id TEXT CHECK (project_id IS NULL OR project_id GLOB 'prj-{_HEX12}'),
    project_revision TEXT CHECK (project_revision IS NULL OR project_revision GLOB '{_SHA40}'),
    CHECK ((project_id IS NULL) = (project_revision IS NULL)),
    CHECK ((status = 'awaiting_review') = ({_SEALED_ALL_SET})),
    CHECK (status = 'awaiting_review' OR ({_SEALED_NONE_SET})),
    CHECK ((status IN ('failed', 'interrupted')) = (error_code IS NOT NULL)),
    CHECK (status NOT IN ('queued', 'running', 'awaiting_review') OR job_id IS NOT NULL),
    CHECK ((status IN ('awaiting_review', 'failed', 'interrupted')) = (finished_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS runs_accepted ON runs (accepted_at);
CREATE TABLE IF NOT EXISTS attempts (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    source_key TEXT NOT NULL UNIQUE,
    job_id TEXT UNIQUE CHECK (job_id IS NULL OR job_id GLOB 'job-{_HEX12}'),
    status TEXT NOT NULL CHECK (status IN ({_STATUS_SQL})),
    error_code TEXT,
    accepted_at TEXT NOT NULL,
    queued_at TEXT,
    running_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (run_id, attempt),
    CHECK ((status IN ('failed', 'interrupted')) = (error_code IS NOT NULL)),
    CHECK (status NOT IN ('queued', 'running', 'awaiting_review') OR job_id IS NOT NULL),
    CHECK ((status IN ({_TERMINAL_SQL})) = (finished_at IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS fixture_generations (
    exercise_id TEXT PRIMARY KEY,
    generation INTEGER NOT NULL CHECK (generation >= 1),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS generation_history (
    exercise_id TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK (generation >= 2),
    reset_at TEXT NOT NULL,
    PRIMARY KEY (exercise_id, generation)
);
CREATE TABLE IF NOT EXISTS exports (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    artifact_hash TEXT NOT NULL,
    export_path TEXT NOT NULL,
    exported_at TEXT NOT NULL,
    PRIMARY KEY (run_id, artifact_hash)
);
CREATE TABLE IF NOT EXISTS write_requests (
    idempotency_key TEXT PRIMARY KEY CHECK (
        length(idempotency_key) BETWEEN 8 AND 64
        AND idempotency_key NOT GLOB '*[^A-Za-z0-9-]*'),
    op TEXT NOT NULL CHECK (op IN ('stop', 'retry', 'reset')),
    request_hash TEXT NOT NULL CHECK (length(request_hash) = 64),
    response_status INTEGER NOT NULL,
    response_body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS runs_transition BEFORE UPDATE OF status ON runs
WHEN NEW.status <> OLD.status AND NOT ({_TRANSITION_SQL} OR {_RETRY_SQL})
BEGIN SELECT RAISE(ABORT, 'invalid run status transition'); END;
CREATE TRIGGER IF NOT EXISTS runs_attempts_forward BEFORE UPDATE OF attempts ON runs
WHEN NEW.attempts <> OLD.attempts AND NOT {_RETRY_SQL}
BEGIN SELECT RAISE(ABORT, 'attempts only grow by one, through a retry'); END;
CREATE TRIGGER IF NOT EXISTS runs_project_immutable
BEFORE UPDATE OF project_id, project_revision ON runs
WHEN NEW.project_id IS NOT OLD.project_id OR NEW.project_revision IS NOT OLD.project_revision
BEGIN SELECT RAISE(ABORT, 'the project association is immutable'); END;
CREATE TRIGGER IF NOT EXISTS runs_accepted_at_once BEFORE UPDATE OF accepted_at ON runs
WHEN NEW.accepted_at IS NOT OLD.accepted_at
BEGIN SELECT RAISE(ABORT, 'accepted_at is written once'); END;
CREATE TRIGGER IF NOT EXISTS attempts_transition BEFORE UPDATE OF status ON attempts
WHEN NEW.status <> OLD.status AND NOT ({_ATTEMPT_TRANSITION_SQL})
BEGIN SELECT RAISE(ABORT, 'invalid attempt status transition'); END;
CREATE TRIGGER IF NOT EXISTS attempts_final BEFORE UPDATE ON attempts
WHEN OLD.status IN ({_TERMINAL_SQL})
BEGIN SELECT RAISE(ABORT, 'a finished attempt is evidence and never changes'); END;
CREATE TRIGGER IF NOT EXISTS attempts_identity BEFORE UPDATE OF run_id, attempt, source_key
ON attempts
BEGIN SELECT RAISE(ABORT, 'attempt identity is immutable'); END;
CREATE TRIGGER IF NOT EXISTS attempts_job_once BEFORE UPDATE OF job_id ON attempts
WHEN OLD.job_id IS NOT NULL AND NEW.job_id IS NOT OLD.job_id
BEGIN SELECT RAISE(ABORT, 'attempt job_id is written once'); END;
CREATE TRIGGER IF NOT EXISTS fixture_generations_forward
BEFORE UPDATE OF generation ON fixture_generations
WHEN NEW.generation <> OLD.generation + 1
BEGIN SELECT RAISE(ABORT, 'a generation only moves forward by one'); END;
""" + "".join(
    f"""CREATE TRIGGER IF NOT EXISTS runs_{ts}_once BEFORE UPDATE OF {ts} ON runs
WHEN OLD.{ts} IS NOT NULL AND NEW.{ts} IS NOT OLD.{ts} AND NOT {_RETRY_SQL}
BEGIN SELECT RAISE(ABORT, '{ts} is written once per attempt'); END;
""" for ts in _TIMESTAMPS if ts != "accepted_at"
) + f"""CREATE TRIGGER IF NOT EXISTS runs_job_once BEFORE UPDATE OF job_id ON runs
WHEN OLD.job_id IS NOT NULL AND NEW.job_id IS NOT OLD.job_id AND NOT {_RETRY_SQL}
BEGIN SELECT RAISE(ABORT, 'job_id is written once per attempt'); END;
""" + "".join(_no_delete(t) for t in ("runs", "attempts", "fixture_generations",
                                         "generation_history", "exports", "write_requests")
              ) + "".join(_no_update(t) for t in ("generation_history", "exports",
                                                    "write_requests"))

_RUN_COLUMNS_A = (
    "run_id", "idempotency_key", "request_hash", "exercise_id", "subject_revision", "generation",
    "release_id", "persona", "mode", "controller", "writer", "status", "accepted_at",
    "queued_at", "running_at", "finished_at", "job_id", "draft_id", "draft_revision",
    "artifact_hash", "fixture_hash", "policy_refs", "attempts", "error_code", "response_status",
    "response_body",
)
_BACKFILL_ATTEMPTS = """
INSERT INTO attempts (run_id, attempt, source_key, job_id, status, error_code, accepted_at,
                      queued_at, running_at, finished_at)
SELECT run_id, 1, 'run:' || run_id || ':g' || generation || ':draft_reply', job_id, status,
       error_code, accepted_at, queued_at, running_at, finished_at
FROM runs WHERE attempts = 1
  AND NOT EXISTS (SELECT 1 FROM attempts a WHERE a.run_id = runs.run_id)
"""


def _statements(script: str) -> list[str]:
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf.strip())
            buf = ""
    return out


def _migrate(conn: sqlite3.Connection) -> None:
    """Create or upgrade the schema in one transaction (slice A ledgers keep every row)."""
    previous = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
        slice_a = bool(cols) and "project_id" not in cols
        if slice_a:
            for (name,) in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'runs'"
            ).fetchall():
                conn.execute(f'DROP TRIGGER "{name}"')
            conn.execute("DROP INDEX IF EXISTS runs_accepted")
            conn.execute("ALTER TABLE runs RENAME TO runs_slice_a")
        for statement in _statements(SCHEMA):
            conn.execute(statement)
        if slice_a:
            names = ", ".join(_RUN_COLUMNS_A)
            conn.execute(f"INSERT INTO runs ({names}) SELECT {names} FROM runs_slice_a")
            conn.execute("DROP TABLE runs_slice_a")
        conn.execute(_BACKFILL_ATTEMPTS)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.isolation_level = previous


def source_key(run_id: str, generation: int, task: str, attempt: int = 1) -> str:
    """Native PersonaDesk source key; attempt 1 keeps the slice-A form (contracts §3, §13)."""
    if attempt == 1:
        return f"run:{run_id}:g{generation}:{task}"
    return f"run:{run_id}:g{generation}:a{attempt}:{task}"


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
        _migrate(conn)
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

    def attempts(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM attempts WHERE run_id = ? ORDER BY attempt", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def current_attempt(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT a.* FROM attempts a JOIN runs r ON r.run_id = a.run_id"
            " AND r.attempts = a.attempt WHERE a.run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def generation_history(self, exercise_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM generation_history WHERE exercise_id = ? ORDER BY generation",
            (exercise_id,)).fetchall()
        return [dict(r) for r in rows]

    def exports(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM exports WHERE run_id = ? ORDER BY exported_at", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def find_key(self, key: str) -> tuple[str, dict[str, Any]] | None:
        """Where an Idempotency-Key was used: ``("run", run)`` or ``("write", request)``."""
        run = self.get_by_key(key)
        if run is not None:
            return "run", run
        row = self.conn.execute(
            "SELECT * FROM write_requests WHERE idempotency_key = ?", (key,)).fetchone()
        return ("write", dict(row)) if row else None

    def generation(self, exercise_id: str) -> int:
        """Current fixture generation; starts at 1 and only a confirmed reset moves it."""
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
        project_id: str | None = None, project_revision: str | None = None,
        task: str = "draft_reply",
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
        _require((project_id is None) == (project_revision is None),
                 "project_id and project_revision come together")
        if project_id is not None:
            _require(isinstance(project_id, str) and bool(PROJECT_ID_RE.match(project_id)),
                     "project_id format")
            _require(isinstance(project_revision, str)
                     and bool(COMMIT_SHA_RE.match(project_revision)), "project_revision format")
        _require(bool(SLUG_RE.match(task.replace("_", "-"))), "task format")
        stamp = now()
        try:
            if self.find_key(idempotency_key) is not None:
                raise DuplicateKey("idempotency key already used")
            self.conn.execute(
                "INSERT INTO runs (run_id, idempotency_key, request_hash, exercise_id,"
                " subject_revision, generation, release_id, persona, mode, controller, writer,"
                " status, accepted_at, attempts, project_id, project_revision)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,'accepted',?,1,?,?)",
                (run_id, idempotency_key, request_hash, exercise_id, subject_revision,
                 generation, release_id, persona, mode, controller, writer, stamp,
                 project_id, project_revision),
            )
            self.conn.execute(
                "INSERT INTO attempts (run_id, attempt, source_key, status, accepted_at)"
                " VALUES (?, 1, ?, 'accepted', ?)",
                (run_id, source_key(run_id, generation, task, 1), stamp))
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
        mirrored = {k: v for k, v in fields.items()
                    if k in ("job_id", "error_code", "queued_at", "running_at", "finished_at")}
        attempt_sets = ", ".join(f"{k} = ?" for k in mirrored)
        try:
            cur = self.conn.execute(
                f"UPDATE runs SET status = ?, {sets} WHERE run_id = ? AND status = ?",
                (new, *fields.values(), run_id, run["status"]),
            )
            if cur.rowcount != 1:
                raise InvalidTransition(f"{run_id} changed concurrently")
            cur = self.conn.execute(
                f"UPDATE attempts SET status = ?, {attempt_sets}"
                " WHERE run_id = ? AND attempt = ? AND status = ?",
                (new, *mirrored.values(), run_id, run["attempts"], run["status"]),
            )
            if cur.rowcount != 1:
                raise LedgerError(f"{run_id}: attempt {run['attempts']} is out of step")
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise LedgerError(str(exc)) from exc
        except LedgerError:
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
        _require(error_code in ERROR_CODES and error_code not in INTERRUPT_CODES,
                 "error_code must be a known failure code")
        return self._transition(run_id, "failed", error_code=error_code)

    def interrupt(self, run_id: str, error_code: str = "interrupted_by_restart") -> dict[str, Any]:
        _require(error_code in INTERRUPT_CODES, "error_code must be an interruption code")
        return self._transition(run_id, "interrupted", error_code=error_code)

    def begin_retry(self, run_id: str, task: str = "draft_reply") -> dict[str, Any]:
        """failed/interrupted -> accepted as attempt n+1 with a new source key (contracts §13).

        The run's per-attempt fields (job, error, queued/running/finished) are cleared on the run
        row only; the earlier attempt row keeps them unchanged, and the run's acceptance time and
        project association stay as they were.
        """
        run = self.get_run(run_id)
        if run is None:
            raise LedgerError(f"unknown run {run_id}")
        if run["status"] not in ("failed", "interrupted"):
            raise InvalidTransition(f"{run_id}: {run['status']} is not retryable")
        attempt = run["attempts"] + 1
        stamp = now()
        try:
            cur = self.conn.execute(
                "UPDATE runs SET status = 'accepted', attempts = ?, job_id = NULL,"
                " error_code = NULL, queued_at = NULL, running_at = NULL, finished_at = NULL"
                " WHERE run_id = ? AND status = ? AND attempts = ?",
                (attempt, run_id, run["status"], run["attempts"]))
            if cur.rowcount != 1:
                raise InvalidTransition(f"{run_id} changed concurrently")
            self.conn.execute(
                "INSERT INTO attempts (run_id, attempt, source_key, status, accepted_at)"
                " VALUES (?, ?, ?, 'accepted', ?)",
                (run_id, attempt, source_key(run_id, run["generation"], task, attempt), stamp))
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise LedgerError(str(exc)) from exc
        except LedgerError:
            self.conn.rollback()
            raise
        return self.get_run(run_id)  # type: ignore[return-value]

    def reset_generation(self, exercise_id: str) -> int:
        """Confirmed reset: generation + 1 with a history row. Never deletes anything."""
        _require(isinstance(exercise_id, str) and bool(SLUG_RE.match(exercise_id)),
                 "exercise_id format")
        current = self.generation(exercise_id)
        stamp = now()
        try:
            cur = self.conn.execute(
                "UPDATE fixture_generations SET generation = generation + 1"
                " WHERE exercise_id = ? AND generation = ?", (exercise_id, current))
            if cur.rowcount != 1:
                raise LedgerError(f"{exercise_id} generation changed concurrently")
            self.conn.execute(
                "INSERT INTO generation_history (exercise_id, generation, reset_at)"
                " VALUES (?, ?, ?)", (exercise_id, current + 1, stamp))
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise LedgerError(str(exc)) from exc
        except LedgerError:
            self.conn.rollback()
            raise
        return current + 1

    def record_export(self, run_id: str, artifact_hash: str, export_path: str
                      ) -> dict[str, Any]:
        """Record a sealed-run export once (only for the run's own sealed hash)."""
        run = self.get_run(run_id)
        if run is None or run["status"] != "awaiting_review":
            raise LedgerError(f"{run_id} is not sealed")
        if run["artifact_hash"] != artifact_hash:
            raise LedgerError(f"{run_id}: export hash differs from the sealed hash")
        self.conn.execute(
            "INSERT OR IGNORE INTO exports (run_id, attempt, artifact_hash, export_path,"
            " exported_at) VALUES (?, ?, ?, ?, ?)",
            (run_id, run["attempts"], artifact_hash, export_path, now()))
        self.conn.commit()
        row = self.conn.execute(
            "SELECT * FROM exports WHERE run_id = ? AND artifact_hash = ?",
            (run_id, artifact_hash)).fetchone()
        return dict(row)

    def store_write(self, key: str, op: str, request_hash: str, status: int,
                    body: dict[str, Any]) -> None:
        """Remember the response of a stop/retry/reset write for idempotent replay."""
        _require(bool(IDEMPOTENCY_KEY_RE.match(key)) and key.isascii(), "idempotency_key format")
        _require(op in WRITE_OPS, "unknown write op")
        _require(bool(REQUEST_HASH_RE.match(request_hash)), "request_hash must be sha256 hex")
        if self.find_key(key) is not None:
            raise DuplicateKey("idempotency key already used")
        try:
            self.conn.execute(
                "INSERT INTO write_requests (idempotency_key, op, request_hash,"
                " response_status, response_body, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (key, op, request_hash, status,
                 json.dumps(body, sort_keys=True, separators=(",", ":")), now()))
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            self.conn.rollback()
            raise DuplicateKey("idempotency key already used") from exc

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
