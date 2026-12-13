# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 2 gates: DSPy planner -> writer drafting (fake LM), point-in-time cutoff, immutable
revisions with optimistic concurrency, and hash-bound reviews."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import (
    DEMO,
    FUTURE,
    FUTURE_BODY,
    LAB,
    TARGET,
    THREAD_ROOT,
    approved_dataset,
    import_csv,
    rows_with_future_reply,
)

from replyops import drafting, dspy_program
from replyops.errors import PermissionDenied, ReplyOpsError


@pytest.fixture
def approved(ws):
    return approved_dataset(ws, rows_with_future_reply())


def draft(ws, store, dataset_id, *, principal="alice", message=None, lm=None):
    return drafting.draft_reply(ws, store, principal=principal, account_id=DEMO,
                                dataset_id=dataset_id, thread_id=THREAD_ROOT,
                                message_id=message, lm=lm)


def revise(ws, store, job_id, expected, body, principal="alice", reason=None):
    return drafting.revise_draft(ws, store, principal=principal, account_id=DEMO,
                                 job_id=job_id, expected_hash=expected, body=body,
                                 reason=reason)


def review(ws, store, job_id, presented, decision="approve", principal="bob", reason=None):
    return drafting.review_draft(ws, store, principal=principal, account_id=DEMO,
                                 job_id=job_id, presented_hash=presented, decision=decision,
                                 reason=reason)


# ---- drafting ---------------------------------------------------------------------------
def test_dspy_draft_records_program_lm_snapshot_and_citations(ws, store, approved):
    receipt = draft(ws, store, approved["dataset_id"])
    assert receipt["ok"] and receipt["created"] and receipt["status"] == "awaiting_review"
    stored = store.latest_draft(receipt["job_id"])
    writer = stored["writer"]
    assert writer["backend"] == "replyops-dspy" and writer["lm"] == "fake"
    assert writer["program"] == dspy_program.PROGRAM_ID
    assert writer["program_version"] == dspy_program.PROGRAM_VERSION
    assert writer["network"] is False and writer["input_class"] == "synthetic"
    assert writer["input_snapshot_digest"] == approved["snapshot"]["snapshot_digest"]
    assert writer["cutoff"]["target_message_id"] == TARGET
    assert writer["cutoff"]["excluded_later_messages"] == 1
    cited = [e["message_id"] for e in stored["evidence"]]
    assert cited and set(cited) <= set(writer["cutoff"]["context_message_ids"])
    assert FUTURE not in writer["cutoff"]["context_message_ids"]
    assert stored["blocked_actions"] == ["send_email"]
    assert "fake-LM draft" in stored["body"] and "not sent" in stored["body"]
    assert writer["plan"]["disposition"] == "draft"


def test_future_messages_never_reach_the_program(ws, store, approved):
    lm = dspy_program.FakeReplyLM()
    draft(ws, store, approved["dataset_id"], lm=lm)
    assert len(lm.prompts) == 2  # planner, then writer; no retries
    for prompt in lm.prompts:
        assert FUTURE_BODY not in prompt and "m4@" not in prompt
    assert "Any update?" in lm.prompts[0]  # the target itself is visible

    early = dspy_program.FakeReplyLM()  # target m1: nothing after it is visible
    first = draft(ws, store, approved["dataset_id"], message=THREAD_ROOT, lm=early)
    for prompt in early.prompts:
        for later in ("Checking with the warehouse", "Any update?", FUTURE_BODY):
            assert later not in prompt
    assert store.latest_draft(first["job_id"])["writer"]["cutoff"]["context_message_ids"] == [
        THREAD_ROOT]


def test_same_timestamp_sibling_is_excluded(ws, store):
    rows = rows_with_future_reply()
    rows[3]["Date"] = rows[2]["Date"]  # the reply claims the target's exact timestamp
    approved = approved_dataset(ws, rows)
    lm = dspy_program.FakeReplyLM()
    draft(ws, store, approved["dataset_id"], lm=lm)
    assert all(FUTURE_BODY not in p for p in lm.prompts)


def test_target_must_be_an_incoming_message_of_the_thread(ws, store, approved):
    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"], message=FUTURE)
    assert err.value.code == "TARGET_NOT_INCOMING"
    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"], message="<nope@mailbox.replyops.test>")
    assert err.value.code == "UNKNOWN_MESSAGE"


def test_real_input_drafts_only_in_production_mode(ws, store):
    # Owner decision 2026-12-05 (two modes): a real import is drafted in production mode
    # (still authorized, unsent, hash-bound); the learning paths keep refusing it.
    from replyops import replay

    _, real = import_csv(ws)
    with pytest.raises(PermissionDenied):
        draft(ws, store, real["dataset_id"], principal="mallory")
    assert store.list_jobs() == []
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=real["dataset_id"])
    assert err.value.code == "REAL_INPUT_QUARANTINED"
    receipt = draft(ws, store, real["dataset_id"])
    assert (receipt["input_class"], receipt["mode"]) == ("real", "production")
    writer = store.latest_draft(receipt["job_id"])["writer"]
    assert (writer["input_class"], writer["mode"], writer["network"]) == (
        "real", "production", False)


