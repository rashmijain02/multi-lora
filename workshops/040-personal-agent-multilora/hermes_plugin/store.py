"""Application records: jobs, canonical drafts, and reviews.

Inside Hermes this uses ``plugin_db("personadesk")`` (profile-scoped SQLite under
``<HERMES_HOME>/plugin-data/personadesk/``). Tests and the standalone CLI pass an explicit
database path. Native Hermes session IDs are referenced, never copied.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .evidence import content_hash
from .migrations import (
    REPLYOPS_SOURCES,
    SOURCE_FIXTURE,
    migrate,
)

STATE_DB_ENV = "PERSONADESK_STATE_DB"
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    source_key TEXT NOT NULL UNIQUE,
    principal TEXT NOT NULL,
    client_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    fixture_id TEXT NOT NULL,
    task TEXT NOT NULL,
    release_id TEXT,
    status TEXT NOT NULL,
    hermes_session_id TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts (
    draft_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    revision INTEGER NOT NULL,
    client_id TEXT NOT NULL,
    body TEXT NOT NULL,
    evidence TEXT NOT NULL,
    uncertainties TEXT NOT NULL,
    blocked_actions TEXT NOT NULL,
    writer TEXT NOT NULL,
    artifact_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (job_id, revision)
);
CREATE TABLE IF NOT EXISTS reviews (
    review_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    draft_hash TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    decision TEXT NOT NULL,
    edited_text TEXT,
    reason TEXT,
    learning_consent INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""

# Additive column (AetherWorks Studio slice B, H1): the sanitized tool-call trace of the job's
# latest attempt, as a JSON array of tool names (no arguments). NULL means "no trace recorded",
# never "no tool calls". Not part of artifact_hash.
TOOL_CALLS_COLUMN = "tool_calls"
TOOL_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
_TOOL_NAME_BAD = re.compile(r"[^a-z0-9_]")


def sanitize_tool_names(names: list[Any]) -> list[str]:
    """Map raw tool names to ``^[a-z_][a-z0-9_]{0,63}$``; arguments are never recorded."""
    out = []
    for raw in names:
        name = _TOOL_NAME_BAD.sub("_", str(raw).lower()) if raw else ""
        if not name:
            name = "unknown"
        if name[0].isdigit():
            name = "_" + name
        name = name[:64]
        out.append(name if TOOL_NAME_RE.match(name) else "unknown")
    return out


def _migrate(conn: sqlite3.Connection) -> None:
    """Add ``jobs.tool_calls`` once; existing rows stay NULL. Safe on any existing database."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if TOOL_CALLS_COLUMN not in columns:
        try:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {TOOL_CALLS_COLUMN} TEXT")
        except sqlite3.OperationalError as exc:  # another process migrated first
            if "duplicate column" not in str(exc).lower():
                raise


TRANSITIONS = {
    "queued": {"running", "cancelled"},
    "running": {"awaiting_review", "failed", "cancelled"},
    "awaiting_review": {"approved", "rejected"},
    "failed": {"queued"},
    "approved": set(),
    "rejected": set(),
    "cancelled": set(),
}


class InvalidTransition(Exception):
    pass


class StaleRevision(InvalidTransition):
    """A ReplyOps revision/review named a draft hash that is no longer the latest."""


# ReplyOps snapshot jobs may gain a new revision after a review; legacy jobs may not.
REVISABLE = ("awaiting_review", "approved", "rejected")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def draft_hash(job_id: str, revision: int, client_id: str, body: str, evidence: list) -> str:
    canonical = json.dumps(
        {"job_id": job_id, "revision": revision, "client_id": client_id, "body": body,
         "evidence": evidence},
        sort_keys=True, separators=(",", ":"),
    )
    return content_hash(canonical)


