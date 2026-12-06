# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Approval separation, quarantine blocking, snapshot integrity, and the fake draft ledger."""

from __future__ import annotations

import json

import pytest
from conftest import (
    DEMO,
    OTHER,
    THREAD_ROOT,
    approved_dataset,
    declared_synthetic,
    import_csv,
)

from replyops import drafter, drafting
from replyops.errors import PermissionDenied, ReplyOpsError
from replyops.service import approve_import


def approve(ws, receipt, principal="bob", digest=None):
    return approve_import(ws, principal=principal, account_id=DEMO,
                          import_id=receipt["dataset_id"],
                          confirm_digest=digest or receipt["records_digest"])


def draft(ws, store, dataset_id, principal="alice", thread=THREAD_ROOT, account=DEMO):
    return drafter.draft_thread(ws, store, principal=principal, account_id=account,
                                dataset_id=dataset_id, thread_id=thread)


def test_self_approval_is_rejected(ws):
    pending = declared_synthetic(ws)
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, pending, principal="alice")
    assert err.value.code == "SELF_APPROVAL"
    assert ws.get_import(pending["dataset_id"], DEMO)["stage"] == "pending_approval"


def test_unauthorized_approver_is_rejected(ws):
    pending = declared_synthetic(ws)
    for principal in ("mallory", "carol"):  # carol operates a different account only
        with pytest.raises(PermissionDenied):
            approve(ws, pending, principal=principal)


def test_approval_must_confirm_the_records_digest(ws):
    pending = declared_synthetic(ws)
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, pending, digest=pending["file_digest"])
    assert err.value.code == "APPROVAL_UNCONFIRMED"


def test_real_import_cannot_be_approved_and_drafts_only_in_production_mode(ws, store):
    # Owner decision 2026-12-05 (two modes): drafting a real import is production mode; the
    # learning paths (approval as synthetic, replay, learning cases) still refuse it.
    from replyops import conversion, replay

    _, receipt = import_csv(ws)
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt)
    assert err.value.code == "REAL_INPUT_QUARANTINED"
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=receipt["dataset_id"])
    assert err.value.code == "REAL_INPUT_QUARANTINED"
    drafted = draft(ws, store, receipt["dataset_id"])
    assert (drafted["input_class"], drafted["mode"]) == ("real", "production")
    assert drafted["source_type"] == "replyops_real_import"
    assert ws.get_import(receipt["dataset_id"], DEMO)["stage"] == "quarantined"
    assert conversion.learning_cases(ws, DEMO) == []


def test_unapproved_synthetic_cannot_be_drafted(ws, store):
    pending = declared_synthetic(ws)
    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, pending["dataset_id"])
    assert err.value.code == "SYNTHETIC_DATA_NOT_READY"
    assert store.list_jobs() == []


def test_tampered_private_records_block_approval(ws):
    pending = declared_synthetic(ws)
    path = ws.private_records_path(DEMO, pending["dataset_id"])
    path.write_bytes(path.read_bytes().replace(b"warehouse", b"warehouses"))
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, pending)
    assert err.value.code == "DIGEST_MISMATCH"


def test_snapshot_changed_after_approval_blocks_drafting(ws, store):
    approved = approved_dataset(ws)
    snapshot = approved["snapshot"]["snapshot_id"]
    path = ws.snapshot_dir(DEMO, snapshot) / "messages.jsonl"
    path.write_bytes(path.read_bytes().replace(b"Any update?", b"Any news?"))
    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"])
    assert err.value.code == "SYNTHETIC_DATA_NOT_READY"


def test_approval_is_one_time(ws):
    approved = approved_dataset(ws)
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, approved)
    assert err.value.code == "ALREADY_APPROVED"


def test_approved_snapshot_lives_outside_the_private_store(ws):
    approved = approved_dataset(ws)
    snapshot_dir = ws.snapshot_dir(DEMO, approved["snapshot"]["snapshot_id"])
    private = ws.private_records_path(DEMO, approved["dataset_id"]).parent
    assert (ws.home / "private") not in snapshot_dir.parents
    assert (ws.home / "synthetic") not in private.parents
    manifest = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["approved_by"] == "bob" and manifest["declared_by"] == "alice"
    assert manifest["grants"] == ["synthetic_drafting"]


def test_fake_draft_end_to_end_through_the_ledger(ws, store):
    approved = approved_dataset(ws)
    assert approved["stage"] == "approved" and approved["blocking_codes"] == []
    receipt = draft(ws, store, approved["dataset_id"])
    assert receipt["ok"] and receipt["created"]
    assert receipt["status"] == "awaiting_review"
    assert receipt["source_type"] == "replyops_snapshot"
    assert receipt["source_digest"] == approved["snapshot"]["snapshot_digest"]
    assert "body" not in json.dumps(receipt) and "Dana" not in json.dumps(receipt)

    job = store.get_job(receipt["job_id"])
    assert job["fixture_id"] is None and job["client_id"] == DEMO
    assert job["profile"] == "ro-demo"
    stored = store.latest_draft(job["job_id"])
    assert stored["writer"] == drafter.WRITER and stored["blocked_actions"] == ["send_email"]
    assert stored["body"].startswith("Hello Dana,")
    assert "not sent" in stored["body"]
    assert stored["evidence"][0]["message_id"] == "<m3@mailbox.replyops.test>"

    again = draft(ws, store, approved["dataset_id"])  # idempotent per snapshot thread
    assert not again["created"] and again["job_id"] == receipt["job_id"]

    # Snapshot jobs are reviewed only through the ReplyOps path (hash-bound, account-bound);
    # PersonaDesk's legacy record_review refuses them.
    with pytest.raises(PermissionError):
        store.record_review(
            job_id=job["job_id"], reviewer="alice", presented_hash=stored["artifact_hash"],
            decision="approve", edited_text=None, reason=None, learning_consent=False)
    review = drafting.review_draft(
        ws, store, principal="alice", account_id=DEMO, job_id=job["job_id"],
        presented_hash=stored["artifact_hash"], decision="approve")
    assert review["job"]["review"]["decision"] == "approve"
    assert store.get_job(job["job_id"])["status"] == "approved"


def test_fake_draft_text_is_deterministic(ws, store, tmp_path):
    from hermes_plugin.store import open_store

    approved = approved_dataset(ws)
    first = store.latest_draft(draft(ws, store, approved["dataset_id"])["job_id"])["body"]
    other = open_store(tmp_path / "other.db")
    second = other.latest_draft(draft(ws, other, approved["dataset_id"])["job_id"])["body"]
    other.conn.close()
    assert first == second


def test_unknown_thread_and_foreign_account_are_refused(ws, store):
    approved = approved_dataset(ws)
    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"], thread="<nope@mailbox.replyops.test>")
    assert err.value.code == "UNKNOWN_THREAD"
    with pytest.raises(ReplyOpsError) as err:  # alice operates OTHER too, but not its data
        draft(ws, store, approved["dataset_id"], account=OTHER)
    assert err.value.code == "UNKNOWN_HANDLE"
    with pytest.raises(PermissionDenied):
        draft(ws, store, approved["dataset_id"], principal="mallory")
