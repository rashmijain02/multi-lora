"""Append-only, hash-chained log of every message delivered to the AI (FR-053).

Entries hold identifiers, the route, the deciding rule and its version, and a plain reason;
never message bodies. SQLite triggers refuse UPDATE and DELETE, and each entry's hash covers
the previous entry's hash, so editing the file outside this module is detectable with
``verify_chain``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

ADMITTED_ROUTES = ("drafting", "summary")
GENESIS = "0" * 64
FIELDS = ("seq", "owner", "message_key", "route", "deciding_rule", "rule_version", "reason",
          "delivered_at", "prev_hash")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_access_log (
    seq INTEGER PRIMARY KEY,
    owner TEXT NOT NULL,
    message_key TEXT NOT NULL,
    route TEXT NOT NULL,
    deciding_rule TEXT NOT NULL,
    rule_version INTEGER NOT NULL,
    reason TEXT NOT NULL,
    delivered_at TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ai_access_log_owner ON ai_access_log (owner, message_key);
CREATE TRIGGER IF NOT EXISTS ai_access_log_no_update BEFORE UPDATE ON ai_access_log
BEGIN SELECT RAISE(ABORT, 'ai_access_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ai_access_log_no_delete BEFORE DELETE ON ai_access_log
BEGIN SELECT RAISE(ABORT, 'ai_access_log is append-only'); END;
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def entry_hash(entry: Mapping[str, Any]) -> str:
    payload = {name: entry[name] for name in FIELDS}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _field(decision: Any, name: str) -> Any:
    if isinstance(decision, Mapping):
        return decision.get(name)
    return getattr(decision, name, None)


class AccessLog:
    """The AI access log on a gate store connection (or any SQLite connection)."""

    def __init__(self, store_or_conn: Any) -> None:
        conn = getattr(store_or_conn, "conn", store_or_conn)
        if not isinstance(conn, sqlite3.Connection):
            raise TypeError("AccessLog needs a GateStore or a sqlite3.Connection.")
        self.conn = conn
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def append(self, owner: str, decision: Any, *, delivered_at: str | None = None) -> dict:
        route = _field(decision, "route")
        if route not in ADMITTED_ROUTES:
            raise ValueError(f"Only admitted mail is delivered to the AI, not route {route!r}.")
        if _field(decision, "owner") not in (None, owner):
            raise ValueError("The decision belongs to another owner.")
        with self.conn:
            last = self.conn.execute(
                "SELECT seq, entry_hash FROM ai_access_log ORDER BY seq DESC LIMIT 1").fetchone()
            entry = {
                "seq": (last[0] + 1) if last else 1,
                "owner": owner,
                "message_key": str(_field(decision, "message_key")),
                "route": route,
                "deciding_rule": str(_field(decision, "deciding_rule")),
                "rule_version": int(_field(decision, "rule_version") or 0),
                "reason": str(_field(decision, "reason") or ""),
                "delivered_at": delivered_at or _now(),
                "prev_hash": last[1] if last else GENESIS,
            }
            entry["entry_hash"] = entry_hash(entry)
            self.conn.execute(
                f"INSERT INTO ai_access_log ({', '.join((*FIELDS, 'entry_hash'))}) "
                f"VALUES ({', '.join('?' * (len(FIELDS) + 1))})",
                [entry[name] for name in (*FIELDS, "entry_hash")])
        return entry

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        cursor = self.conn.execute(sql, params)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def entries(self, owner: str | None = None, start: str | None = None,
                end: str | None = None) -> list[dict]:
        """Entries for an owner, optionally with ``start <= delivered_at <= end``.

        Dates may be ``YYYY-MM-DD``; an end date then includes that whole day.
        """
        clauses, params = [], []
        if owner is not None:
            clauses.append("owner = ?")
            params.append(owner)
        if start:
            clauses.append("delivered_at >= ?")
            params.append(start)
        if end:
            clauses.append("delivered_at <= ?")
            params.append(end + "T23:59:59Z" if len(end) == 10 else end)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return self._rows(f"SELECT * FROM ai_access_log{where} ORDER BY seq", tuple(params))

    def delivered(self, owner: str, message_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM ai_access_log WHERE owner = ? AND message_key = ? LIMIT 1",
            (owner, message_key)).fetchone()
        return row is not None

    def delivered_keys(self, owner: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT message_key FROM ai_access_log WHERE owner = ?", (owner,)).fetchall()
        return {row[0] for row in rows}

    def verify_chain(self) -> bool:
        previous, expected_seq = GENESIS, 1
        for entry in self._rows("SELECT * FROM ai_access_log ORDER BY seq"):
            if entry["seq"] != expected_seq or entry["prev_hash"] != previous:
                return False
            if entry_hash(entry) != entry["entry_hash"]:
                return False
            previous, expected_seq = entry["entry_hash"], expected_seq + 1
        return True


class NotDelivered(LookupError):
    """The message was never delivered to this owner's AI, or is no longer admitted."""


