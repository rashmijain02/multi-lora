# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The shipped original fictional fixture: default-real when undeclared, clean when declared."""

from __future__ import annotations

import json

from conftest import DEMO, LAB

from replyops.mapping import load_mapping
from replyops.records import sha256_bytes
from replyops.service import approve_import, import_file

FIXTURES = LAB / "fixtures"


def load():
    data = (FIXTURES / "demo-export.csv").read_bytes()
    mapping = load_mapping(FIXTURES / "demo-mapping.json")
    provenance = json.loads((FIXTURES / "demo-provenance.json").read_text(encoding="utf-8"))
    return data, mapping, provenance


def test_demo_fixture_is_real_unless_declared(ws):
    data, mapping, _ = load()
    receipt = import_file(ws, principal="alice", account_id=DEMO, data=data, mapping=mapping)
    assert (receipt["input_class"], receipt["stage"]) == ("real", "quarantined")
    assert receipt["record_count"] == 13


def test_demo_fixture_passes_synthetic_validation_and_approval(ws):
    data, mapping, provenance = load()
    pending = import_file(ws, principal="alice", account_id=DEMO, data=data, mapping=mapping,
                          declare="synthetic", confirm_digest=sha256_bytes(data),
                          provenance=provenance)
    assert pending["stage"] == "pending_approval", pending
    approved = approve_import(ws, principal="bob", account_id=DEMO,
                              import_id=pending["dataset_id"],
                              confirm_digest=pending["records_digest"])
    assert approved["snapshot"]["thread_count"] == 6
