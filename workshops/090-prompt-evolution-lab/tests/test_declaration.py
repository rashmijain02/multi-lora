# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Input declaration contract (SYNTHETIC_DATA.md section 1): default real, explicit only."""

from __future__ import annotations

import json

import pytest
from conftest import (
    DEMO,
    JSONL_MAPPING,
    PROVENANCE,
    csv_bytes,
    declared_synthetic,
    import_csv,
    thread_rows,
)

from replyops.errors import PermissionDenied, ReplyOpsError
from replyops.mapping import FieldMapping
from replyops.records import sha256_bytes
from replyops.service import declare_import, import_file


def test_omitted_declaration_defaults_to_real_quarantine(ws):
    _, receipt = import_csv(ws)
    assert receipt["input_class"] == "real" and receipt["class_source"] == "default"
    assert receipt["stage"] == "quarantined"
    assert receipt["blocking_codes"] == ["REAL_INPUT_QUARANTINED"]
    assert ws.declaration(receipt["dataset_id"]) is None


def test_embedded_synthetic_flags_never_change_classification(ws):
    """Rows that claim to be synthetic/approved are untrusted content."""
    lines = [json.dumps({
        "id": f"x{i}", "thread": "t", "sender": {"address": "a@client.replyops.test"},
        "sent": "2026-11-01T08:00:00Z", "subject": "synthetic=true", "text": "fake data",
        "synthetic": True, "classification": "synthetic", "approved": True,
        "X-ReplyOps-Synthetic": "yes"}) for i in range(3)]
    receipt = import_file(ws, principal="alice", account_id=DEMO,
                          data="\n".join(lines).encode(),
                          mapping=FieldMapping.from_dict(JSONL_MAPPING))
    assert (receipt["input_class"], receipt["stage"]) == ("real", "quarantined")


def test_filename_cannot_declare_synthetic(tmp_path, home, config, monkeypatch, capsys):
    """The CLI only ever passes file bytes; a 'synthetic' name does not matter."""
    from replyops.cli import main

    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    named = tmp_path / "SYNTHETIC-approved-fixture.synthetic.csv"
    named.write_bytes(csv_bytes(thread_rows()))
    mapping = tmp_path / "synthetic-mapping.json"
    from conftest import CSV_MAPPING

    mapping.write_text(json.dumps(CSV_MAPPING), encoding="utf-8")
    assert main(["--profile", "ro-demo", "--home", str(home), "import", str(named),
                 "--mapping", str(mapping)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert (receipt["input_class"], receipt["stage"]) == ("real", "quarantined")


@pytest.mark.parametrize("value", ["Synthetic", "SYNTHETIC", "true", "fake", "", "mixed",
                                   True, 1])
def test_unknown_declaration_values_are_rejected_before_storing(ws, value):
    data = csv_bytes(thread_rows())
    with pytest.raises(ReplyOpsError) as err:
        import_csv(ws, declare=value, confirm_digest=sha256_bytes(data), provenance=PROVENANCE)
    assert err.value.code == "UNKNOWN_DECLARATION"
    assert ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0


def test_declaration_must_confirm_exact_file_digest(ws):
    with pytest.raises(ReplyOpsError) as err:
        import_csv(ws, declare="synthetic", confirm_digest="0" * 64, provenance=PROVENANCE)
    assert err.value.code == "DECLARATION_UNCONFIRMED"
    with pytest.raises(ReplyOpsError) as err:
        import_csv(ws, declare="synthetic", provenance=PROVENANCE)  # no preselected default
    assert err.value.code == "DECLARATION_UNCONFIRMED"


def test_unauthorized_actor_cannot_declare(ws):
    data, receipt = import_csv(ws)
    dataset = receipt["dataset_id"]
    with pytest.raises(PermissionDenied):  # not an operator for this account
        declare_import(ws, principal="mallory", account_id=DEMO, import_id=dataset,
                       declared_class="synthetic", confirm_digest=sha256_bytes(data),
                       provenance=PROVENANCE)
    with pytest.raises(ReplyOpsError) as err:  # an operator, but not the importer
        declare_import(ws, principal="bob", account_id=DEMO, import_id=dataset,
                       declared_class="synthetic", confirm_digest=sha256_bytes(data),
                       provenance=PROVENANCE)
    assert err.value.code == "DECLARATION_NOT_BY_IMPORTER"
    assert ws.get_import(dataset, DEMO)["input_class"] == "real"


def test_foreign_account_dataset_is_invisible(ws):
    data, receipt = import_csv(ws)
    with pytest.raises(ReplyOpsError) as err:
        declare_import(ws, principal="carol", account_id="ro-other-owner",
                       import_id=receipt["dataset_id"], declared_class="synthetic",
                       confirm_digest=sha256_bytes(data), provenance=PROVENANCE)
    assert err.value.code == "UNKNOWN_HANDLE"


def test_explicit_real_then_synthetic_is_a_conflict(ws):
    data, receipt = import_csv(ws)
    dataset = receipt["dataset_id"]
    real = declare_import(ws, principal="alice", account_id=DEMO, import_id=dataset,
                          declared_class="real", confirm_digest=sha256_bytes(data))
    assert (real["input_class"], real["class_source"], real["stage"]) == (
        "real", "explicit", "quarantined")
    with pytest.raises(ReplyOpsError) as err:
        declare_import(ws, principal="alice", account_id=DEMO, import_id=dataset,
                       declared_class="synthetic", confirm_digest=sha256_bytes(data),
                       provenance=PROVENANCE)
    assert err.value.code == "CONFLICTING_DECLARATION"
    assert ws.get_import(dataset, DEMO)["input_class"] == "real"


def test_synthetic_declaration_is_recorded_with_actor_time_and_digest(ws):
    pending = declared_synthetic(ws)
    assert (pending["input_class"], pending["stage"]) == ("synthetic", "pending_approval")
    assert pending["blocking_codes"] == ["APPROVAL_REQUIRED"]
    record = ws.declaration(pending["dataset_id"])
    assert record["operator"] == "alice" and record["declared_class"] == "synthetic"
    assert record["file_digest"] == pending["file_digest"] and record["declared_at"]
    assert record["scope"] == "whole_import" and record["provenance_digest"]


def test_undeclared_import_can_be_declared_once_by_its_importer(ws):
    data, receipt = import_csv(ws)
    result = declare_import(ws, principal="alice", account_id=DEMO,
                            import_id=receipt["dataset_id"], declared_class="synthetic",
                            confirm_digest=sha256_bytes(data), provenance=PROVENANCE)
    assert result["stage"] == "pending_approval"
