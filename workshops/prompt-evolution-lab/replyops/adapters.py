# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""CSV, JSON, and JSONL source adapters producing canonical records.

Import is atomic: any malformed record rejects the whole file with record numbers, field names,
and reason codes only. No raw value is ever placed in an error. Nothing in a record (for
example a ``synthetic`` column or JSON key) is read unless the mapping names it, and no mapped
field can change classification.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import UTC, datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any

from .errors import ImportRejected
from .mapping import FieldMapping
from .records import EmailMessage, digest_json, normalize_text

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_PROBLEMS = 100
ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*")  # fullmatch
MAX_ID_CHARS = 998  # RFC 5322 line limit


class _Problems:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.total = 0

    def add(self, record: int | None, field: str | None, code: str) -> None:
        self.total += 1
        if len(self.items) < MAX_PROBLEMS:
            self.items.append({"record": record, "field": field, "code": code})

    def raise_if_any(self) -> None:
        if self.total:
            raise ImportRejected(None, f"Import rejected: {self.total} problem(s).",
                                 {"problems": self.items, "problem_count": self.total})


def _tz(mapping: FieldMapping) -> timezone | None:
    value = mapping.assume_timezone
    if value is None:
        return None
    if value == "UTC":
        return UTC
    sign = 1 if value[0] == "+" else -1
    hours, minutes = int(value[1:3]), int(value[4:6])
    return timezone(sign * timedelta(hours=hours, minutes=minutes))


def _decode(data: bytes, mapping: FieldMapping) -> str:
    if len(data) > MAX_FILE_BYTES:
        raise ImportRejected("FILE_TOO_LARGE", "Import file exceeds the size limit.")
    try:
        return data.decode(mapping.encoding)
    except UnicodeDecodeError:
        raise ImportRejected("UNKNOWN_ENCODING",
                             f"File is not valid {mapping.encoding}.") from None


def _rows_csv(text: str, mapping: FieldMapping, problems: _Problems) -> list[dict[str, Any]]:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=mapping.delimiter, strict=True)
    try:
        header = next(reader)
    except StopIteration:
        raise ImportRejected("EMPTY_IMPORT", "File has no header row.") from None
    except csv.Error:
        raise ImportRejected("MALFORMED_CSV", "Header row is malformed.") from None
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        problems.add(None, None, "DUPLICATE_COLUMN")
    for canonical, column in mapping.fields.items():
        if column not in header:
            problems.add(None, canonical, "MISSING_COLUMN")
    problems.raise_if_any()
    rows: list[dict[str, Any]] = []
    number = 0
    while True:
        try:
            values = next(reader)
        except StopIteration:
            break
        except csv.Error:
            problems.add(number + 1, None, "MALFORMED_CSV")
            break
        number += 1
        if not any(v.strip() for v in values):
            continue
        if len(values) != len(header):
            problems.add(number, None, "WRONG_COLUMN_COUNT")
            continue
        rows.append({"_n": number, **dict(zip(header, values, strict=True))})
    return rows


