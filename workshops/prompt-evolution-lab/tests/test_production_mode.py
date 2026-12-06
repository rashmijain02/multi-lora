# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Two modes (owner decision 2026-12-05): production drafting may use real mail; every learning
path (conversion, replay, feedback, optimization, evaluation) stays synthetic-guarded.

A real import is drafted in production mode with the same point-in-time context, citation
checks, revisions and hash-bound reviews; nothing drafted from real mail, nor its revisions or
corrections, ever reaches ``learning_cases``, ``synthetic_feedback``, the optimizer, the
evaluator or replay.
"""

from __future__ import annotations

import json

import pytest
from conftest import (
    DEMO,
    FUTURE,
    FUTURE_BODY,
    TARGET,
    THREAD_ROOT,
    declared_synthetic,
    import_csv,
    rows_with_future_reply,
)

from replyops import (
    conversion,
    corrections,
    drafter,
    drafting,
    dspy_program,
    pii,
    replay,
)
from replyops.errors import ReplyOpsError
from replyops.records import sha256_bytes


def code_of(fn, *args, **kwargs) -> str:
    with pytest.raises(ReplyOpsError) as err:
        fn(*args, **kwargs)
    return err.value.code


def real_draft(ws, store, lm=None):
    data, receipt = import_csv(ws, rows_with_future_reply())
    drafted = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=receipt["dataset_id"], thread_id=THREAD_ROOT,
                                   message_id=TARGET, lm=lm)
    return data, receipt, drafted


def test_real_mail_drafts_in_production_mode_with_the_same_guards(ws, store):
    lm = dspy_program.FakeReplyLM()
    _, receipt, drafted = real_draft(ws, store, lm)
    assert receipt["input_class"] == "real" and receipt["stage"] == "quarantined"
    assert (drafted["input_class"], drafted["mode"]) == ("real", "production")
    assert drafted["source_type"] == "replyops_real_import" and drafted["status"] == (
        "awaiting_review")
    assert drafted["snapshot_integrity"] == "verified"
    assert "Production mode" in drafted["note"] and "nothing was sent" in drafted["note"]
    stored = store.latest_draft(drafted["job_id"])
    assert stored["writer"]["input_class"] == "real" and stored["writer"]["network"] is False
    assert stored["blocked_actions"] == ["send_email"]
    assert all(e["kind"] == "replyops_real_import" for e in stored["evidence"])
    # point-in-time: the later reply is in the import but never in a prompt
    assert lm.prompts and all(FUTURE_BODY not in p and FUTURE not in p for p in lm.prompts)
    dumped = json.dumps(drafted)
    assert "Dana" not in dumped and "Delivery window" not in dumped  # metadata only
    # revision and a hash-bound review by the account operator alone (no second operator)
    r1 = drafted["draft"]["artifact_hash"]
    revised = drafting.revise_draft(ws, store, principal="alice", account_id=DEMO,
                                    job_id=drafted["job_id"], expected_hash=r1,
                                    body="Edited reply.")
    r2 = revised["draft"]["artifact_hash"]
    assert code_of(drafting.review_draft, ws, store, principal="alice", account_id=DEMO,
                   job_id=drafted["job_id"], presented_hash=r1,
                   decision="approve") == "STALE_REVISION"
    review = drafting.review_draft(ws, store, principal="alice", account_id=DEMO,
                                   job_id=drafted["job_id"], presented_hash=r2,
                                   decision="approve")
    assert review["job"]["approval_valid"] is True


def test_production_drafting_still_refuses_learning_artifacts(ws, store):
    pending = declared_synthetic(ws)  # a declaration awaiting its second operator
    assert code_of(drafting.draft_reply, ws, store, principal="alice", account_id=DEMO,
                   dataset_id=pending["dataset_id"],
                   thread_id=THREAD_ROOT) == "SYNTHETIC_DATA_NOT_READY"
    assert code_of(drafter.draft_thread, ws, store, principal="alice", account_id=DEMO,
                   dataset_id=pending["dataset_id"],
                   thread_id=THREAD_ROOT) == "SYNTHETIC_DATA_NOT_READY"
    assert code_of(drafting.draft_reply, ws, store, principal="alice", account_id=DEMO,
                   dataset_id="imp-unknown", thread_id=THREAD_ROOT) == "UNKNOWN_HANDLE"
    assert store.list_jobs() == []


def test_purging_a_real_import_blanks_its_production_drafts(ws, store):
    data, receipt, drafted = real_draft(ws, store)
    corrections.purge(ws, principal="alice", account_id=DEMO, handle=receipt["dataset_id"],
                      confirm_digest=receipt["file_digest"], store=store)
    job = store.get_job(drafted["job_id"])
    assert job["status"] == "cancelled" and job["error"] == "SOURCE_REVOKED"
    assert all(d["body"] == "" and d["evidence"] == [] for d in store.drafts(job["job_id"]))
    assert code_of(drafting.draft_reply, ws, store, principal="alice", account_id=DEMO,
                   dataset_id=receipt["dataset_id"], thread_id=THREAD_ROOT) == "UNKNOWN_HANDLE"


def test_corrections_of_real_drafts_stay_real(ws, store):
    _, _, drafted = real_draft(ws, store)
    text = b"A synthetic-looking correction for the fictional courier."
    assert code_of(corrections.submit_correction, ws, store, principal="alice",
                   account_id=DEMO, job_id=drafted["job_id"],
                   draft_hash=drafted["draft"]["artifact_hash"], data=text, reason_code="tone",
                   declare="synthetic", confirm_digest=sha256_bytes(text)) == (
        "REAL_DRAFT_CORRECTION")
    out = corrections.submit_correction(ws, store, principal="alice", account_id=DEMO,
                                        job_id=drafted["job_id"],
                                        draft_hash=drafted["draft"]["artifact_hash"],
                                        data=b"Shorter please.", reason_code="tone")
    assert (out["input_class"], out["stage"]) == ("real", "quarantined")
    assert corrections.synthetic_feedback(ws, DEMO) == []


def test_production_lm_setting():
    assert dspy_program.production_lm("fake").lm_id == "fake"
    assert code_of(dspy_program.production_lm, "hosted-model") == "LM_NOT_CONFIGURED"


@pytest.mark.skipif(pii.unavailable_reason() is not None,
                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")
def test_real_drafts_never_reach_any_learning_path(home, config, store, monkeypatch):
    """Learning isolation: drafts, revisions and corrections of real mail are invisible to
    learning_cases, synthetic_feedback, conversion of corrections, the optimizer, the
    evaluator and replay. The learning paths never even open the PersonaDesk ledger."""
    from phase3_fixtures import THREADS
    from phase4_fixtures import grant_learning_consent, learning_data

    from replyops import evaluation, optimizer
    from replyops.registry import Workspace

    grant_learning_consent(config)
    ws = Workspace.open(home, config)
    try:
        data = learning_data(ws)  # converted development + sealed-test data of a real import
        # production use of the very same real import: draft, revise, correct
        source_thread = "<src2@mailbox.replyops.test>"
        drafted = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                       dataset_id=data.source, thread_id=source_thread)
        assert drafted["mode"] == "production"
        r1 = drafted["draft"]["artifact_hash"]
        drafting.revise_draft(ws, store, principal="alice", account_id=DEMO,
                              job_id=drafted["job_id"], expected_hash=r1,
                              body="PRODUCTION-REVISION-MARKER")
        real_cor = corrections.submit_correction(
            ws, store, principal="alice", account_id=DEMO, job_id=drafted["job_id"],
            draft_hash=r1, data=b"PRODUCTION-CORRECTION-MARKER be brief", reason_code="tone")
        converted = conversion.convert_correction(ws, principal="alice", account_id=DEMO,
                                                  correction_id=real_cor["correction_id"])
        corrections.approve_correction(ws, principal="bob", account_id=DEMO,
                                       correction_id=converted["correction_id"],
                                       confirm_digest=converted["text_digest"])
        real_body = store.drafts(drafted["job_id"])[0]["body"]

        # The learning paths never touch the PersonaDesk ledger.
        from hermes_plugin import store as store_module

        def ledger_touched(*args, **kwargs):
            raise AssertionError("a learning path opened the production ledger")

        for name in ("get_job", "drafts", "latest_draft", "list_jobs", "job_reviews"):
            monkeypatch.setattr(store_module.Store, name, ledger_touched)

        cases = conversion.learning_cases(ws, DEMO)
        assert cases and {c["dataset_id"] for c in cases} == {data.dev}
        assert all(c["split"] in ("train", "validation") for c in cases)
        # The converted generic correction of a production draft is still not learning
        # material: its job was not drafted from a learning-eligible synthetic snapshot.
        assert corrections.synthetic_feedback(ws, DEMO) == []
        lms = []

        def factory():
            lm = dspy_program.FakeReplyLM()
            lms.append(lm)
            return lm

        job = optimizer.optimize(ws, principal="alice", account_id=DEMO, lm_factory=factory)
        assert job["status"] == "completed" and job["result"]["synthetic_feedback"] == 0
        report = evaluation.evaluate(ws, principal="bob", account_id=DEMO,
                                     job_id=job["job_id"], dataset_id=data.sealed,
                                     lm_factory=factory)
        assert report["decision"] == "reject"
        assert code_of(replay.replay, ws, principal="alice", account_id=DEMO,
                       dataset_id=data.source) == "REAL_INPUT_QUARANTINED"
        prompts = "\n".join(p for lm in lms for p in lm.prompts)
        assert prompts
        for marker in ("PRODUCTION-REVISION-MARKER", "PRODUCTION-CORRECTION-MARKER",
                       real_body):
            assert marker not in prompts
        for _, subject, body, reply, _ in THREADS:  # one-word subjects are template words
            assert body not in prompts and reply not in prompts
            assert len(subject.split()) < 2 or subject not in prompts
        learning = json.loads(ws.conn.execute(
            "SELECT learning_set FROM optimization_jobs WHERE job_id = ?",
            (job["job_id"],)).fetchone()[0])
        assert {m["snapshot_id"] for m in learning} == {data.dev_snapshot}
    finally:
        ws.close()


def test_purging_a_real_import_deletes_corrections_of_its_drafts(ws, store):
    _, receipt, drafted = real_draft(ws, store)
    out = corrections.submit_correction(ws, store, principal="alice", account_id=DEMO,
                                        job_id=drafted["job_id"],
                                        draft_hash=drafted["draft"]["artifact_hash"],
                                        data=b"Tell them the courier arrives Tuesday.",
                                        reason_code="tone")
    path = ws.private_correction_path(DEMO, out["correction_id"])
    assert path.exists()
    corrections.purge(ws, principal="alice", account_id=DEMO, handle=receipt["dataset_id"],
                      confirm_digest=receipt["file_digest"], store=store)
    assert ws.conn.execute("SELECT 1 FROM corrections WHERE correction_id = ?",
                           (out["correction_id"],)).fetchone() is None
    assert not path.exists()


def test_review_of_a_real_draft_rehashes_the_stored_records(ws, store):
    _, receipt, drafted = real_draft(ws, store)
    path = ws.private_records_path(DEMO, receipt["dataset_id"])
    path.write_bytes(path.read_bytes() + b"\n")
    assert code_of(drafting.review_draft, ws, store, principal="alice", account_id=DEMO,
                   job_id=drafted["job_id"], presented_hash=drafted["draft"]["artifact_hash"],
                   decision="approve") == "SNAPSHOT_INTEGRITY_FAILED"
