# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Canonical message records (PROPOSAL.md section 3, "Canonical records and import semantics").

Each record is normalized Unicode text (NFC, ``\\n`` line endings) with timezone-aware UTC
timestamps. ``content_digest`` covers the message content and linkage, not import-session
fields, so the same message imported twice has the same digest.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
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


OVERLAP_SCHEMA = "replyops.overlap/1"
_WHITESPACE = re.compile(r"\s+")


def fold_text(text: str) -> str:
    """Comparison form for the real-history index: unified line endings, NFKC, casefold,
    whitespace runs collapsed to one space, stripped. Lossy on purpose: texts that differ only
    in case, compatibility forms (fullwidth letters), line endings or spacing fold the same."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())
    return _WHITESPACE.sub(" ", text).strip()


def _utc(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return fold_text(value)
    if parsed.tzinfo is None:
        return parsed.isoformat(timespec="seconds")
    return parsed.astimezone(UTC).isoformat(timespec="seconds")


SHINGLE_WORDS = 3
_WORD = re.compile(r"\w+")


def correction_fingerprint(text: str, key: bytes) -> tuple[str, set[str]]:
    """Keyed one-way fingerprint of a correction text: the HMAC of its folded form and the
    HMACs of its overlapping word 3-grams (one gram for shorter texts). Used only to compare
    a synthetic declaration against real correction history; no text is recoverable without
    the registry's private key."""
    def mac(value: str) -> str:
        return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()

    folded = fold_text(text)
    words = _WORD.findall(folded)
    grams = {" ".join(words[i:i + SHINGLE_WORDS])
             for i in range(max(1, len(words) - SHINGLE_WORDS + 1))} if words else set()
    return mac("text:" + folded), {mac("gram:" + g) for g in grams}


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

    def overlap_digest(self) -> str:
        """Normalized digest for the real-history (overlap) index.

        Excludes ``message_id``/``thread_id``/linkage (rewritable without touching content)
        and folds sender, recipients, UTC send time, subject and body (:func:`fold_text`), so
        re-encoded, re-cased, re-spaced or re-identified copies of a record collide.
        """
        return digest_json({
            "schema": OVERLAP_SCHEMA, "from": fold_text(self.from_addr),
            "to": sorted(fold_text(a) for a in self.to), "sent_at": _utc(self.sent_at),
            "subject": fold_text(self.subject), "body": fold_text(self.body_text)})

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
