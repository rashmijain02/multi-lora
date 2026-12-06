# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Explicit field mapping manifests for CSV, JSON, and JSONL exports.

A mapping binds user columns or JSON paths to canonical fields. It is strict: unknown keys or
canonical names are rejected, and a mapping has no way to express a real/synthetic
classification (that is an operator declaration, never data or configuration).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .records import digest_json

FORMATS = ("csv", "json", "jsonl")
ENCODINGS = ("utf-8", "utf-8-sig")
CANONICAL_FIELDS = (
    "message_id", "thread_id", "in_reply_to", "references", "from", "to", "cc", "sent_at",
    "subject", "body",
)
REQUIRED_FIELDS = ("from", "sent_at", "subject", "body")
OFFSET = re.compile(r"[+-](0\d|1[0-4]):[0-5]\d")  # fullmatch
ALLOWED_KEYS = {
    "format", "fields", "record_path", "delimiter", "encoding", "address_separator",
    "assume_timezone", "max_records", "max_body_chars",
}
HARD_MAX_RECORDS = 50_000
HARD_MAX_BODY_CHARS = 200_000


@dataclass(frozen=True)
class FieldMapping:
    format: str
    fields: dict[str, str]
    record_path: str | None = None
    delimiter: str = ","
    encoding: str = "utf-8"
    address_separator: str = ","
    assume_timezone: str | None = None
    max_records: int = 5_000
    max_body_chars: int = 50_000

    @classmethod
    def from_dict(cls, raw: Any) -> FieldMapping:
        if not isinstance(raw, dict):
            raise ValueError("Mapping must be a JSON object.")
        unknown = set(raw) - ALLOWED_KEYS
        if unknown:
            raise ValueError(f"Unknown mapping keys: {sorted(unknown)}")
        fmt = raw.get("format")
        if fmt not in FORMATS:
            raise ValueError(f"format must be one of {FORMATS}.")
        fields = raw.get("fields")
        if not isinstance(fields, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and v for k, v in fields.items()):
            raise ValueError("fields must map canonical names to non-empty source keys.")
        bad = set(fields) - set(CANONICAL_FIELDS)
        if bad:
            raise ValueError(f"Unknown canonical fields: {sorted(bad)}")
        missing = [f for f in REQUIRED_FIELDS if f not in fields]
        if missing:
            raise ValueError(f"Mapping lacks required fields: {missing}")
        record_path = raw.get("record_path")
        if fmt == "json":
            if not isinstance(record_path, str):
                raise ValueError("JSON mappings need record_path ('' for a top-level array).")
        elif record_path is not None:
            raise ValueError("record_path applies to JSON mappings only.")
        delimiter = raw.get("delimiter", ",")
        if fmt != "csv" and "delimiter" in raw:
            raise ValueError("delimiter applies to CSV mappings only.")
        if not isinstance(delimiter, str) or len(delimiter) != 1:
            raise ValueError("delimiter must be one character.")
        encoding = raw.get("encoding", "utf-8")
        if encoding not in ENCODINGS:
            raise ValueError(f"encoding must be one of {ENCODINGS}.")
        separator = raw.get("address_separator", ",")
        if not isinstance(separator, str) or len(separator) != 1:
            raise ValueError("address_separator must be one character.")
        tz = raw.get("assume_timezone")
        if tz is not None and tz != "UTC" and not (
                isinstance(tz, str) and OFFSET.fullmatch(tz)):
            raise ValueError("assume_timezone must be 'UTC' or an offset such as '+05:30'.")
        max_records = raw.get("max_records", 5_000)
        max_body = raw.get("max_body_chars", 50_000)
        for value, hard, label in ((max_records, HARD_MAX_RECORDS, "max_records"),
                                   (max_body, HARD_MAX_BODY_CHARS, "max_body_chars")):
            if not isinstance(value, int) or isinstance(value, bool) or not 0 < value <= hard:
                raise ValueError(f"{label} must be an integer in 1..{hard}.")
        return cls(format=fmt, fields=dict(fields), record_path=record_path,
                   delimiter=delimiter, encoding=encoding, address_separator=separator,
                   assume_timezone=tz, max_records=max_records, max_body_chars=max_body)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format, "fields": dict(sorted(self.fields.items())),
            "record_path": self.record_path, "delimiter": self.delimiter,
            "encoding": self.encoding, "address_separator": self.address_separator,
            "assume_timezone": self.assume_timezone, "max_records": self.max_records,
            "max_body_chars": self.max_body_chars,
        }

    @property
    def digest(self) -> str:
        return digest_json(self.to_dict())


def load_mapping(path: Path) -> FieldMapping:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Mapping is not valid JSON (line {exc.lineno}).") from None
    return FieldMapping.from_dict(raw)