def _bad_planner(cited):
    def responder(inputs, outputs):
        answer = dspy_program.fake_responder(inputs, outputs)
        if "disposition" in outputs:
            answer["cited_evidence"] = cited
        return answer
    return responder


def test_citation_outside_the_context_blocks_the_draft(ws, store, approved):
    lm = dspy_program.FakeReplyLM(_bad_planner(["ctx-1", "ctx-4"]))  # ctx-4 would be m4
    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"], lm=lm)
    assert err.value.code == "EVIDENCE_OUT_OF_CONTEXT"
    assert len(lm.prompts) == 1  # the writer never ran; nothing repaired or regenerated
    job = store.list_jobs()[0]
    assert job["status"] == "failed" and job["error"] == "EVIDENCE_OUT_OF_CONTEXT"
    assert store.latest_draft(job["job_id"]) is None

    retry = draft(ws, store, approved["dataset_id"])  # an explicit retry with the real fake
    assert retry["job_id"] == job["job_id"] and retry["status"] == "awaiting_review"


def test_writer_may_only_cite_what_the_plan_cited(ws, store, approved):
    def responder(inputs, outputs):
        answer = dspy_program.fake_responder(inputs, outputs)
        if "disposition" in outputs:
            answer["cited_evidence"] = ["ctx-3"]
        else:
            answer["cited_evidence"] = ["ctx-1"]
        return answer

    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"], lm=dspy_program.FakeReplyLM(responder))
    assert err.value.code == "EVIDENCE_OUT_OF_CONTEXT"


def test_invalid_typed_output_is_an_explicit_failure(ws, store, approved):
    def responder(inputs, outputs):
        answer = dspy_program.fake_responder(inputs, outputs)
        if "disposition" in outputs:
            answer["disposition"] = "send_now"
        return answer

    lm = dspy_program.FakeReplyLM(responder)
    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"], lm=lm)
    assert err.value.code == "INVALID_PROGRAM_OUTPUT"
    assert len(lm.prompts) == 1


def test_do_not_reply_writes_no_draft(ws, store, approved):
    def responder(inputs, outputs):
        answer = dspy_program.fake_responder(inputs, outputs)
        if "disposition" in outputs:
            answer["disposition"] = "do_not_reply"
        return answer

    with pytest.raises(ReplyOpsError) as err:
        draft(ws, store, approved["dataset_id"], lm=dspy_program.FakeReplyLM(responder))
    assert err.value.code == "DISPOSITION_DO_NOT_REPLY"


def test_draft_is_deterministic_and_idempotent(ws, store, approved, tmp_path):
    from hermes_plugin.store import open_store

    first = draft(ws, store, approved["dataset_id"])
    again = draft(ws, store, approved["dataset_id"])
    assert not again["created"] and again["job_id"] == first["job_id"]
    other = open_store(tmp_path / "other.db")
    second = draft(ws, other, approved["dataset_id"])
    assert (store.latest_draft(first["job_id"])["body"]
            == other.latest_draft(second["job_id"])["body"])
    other.conn.close()


def test_fake_lm_does_not_cache_and_package_imports_without_dspy(ws, store):
    assert dspy_program.FakeReplyLM().cache is False
    code = ("import sys; import replyops.cli, replyops.hermes, replyops.drafting, "
            "replyops.corrections, replyops.context; "
            "assert 'dspy' not in sys.modules, 'dspy imported eagerly'")
    subprocess.run([sys.executable, "-c", code], check=True, cwd=LAB)


# ---- revisions and reviews ---------------------------------------------------------------
@pytest.fixture
def job(ws, store, approved):
    receipt = draft(ws, store, approved["dataset_id"])
    return receipt["job_id"], receipt["draft"]["artifact_hash"]


def test_every_revision_is_retained(ws, store, job):
    job_id, r1 = job
    original = store.latest_draft(job_id)["body"]
    out = revise(ws, store, job_id, r1, "Hello Dana,\n\nThursday works.\n", reason="tone")
    assert out["draft"]["revision"] == 2 and out["draft"]["artifact_hash"] != r1
    versions = store.drafts(job_id)
    assert [v["revision"] for v in versions] == [1, 2]
    assert versions[0]["body"] == original and versions[0]["artifact_hash"] == r1
    assert versions[1]["writer"]["parent_hash"] == r1
    assert versions[1]["writer"]["input_class"] == "real"
    assert versions[1]["writer"]["learning_eligible"] is False
    assert versions[1]["evidence"] == versions[0]["evidence"]


