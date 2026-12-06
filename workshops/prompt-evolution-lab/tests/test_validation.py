# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Declared-synthetic validation: planted real-looking identifiers and provenance gates."""

from __future__ import annotations

import json

import pytest
from conftest import DEMO, PROVENANCE, declared_synthetic, import_csv, thread_rows

from replyops.errors import ReplyOpsError
from replyops.records import sha256_bytes
from replyops.service import declare_import
from replyops.validation import scan_text

CLEAN = ("Call 555-0142 or see https://portal.example.com/orders and "
         "http://files.replyops.test/a. Gateway 192.0.2.10. Order SYN-1001 for $1,250.00 "
         "on 2026-11-02.")


def test_clean_fictional_content_passes():
    assert scan_text(CLEAN) == []


PLANTED = [
    ("body", "Reach me at jane.doe@gmail.com", "NON_RESERVED_DOMAIN"),
    ("body", "Docs: https://intranet.acme-corp.com/wiki", "NON_RESERVED_URL"),
    ("body", "See www.realcompany.io for terms", "NON_RESERVED_URL"),
    ("body", "Card 4111 1111 1111 1111 exp 12/29", "CARD_NUMBER"),
    ("body", "SSN 123-45-6789", "NATIONAL_ID"),
    ("body", "Wire to GB82 WEST 1234 5698 7654 32", "BANK_ACCOUNT"),
    ("body", "Call me on (415) 867-5309", "PHONE_NUMBER"),
    ("body", "key AKIAIOSFODNN7EXAMPLE", "AWS_ACCESS_KEY"),
    ("body", "token sk-abcdefghijklmnopqrstuvwxyz123456", "API_KEY"),
    ("body", "-----BEGIN RSA PRIVATE KEY-----", "PRIVATE_KEY"),
    ("body", "password: hunter2secret", "PASSWORD_ASSIGNMENT"),
    ("body", "server 8.8.8.8 is down", "PUBLIC_IP"),
    ("subject", "Invoice for jdoe@contoso.com", "NON_RESERVED_DOMAIN"),
    ("from", "real.person@outlook.com", "NON_RESERVED_DOMAIN"),
    ("message_id", "<abc123@mail.realcorp.com>", "NON_RESERVED_DOMAIN"),
]


@pytest.mark.parametrize("field, planted, code", PLANTED)
def test_planted_identifiers_reject_synthetic_declaration(ws, field, planted, code):
    rows = thread_rows()
    column = {"body": "Body", "subject": "Subject", "from": "From",
              "message_id": "Message-ID"}[field]
    rows[2] = {**rows[2], column: planted}
    with pytest.raises(ReplyOpsError) as err:
        declared_synthetic(ws, rows)
    assert err.value.code == "SYNTHETIC_DECLARATION_REJECTED"
    assert code in err.value.details["codes"]
    assert {"record": 3, "field": field, "code": code} in err.value.details["findings"]
    rendered = json.dumps(err.value.as_dict())
    assert planted not in rendered  # findings carry codes, never values
    item = ws.get_import(err.value.details["dataset_id"], DEMO)
    assert (item["input_class"], item["stage"]) == ("real", "quarantined")
    assert item["blocking_codes"][0] == "SYNTHETIC_DECLARATION_REJECTED"


@pytest.mark.parametrize("provenance, code", [
    ({**PROVENANCE, "license": "GPL-3.0-only"}, "LICENSE_NOT_PERMITTED"),
    ({**PROVENANCE, "license": "MIT-like"}, "LICENSE_NOT_PERMITTED"),
    ({**PROVENANCE, "derivation": "source_derived"}, "DERIVATION_NOT_SUPPORTED"),
    ({k: v for k, v in PROVENANCE.items() if k != "author"}, "PROVENANCE_INCOMPLETE"),
    ({**PROVENANCE, "synthetic": True}, "PROVENANCE_UNKNOWN_FIELD"),
    ("not a manifest", "PROVENANCE_MISSING"),
])
def test_license_and_provenance_gate(ws, provenance, code):
    data, receipt = import_csv(ws)
    with pytest.raises(ReplyOpsError) as err:
        declare_import(ws, principal="alice", account_id=DEMO,
                       import_id=receipt["dataset_id"], declared_class="synthetic",
                       confirm_digest=sha256_bytes(data), provenance=provenance)
    assert err.value.code == "SYNTHETIC_DECLARATION_REJECTED"
    assert code in err.value.details["codes"]


def test_missing_provenance_rejects(ws):
    data, receipt = import_csv(ws)
    with pytest.raises(ReplyOpsError) as err:
        declare_import(ws, principal="alice", account_id=DEMO,
                       import_id=receipt["dataset_id"], declared_class="synthetic",
                       confirm_digest=sha256_bytes(data), provenance=None)
    assert "PROVENANCE_MISSING" in err.value.details["codes"]


def test_rejected_declaration_cannot_be_retried_as_synthetic(ws):
    rows = thread_rows(body="Reach me at someone@gmail.com")
    with pytest.raises(ReplyOpsError):
        declared_synthetic(ws, rows)
    data, receipt = import_csv(ws, rows)  # same bytes: the same quarantined dataset
    assert receipt["stage"] == "quarantined"
    with pytest.raises(ReplyOpsError) as err:
        declare_import(ws, principal="alice", account_id=DEMO,
                       import_id=receipt["dataset_id"], declared_class="synthetic",
                       confirm_digest=sha256_bytes(data), provenance=PROVENANCE)
    assert err.value.code == "CONFLICTING_DECLARATION"
