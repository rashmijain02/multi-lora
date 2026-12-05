# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Source adapters: canonical records, stable IDs, linkage, and atomic rejection."""

from __future__ import annotations

import json

import pytest
from conftest import (
    CSV_MAPPING,
    DEMO,
    JSONL_MAPPING,
    OWNER,
    THREAD_ROOT,
    csv_bytes,
    import_csv,
    thread_rows,
)

from replyops.adapters import parse_export
from replyops.errors import ImportRejected
from replyops.mapping import FieldMapping
from replyops.service import import_file


def parse(data: bytes, mapping: dict):
    return parse_export(data, FieldMapping.from_dict(mapping), account_id=DEMO, source_id="s1",
                        owned_addresses=(OWNER,), imported_at="2026-12-05T00:00:00+00:00")


def test_csv_import_produces_canonical_records_and_reply_chain_thread():
    records, duplicates = parse(csv_bytes(thread_rows()), CSV_MAPPING)
    assert duplicates == 0 and len(records) == 3
    by_id = {r.message_id: r for r in records}
    assert {r.thread_id for r in records} == {THREAD_ROOT}
    first = by_id[THREAD_ROOT]
    assert first.from_addr == "dana.lee@client.replyops.test"  # display name stripped
    assert first.direction == "inbound" and by_id["<m2@mailbox.replyops.test>"].direction == \
        "outbound"
    assert first.sent_at == "2026-11-02T09:15:00+00:00"
    assert by_id["<m3@mailbox.replyops.test>"].body_text == "Any update?\nThanks, Dana"
    assert all(len(r.content_digest) == 64 for r in records)


def test_json_record_path_and_nested_fields():
    data = json.dumps({"export": {"items": [
        {"id": "a1", "thread": "t1", "sender": {"address": "x@client.replyops.test"},
         "recipients": [OWNER], "sent": "2026-11-01T08:00:00Z", "subject": "Hi",
         "text": "Body"}]}}).encode()
    mapping = {**JSONL_MAPPING, "format": "json", "record_path": "export.items"}
    (record,), _ = parse(data, mapping)
    assert (record.message_id, record.thread_id, record.to) == ("a1", "t1", (OWNER,))
    assert record.linkage_flags == ()


def test_missing_message_id_gets_stable_import_local_id():
    rows = [{**thread_rows()[0], "Message-ID": ""}]
    first, _ = parse(csv_bytes(rows), CSV_MAPPING)
    again, _ = parse(csv_bytes(rows), CSV_MAPPING)
    assert first[0].message_id == again[0].message_id
    assert first[0].message_id.startswith("local-")
    assert "message_id_assigned" in first[0].linkage_flags


def test_identical_duplicate_is_noop_but_conflicting_id_rejects():
    rows = thread_rows()
    _, duplicates = parse(csv_bytes(rows + [rows[0]]), CSV_MAPPING)
    assert duplicates == 1
    conflicting = {**rows[0], "Body": "different text"}
    with pytest.raises(ImportRejected) as err:
        parse(csv_bytes(rows + [conflicting]), CSV_MAPPING)
    assert err.value.details["problems"] == [
        {"record": 4, "field": "message_id", "code": "CONFLICTING_ID"}]


@pytest.mark.parametrize("change, field, code", [
    ({"Date": "2026-11-02T09:15:00"}, "sent_at", "NAIVE_TIMESTAMP"),
    ({"Date": "yesterday"}, "sent_at", "INVALID_TIMESTAMP"),
    ({"From": "not an address"}, "from", "INVALID_ADDRESS"),
    ({"From": ""}, "from", "MISSING_VALUE"),
    ({"Body": ""}, "body", "MISSING_VALUE"),
])
def test_malformed_csv_rows_reject_whole_import_without_values(ws, change, field, code):
    rows = thread_rows()
    rows[1] = {**rows[1], **change}
    with pytest.raises(ImportRejected) as err:
        import_csv(ws, rows)
    assert {"record": 2, "field": field, "code": code} in err.value.details["problems"]
    rendered = json.dumps(err.value.as_dict())
    assert "warehouse" not in rendered and "yesterday" not in rendered
    assert ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
    assert not (ws.home / "private").exists()


