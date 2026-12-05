# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Canonical message records (PROPOSAL.md section 3, "Canonical records and import semantics").

Each record is normalized Unicode text (NFC, ``\\n`` line endings) with timezone-aware UTC
timestamps. ``content_digest`` covers the message content and linkage, not import-session
fields, so the same message imported twice has the same digest.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any

SCHEMA = "replyops.email/1"
NORMALIZATION = "nfc-lf/1"
DIRECTIONS = ("inbound", "outbound", "unknown")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest_json(value: Any) -> str:
    return sha256_bytes(canonical_json(value).encode("utf-8"))


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


@dataclass(frozen=True)
class EmailMessage:
    account_id: str
    source_id: str
    message_id: str
    thread_id: str
    in_reply_to: str | None
    references: tuple[str, ...]
    direction: str
    from_addr: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    sent_at: str
    imported_at: str
    subject: str
    body_text: str
    record_number: int
    linkage_flags: tuple[str, ...] = ()
    content_digest: str = ""
    schema: str = SCHEMA
    normalization: str = NORMALIZATION

    def content(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id, "thread_id": self.thread_id,
            "in_reply_to": self.in_reply_to, "references": list(self.references),
            "from": self.from_addr, "to": list(self.to), "cc": list(self.cc),
            "sent_at": self.sent_at, "subject": self.subject, "body_text": self.body_text,
        }

    def with_digest(self) -> EmailMessage:
        data = asdict(self)
        data["content_digest"] = digest_json(self.content())
        for key in ("references", "to", "cc", "linkage_flags"):
            data[key] = tuple(data[key])
        return EmailMessage(**data)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("references", "to", "cc", "linkage_flags"):
            data[key] = list(data[key])
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EmailMessage:
        data = dict(data)
        for key in ("references", "to", "cc", "linkage_flags"):
            data[key] = tuple(data.get(key) or ())
        return cls(**data)


def records_digest(records: list[EmailMessage]) -> str:
    """Order-independent digest over every record's content digest and linkage."""
    return digest_json(sorted(
        [r.content_digest, r.message_id, r.thread_id, r.direction] for r in records))


def dump_records(records: list[EmailMessage]) -> bytes:
    ordered = sorted(records, key=lambda r: (r.thread_id, r.sent_at, r.message_id))
    return "".join(canonical_json(r.to_dict()) + "\n" for r in ordered).encode("utf-8")


def load_records(data: bytes) -> list[EmailMessage]:
    return [EmailMessage.from_dict(json.loads(line))
            for line in data.decode("utf-8").splitlines() if line.strip()]