def _payload(decision: Any, facts: Any, entry: dict | None) -> dict:
    withheld = set(decision.withheld_attachments)
    message = facts.to_dict(include_body=True)
    message["attachments"] = [a for a in message.get("attachments", [])
                              if a.get("type") not in withheld]
    message.pop("build_id", None)
    return {
        "message_key": decision.message_key,
        "owner": decision.owner,
        "route": decision.route,
        "deciding_rule": decision.deciding_rule,
        "rule_version": decision.rule_version,
        "reason": decision.reason,
        "limited_reply_to": decision.limited_reply_to,
        "withheld_attachments": sorted(withheld),
        "may_draft": decision.route == "drafting",
        "message": message,
        "log_seq": entry["seq"] if entry else None,
    }


class IntakeDelivery:
    """Hands admitted mail to the AI on the trusted host side (research R15).

    Only messages whose current gate decision is ``drafting`` or ``summary`` are delivered;
    filed, held, quarantined, and human-only mail never leaves the host. Every first delivery
    is appended to the access log. ``source`` is a ``GateStore`` (single-threaded use) or the
    path of its SQLite file, which is opened per call so a threaded server can share it.
    """

    def __init__(self, source: Any) -> None:
        self._source = source
        self._lock = threading.Lock()

    @contextmanager
    def _store(self) -> Iterator[Any]:
        if hasattr(self._source, "conn"):
            yield self._source
            return
        from .store import GateStore

        store = GateStore(self._source)
        try:
            yield store
        finally:
            store.close()

    @staticmethod
    def _admitted(store: Any, owner: str) -> dict[str, Any]:
        return {d.message_key: d for d in store.decisions(owner) if d.route in ADMITTED_ROUTES}

    def next(self, owner: str) -> dict | None:
        with self._lock, self._store() as store:
            log = AccessLog(store)
            delivered = log.delivered_keys(owner)
            admitted = self._admitted(store, owner)
            for facts in store.messages(owner):
                decision = admitted.get(facts.message_key)
                if decision is None or facts.message_key in delivered or facts.duplicate_of:
                    continue
                entry = log.append(owner, decision)
                return _payload(decision, facts, entry)
        return None

    def message(self, owner: str, key: str) -> dict:
        with self._lock, self._store() as store:
            log = AccessLog(store)
            decision = self._admitted(store, owner).get(key)
            if decision is None or not log.delivered(owner, key):
                raise NotDelivered(key)
            facts = store.message(key)
            if facts is None or facts.owner != owner:
                raise NotDelivered(key)
            return _payload(decision, facts, None)

    def pending(self, owner: str) -> int:
        with self._lock, self._store() as store:
            delivered = AccessLog(store).delivered_keys(owner)
            return sum(1 for key in self._admitted(store, owner) if key not in delivered)