def test_naive_timestamp_accepted_only_with_explicit_timezone_rule():
    rows = [{**thread_rows()[0], "Date": "2026-11-02T09:15:00"}]
    (record,), _ = parse(csv_bytes(rows), {**CSV_MAPPING, "assume_timezone": "+05:30"})
    assert record.sent_at == "2026-11-02T03:45:00+00:00"


def test_jsonl_line_diagnostics_and_structural_errors():
    good = json.dumps({"id": "a", "sender": {"address": "x@client.replyops.test"},
                       "sent": "2026-11-01T08:00:00Z", "subject": "s", "text": "b"})
    data = "\n".join([good, "{not json", "[1, 2]", ""]).encode()
    with pytest.raises(ImportRejected) as err:
        parse(data, JSONL_MAPPING)
    assert err.value.details["problems"] == [
        {"record": 2, "field": None, "code": "INVALID_JSON"},
        {"record": 3, "field": None, "code": "NOT_OBJECT"}]


@pytest.mark.parametrize("data, mapping, code", [
    (b"\xff\xfe\x00bad", CSV_MAPPING, "UNKNOWN_ENCODING"),
    (b"Message-ID,From\n", CSV_MAPPING, "IMPORT_REJECTED"),  # missing mapped columns
    (b"", CSV_MAPPING, "EMPTY_IMPORT"),
    (b'{"items": {}}', {**JSONL_MAPPING, "format": "json", "record_path": "items"},
     "RECORDS_NOT_ARRAY"),
    (b"[]", {**JSONL_MAPPING, "format": "json", "record_path": ""}, "EMPTY_IMPORT"),
])
def test_structurally_invalid_files_are_rejected(data, mapping, code):
    with pytest.raises(ImportRejected) as err:
        parse(data, mapping)
    assert err.value.code == code


def test_record_limit_is_enforced():
    with pytest.raises(ImportRejected) as err:
        parse(csv_bytes(thread_rows()), {**CSV_MAPPING, "max_records": 2})
    assert err.value.code == "TOO_MANY_RECORDS"


@pytest.mark.parametrize("bad", [
    {"format": "xml", "fields": CSV_MAPPING["fields"]},
    {**CSV_MAPPING, "fields": {**CSV_MAPPING["fields"], "synthetic": "Synthetic"}},
    {**CSV_MAPPING, "classification": "synthetic"},
    {"format": "csv", "fields": {"from": "From"}},
    {**JSONL_MAPPING, "format": "json"},
])
def test_mapping_is_strict_and_cannot_express_classification(bad):
    with pytest.raises(ValueError):
        FieldMapping.from_dict(bad)


def test_reimporting_same_file_is_idempotent(ws):
    data, first = import_csv(ws)
    _, again = import_csv(ws)
    assert first["created"] and not again["created"]
    assert first["dataset_id"] == again["dataset_id"]
    assert ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 1


def test_receipts_are_metadata_only(ws):
    _, receipt = import_csv(ws)
    rendered = json.dumps(receipt)
    for private in ("Delivery window", "warehouse", "dana.lee", OWNER):
        assert private not in rendered


def test_import_requires_an_authorized_operator(ws):
    from replyops.errors import PermissionDenied

    for principal in ("mallory", "nobody"):
        with pytest.raises(PermissionDenied):
            import_file(ws, principal=principal, account_id=DEMO,
                        data=csv_bytes(thread_rows()),
                        mapping=FieldMapping.from_dict(CSV_MAPPING))
    assert ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
    denied = ws.conn.execute("SELECT COUNT(*) FROM audit WHERE outcome = 'denied'").fetchone()
    assert denied[0] == 2
