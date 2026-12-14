"""SQLite store for message facts, bodies, route decisions, and holds.

Bodies live in their own table and are read only when a human opens a message or the message is
admitted. Decisions are append-only history; the current decision for a message is its latest
row. Other modules may add their own tables on ``GateStore.conn``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .facts import ADMITTED_ROUTES, WORKSHOP, MessageFacts

TIERS = ("mini", "1k", "10k", "100k", "1m")

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    message_key TEXT PRIMARY KEY, owner TEXT NOT NULL, date TEXT NOT NULL, facts TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_owner ON messages(owner, date);
CREATE TABLE IF NOT EXISTS bodies (message_key TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, message_key TEXT NOT NULL, owner TEXT NOT NULL,
    rule_version INTEGER NOT NULL, route TEXT NOT NULL, folder TEXT, deciding_rule TEXT NOT NULL,
    reason TEXT NOT NULL, withheld TEXT NOT NULL, limited_reply_to TEXT, ai_day TEXT,
    decided_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS decisions_key ON decisions(message_key, seq);
CREATE INDEX IF NOT EXISTS decisions_owner ON decisions(owner);
CREATE TABLE IF NOT EXISTS holds (
    id INTEGER PRIMARY KEY AUTOINCREMENT, message_key TEXT NOT NULL, owner TEXT NOT NULL,
    limit_name TEXT NOT NULL, held_at TEXT NOT NULL, released_at TEXT, release_route TEXT,
    rule_version INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS holds_owner ON holds(owner, released_at);
"""