def test_stale_revision_is_rejected_not_merged(ws, store, job):
    from hermes_plugin.store import open_store

    job_id, r1 = job
    second_session = open_store(Path(store.path))  # another operator's connection, same ledger
    revise(ws, store, job_id, r1, "First operator's edit.")
    with pytest.raises(ReplyOpsError) as err:
        revise(ws, second_session, job_id, r1, "Second operator's conflicting edit.",
               principal="bob")
    assert err.value.code == "STALE_REVISION"
    bodies = [d["body"] for d in store.drafts(job_id)]
    assert len(bodies) == 2 and "Second operator's conflicting edit." not in bodies
    with pytest.raises(ReplyOpsError) as err:
        revise(ws, store, job_id, "0" * 64, "Unknown parent.")
    assert err.value.code == "STALE_REVISION"
    second_session.conn.close()


def test_approval_is_bound_to_the_exact_hash(ws, store, job):
    job_id, r1 = job
    with pytest.raises(ReplyOpsError) as err:
        review(ws, store, job_id, "f" * 64)
    assert err.value.code == "STALE_REVISION"
    assert store.get_job(job_id)["status"] == "awaiting_review"
    out = review(ws, store, job_id, r1)
    assert out["draft_hash"] == r1 and out["job"]["approval_valid"] is True
    assert store.job_reviews(job_id)[0]["draft_hash"] == r1


def test_edit_after_approval_invalidates_it(ws, store, job):
    job_id, r1 = job
    review(ws, store, job_id, r1)
    out = revise(ws, store, job_id, r1, "Edited after approval.")
    r2 = out["draft"]["artifact_hash"]
    assert out["status"] == "awaiting_review" and out["approval_valid"] is False
    assert out["review"] == {"decision": "approve", "draft_hash": r1,
                             "applies_to_latest": False}
    with pytest.raises(ReplyOpsError) as err:  # the old approval cannot be replayed
        review(ws, store, job_id, r1)
    assert err.value.code == "STALE_REVISION"
    assert review(ws, store, job_id, r2)["job"]["approval_valid"] is True


def test_reject_with_optional_reason_then_revise_reopens(ws, store, job):
    job_id, r1 = job
    review(ws, store, job_id, r1, decision="reject")
    assert store.get_job(job_id)["status"] == "rejected"
    out = revise(ws, store, job_id, r1, "Rewritten after rejection.")
    review(ws, store, job_id, out["draft"]["artifact_hash"], decision="reject",
           reason="still too vague")
    assert [r["decision"] for r in store.job_reviews(job_id)] == ["reject", "reject"]
    with pytest.raises(ReplyOpsError) as err:  # a closed decision is not reviewed twice
        review(ws, store, job_id, out["draft"]["artifact_hash"])
    assert err.value.code == "INVALID_STATE"


def test_revisions_and_reviews_are_account_scoped(ws, store, job):
    job_id, r1 = job
    with pytest.raises(PermissionDenied):
        revise(ws, store, job_id, r1, "x", principal="mallory")
    with pytest.raises(ReplyOpsError) as err:
        drafting.revise_draft(ws, store, principal="alice", account_id="ro-other-owner",
                              job_id=job_id, expected_hash=r1, body="x")
    assert err.value.code == "UNKNOWN_HANDLE"
    assert len(store.drafts(job_id)) == 1


def test_legacy_fixture_jobs_cannot_be_revised(store):
    job, _ = store.create_job(source_key="legacy-1", principal="p", client_id="priya",
                              profile="pd-priya", fixture_id="priya-001", task="draft_reply",
                              release_id=None)
    store.transition(job["job_id"], "running")
    saved = store.save_draft(job_id=job["job_id"], client_id="priya", body="b", evidence=[],
                             uncertainties=[], blocked_actions=[], writer={})
    store.transition(job["job_id"], "awaiting_review")
    with pytest.raises(PermissionError):
        store.revise_snapshot_draft(job_id=job["job_id"], client_id="priya",
                                    expected_hash=saved["artifact_hash"], body="c", evidence=[],
                                    uncertainties=[], blocked_actions=[], writer={})
    assert len(store.drafts(job["job_id"])) == 1


def test_history_lists_versions_without_bodies(ws, store, job):
    job_id, r1 = job
    revise(ws, store, job_id, r1, "History body marker.", reason="private reason marker")
    hist = drafting.draft_history(ws, store, principal="alice", account_id=DEMO, job_id=job_id)
    assert [r["revision"] for r in hist["revisions"]] == [1, 2]
    assert hist["revisions"][1]["parent_hash"] == r1
    rendered = json.dumps(hist)
    for private in ("History body marker", "private reason marker", "Any update?"):
        assert private not in rendered
