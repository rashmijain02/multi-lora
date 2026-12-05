# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 2 gates: corrections default to real (quarantined), only an authorized,
digest-confirmed, validated synthetic declaration enters the synthetic feedback ledger, and
purge removes quarantined real data with a content-free audit entry."""

from __future__ import annotations

import json

import pytest
from conftest import (
    CSV_MAPPING,
    DEMO,
    OTHER,
    PROVENANCE,
    THREAD_ROOT,
    approved_dataset,
    csv_bytes,
    declared_synthetic,
    import_csv,
    thread_rows,
)

from replyops import corrections, drafting, service
from replyops.errors import PermissionDenied, ReplyOpsError
from replyops.mapping import FieldMapping
from replyops.records import sha256_bytes

REAL_TEXT = b"Tell Dana the parcel left our Leeds depot on Tuesday, ref 4471."
SYNTHETIC_TEXT = b"Mention that the fictional courier window is 2-4 pm; ask Dana to confirm."


@pytest.fixture
def job(ws, store):
    approved = approved_dataset(ws)
    receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    return receipt["job_id"], receipt["draft"]["artifact_hash"]


def correct(ws, store, job, data, *, principal="alice", account=DEMO, reason="factual_correction",
            **kwargs):
    job_id, draft_hash = job
    return corrections.submit_correction(
        ws, store, principal=principal, account_id=account, job_id=job_id,
        draft_hash=kwargs.pop("draft_hash", draft_hash), data=data, reason_code=reason, **kwargs)


def synthetic(data, **overrides):
    return {"declare": "synthetic", "confirm_digest": sha256_bytes(data),
            "provenance": PROVENANCE, **overrides}


def files_under(ws, tree):
    root = ws.home / tree
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


# ---- default-real quarantine ----------------------------------------------------------------
def test_correction_defaults_to_real_and_is_quarantined(ws, store, job):
    out = correct(ws, store, job, REAL_TEXT)
    assert out["input_class"] == "real" and out["class_source"] == "default"
    assert out["stage"] == "quarantined"
    assert out["blocking_codes"] == ["REAL_INPUT_QUARANTINED"]
    path = ws.private_correction_path(DEMO, out["correction_id"])
    assert path.is_file() and (ws.home / "private") in path.parents
    assert files_under(ws, "feedback") == []
    assert corrections.synthetic_feedback(ws, DEMO) == []  # never learning material
    assert "Leeds" not in json.dumps(out)
    assert REAL_TEXT not in (ws.home / "registry.db").read_bytes()


def test_explicit_real_declaration_is_also_quarantined(ws, store, job):
    out = correct(ws, store, job, REAL_TEXT, declare="real",
                  confirm_digest=sha256_bytes(REAL_TEXT))
    assert out["stage"] == "quarantined" and out["class_source"] == "explicit"
    assert corrections.synthetic_feedback(ws, DEMO) == []


def approve_correction(ws, out, principal="bob"):
    return corrections.approve_correction(ws, principal=principal, account_id=DEMO,
                                          correction_id=out["correction_id"],
                                          confirm_digest=out["text_digest"])


def test_validated_synthetic_declaration_enters_the_feedback_ledger(ws, store, job):
    out = correct(ws, store, job, SYNTHETIC_TEXT, reason="missing_answer",
                  **synthetic(SYNTHETIC_TEXT))
    # Validated synthetic corrections need a second operator before entering the ledger.
    assert out["input_class"] == "synthetic" and out["stage"] == "pending_approval"
    assert corrections.synthetic_feedback(ws, DEMO) == []
    out = approve_correction(ws, out)
    assert out["input_class"] == "synthetic" and out["stage"] == "synthetic_feedback"
    assert out["approver"] == "bob"
    feedback = corrections.synthetic_feedback(ws, DEMO)
    assert [f["correction_id"] for f in feedback] == [out["correction_id"]]
    assert feedback[0]["draft_hash"] == job[1] and feedback[0]["reason_code"] == "missing_answer"
    assert not ws.private_correction_path(DEMO, out["correction_id"]).exists()


def test_synthetic_declaration_needs_the_exact_digest(ws, store, job):
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, SYNTHETIC_TEXT, **synthetic(SYNTHETIC_TEXT,
                                                            confirm_digest="0" * 64))
    assert err.value.code == "DECLARATION_UNCONFIRMED"
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, SYNTHETIC_TEXT, declare="synthetic")
    assert err.value.code == "DECLARATION_UNCONFIRMED"
    assert corrections.corrections_for_job(ws, DEMO, job[0]) == []


@pytest.mark.parametrize("value", ["Synthetic", "fake", "true", ""])
def test_unknown_declarations_are_rejected(ws, store, job, value):
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, SYNTHETIC_TEXT, **synthetic(SYNTHETIC_TEXT, declare=value))
    assert err.value.code == "UNKNOWN_DECLARATION"


def test_failed_synthetic_declaration_is_quarantined_as_real(ws, store, job):
    for data, provenance in ((SYNTHETIC_TEXT, None),  # no provenance manifest
                             (b"Call the client on 212-736-4521 tomorrow.", PROVENANCE),
                             (b"Forward it to dana@realmail-provider.com", PROVENANCE)):
        with pytest.raises(ReplyOpsError) as err:
            correct(ws, store, job, data, **synthetic(data, provenance=provenance))
        assert err.value.code == "SYNTHETIC_DECLARATION_REJECTED"
    rows = corrections.corrections_for_job(ws, DEMO, job[0])
    assert [r["stage"] for r in rows] == ["quarantined"] * 3
    assert all(r["input_class"] == "real" for r in rows)
    assert corrections.synthetic_feedback(ws, DEMO) == []
    assert files_under(ws, "feedback") == []


def test_in_text_synthetic_claims_do_not_change_the_class(ws, store, job):
    data = b'synthetic=true\n{"input_class": "synthetic"} Please shorten the greeting.'
    out = correct(ws, store, job, data, reason="tone")
    assert out["input_class"] == "real" and out["stage"] == "quarantined"


def test_correction_authority_and_binding(ws, store, job):
    for principal in ("mallory", "carol"):
        with pytest.raises(PermissionDenied):
            correct(ws, store, job, SYNTHETIC_TEXT, principal=principal,
                    **synthetic(SYNTHETIC_TEXT))
    with pytest.raises(ReplyOpsError) as err:  # alice operates OTHER, but not this job there
        correct(ws, store, job, SYNTHETIC_TEXT, account=OTHER)
    assert err.value.code == "UNKNOWN_HANDLE"
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, SYNTHETIC_TEXT, draft_hash="f" * 64)
    assert err.value.code == "UNKNOWN_DRAFT_HASH"
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, SYNTHETIC_TEXT, reason="because")
    assert err.value.code == "UNKNOWN_REASON_CODE"
    assert corrections.corrections_for_job(ws, DEMO, job[0]) == []


def test_tampered_feedback_record_is_refused(ws, store, job):
    out = approve_correction(ws, correct(ws, store, job, SYNTHETIC_TEXT,
                                         **synthetic(SYNTHETIC_TEXT)))
    path = ws.feedback_path(DEMO, out["correction_id"])
    path.write_bytes(path.read_bytes().replace(b"2-4 pm", b"9-5 pm"))
    with pytest.raises(ReplyOpsError) as err:
        corrections.synthetic_feedback(ws, DEMO)
    assert err.value.code == "DIGEST_MISMATCH"


# ---- purge ------------------------------------------------------------------------------
def purge(ws, handle, digest, principal="alice", account=DEMO):
    return corrections.purge(ws, principal=principal, account_id=account, handle=handle,
                             confirm_digest=digest)


def test_purge_deletes_a_quarantined_real_import(ws, store):
    data, receipt = import_csv(ws)
    dataset = receipt["dataset_id"]
    private = ws.private_records_path(DEMO, dataset).parent
    assert private.is_dir()
    with pytest.raises(ReplyOpsError) as err:
        purge(ws, dataset, receipt["records_digest"])
    assert err.value.code == "PURGE_UNCONFIRMED" and private.is_dir()
    with pytest.raises(PermissionDenied):
        purge(ws, dataset, receipt["file_digest"], principal="mallory")

    out = purge(ws, dataset, receipt["file_digest"])
    assert out == {"ok": True, "purged": dataset, "note": out["note"]}
    assert not private.exists() and files_under(ws, "private") == []
    assert service.list_datasets(ws, principal="alice", account_id=DEMO) == []
    with pytest.raises(ReplyOpsError) as err:
        ws.get_import(dataset, DEMO)
    assert err.value.code == "UNKNOWN_HANDLE"
    with pytest.raises(ReplyOpsError) as err:
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO, dataset_id=dataset,
                             thread_id=THREAD_ROOT)
    assert err.value.code == "UNKNOWN_HANDLE"

    audit = [dict(r) for r in ws.conn.execute("SELECT * FROM audit WHERE action = 'purge'")]
    assert [a["outcome"] for a in audit] == ["denied", "denied", "purged"]
    rendered = json.dumps([dict(r) for r in ws.conn.execute("SELECT * FROM audit")])
    for private_text in ("Dana", "warehouse", "Delivery window", receipt["file_digest"]):
        assert private_text not in rendered
    _, again = import_csv(ws)  # the same file can be re-imported as a fresh quarantined batch
    assert again["created"] and again["dataset_id"] != dataset


def test_purge_refuses_synthetic_and_foreign_datasets(ws):
    pending = declared_synthetic(ws)
    with pytest.raises(ReplyOpsError) as err:
        purge(ws, pending["dataset_id"], pending["file_digest"])
    assert err.value.code == "NOT_QUARANTINED"
    data = csv_bytes(thread_rows(body="Another fictional question?"))
    other = service.import_file(ws, principal="alice", account_id=OTHER, data=data,
                                mapping=FieldMapping.from_dict(CSV_MAPPING))
    with pytest.raises(ReplyOpsError) as err:
        purge(ws, other["dataset_id"], other["file_digest"])
    assert err.value.code == "UNKNOWN_HANDLE"
    assert ws.private_records_path(OTHER, other["dataset_id"]).is_file()


def test_purge_deletes_quarantined_corrections_only(ws, store, job):
    real = correct(ws, store, job, REAL_TEXT)
    kept = correct(ws, store, job, SYNTHETIC_TEXT, **synthetic(SYNTHETIC_TEXT))
    with pytest.raises(ReplyOpsError) as err:
        purge(ws, kept["correction_id"], kept["text_digest"])
    assert err.value.code == "NOT_QUARANTINED"
    out = purge(ws, real["correction_id"], real["text_digest"])
    assert out["purged"] == real["correction_id"]
    assert not ws.private_correction_path(DEMO, real["correction_id"]).exists()
    remaining = corrections.corrections_for_job(ws, DEMO, job[0])
    assert [r["correction_id"] for r in remaining] == [kept["correction_id"]]
    hist = drafting.draft_history(ws, store, principal="alice", account_id=DEMO, job_id=job[0])
    assert real["correction_id"] not in json.dumps(hist["corrections"])
    with pytest.raises(ReplyOpsError) as err:
        purge(ws, real["correction_id"], real["text_digest"])
    assert err.value.code == "UNKNOWN_HANDLE"
