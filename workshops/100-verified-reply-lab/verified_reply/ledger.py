"""Host-owned SQLite ledger of verifications and verified-draft envelopes."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS verifications (
    id TEXT PRIMARY KEY,
    persona TEXT NOT NULL,
    case_id TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS envelopes (
    id TEXT PRIMARY KEY,
    verification_id TEXT NOT NULL,
    persona TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(6)}"


class Ledger:
    def __init__(self, path: str | Path = ":memory:") -> None:
        target = str(path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(target, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._db.commit()

    def add_verification(
        self, *, persona: str, case_id: str, plan: dict[str, Any], result: dict[str, Any]
    ) -> str:
        verification_id = new_id("ver")
        with self._lock:
            self._db.execute(
                "INSERT INTO verifications VALUES (?, ?, ?, ?, ?, ?)",
                (verification_id, persona, case_id, json.dumps(plan, sort_keys=True),
                 json.dumps(result, sort_keys=True), utc_now()),
            )
            self._db.commit()
        return verification_id

    def get_verification(self, verification_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT id, persona, case_id, plan_json, result_json, created_at "
                "FROM verifications WHERE id = ?",
                (verification_id,),
            ).fetchone()
        if row is None:
            return None
        return {"id": row[0], "persona": row[1], "case_id": row[2],
                "plan": json.loads(row[3]), "result": json.loads(row[4]), "created_at": row[5]}

    def add_envelope(self, envelope: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO envelopes VALUES (?, ?, ?, ?, ?)",
                (envelope["envelope_id"], envelope["verification_id"], envelope["persona"],
                 json.dumps(envelope, sort_keys=True), utc_now()),
            )
            self._db.commit()

    def get_envelope(self, envelope_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT envelope_json FROM envelopes WHERE id = ?", (envelope_id,)
            ).fetchone()
        return None if row is None else json.loads(row[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()