def _lookup(obj: Any, dotted: str) -> tuple[bool, Any]:
    current = obj
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _rows_json(text: str, mapping: FieldMapping, problems: _Problems) -> list[dict[str, Any]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ImportRejected("INVALID_JSON", f"File is not valid JSON (line {exc.lineno}).",
                             {"line": exc.lineno}) from None
    if mapping.record_path:
        found, data = _lookup(data, mapping.record_path)
        if not found:
            raise ImportRejected("RECORD_PATH_NOT_FOUND", "record_path not found in file.")
    if not isinstance(data, list):
        raise ImportRejected("RECORDS_NOT_ARRAY", "record_path does not select an array.")
    rows = []
    for number, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            problems.add(number, None, "NOT_OBJECT")
            continue
        rows.append({"_n": number, "_obj": item})
    return rows


def _rows_jsonl(text: str, problems: _Problems) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            problems.add(number, None, "INVALID_JSON")
            continue
        if not isinstance(item, dict):
            problems.add(number, None, "NOT_OBJECT")
            continue
        rows.append({"_n": number, "_obj": item})
    return rows


def _value(row: dict[str, Any], mapping: FieldMapping, canonical: str) -> tuple[bool, Any]:
    source = mapping.fields.get(canonical)
    if source is None:
        return False, None
    if "_obj" in row:
        return _lookup(row["_obj"], source)
    value = row.get(source)
    return (value is not None and value != ""), value


def _text(value: Any, number: int, field: str, problems: _Problems,
          *, required: bool) -> str | None:
    if value is None or value == "":
        if required:
            problems.add(number, field, "MISSING_VALUE")
        return None
    if not isinstance(value, str):
        problems.add(number, field, "INVALID_TYPE")
        return None
    return normalize_text(value)


def _address(value: str, number: int, field: str, problems: _Problems) -> str | None:
    _name, addr = parseaddr(value)
    addr = addr.strip().lower()
    if not ADDRESS.fullmatch(addr):
        problems.add(number, field, "INVALID_ADDRESS")
        return None
    return addr


def _addresses(value: Any, number: int, field: str, mapping: FieldMapping,
               problems: _Problems) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        items = [v for v in (p.strip() for p in value.split(mapping.address_separator)) if v]
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        items = [v.strip() for v in value if v.strip()]
    else:
        problems.add(number, field, "INVALID_TYPE")
        return ()
    out = []
    for item in items:
        addr = _address(item, number, field, problems)
        if addr:
            out.append(addr)
    return tuple(out)


def _timestamp(value: Any, number: int, mapping: FieldMapping, problems: _Problems) -> str | None:
    if not isinstance(value, str) or not value.strip():
        problems.add(number, "sent_at", "MISSING_VALUE" if not value else "INVALID_TYPE")
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        problems.add(number, "sent_at", "INVALID_TIMESTAMP")
        return None
    if parsed.tzinfo is None:
        tz = _tz(mapping)
        if tz is None:  # never guess a local timezone silently
            problems.add(number, "sent_at", "NAIVE_TIMESTAMP")
            return None
        parsed = parsed.replace(tzinfo=tz)
    return parsed.astimezone(UTC).isoformat(timespec="seconds")


def _message_ref(value: Any, number: int, field: str, problems: _Problems) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > MAX_ID_CHARS or not value.strip():
        problems.add(number, field, "INVALID_ID")
        return None
    return value.strip()


def _references(value: Any, number: int, problems: _Problems) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        items = value.split()
    elif isinstance(value, list) and all(isinstance(v, str) for v in value):
        items = [v.strip() for v in value if v.strip()]
    else:
        problems.add(number, "references", "INVALID_TYPE")
        return ()
    if any(len(v) > MAX_ID_CHARS for v in items):
        problems.add(number, "references", "INVALID_ID")
        return ()
    return tuple(items)


def parse_export(
    data: bytes, mapping: FieldMapping, *, account_id: str, source_id: str,
    owned_addresses: tuple[str, ...], imported_at: str,
) -> tuple[list[EmailMessage], int]:
    """Parse one export into canonical records. Returns ``(records, duplicates_skipped)``."""
    problems = _Problems()
    text = _decode(data, mapping)
    if mapping.format == "csv":
        rows = _rows_csv(text, mapping, problems)
    elif mapping.format == "json":
        rows = _rows_json(text, mapping, problems)
    else:
        rows = _rows_jsonl(text, problems)
    if len(rows) > mapping.max_records:
        raise ImportRejected("TOO_MANY_RECORDS", "Import exceeds max_records.",
                             {"record_count": len(rows)})
    owned = set(owned_addresses)
    parsed: list[dict[str, Any]] = []
    for row in rows:
        n = row["_n"]
        before = problems.total
        sender_raw = _text(_value(row, mapping, "from")[1], n, "from", problems, required=True)
        sender = _address(sender_raw, n, "from", problems) if sender_raw else None
        to = _addresses(_value(row, mapping, "to")[1], n, "to", mapping, problems)
        cc = _addresses(_value(row, mapping, "cc")[1], n, "cc", mapping, problems)
        sent_at = _timestamp(_value(row, mapping, "sent_at")[1], n, mapping, problems)
        # An empty subject is legitimate mail; a non-string subject is not.
        subject = _text(_value(row, mapping, "subject")[1], n, "subject", problems,
                        required=False) or ""
        body = _text(_value(row, mapping, "body")[1], n, "body", problems, required=True)
        if body is not None and len(body) > mapping.max_body_chars:
            problems.add(n, "body", "OVERSIZED_BODY")
        message_id = _message_ref(_value(row, mapping, "message_id")[1], n, "message_id",
                                  problems)
        thread_id = _message_ref(_value(row, mapping, "thread_id")[1], n, "thread_id", problems)
        in_reply_to = _message_ref(_value(row, mapping, "in_reply_to")[1], n, "in_reply_to",
                                   problems)
        references = _references(_value(row, mapping, "references")[1], n, problems)
        if problems.total != before:
            continue
        flags = []
        if message_id is None:
            # Derived from this record's own content (never the whole-file digest), so the
            # same record keeps its ID when other bytes of the export change.
            message_id = "local-" + digest_json({
                "from": sender, "to": list(to), "cc": list(cc), "sent_at": sent_at,
                "subject": subject, "body": body, "in_reply_to": in_reply_to,
                "references": list(references)})[:20]
            flags.append("message_id_assigned")
        if sender in owned:
            direction = "outbound"
        elif owned & set(to + cc):
            direction = "inbound"
        else:
            direction = "unknown"
        parsed.append({
            "n": n, "message_id": message_id, "thread_id": thread_id,
            "in_reply_to": in_reply_to, "references": references, "from": sender, "to": to,
            "cc": cc, "sent_at": sent_at, "subject": subject, "body": body,
            "direction": direction, "flags": flags,
        })
    problems.raise_if_any()
    if not parsed:
        raise ImportRejected("EMPTY_IMPORT", "Import contains no records.")

    # Thread linkage: mapped thread ID, else the root reference, else the in-import reply chain.
    by_id = {p["message_id"]: p for p in parsed}

    def root_of(item: dict[str, Any]) -> str:
        if item["thread_id"]:
            return item["thread_id"]
        if item["references"]:
            return item["references"][0]
        seen: set[str] = set()
        current = item
        while current["in_reply_to"] and current["in_reply_to"] not in seen:
            seen.add(current["message_id"])
            parent = by_id.get(current["in_reply_to"])
            if parent is None:
                return current["in_reply_to"]
            if parent["thread_id"] or parent["references"]:
                return root_of(parent)
            current = parent
        return current["message_id"]

    records: dict[str, EmailMessage] = {}
    duplicates = 0
    for item in parsed:
        flags = list(item["flags"])
        if not item["thread_id"]:
            flags.append("thread_inferred")
        record = EmailMessage(
            account_id=account_id, source_id=source_id, message_id=item["message_id"],
            thread_id=root_of(item), in_reply_to=item["in_reply_to"],
            references=item["references"], direction=item["direction"],
            from_addr=item["from"], to=item["to"], cc=item["cc"], sent_at=item["sent_at"],
            imported_at=imported_at, subject=item["subject"], body_text=item["body"],
            record_number=item["n"], linkage_flags=tuple(flags),
        ).with_digest()
        existing = records.get(record.message_id)
        if existing is None:
            records[record.message_id] = record
        elif existing.content_digest == record.content_digest:
            duplicates += 1  # same ID and content: a no-op
        else:
            problems.add(item["n"], "message_id", "CONFLICTING_ID")
    problems.raise_if_any()
    return list(records.values()), duplicates
