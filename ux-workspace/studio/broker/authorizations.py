"""Broker ledger: live authorizations, per-use tokens and call records (data-model "Broker
ledger"; contracts §16; T-C04).

``broker-state/broker.sqlite3``, writer: the broker only.

* **Authorization** ``active -> revoked | expired | exhausted``. One active per agent (partial
  unique index). The data-scope acknowledgement must equal the disclosed classes for that agent.
  The upstream id is fixed at grant time so evidence names the upstream that served it. Terminal
  states never return to active; agent, alias, upstream, scope, caps and times never change.
  Usage counters may still grow after a terminal state (a call that was cut is still counted).
* **Use token** (H6): plaintext handed once to the runner (per run) or the projects service (per
  proposal); only ``sha256(token)`` is stored. Invalid after use end, its own TTL, or the end of
  its authorization. Re-issuing for the same use revokes the previous token.
* **Call record**: metadata only (no prompt, completion, header or key): time, authorization,
  use, alias, upstream, status, token counts, duration, stream flag, whether ``system_into_user``
  was applied, usage source, error code, names of stripped body fields. Append-only.

SQLite triggers refuse every DELETE and every forbidden UPDATE. Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

AGENTS = ("opencode", "hermes")
DATA_SCOPES: dict[str, tuple[str, ...]] = {
    "opencode": ("learner_copy_files", "brief_and_criteria", "learner_prompt"),
    "hermes": ("synthetic_fixture_priya-001", "synthetic_fixture_priya-003", "persona_policy",
               "persona_profile"),
}
USE_KINDS = {"run": re.compile(r"^run-[0-9a-f]{12}$"), "proposal": re.compile(r"^prp-[0-9a-f]{12}$")}
USE_KIND_BY_PREFIX = {"run-": "run", "prp-": "proposal"}
AUTH_RE = re.compile(r"^lau-[0-9a-f]{12}$")
PROJECT_RE = re.compile(r"^prj-[0-9a-f]{12}$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
UPSTREAM_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
TERMINAL = ("revoked", "expired", "exhausted")

CALL_FIELDS = ("authorization_id", "use_id", "alias", "upstream", "status", "prompt_tokens",
               "completion_tokens", "duration_ms", "stream", "system_into_user",
               "usage_source", "error_code", "stripped_fields")
_AUTH_FIXED = ("authorization_id", "agent", "model_alias", "upstream", "data_scope",
               "project_id", "caps_requests", "caps_tokens", "caps_concurrent", "created_at",
               "expires_at")
_TOKEN_FIXED = ("token_hash", "authorization_id", "use_kind", "use_id", "issued_at",
                "expires_at")


def _changed(cols: tuple[str, ...]) -> str:
    return " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in cols)


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS authorizations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    authorization_id TEXT NOT NULL UNIQUE,
    agent TEXT NOT NULL CHECK (agent IN ('opencode', 'hermes')),
    model_alias TEXT NOT NULL,
    upstream TEXT NOT NULL,
    data_scope TEXT NOT NULL,
    project_id TEXT,
    caps_requests INTEGER NOT NULL CHECK (caps_requests > 0),
    caps_tokens INTEGER NOT NULL CHECK (caps_tokens > 0),
    caps_concurrent INTEGER NOT NULL CHECK (caps_concurrent > 0),
    used_requests INTEGER NOT NULL DEFAULT 0,
    used_tokens INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK (state IN ('active', 'revoked', 'expired', 'exhausted')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS authorizations_one_active
    ON authorizations (agent) WHERE state = 'active';
CREATE TRIGGER IF NOT EXISTS authorizations_fixed BEFORE UPDATE ON authorizations
WHEN {_changed(_AUTH_FIXED)}
BEGIN SELECT RAISE(ABORT, 'authorization fields are fixed'); END;
CREATE TRIGGER IF NOT EXISTS authorizations_terminal BEFORE UPDATE ON authorizations
WHEN OLD.state != 'active' AND (NEW.state IS NOT OLD.state OR NEW.ended_at IS NOT OLD.ended_at)
BEGIN SELECT RAISE(ABORT, 'terminal authorization states are final'); END;
CREATE TRIGGER IF NOT EXISTS authorizations_counters BEFORE UPDATE ON authorizations
WHEN NEW.used_requests < OLD.used_requests OR NEW.used_tokens < OLD.used_tokens
BEGIN SELECT RAISE(ABORT, 'usage counters never decrease'); END;
CREATE TRIGGER IF NOT EXISTS authorizations_no_delete BEFORE DELETE ON authorizations
BEGIN SELECT RAISE(ABORT, 'authorizations are never deleted'); END;

CREATE TABLE IF NOT EXISTS use_tokens (
    token_hash TEXT PRIMARY KEY CHECK (length(token_hash) = 64),
    authorization_id TEXT NOT NULL REFERENCES authorizations (authorization_id),
    use_kind TEXT NOT NULL CHECK (use_kind IN ('run', 'proposal')),
    use_id TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS use_tokens_use ON use_tokens (use_id);
CREATE TRIGGER IF NOT EXISTS use_tokens_fixed BEFORE UPDATE ON use_tokens
WHEN {_changed(_TOKEN_FIXED)} OR (OLD.revoked_at IS NOT NULL
                                  AND NEW.revoked_at IS NOT OLD.revoked_at)
BEGIN SELECT RAISE(ABORT, 'use tokens are fixed; revocation is final'); END;
CREATE TRIGGER IF NOT EXISTS use_tokens_no_delete BEFORE DELETE ON use_tokens
BEGIN SELECT RAISE(ABORT, 'use tokens are never deleted'); END;

CREATE TABLE IF NOT EXISTS calls (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    authorization_id TEXT NOT NULL,
    use_id TEXT,
    alias TEXT NOT NULL,
    upstream TEXT NOT NULL,
    status INTEGER NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    stream INTEGER NOT NULL DEFAULT 0,
    system_into_user INTEGER NOT NULL DEFAULT 0,
    usage_source TEXT,
    error_code TEXT,
    stripped_fields TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS calls_use ON calls (use_id);
CREATE INDEX IF NOT EXISTS calls_auth ON calls (authorization_id);
CREATE TRIGGER IF NOT EXISTS calls_no_update BEFORE UPDATE ON calls
BEGIN SELECT RAISE(ABORT, 'call records are append-only'); END;
CREATE TRIGGER IF NOT EXISTS calls_no_delete BEFORE DELETE ON calls
BEGIN SELECT RAISE(ABORT, 'call records are append-only'); END;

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


class AuthError(Exception):
    """A refusal with an HTTP status and a stable error code (never secret material)."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