def _now(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def store_path(tier: str = "mini") -> Path:
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {', '.join(TIERS)}.")
    return WORKSHOP / "artifacts" / "intake" / tier / "gate.sqlite3"


class GateStore:
    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> GateStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------ messages

    def put_messages(self, items: Iterable[Any]) -> int:
        """Insert or replace (facts, body) pairs (or bare facts carrying ``body``)."""
        count = 0
        batch_m: list[tuple] = []
        batch_b: list[tuple] = []
        for item in items:
            if isinstance(item, MessageFacts):
                facts, body = item, item.body
            else:
                facts, body = item
            batch_m.append((facts.message_key, facts.owner, facts.date,
                            json.dumps(facts.to_dict(), ensure_ascii=False, sort_keys=True)))
            batch_b.append((facts.message_key, body or facts.body or ""))
            count += 1
            if len(batch_m) >= 5000:
                self._flush(batch_m, batch_b)
        self._flush(batch_m, batch_b)
        return count

    def _flush(self, batch_m: list[tuple], batch_b: list[tuple]) -> None:
        if batch_m:
            with self._conn:
                self._conn.executemany("INSERT OR REPLACE INTO messages VALUES (?,?,?,?)", batch_m)
                self._conn.executemany("INSERT OR REPLACE INTO bodies VALUES (?,?)", batch_b)
            batch_m.clear()
            batch_b.clear()

    def reset_owner(self, owner: str) -> None:
        """Remove an owner's messages and bodies (decision and hold history is kept)."""
        with self._conn:
            self._conn.execute("DELETE FROM bodies WHERE message_key IN "
                               "(SELECT message_key FROM messages WHERE owner = ?)", (owner,))
            self._conn.execute("DELETE FROM messages WHERE owner = ?", (owner,))

    def messages(self, owner: str | None = None, *, with_body: bool = True
                 ) -> Iterator[MessageFacts]:
        sql = ("SELECT m.facts, b.body FROM messages m LEFT JOIN bodies b "
               "ON b.message_key = m.message_key")
        args: tuple = ()
        if owner is not None:
            sql += " WHERE m.owner = ?"
            args = (owner,)
        sql += " ORDER BY m.owner, m.date, m.message_key"
        for row in self._conn.execute(sql, args):
            yield MessageFacts.from_dict(json.loads(row["facts"]),
                                         body=(row["body"] or "") if with_body else "")

    def message(self, key: str, *, with_body: bool = True) -> MessageFacts | None:
        row = self._conn.execute(
            "SELECT m.facts, b.body FROM messages m LEFT JOIN bodies b "
            "ON b.message_key = m.message_key WHERE m.message_key = ?", (key,)).fetchone()
        if row is None:
            return None
        return MessageFacts.from_dict(json.loads(row["facts"]),
                                      body=(row["body"] or "") if with_body else "")

    def body(self, key: str) -> str:
        row = self._conn.execute("SELECT body FROM bodies WHERE message_key = ?",
                                 (key,)).fetchone()
        if row is None:
            raise KeyError(key)
        return row["body"]

    def owners(self) -> list[str]:
        return [row[0] for row in self._conn.execute(
            "SELECT DISTINCT owner FROM messages ORDER BY owner")]

    def message_count(self, owner: str | None = None) -> int:
        if owner is None:
            return self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        return self._conn.execute("SELECT COUNT(*) FROM messages WHERE owner = ?",
                                  (owner,)).fetchone()[0]

    # ------------------------------------------------------------ decisions and holds

    def put_decisions(self, decisions: Iterable[Any], *, rule_version: int,
                      now: datetime | None = None, ai_day: str | None = None) -> None:
        """Append decisions. Admitted mail counts against the day of the message (or ``ai_day``).

        A new hold opens a hold entry; a message that was held and is now routed otherwise has
        its entry closed with the new route (re-routing is an owner action).
        """
        stamp = _now(now)
        with self._conn:
            for decision in decisions:
                day = None
                if decision.route in ADMITTED_ROUTES:
                    if ai_day is not None:
                        day = ai_day
                    else:
                        row = self._conn.execute("SELECT date FROM messages WHERE message_key=?",
                                                 (decision.message_key,)).fetchone()
                        day = (row["date"] if row else stamp)[:10]
                self._conn.execute(
                    "INSERT INTO decisions (message_key, owner, rule_version, route, folder, "
                    "deciding_rule, reason, withheld, limited_reply_to, ai_day, decided_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (decision.message_key, decision.owner, decision.rule_version or rule_version,
                     decision.route, decision.folder, decision.deciding_rule, decision.reason,
                     json.dumps(list(decision.withheld_attachments)), decision.limited_reply_to,
                     day, stamp))
                active = self._conn.execute(
                    "SELECT id, limit_name FROM holds WHERE message_key=? AND released_at IS NULL",
                    (decision.message_key,)).fetchone()
                if decision.route == "hold":
                    limit = decision.hold_limit
                    if active is None:
                        self._conn.execute(
                            "INSERT INTO holds (message_key, owner, limit_name, held_at, "
                            "rule_version) VALUES (?,?,?,?,?)",
                            (decision.message_key, decision.owner, limit, stamp,
                             decision.rule_version))
                    elif active["limit_name"] != limit:
                        self._conn.execute("UPDATE holds SET limit_name=? WHERE id=?",
                                           (limit, active["id"]))
                elif active is not None:
                    self._conn.execute(
                        "UPDATE holds SET released_at=?, release_route=? WHERE id=?",
                        (stamp, decision.route, active["id"]))

    def iter_decisions(self, owner: str | None = None) -> Iterator:
        """Current decisions streamed in (owner, message_key) order."""
        from .gate import RouteDecision

        sql = ("SELECT d.* FROM decisions d JOIN (SELECT message_key, MAX(seq) AS seq "
               "FROM decisions GROUP BY message_key) last ON last.seq = d.seq")
        args: tuple = ()
        if owner is not None:
            sql += " WHERE d.owner = ?"
            args = (owner,)
        sql += " ORDER BY d.owner, d.message_key"
        for row in self._conn.execute(sql, args):
            yield RouteDecision(
                message_key=row["message_key"], owner=row["owner"], route=row["route"],
                folder=row["folder"], deciding_rule=row["deciding_rule"],
                rule_version=row["rule_version"], reason=row["reason"],
                withheld_attachments=tuple(json.loads(row["withheld"])),
                limited_reply_to=row["limited_reply_to"],
            )

    def decisions(self, owner: str | None = None) -> list:
        return list(self.iter_decisions(owner))

    def decision_owners(self) -> list[str]:
        return [row[0] for row in self._conn.execute(
            "SELECT DISTINCT owner FROM decisions ORDER BY owner")]

    def decision(self, key: str):
        from .gate import RouteDecision

        row = self._conn.execute("SELECT * FROM decisions WHERE message_key=? "
                                 "ORDER BY seq DESC LIMIT 1", (key,)).fetchone()
        if row is None:
            return None
        return RouteDecision(row["message_key"], row["owner"], row["route"], row["folder"],
                             row["deciding_rule"], row["rule_version"], row["reason"],
                             tuple(json.loads(row["withheld"])), row["limited_reply_to"])

    def admitted_on(self, owner: str, day: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM decisions d JOIN (SELECT message_key, MAX(seq) AS seq "
            "FROM decisions WHERE owner=? GROUP BY message_key) last ON last.seq = d.seq "
            "WHERE d.ai_day = ? AND d.route IN ('drafting', 'summary')", (owner, day)
        ).fetchone()[0]

    def holds(self, owner: str, *, include_released: bool = False) -> list[dict]:
        sql = ("SELECT h.*, m.date, m.facts FROM holds h LEFT JOIN messages m "
               "ON m.message_key = h.message_key WHERE h.owner = ?")
        if not include_released:
            sql += " AND h.released_at IS NULL"
        sql += " ORDER BY m.date, h.message_key"
        out = []
        for row in self._conn.execute(sql, (owner,)):
            facts = json.loads(row["facts"]) if row["facts"] else {}
            out.append({
                "message_key": row["message_key"], "owner": row["owner"],
                "limit": row["limit_name"], "held_at": row["held_at"],
                "released_at": row["released_at"], "release_route": row["release_route"],
                "rule_version": row["rule_version"], "date": row["date"],
                "sender": (facts.get("sender") or {}).get("address"),
                "subject": facts.get("subject"),
            })
        return out

    def release(self, owner: str, limit: str | None = None, *, ruleset=None, protections=None,
                now: datetime | None = None) -> list:
        """Owner release: re-route held mail under ``ruleset`` (default: the active rule set),
        still within today's AI budget; mail over budget stays held (FR-048)."""
        from .gate import release_decision, resolve_ruleset
        from .rules import load_protections

        if ruleset is None:
            ruleset, _ = resolve_ruleset(owner, store=self)
        if protections is None:
            protections = load_protections()
        moment = now or datetime.now(UTC)
        day = moment.astimezone(UTC).date().isoformat()
        admitted_today = self.admitted_on(owner, day)
        out = []
        for entry in self.holds(owner):
            if limit is not None and entry["limit"] != limit:
                continue
            facts = self.message(entry["message_key"])
            if facts is None:
                continue
            decision = release_decision(facts, ruleset, protections,
                                        admitted_today=admitted_today, day=day)
            if decision.admitted:
                admitted_today += 1
            self.put_decisions([decision], rule_version=ruleset.version, now=moment, ai_day=day)
            out.append(decision)
        return out


def open_store(tier: str = "mini") -> GateStore:
    return GateStore(store_path(tier))
