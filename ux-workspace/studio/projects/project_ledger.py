"""Projects ledger (``project-state/projects.sqlite3``; data model "Projects ledger").

Single writer: the projects service. Tables: ``starters``, ``copies``, ``brief_snapshots``,
``revisions`` (immutable), ``deletion_tokens`` (single use, hashed), ``deletions`` (append-only,
M9) and ``idempotency`` (stored responses per Idempotency-Key). Slice C adds ``proposals``
(immutable), ``proposal_events`` (append-only status history) and ``worktree_stale_acks``
(append-only). Constraints are enforced by
SQLite ``CHECK``s and triggers as well as by the service code, so a stray statement cannot
rewrite a revision or a deletion record.

Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PROJECT_ID_RE = re.compile(r"^prj-[0-9a-f]{12}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
AUTHORS = ("initial", "learner-save", "opencode-keep")
MAX_REVISIONS = 50
_HEX12 = "[0-9a-f]" * 12
_SHA_GLOB = "[0-9a-f]" * 40

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS starters (
    starter_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    repo TEXT NOT NULL UNIQUE,
    starter_commit TEXT NOT NULL CHECK (starter_commit GLOB '{_SHA_GLOB}'),
    file_allowlist TEXT NOT NULL,
    heading_id TEXT NOT NULL,
    seeded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS copies (
    project_id TEXT PRIMARY KEY CHECK (project_id GLOB 'prj-{_HEX12}'),
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 60),
    starter_id TEXT NOT NULL REFERENCES starters (starter_id),
    starter_commit TEXT NOT NULL CHECK (starter_commit GLOB '{_SHA_GLOB}'),
    repo TEXT NOT NULL UNIQUE CHECK (repo = 'learners/' || project_id),
    head_revision TEXT NOT NULL CHECK (head_revision GLOB '{_SHA_GLOB}'),
    created_at TEXT NOT NULL,
    exported_at TEXT,
    deleted_at TEXT
);
CREATE TABLE IF NOT EXISTS brief_snapshots (
    brief_snapshot_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES copies (project_id),
    brief TEXT NOT NULL,
    criteria TEXT NOT NULL,
    brief_hash TEXT NOT NULL CHECK (length(brief_hash) = 64),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revisions (
    project_id TEXT NOT NULL REFERENCES copies (project_id),
    sha TEXT NOT NULL CHECK (sha GLOB '{_SHA_GLOB}'),
    parent_sha TEXT CHECK (parent_sha IS NULL OR parent_sha GLOB '{_SHA_GLOB}'),
    tree_sha TEXT NOT NULL CHECK (tree_sha GLOB '{_SHA_GLOB}'),
    brief_snapshot_id TEXT NOT NULL REFERENCES brief_snapshots (brief_snapshot_id),
    starter_head_at_save TEXT CHECK (starter_head_at_save IS NULL
        OR starter_head_at_save GLOB '{_SHA_GLOB}'),
    author TEXT NOT NULL CHECK (author IN ('initial', 'learner-save', 'opencode-keep')),
    created_at TEXT NOT NULL,
    snapshot_path TEXT NOT NULL,
    seq INTEGER NOT NULL,
    PRIMARY KEY (project_id, sha)
);
CREATE TABLE IF NOT EXISTS deletion_tokens (
    token_hash TEXT PRIMARY KEY CHECK (length(token_hash) = 64),
    project_id TEXT NOT NULL REFERENCES copies (project_id),
    affected_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);
CREATE TABLE IF NOT EXISTS deletions (
    project_id TEXT NOT NULL,
    deleted_at TEXT NOT NULL,
    affected_json TEXT NOT NULL,
    exported INTEGER NOT NULL CHECK (exported IN (0, 1)),
    evaluator_notified INTEGER NOT NULL CHECK (evaluator_notified IN (0, 1))
);
CREATE TABLE IF NOT EXISTS deletion_notices (
    project_id TEXT PRIMARY KEY,
    notified_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orphans (
    project_id TEXT PRIMARY KEY CHECK (project_id GLOB 'prj-{_HEX12}'),
    repo TEXT NOT NULL CHECK (repo = 'learners/' || project_id),
    state TEXT NOT NULL CHECK (state IN ('orphaned', 'removed')),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    removed_at TEXT,
    CHECK ((state = 'removed') = (removed_at IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS idempotency (
    idempotency_key TEXT PRIMARY KEY,
    request_hash TEXT NOT NULL,
    status INTEGER NOT NULL,
    response_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS revisions_immutable BEFORE UPDATE ON revisions
BEGIN SELECT RAISE(ABORT, 'revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS revisions_no_delete BEFORE DELETE ON revisions
BEGIN SELECT RAISE(ABORT, 'revisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS briefs_immutable BEFORE UPDATE ON brief_snapshots
BEGIN SELECT RAISE(ABORT, 'brief snapshots are immutable'); END;
CREATE TRIGGER IF NOT EXISTS deletions_append_only BEFORE UPDATE ON deletions
BEGIN SELECT RAISE(ABORT, 'deletion records are append-only'); END;
CREATE TRIGGER IF NOT EXISTS deletions_no_delete BEFORE DELETE ON deletions
BEGIN SELECT RAISE(ABORT, 'deletion records are append-only'); END;
CREATE TRIGGER IF NOT EXISTS copies_head_known BEFORE UPDATE OF head_revision ON copies
WHEN NOT EXISTS (SELECT 1 FROM revisions WHERE project_id = NEW.project_id
                 AND sha = NEW.head_revision)
BEGIN SELECT RAISE(ABORT, 'head must be a recorded revision'); END;
CREATE TRIGGER IF NOT EXISTS copies_deleted_final BEFORE UPDATE ON copies
WHEN OLD.deleted_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a deleted copy is final'); END;
CREATE TRIGGER IF NOT EXISTS starters_commit_once BEFORE UPDATE OF starter_commit ON starters
WHEN NEW.starter_commit IS NOT OLD.starter_commit
BEGIN SELECT RAISE(ABORT, 'starter_commit is recorded once'); END;
CREATE TRIGGER IF NOT EXISTS tokens_used_once BEFORE UPDATE OF used_at ON deletion_tokens
WHEN OLD.used_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'a confirm token is single use'); END;
"""