@dataclass(frozen=True)
class Caps:
    requests: int
    tokens: int
    concurrent: int


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


class AuthLedger:
    def __init__(self, path: Path, now: Callable[[], datetime] | None = None) -> None:
        self.path = path
        self._now = now or (lambda: datetime.now(UTC))
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def now(self) -> str:
        return _iso(self._now())

    # ---- authorizations -------------------------------------------------------------------
    def _sweep(self, conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE authorizations SET state = 'expired', ended_at = expires_at"
                     " WHERE state = 'active' AND expires_at <= ?", (self.now(),))

    def grant(self, agent: Any, model_alias: Any, data_scope_ack: Any, *, upstream: str,
              caps: Caps, ttl_seconds: int, project_id: Any = None) -> dict[str, Any]:
        if agent not in AGENTS:
            raise AuthError(400, "unknown_agent")
        if not isinstance(model_alias, str) or not ALIAS_RE.match(model_alias):
            raise AuthError(400, "alias_not_allowed")
        if not UPSTREAM_RE.match(upstream or ""):
            raise AuthError(400, "invalid_upstream")
        disclosed = DATA_SCOPES[agent]
        if (not isinstance(data_scope_ack, list)
                or not all(isinstance(x, str) for x in data_scope_ack)
                or len(data_scope_ack) != len(disclosed)
                or sorted(data_scope_ack) != sorted(disclosed)):
            raise AuthError(400, "data_scope_mismatch")
        if project_id is not None and (not isinstance(project_id, str)
                                       or not PROJECT_RE.match(project_id)):
            raise AuthError(400, "invalid_project_id")
        if min(caps.requests, caps.tokens, caps.concurrent, ttl_seconds) <= 0:
            raise AuthError(400, "invalid_caps")
        now = self._now()
        aid = "lau-" + uuid.uuid4().hex[:12]
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            try:
                conn.execute(
                    "INSERT INTO authorizations (authorization_id, agent, model_alias, upstream,"
                    " data_scope, project_id, caps_requests, caps_tokens, caps_concurrent, state,"
                    " created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
                    (aid, agent, model_alias, upstream, json.dumps(list(disclosed)), project_id,
                     caps.requests, caps.tokens, caps.concurrent, _iso(now),
                     _iso(now + timedelta(seconds=ttl_seconds))))
            except sqlite3.IntegrityError:
                conn.rollback()
                raise AuthError(409, "already_authorized") from None
            conn.commit()
        return self.get(aid)  # type: ignore[return-value]

    def get(self, authorization_id: str) -> dict[str, Any] | None:
        if not AUTH_RE.match(authorization_id or ""):
            return None
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            conn.commit()
            row = conn.execute("SELECT * FROM authorizations WHERE authorization_id = ?",
                               (authorization_id,)).fetchone()
        return _public_auth(row) if row else None

    def active_for(self, agent: str) -> dict[str, Any] | None:
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            conn.commit()
            row = conn.execute("SELECT * FROM authorizations WHERE agent = ? AND"
                               " state = 'active'", (agent,)).fetchone()
        return _public_auth(row) if row else None

    def listing(self, limit: int = 20) -> list[dict[str, Any]]:
        """Active authorizations first, then the most recent terminal ones."""
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            conn.commit()
            rows = conn.execute("SELECT * FROM authorizations ORDER BY state != 'active',"
                                " seq DESC LIMIT ?", (limit,)).fetchall()
        return [_public_auth(r) for r in rows]

    def revoke(self, authorization_id: str) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            now = self.now()
            row = conn.execute("SELECT state FROM authorizations WHERE authorization_id = ?",
                               (authorization_id,)).fetchone()
            if row is None:
                raise AuthError(404, "unknown_authorization")
            if row["state"] == "active":
                conn.execute("UPDATE authorizations SET state = 'revoked', ended_at = ?"
                             " WHERE authorization_id = ?", (now, authorization_id))
            conn.execute("UPDATE use_tokens SET revoked_at = ? WHERE authorization_id = ?"
                         " AND revoked_at IS NULL", (now, authorization_id))
            conn.commit()
        return self.get(authorization_id)  # type: ignore[return-value]

    # ---- use tokens -----------------------------------------------------------------------
    def issue_token(self, authorization_id: str, use_kind: str, use_id: str, *,
                    ttl_seconds: int) -> tuple[str, dict[str, Any]]:
        rx = USE_KINDS.get(use_kind)
        if rx is None or not isinstance(use_id, str) or not rx.match(use_id):
            raise AuthError(400, "invalid_use")
        token = secrets.token_urlsafe(32)
        now = self._now()
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            auth = conn.execute("SELECT * FROM authorizations WHERE authorization_id = ?",
                                (authorization_id,)).fetchone()
            if auth is None:
                raise AuthError(404, "unknown_authorization")
            if auth["state"] != "active":
                conn.commit()
                raise AuthError(409, "authorization_not_active")
            expires = min(now + timedelta(seconds=ttl_seconds),
                          datetime.fromisoformat(auth["expires_at"]))
            conn.execute("UPDATE use_tokens SET revoked_at = ? WHERE use_id = ? AND"
                         " revoked_at IS NULL", (_iso(now), use_id))
            conn.execute("INSERT INTO use_tokens (token_hash, authorization_id, use_kind,"
                         " use_id, issued_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (hash_token(token), authorization_id, use_kind, use_id, _iso(now),
                          _iso(expires)))
            conn.commit()
        return token, {"authorization_id": authorization_id, "use_kind": use_kind,
                       "use_id": use_id, "issued_at": _iso(now), "expires_at": _iso(expires),
                       "model_alias": auth["model_alias"]}

    def end_use(self, use_id: str) -> int:
        with self._lock, closing(self._connect()) as conn:
            cur = conn.execute("UPDATE use_tokens SET revoked_at = ? WHERE use_id = ? AND"
                               " revoked_at IS NULL", (self.now(), use_id))
            conn.commit()
            return cur.rowcount

    def resolve(self, token: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        """The (authorization, token row) for a presented token, else AuthError.

        403 ``not_authorized`` for unknown, ended, expired or revoked; 429 ``cap_exceeded`` for
        an exhausted authorization.
        """
        if not isinstance(token, str) or not 16 <= len(token) <= 256:
            raise AuthError(403, "not_authorized")
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            conn.commit()
            row = conn.execute("SELECT * FROM use_tokens WHERE token_hash = ?",
                               (hash_token(token),)).fetchone()
            if row is None or row["revoked_at"] is not None or row["expires_at"] <= self.now():
                raise AuthError(403, "not_authorized")
            auth = conn.execute("SELECT * FROM authorizations WHERE authorization_id = ?",
                                (row["authorization_id"],)).fetchone()
        if auth["state"] == "exhausted":
            raise AuthError(429, "cap_exceeded")
        if auth["state"] != "active":
            raise AuthError(403, "not_authorized")
        return _public_auth(auth), {k: row[k] for k in ("authorization_id", "use_kind",
                                                       "use_id", "issued_at", "expires_at")}

    # ---- caps and usage -------------------------------------------------------------------
    def reserve_request(self, authorization_id: str) -> None:
        """Count one request against the cap; the request that reaches it exhausts it."""
        with self._lock, closing(self._connect()) as conn:
            self._sweep(conn)
            row = conn.execute("SELECT * FROM authorizations WHERE authorization_id = ?",
                               (authorization_id,)).fetchone()
            if row is None:
                raise AuthError(403, "not_authorized")
            if row["state"] == "exhausted":
                conn.commit()
                raise AuthError(429, "cap_exceeded")
            if row["state"] != "active":
                conn.commit()
                raise AuthError(403, "not_authorized")
            if row["used_tokens"] >= row["caps_tokens"] or \
                    row["used_requests"] >= row["caps_requests"]:
                self._exhaust(conn, authorization_id)
                conn.commit()
                raise AuthError(429, "cap_exceeded")
            conn.execute("UPDATE authorizations SET used_requests = used_requests + 1"
                         " WHERE authorization_id = ?", (authorization_id,))
            if row["used_requests"] + 1 >= row["caps_requests"]:
                self._exhaust(conn, authorization_id)
            conn.commit()

    def add_usage(self, authorization_id: str, prompt_tokens: int,
                  completion_tokens: int) -> None:
        total = max(0, int(prompt_tokens)) + max(0, int(completion_tokens))
        with self._lock, closing(self._connect()) as conn:
            conn.execute("UPDATE authorizations SET used_tokens = used_tokens + ?"
                         " WHERE authorization_id = ?", (total, authorization_id))
            row = conn.execute("SELECT state, used_tokens, caps_tokens FROM authorizations"
                               " WHERE authorization_id = ?", (authorization_id,)).fetchone()
            if row and row["state"] == "active" and row["used_tokens"] >= row["caps_tokens"]:
                self._exhaust(conn, authorization_id)
            conn.commit()

    def _exhaust(self, conn: sqlite3.Connection, authorization_id: str) -> None:
        conn.execute("UPDATE authorizations SET state = 'exhausted', ended_at = ?"
                     " WHERE authorization_id = ? AND state = 'active'",
                     (self.now(), authorization_id))

    # ---- call records ---------------------------------------------------------------------
    def record_call(self, entry: dict[str, Any]) -> None:
        unknown = set(entry) - set(CALL_FIELDS)
        if unknown:
            raise ValueError("call records hold metadata only")
        stripped = [f for f in entry.get("stripped_fields") or [] if isinstance(f, str)
                    and FIELD_RE.match(f)][:32]
        row = (self.now(), entry["authorization_id"], entry.get("use_id"), entry["alias"],
               entry["upstream"], int(entry["status"]), int(entry.get("prompt_tokens") or 0),
               int(entry.get("completion_tokens") or 0), int(entry.get("duration_ms") or 0),
               int(bool(entry.get("stream"))), int(bool(entry.get("system_into_user"))),
               entry.get("usage_source"), entry.get("error_code"), json.dumps(stripped))
        with self._lock, closing(self._connect()) as conn:
            conn.execute("INSERT INTO calls (at, authorization_id, use_id, alias, upstream,"
                         " status, prompt_tokens, completion_tokens, duration_ms, stream,"
                         " system_into_user, usage_source, error_code, stripped_fields)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
            conn.commit()

    def calls_for_use(self, use_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM calls WHERE use_id = ? ORDER BY seq LIMIT ?",
                                (use_id, limit)).fetchall()
        return [_public_call(r) for r in rows]

    def use_summary(self, use_id: str) -> dict[str, Any] | None:
        """Tokens issued for ``use_id`` and their authorization (latest first)."""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM use_tokens WHERE use_id = ? ORDER BY issued_at"
                               " DESC, rowid DESC LIMIT 1", (use_id,)).fetchone()
            if row is None:
                return None
            active = conn.execute("SELECT COUNT(*) FROM use_tokens WHERE use_id = ? AND"
                                  " revoked_at IS NULL AND expires_at > ?",
                                  (use_id, self.now())).fetchone()[0]
        return {"authorization_id": row["authorization_id"], "use_kind": row["use_kind"],
                "active_token": bool(active)}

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
                         (caller, key, body_sha256, status, json.dumps(response), self.now()))
            conn.commit()


def _public_auth(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "authorization_id": row["authorization_id"], "agent": row["agent"],
        "model_alias": row["model_alias"], "upstream": row["upstream"],
        "data_scope": json.loads(row["data_scope"]), "project_id": row["project_id"],
        "state": row["state"],
        "caps": {"requests": row["caps_requests"], "tokens": row["caps_tokens"],
                 "concurrent": row["caps_concurrent"]},
        "used": {"requests": row["used_requests"], "tokens": row["used_tokens"]},
        "created_at": row["created_at"], "expires_at": row["expires_at"],
        "ended_at": row["ended_at"],
    }


def _public_call(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "at": row["at"], "authorization_id": row["authorization_id"], "use_id": row["use_id"],
        "alias": row["alias"], "upstream": row["upstream"], "status": row["status"],
        "prompt_tokens": row["prompt_tokens"], "completion_tokens": row["completion_tokens"],
        "duration_ms": row["duration_ms"], "stream": bool(row["stream"]),
        "system_into_user": bool(row["system_into_user"]), "usage_source": row["usage_source"],
        "error_code": row["error_code"], "stripped_fields": json.loads(row["stripped_fields"]),
    }