@dataclass
class Store:
    conn: sqlite3.Connection

    def __post_init__(self) -> None:
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        _migrate(self.conn)
        self.conn.commit()
        migrate(self.conn)  # versioned steps on top of the original (version 0) schema

    @property
    def path(self) -> str | None:
        """The database file, or ``None`` for an in-memory store."""
        row = self.conn.execute("PRAGMA database_list").fetchone()
        return row[2] or None

    # ---- jobs -------------------------------------------------------------------------
    def create_job(
        self, *, source_key: str, principal: str, client_id: str, profile: str,
        fixture_id: str | None = None, task: str, release_id: str | None,
        source_type: str = SOURCE_FIXTURE, source_ref: str | None = None,
        source_digest: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Return ``(job, created)``. A repeated source key returns the existing job.

        A job's source is either a legacy fixture (``fixture_id``) or, for ReplyOps, an
        approved snapshot reference (``source_ref`` plus its ``source_digest``).
        """
        if source_type == SOURCE_FIXTURE:
            if not fixture_id or source_ref is not None or source_digest is not None:
                raise ValueError("A fixture job needs fixture_id and no snapshot reference.")
        elif source_type in REPLYOPS_SOURCES:
            if fixture_id is not None or not source_ref or not source_digest:
                raise ValueError("A snapshot job needs source_ref and source_digest only.")
        else:
            raise ValueError(f"Unknown source_type {source_type!r}.")
        existing = self.conn.execute(
            "SELECT * FROM jobs WHERE source_key = ?", (source_key,)
        ).fetchone()
        if existing:
            job = dict(existing)
            same = (job["client_id"], job["fixture_id"], job["task"], job["source_type"],
                    job["source_ref"], job["source_digest"])
            if same != (client_id, fixture_id, task, source_type, source_ref, source_digest):
                raise ValueError("source_key already used for a different request.")
            return job, False
        now = _now()
        job_id = "job-" + uuid.uuid4().hex[:12]
        self.conn.execute(
            "INSERT INTO jobs (job_id, source_key, principal, client_id, profile, fixture_id,"
            " task, release_id, status, created_at, updated_at, source_type, source_ref,"
            " source_digest)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
            (job_id, source_key, principal, client_id, profile, fixture_id, task, release_id,
             now, now, source_type, source_ref, source_digest),
        )
        self.conn.commit()
        return self.get_job(job_id), True

    def get_job(self, job_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown job {job_id}")
        return dict(row)

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC, job_id LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def transition(self, job_id: str, new: str, **fields: Any) -> dict[str, Any]:
        job = self.get_job(job_id)
        if new not in TRANSITIONS[job["status"]]:
            raise InvalidTransition(f"{job_id}: {job['status']} -> {new} is not allowed.")
        allowed = {"hermes_session_id", "error"}
        if set(fields) - allowed:
            raise ValueError(f"Unexpected fields {set(fields) - allowed}")
        sets = ["status = ?", "updated_at = ?"]
        values: list[Any] = [new, _now()]
        if new == "running":
            sets.append("attempts = attempts + 1")
            sets.append("error = NULL")  # each attempt reports only its own failure
            sets.append("tool_calls = NULL")  # ...and only its own tool-call trace
        for key, value in fields.items():
            sets.append(f"{key} = ?")
            values.append(value)
        cursor = self.conn.execute(
            f"UPDATE jobs SET {', '.join(sets)} WHERE job_id = ? AND status = ?",
            (*values, job_id, job["status"]),
        )
        if cursor.rowcount != 1:
            self.conn.rollback()
            raise InvalidTransition(f"{job_id} changed concurrently.")
        self.conn.commit()
        return self.get_job(job_id)

    def record_tool_calls(self, job_id: str, names: list[Any]) -> list[str]:
        """Persist the sanitized trace parsed from this attempt's worker stream."""
        trace = sanitize_tool_names(names)
        cursor = self.conn.execute(
            "UPDATE jobs SET tool_calls = ? WHERE job_id = ?", (json.dumps(trace), job_id)
        )
        if cursor.rowcount != 1:
            self.conn.rollback()
            raise KeyError(f"Unknown job {job_id}")
        self.conn.commit()
        return trace

    def job_tool_calls(self, job_id: str) -> list[str] | None:
        """The recorded trace, or ``None`` when no trace was recorded."""
        raw = self.get_job(job_id).get(TOOL_CALLS_COLUMN)
        return None if raw is None else json.loads(raw)

    # ---- drafts -----------------------------------------------------------------------
    def save_draft(
        self, *, job_id: str, client_id: str, body: str, evidence: list[dict[str, Any]],
        uncertainties: list[str], blocked_actions: list[str], writer: dict[str, Any],
    ) -> dict[str, Any]:
        job = self.get_job(job_id)
        if job["client_id"] != client_id:
            raise PermissionError("Draft persona does not match its job.")
        if job["status"] != "running":
            raise InvalidTransition(f"Drafts can be saved only while {job_id} is running.")
        row = self.conn.execute(
            "SELECT COALESCE(MAX(revision), 0) FROM drafts WHERE job_id = ?", (job_id,)
        ).fetchone()
        revision = int(row[0]) + 1
        artifact = draft_hash(job_id, revision, client_id, body, evidence)
        draft_id = f"{job_id}-r{revision}"
        self.conn.execute(
            "INSERT INTO drafts (draft_id, job_id, revision, client_id, body, evidence,"
            " uncertainties, blocked_actions, writer, artifact_hash, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (draft_id, job_id, revision, client_id, body, json.dumps(evidence),
             json.dumps(uncertainties), json.dumps(blocked_actions), json.dumps(writer),
             artifact, _now()),
        )
        self.conn.commit()
        return self.latest_draft(job_id)

    def latest_draft(self, job_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM drafts WHERE job_id = ? ORDER BY revision DESC LIMIT 1", (job_id,)
        ).fetchone()
        if row is None:
            return None
        draft = dict(row)
        for key in ("evidence", "uncertainties", "blocked_actions", "writer"):
            draft[key] = json.loads(draft[key])
        return draft

    # ---- reviews ----------------------------------------------------------------------
    def record_review(
        self, *, job_id: str, reviewer: str, presented_hash: str, decision: str,
        edited_text: str | None, reason: str | None, learning_consent: bool,
    ) -> dict[str, Any]:
        if decision not in ("approve", "reject"):
            raise ValueError("decision must be approve or reject.")
        if self.get_job(job_id).get("source_type", SOURCE_FIXTURE) != SOURCE_FIXTURE:
            # ReplyOps addition (MIT): snapshot jobs are reviewed only through
            # review_snapshot_draft, which is account-bound and atomic.
            raise PermissionError("ReplyOps snapshot jobs are reviewed with review_snapshot_draft.")
        draft = self.latest_draft(job_id)
        if draft is None:
            raise InvalidTransition(f"{job_id} has no draft to review.")
        if presented_hash != draft["artifact_hash"]:
            raise InvalidTransition(
                "Draft hash mismatch: the reviewed artifact is not the latest revision."
            )
        review_id = "rev-" + uuid.uuid4().hex[:12]
        # The review row and the state change commit together or not at all.
        self.conn.execute(
            "INSERT INTO reviews (review_id, job_id, draft_hash, reviewer, decision,"
            " edited_text, reason, learning_consent, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (review_id, job_id, presented_hash, reviewer, decision, edited_text, reason,
             int(learning_consent), _now()),
        )
        try:
            self.transition(job_id, "approved" if decision == "approve" else "rejected")
        except Exception:
            self.conn.rollback()
            raise
        return dict(
            self.conn.execute("SELECT * FROM reviews WHERE review_id = ?", (review_id,)).fetchone()
        )

    def reviews(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM reviews ORDER BY created_at")]

    # ---- ReplyOps revisions and hash-bound reviews (snapshot jobs only) ----------------
    # ReplyOps addition (MIT, see workshops/090-prompt-evolution-lab/LICENSE). Legacy fixture jobs
    # keep the single-draft lifecycle above; these methods refuse them. Each runs in one
    # ``BEGIN IMMEDIATE`` transaction so a concurrent writer cannot interleave between the
    # version check and the write.
    def drafts(self, job_id: str) -> list[dict[str, Any]]:
        """Every revision of a job, oldest first (revisions are never overwritten)."""
        rows = self.conn.execute(
            "SELECT * FROM drafts WHERE job_id = ? ORDER BY revision", (job_id,)).fetchall()
        drafts = []
        for row in rows:
            draft = dict(row)
            for key in ("evidence", "uncertainties", "blocked_actions", "writer"):
                draft[key] = json.loads(draft[key])
            drafts.append(draft)
        return drafts

    def job_reviews(self, job_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM reviews WHERE job_id = ? ORDER BY created_at, rowid", (job_id,))]

    def _snapshot_job(self, job_id: str, client_id: str) -> dict[str, Any]:
        job = self.get_job(job_id)
        if job.get("source_type") not in REPLYOPS_SOURCES:
            raise PermissionError("Only ReplyOps jobs support revisions.")
        if job["client_id"] != client_id:
            raise PermissionError("Draft account does not match its job.")
        return job

    def revise_snapshot_draft(
        self, *, job_id: str, client_id: str, expected_hash: str, body: str,
        evidence: list[dict[str, Any]], uncertainties: list[str], blocked_actions: list[str],
        writer: dict[str, Any],
    ) -> dict[str, Any]:
        """Append revision n+1 if ``expected_hash`` is still the latest revision's hash.

        A stale hash raises :class:`StaleRevision` (nothing is merged or overwritten). A new
        revision re-opens the job for review, so an approval of an older revision no longer
        applies to the job.
        """
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            job = self._snapshot_job(job_id, client_id)
            if job["status"] not in REVISABLE:
                raise InvalidTransition(f"{job_id} is {job['status']}; it has no draft to revise.")
            latest = self.latest_draft(job_id)
            if latest is None or latest["artifact_hash"] != expected_hash:
                raise StaleRevision("Expected revision is not the latest; reload and retry.")
            revision = latest["revision"] + 1
            artifact = draft_hash(job_id, revision, client_id, body, evidence)
            stamp = _now()
            self.conn.execute(
                "INSERT INTO drafts (draft_id, job_id, revision, client_id, body, evidence,"
                " uncertainties, blocked_actions, writer, artifact_hash, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"{job_id}-r{revision}", job_id, revision, client_id, body,
                 json.dumps(evidence), json.dumps(uncertainties), json.dumps(blocked_actions),
                 json.dumps(writer), artifact, stamp))
            self.conn.execute(
                "UPDATE jobs SET status = 'awaiting_review', updated_at = ?"
                " WHERE job_id = ? AND status = ?", (stamp, job_id, job["status"]))
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        return self.latest_draft(job_id)

    def review_snapshot_draft(
        self, *, job_id: str, client_id: str, reviewer: str, presented_hash: str, decision: str,
        reason: str | None,
    ) -> dict[str, Any]:
        """Approve or reject exactly ``presented_hash``; it must be the latest revision."""
        if decision not in ("approve", "reject"):
            raise ValueError("decision must be approve or reject.")
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            job = self._snapshot_job(job_id, client_id)
            if job["status"] != "awaiting_review":
                raise InvalidTransition(f"{job_id} is {job['status']}, not awaiting review.")
            latest = self.latest_draft(job_id)
            if latest is None or latest["artifact_hash"] != presented_hash:
                raise StaleRevision(
                    "Draft hash mismatch: the reviewed artifact is not the latest revision.")
            review_id = "rev-" + uuid.uuid4().hex[:12]
            stamp = _now()
            self.conn.execute(
                "INSERT INTO reviews (review_id, job_id, draft_hash, reviewer, decision,"
                " edited_text, reason, learning_consent, created_at)"
                " VALUES (?, ?, ?, ?, ?, NULL, ?, 0, ?)",
                (review_id, job_id, presented_hash, reviewer, decision, reason, stamp))
            self.conn.execute(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE job_id = ?"
                " AND status = 'awaiting_review'",
                ("approved" if decision == "approve" else "rejected", stamp, job_id))
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        return dict(self.conn.execute(
            "SELECT * FROM reviews WHERE review_id = ?", (review_id,)).fetchone())

    def revoke_snapshot_drafts(self, *, client_id: str, snapshot_id: str) -> int:
        """Blank every draft of the snapshot jobs drafted from ``snapshot_id`` (its source was
        purged or withdrawn in ReplyOps): bodies, evidence, uncertainties and writer records
        are emptied, review reasons cleared, and the job is ``cancelled`` with error
        ``SOURCE_REVOKED``. Revision rows and hashes stay as an audit trail. Only ReplyOps
        snapshot jobs of ``client_id`` are selected; a legacy fixture job is refused, never
        changed. Returns the number of jobs revoked."""
        if not snapshot_id or "#" in snapshot_id:
            raise ValueError("snapshot_id must be a ReplyOps snapshot handle.")
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            rows = self.conn.execute(
                "SELECT job_id, source_type FROM jobs WHERE client_id = ?"
                " AND substr(source_ref, 1, ?) = ?",
                (client_id, len(snapshot_id) + 1, snapshot_id + "#")).fetchall()
            if any(r["source_type"] not in REPLYOPS_SOURCES for r in rows):
                raise PermissionError("Only ReplyOps jobs can be revoked.")
            stamp = _now()
            for row in rows:
                job_id = row["job_id"]
                self.conn.execute(
                    "UPDATE drafts SET body = '', evidence = '[]', uncertainties = '[]',"
                    " writer = ? WHERE job_id = ?",
                    (json.dumps({"revoked": "SOURCE_REVOKED"}), job_id))
                self.conn.execute("UPDATE reviews SET reason = NULL, edited_text = NULL"
                                  " WHERE job_id = ?", (job_id,))
                self.conn.execute(
                    "UPDATE jobs SET status = 'cancelled', error = 'SOURCE_REVOKED',"
                    " updated_at = ? WHERE job_id = ?", (stamp, job_id))
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        return len(rows)


def open_store(db_path: Path | None = None) -> Store:
    """Open the job store: explicit path, ``PERSONADESK_STATE_DB``, else Hermes plugin_db."""
    if db_path is None and os.environ.get(STATE_DB_ENV):
        db_path = Path(os.environ[STATE_DB_ENV]).expanduser()
    if db_path is not None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        return Store(conn)
    from plugins.plugin_storage import plugin_db  # type: ignore[import-not-found]

    return Store(plugin_db("personadesk"))