# Slice C (contracts §17, data model "Proposal (C)"): additive and append-only. A proposal row is
# immutable; its life is a sequence of events (running -> ready|failed -> kept|discarded). The
# prompt itself is never stored, only its sha256 and length. ``worktree_stale_acks`` records that
# the learner saw the fresh comparison after a keep that could not update a dirty work tree.
PROPOSAL_STATUSES = ("running", "ready", "failed", "kept", "discarded")
PROPOSAL_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id TEXT PRIMARY KEY CHECK (proposal_id GLOB 'prp-{_HEX12}'),
    project_id TEXT NOT NULL REFERENCES copies (project_id),
    base_revision TEXT NOT NULL CHECK (base_revision GLOB '{_SHA_GLOB}'),
    agent TEXT NOT NULL CHECK (agent = 'opencode'),
    mode TEXT NOT NULL CHECK (mode = 'live'),
    prompt_sha256 TEXT NOT NULL CHECK (length(prompt_sha256) = 64),
    prompt_chars INTEGER NOT NULL CHECK (prompt_chars BETWEEN 1 AND 4000),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS proposal_events (
    proposal_id TEXT NOT NULL REFERENCES proposals (proposal_id),
    seq INTEGER NOT NULL CHECK (seq >= 1),
    status TEXT NOT NULL CHECK (status IN ('running', 'ready', 'failed', 'kept', 'discarded')),
    at TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    PRIMARY KEY (proposal_id, seq)
);
CREATE TABLE IF NOT EXISTS worktree_stale_acks (
    project_id TEXT NOT NULL REFERENCES copies (project_id),
    kept_revision TEXT NOT NULL CHECK (kept_revision GLOB '{_SHA_GLOB}'),
    acked_at TEXT NOT NULL,
    PRIMARY KEY (project_id, kept_revision)
);
CREATE TRIGGER IF NOT EXISTS proposals_immutable BEFORE UPDATE ON proposals
BEGIN SELECT RAISE(ABORT, 'proposals are immutable'); END;
CREATE TRIGGER IF NOT EXISTS proposals_no_delete BEFORE DELETE ON proposals
BEGIN SELECT RAISE(ABORT, 'proposals are immutable'); END;
CREATE TRIGGER IF NOT EXISTS proposal_events_append_only BEFORE UPDATE ON proposal_events
BEGIN SELECT RAISE(ABORT, 'proposal events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS proposal_events_no_delete BEFORE DELETE ON proposal_events
BEGIN SELECT RAISE(ABORT, 'proposal events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS stale_acks_append_only BEFORE UPDATE ON worktree_stale_acks
BEGIN SELECT RAISE(ABORT, 'acknowledgements are append-only'); END;
CREATE TRIGGER IF NOT EXISTS stale_acks_no_delete BEFORE DELETE ON worktree_stale_acks
BEGIN SELECT RAISE(ABORT, 'acknowledgements are append-only'); END;
"""
# Allowed proposal transitions (data model "Proposal (C)"); None = the first event.
PROPOSAL_TRANSITIONS: dict[str | None, tuple[str, ...]] = {
    None: ("running",),
    "running": ("running", "ready", "failed", "discarded"),   # running -> running: progress
    "ready": ("kept", "discarded"),
    "failed": ("discarded",),
    "kept": (),
    "discarded": (),
}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def brief_hash(brief: str, criteria: list[str]) -> str:
    return hashlib.sha256(canonical_json({"brief": brief, "criteria": criteria})
                          .encode("utf-8")).hexdigest()


def request_hash(endpoint: str, body: Any) -> str:
    return hashlib.sha256(canonical_json({"endpoint": endpoint, "body": body})
                          .encode("utf-8")).hexdigest()


class LedgerError(Exception):
    pass


class ProjectLedger:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.lock = threading.RLock()

    @classmethod
    def open(cls, path: Path) -> ProjectLedger:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(SCHEMA)
        conn.executescript(PROPOSAL_SCHEMA)
        return cls(conn)

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def _one(self, sql: str, args: tuple = ()) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(sql, args).fetchone()
        return dict(row) if row else None

    def _all(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    # -- starters --
    def starter(self, starter_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM starters WHERE starter_id = ?", (starter_id,))
        if row:
            row["file_allowlist"] = json.loads(row["file_allowlist"])
        return row

    def starters(self) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM starters ORDER BY starter_id")
        for row in rows:
            row["file_allowlist"] = json.loads(row["file_allowlist"])
        return rows

    def record_starter(self, *, starter_id: str, title: str, repo: str, starter_commit: str,
                       file_allowlist: list[str], heading_id: str) -> dict[str, Any]:
        with self.tx() as conn:
            existing = conn.execute("SELECT starter_commit FROM starters WHERE starter_id = ?",
                                    (starter_id,)).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO starters VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (starter_id, title, repo, starter_commit, json.dumps(file_allowlist),
                     heading_id, now()))
            elif existing["starter_commit"] != starter_commit:
                raise LedgerError("starter_commit_changed")
        return self.starter(starter_id)  # type: ignore[return-value]

    # -- copies / revisions --
    def copy(self, project_id: str, *, include_deleted: bool = False) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM copies WHERE project_id = ?", (project_id,))
        if row is None or (row["deleted_at"] and not include_deleted):
            return None
        return row

    def copies(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM copies WHERE deleted_at IS NULL ORDER BY created_at DESC")

    def brief(self, brief_snapshot_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM brief_snapshots WHERE brief_snapshot_id = ?",
                        (brief_snapshot_id,))
        assert row is not None
        row["criteria"] = json.loads(row["criteria"])
        return row

    def revision(self, project_id: str, sha: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM revisions WHERE project_id = ? AND sha = ?",
                         (project_id, sha))

    def revisions(self, project_id: str, limit: int = MAX_REVISIONS) -> list[dict[str, Any]]:
        return self._all(
            "SELECT r.*, b.brief_hash FROM revisions r JOIN brief_snapshots b"
            " USING (brief_snapshot_id) WHERE r.project_id = ? ORDER BY r.seq DESC LIMIT ?",
            (project_id, limit))

    def all_revision_shas(self, project_id: str) -> list[str]:
        return [r["sha"] for r in self._all(
            "SELECT sha FROM revisions WHERE project_id = ? ORDER BY seq DESC", (project_id,))]

    def head_brief(self, project_id: str) -> dict[str, Any]:
        copy = self.copy(project_id, include_deleted=True)
        assert copy is not None
        rev = self.revision(project_id, copy["head_revision"])
        assert rev is not None
        return self.brief(rev["brief_snapshot_id"])

    def _insert_brief(self, conn: sqlite3.Connection, project_id: str, brief: str,
                      criteria: list[str], snapshot_id: str) -> str:
        conn.execute("INSERT INTO brief_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                     (snapshot_id, project_id, brief, json.dumps(criteria, ensure_ascii=False),
                      brief_hash(brief, criteria), now()))
        return snapshot_id

    def _insert_revision(self, conn: sqlite3.Connection, project_id: str, rev: dict[str, Any]
                         ) -> None:
        seq = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM revisions WHERE project_id = ?",
                           (project_id,)).fetchone()[0]
        conn.execute(
            "INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, rev["sha"], rev["parent_sha"], rev["tree_sha"],
             rev["brief_snapshot_id"], rev["starter_head_at_save"], rev["author"], now(),
             rev["snapshot_path"], seq))

    def create_copy(self, *, project_id: str, display_name: str, starter_id: str,
                    starter_commit: str, brief: str, criteria: list[str],
                    brief_snapshot_id: str, revision: dict[str, Any]) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO copies (project_id, display_name, starter_id, starter_commit, repo,"
                " head_revision, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (project_id, display_name, starter_id, starter_commit, f"learners/{project_id}",
                 revision["sha"], now()))
            self._insert_brief(conn, project_id, brief, criteria, brief_snapshot_id)
            self._insert_revision(conn, project_id, {**revision,
                                                     "brief_snapshot_id": brief_snapshot_id})

    def add_revision(self, *, project_id: str, expected_head: str, revision: dict[str, Any],
                     new_brief: tuple[str, list[str], str] | None) -> None:
        """Record a pushed revision and move head (compare-and-set on the old head)."""
        with self.tx() as conn:
            row = conn.execute("SELECT head_revision, deleted_at FROM copies WHERE project_id = ?",
                               (project_id,)).fetchone()
            if row is None or row["deleted_at"] or row["head_revision"] != expected_head:
                raise LedgerError("stale_head")
            if new_brief is not None:
                brief, criteria, snapshot_id = new_brief
                self._insert_brief(conn, project_id, brief, criteria, snapshot_id)
            self._insert_revision(conn, project_id, revision)
            conn.execute("UPDATE copies SET head_revision = ? WHERE project_id = ?",
                         (revision["sha"], project_id))

    def mark_exported(self, project_id: str) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE copies SET exported_at = ? WHERE project_id = ?",
                         (now(), project_id))

    # -- deletion --
    def add_deletion_token(self, *, token_hash: str, project_id: str, affected: dict[str, Any],
                           expires_at: str) -> None:
        with self.tx() as conn:
            conn.execute("INSERT INTO deletion_tokens VALUES (?, ?, ?, ?, ?, NULL)",
                         (token_hash, project_id, canonical_json(affected), now(), expires_at))

    def deletion_token(self, token_hash: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM deletion_tokens WHERE token_hash = ?", (token_hash,))

    def complete_deletion(self, *, project_id: str, token_hash: str, affected: dict[str, Any],
                          evaluator_notified: bool) -> str:
        at = now()
        with self.tx() as conn:
            copy = conn.execute("SELECT exported_at FROM copies WHERE project_id = ?",
                                (project_id,)).fetchone()
            conn.execute("UPDATE deletion_tokens SET used_at = ? WHERE token_hash = ?",
                         (at, token_hash))
            conn.execute("UPDATE copies SET deleted_at = ? WHERE project_id = ?",
                         (at, project_id))
            conn.execute("INSERT INTO deletions VALUES (?, ?, ?, ?, ?)",
                         (project_id, at, canonical_json(affected),
                          1 if copy and copy["exported_at"] else 0, 1 if evaluator_notified else 0))
        return at

    def deletions(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM deletions ORDER BY deleted_at")

    # -- evaluator deletion notices (deletions stay append-only; success is a separate row) --
    def pending_notices(self) -> list[str]:
        return [r["project_id"] for r in self._all(
            "SELECT d.project_id FROM deletions d LEFT JOIN deletion_notices n"
            " USING (project_id) WHERE d.evaluator_notified = 0 AND n.project_id IS NULL"
            " ORDER BY d.deleted_at")]

    def record_notice(self, project_id: str) -> None:
        with self.tx() as conn:
            conn.execute("INSERT OR IGNORE INTO deletion_notices VALUES (?, ?)",
                         (project_id, now()))

    def notice(self, project_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM deletion_notices WHERE project_id = ?", (project_id,))

    # -- orphaned Forgejo repositories (a compensating delete that failed) --
    def record_orphan(self, project_id: str, reason: str) -> None:
        with self.tx() as conn:
            conn.execute(
                "INSERT INTO orphans (project_id, repo, state, reason, created_at)"
                " VALUES (?, ?, 'orphaned', ?, ?)",
                (project_id, f"learners/{project_id}", reason, now()))

    def orphans(self, state: str | None = "orphaned") -> list[dict[str, Any]]:
        if state is None:
            return self._all("SELECT * FROM orphans ORDER BY created_at")
        return self._all("SELECT * FROM orphans WHERE state = ? ORDER BY created_at", (state,))

    def orphan_removed(self, project_id: str) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE orphans SET state = 'removed', removed_at = ?,"
                         " attempts = attempts + 1 WHERE project_id = ?", (now(), project_id))

    def orphan_retry_failed(self, project_id: str) -> None:
        with self.tx() as conn:
            conn.execute("UPDATE orphans SET attempts = attempts + 1 WHERE project_id = ?",
                         (project_id,))

    # -- proposals (slice C; append-only) --
    def create_proposal(self, *, proposal_id: str, project_id: str, base_revision: str,
                        prompt_sha256: str, prompt_chars: int, detail: dict[str, Any]) -> None:
        """Insert the proposal and its first ``running`` event, iff ``base_revision`` is head."""
        at = now()
        with self.tx() as conn:
            row = conn.execute("SELECT head_revision, deleted_at FROM copies"
                               " WHERE project_id = ?", (project_id,)).fetchone()
            if row is None or row["deleted_at"] or row["head_revision"] != base_revision:
                raise LedgerError("stale_head")
            conn.execute("INSERT INTO proposals VALUES (?, ?, ?, 'opencode', 'live', ?, ?, ?)",
                         (proposal_id, project_id, base_revision, prompt_sha256, prompt_chars,
                          at))
            conn.execute("INSERT INTO proposal_events VALUES (?, 1, 'running', ?, ?)",
                         (proposal_id, at, canonical_json(detail)))

    def append_proposal_event(self, proposal_id: str, status: str,
                              detail: dict[str, Any]) -> None:
        """Append ``status`` iff it is an allowed transition from the latest event."""
        with self.tx() as conn:
            last = conn.execute("SELECT seq, status FROM proposal_events WHERE proposal_id = ?"
                                " ORDER BY seq DESC LIMIT 1", (proposal_id,)).fetchone()
            current = last["status"] if last else None
            if status not in PROPOSAL_TRANSITIONS.get(current, ()):
                raise LedgerError("invalid_transition")
            conn.execute("INSERT INTO proposal_events VALUES (?, ?, ?, ?, ?)",
                         (proposal_id, (last["seq"] if last else 0) + 1, status, now(),
                          canonical_json(detail)))

    def proposal(self, proposal_id: str) -> dict[str, Any] | None:
        """The proposal row plus ``status`` (latest event), ``events`` and merged ``detail``."""
        row = self._one("SELECT * FROM proposals WHERE proposal_id = ?", (proposal_id,))
        if row is None:
            return None
        events = self._all("SELECT seq, status, at, detail_json FROM proposal_events"
                           " WHERE proposal_id = ? ORDER BY seq", (proposal_id,))
        detail: dict[str, Any] = {}
        for event in events:
            event["detail"] = json.loads(event.pop("detail_json"))
            detail.update(event["detail"])
        row.update(status=events[-1]["status"], updated_at=events[-1]["at"], events=events,
                   detail=detail)
        return row

    def proposals_in(self, status: str, project_id: str | None = None) -> list[str]:
        sql = ("SELECT p.proposal_id FROM proposals p JOIN proposal_events e USING (proposal_id)"
               " WHERE e.seq = (SELECT MAX(seq) FROM proposal_events"
               "                WHERE proposal_id = p.proposal_id) AND e.status = ?")
        args: tuple = (status,)
        if project_id is not None:
            sql += " AND p.project_id = ?"
            args += (project_id,)
        return [r["proposal_id"] for r in self._all(sql + " ORDER BY p.created_at", args)]

    def stale_worktree(self, project_id: str) -> dict[str, Any] | None:
        """The newest keep that left a dirty work tree behind, unless already acknowledged."""
        rows = self._all(
            "SELECT p.proposal_id, e.detail_json FROM proposals p JOIN proposal_events e"
            " USING (proposal_id) WHERE p.project_id = ? AND e.status = 'kept'"
            " ORDER BY e.at DESC LIMIT 1", (project_id,))
        if not rows:
            return None
        detail = json.loads(rows[0]["detail_json"])
        if detail.get("worktree_updated", True):
            return None
        kept = detail.get("kept_revision")
        if self._one("SELECT 1 FROM worktree_stale_acks WHERE project_id = ?"
                     " AND kept_revision = ?", (project_id, kept)):
            return None
        return {"proposal_id": rows[0]["proposal_id"], "kept_revision": kept,
                "base_revision": detail.get("base_revision"),
                "changed_files": detail.get("changed_files", [])}

    def ack_stale_worktree(self, project_id: str, kept_revision: str) -> None:
        with self.tx() as conn:
            conn.execute("INSERT OR IGNORE INTO worktree_stale_acks VALUES (?, ?, ?)",
                         (project_id, kept_revision, now()))

    # -- idempotency --
    def stored(self, key: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM idempotency WHERE idempotency_key = ?", (key,))

    def store(self, key: str, req_hash: str, status: int, response: Any) -> None:
        with self.tx() as conn:
            conn.execute("INSERT OR IGNORE INTO idempotency VALUES (?, ?, ?, ?, ?)",
                         (key, req_hash, status,
                          None if response is None else canonical_json(response), now()))
