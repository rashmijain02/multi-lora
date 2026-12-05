# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The ReplyOps registry: imports, declarations, validations, approvals, snapshots, audit.

Layout under the runtime home (git-ignored ``artifacts/replyops`` by default)::

    registry.db                                 metadata only (digests, counts, codes)
    private/<account>/<import>/records.jsonl    canonical imported records; never downstream
    private/<account>/corrections/<id>.json     default-real operator corrections (quarantine)
    synthetic/<account>/<snapshot>/             approved immutable snapshots only
    feedback/<account>/<id>.json                validated, explicitly declared synthetic
                                                corrections (the synthetic feedback ledger)

Downstream code (the fake drafter, model-callable tools) reaches records only through
:meth:`Workspace.load_snapshot`, which reads the ``synthetic`` tree after verifying approval and
digest. Nothing downstream resolves a path under ``private``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .accounts import Accounts, authorize_operator, load_accounts, load_operators
from .errors import ReplyOpsError
from .paths import config_dir, replyops_home, safe_child
from .records import EmailMessage, load_records, records_digest, sha256_bytes

SCHEMA = """
CREATE TABLE IF NOT EXISTS imports (
    import_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    importer TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    file_digest TEXT NOT NULL,
    mapping_digest TEXT NOT NULL,
    format TEXT NOT NULL,
    record_count INTEGER NOT NULL,
    duplicate_count INTEGER NOT NULL,
    records_digest TEXT NOT NULL,
    store_digest TEXT NOT NULL,
    input_class TEXT NOT NULL CHECK (input_class IN ('real', 'synthetic')),
    class_source TEXT NOT NULL CHECK (class_source IN ('default', 'explicit')),
    stage TEXT NOT NULL CHECK (stage IN ('quarantined', 'pending_approval', 'approved')),
    blocking_codes TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (account_id, file_digest, mapping_digest)
);
CREATE TABLE IF NOT EXISTS declarations (
    import_id TEXT PRIMARY KEY REFERENCES imports(import_id),
    declared_class TEXT NOT NULL CHECK (declared_class IN ('real', 'synthetic')),
    operator TEXT NOT NULL,
    declared_at TEXT NOT NULL,
    file_digest TEXT NOT NULL,
    scope TEXT NOT NULL,
    provenance TEXT,
    provenance_digest TEXT
);
CREATE TABLE IF NOT EXISTS validations (
    validation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    import_id TEXT NOT NULL REFERENCES imports(import_id),
    ran_at TEXT NOT NULL,
    passed INTEGER NOT NULL,
    report_digest TEXT NOT NULL,
    findings TEXT NOT NULL,
    counts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    import_id TEXT NOT NULL UNIQUE REFERENCES imports(import_id),
    snapshot_digest TEXT NOT NULL,
    records_digest TEXT NOT NULL,
    report_digest TEXT NOT NULL,
    approver TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    message_count INTEGER NOT NULL,
    thread_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS corrections (
    correction_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    draft_hash TEXT NOT NULL,
    operator TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    text_digest TEXT NOT NULL,
    input_class TEXT NOT NULL CHECK (input_class IN ('real', 'synthetic')),
    class_source TEXT NOT NULL CHECK (class_source IN ('default', 'explicit')),
    stage TEXT NOT NULL CHECK (stage IN ('quarantined', 'synthetic_feedback')),
    blocking_codes TEXT NOT NULL,
    provenance_digest TEXT,
    report_digest TEXT,
    store_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    account_id TEXT,
    action TEXT NOT NULL,
    subject TEXT,
    outcome TEXT NOT NULL,
    code TEXT
);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    account_id: str
    import_id: str
    snapshot_digest: str
    records: list[EmailMessage]

    def thread(self, thread_id: str) -> list[EmailMessage]:
        return sorted((r for r in self.records if r.thread_id == thread_id),
                      key=lambda r: (r.sent_at, r.message_id))


class Workspace:
    """Registry connection plus account/operator configuration."""

    def __init__(self, home: Path, config: Path):
        self.home = home
        self.config = config
        self.accounts: Accounts = load_accounts(config)
        self.operators = load_operators(config)
        self.conn = sqlite3.connect(home / "registry.db", timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @classmethod
    def open(cls, home: str | Path | None = None, config: str | Path | None = None) -> Workspace:
        return cls(replyops_home(home), config_dir(config))

    def close(self) -> None:
        self.conn.close()

    # ---- authority -----------------------------------------------------------------------
    def authorize(self, principal: str, account_id: str, action: str,
                  subject: str | None = None) -> None:
        try:
            self.accounts.get(account_id)
            authorize_operator(self.operators, principal, account_id)
        except ReplyOpsError as exc:
            self.audit(principal, account_id, action, subject, "denied", exc.code)
            raise

    def audit(self, actor: str, account_id: str | None, action: str, subject: str | None,
              outcome: str, code: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO audit (at, actor, account_id, action, subject, outcome, code)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now(), actor, account_id, action, subject, outcome, code))
        self.conn.commit()

    # ---- storage paths -------------------------------------------------------------------
    def private_records_path(self, account_id: str, import_id: str) -> Path:
        return safe_child(self.home, "private", account_id, import_id, "records.jsonl")

    def private_correction_path(self, account_id: str, correction_id: str) -> Path:
        return safe_child(self.home, "private", account_id, "corrections",
                          f"{correction_id}.json")

    def feedback_path(self, account_id: str, correction_id: str) -> Path:
        return safe_child(self.home, "feedback", account_id, f"{correction_id}.json")

    def snapshot_dir(self, account_id: str, snapshot_id: str) -> Path:
        return safe_child(self.home, "synthetic", account_id, snapshot_id)

    # ---- reads ---------------------------------------------------------------------------
    def get_import(self, import_id: str, account_id: str) -> dict[str, Any]:
        """Return an import owned by ``account_id``; a foreign or unknown ID looks the same."""
        row = self.conn.execute(
            "SELECT * FROM imports WHERE import_id = ? AND account_id = ?",
            (import_id, account_id)).fetchone()
        if row is None:
            raise ReplyOpsError("UNKNOWN_HANDLE", "No such dataset for this account.")
        item = dict(row)
        item["blocking_codes"] = json.loads(item["blocking_codes"])
        return item

    def snapshot_for_import(self, import_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM snapshots WHERE import_id = ?",
                                (import_id,)).fetchone()
        return dict(row) if row else None

    def declaration(self, import_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM declarations WHERE import_id = ?",
                                (import_id,)).fetchone()
        return dict(row) if row else None

    def read_private_records(self, item: dict[str, Any]) -> list[EmailMessage]:
        """Conversion-boundary read used by declaration and approval only."""
        data = self.private_records_path(item["account_id"], item["import_id"]).read_bytes()
        records = load_records(data)
        if (sha256_bytes(data) != item["store_digest"]
                or records_digest(records) != item["records_digest"]
                or any(r.with_digest().content_digest != r.content_digest for r in records)):
            raise ReplyOpsError("DIGEST_MISMATCH", "Stored records changed since import.")
        return records

    def load_snapshot(self, account_id: str, snapshot_id: str) -> Snapshot:
        """The only downstream read path: approved, synthetic, digest-verified snapshots."""
        row = self.conn.execute(
            "SELECT s.*, i.input_class, i.stage FROM snapshots s"
            " JOIN imports i ON i.import_id = s.import_id"
            " WHERE s.snapshot_id = ? AND s.account_id = ?", (snapshot_id, account_id)).fetchone()
        if row is None:
            raise ReplyOpsError("UNKNOWN_HANDLE", "No such snapshot for this account.")
        if row["input_class"] != "synthetic" or row["stage"] != "approved":
            raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY", "Snapshot is not approved synthetic.")
        path = self.snapshot_dir(account_id, snapshot_id) / "messages.jsonl"
        try:
            data = path.read_bytes()
        except OSError:
            raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY",
                                "Snapshot content is missing.") from None
        if sha256_bytes(data) != row["snapshot_digest"]:
            raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY",
                                "Snapshot content changed after approval.")
        return Snapshot(snapshot_id=snapshot_id, account_id=account_id,
                        import_id=row["import_id"], snapshot_digest=row["snapshot_digest"],
                        records=load_records(data))
