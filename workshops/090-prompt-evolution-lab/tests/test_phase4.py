# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 4 gates: bounded GEPA job, independent evaluator, DSPy program releases.

Every test runs offline (sockets are blocked by the autouse fixture in conftest). The shipped
fake LM ignores instructions, so with it GEPA keeps the baseline and the evaluator rejects
("no evidence"); ``scripted_lm`` (phase4_fixtures) is an instruction-sensitive fake used only
to drive the release gates.
"""

from __future__ import annotations

import ast
import json
import sqlite3
import sys
from pathlib import Path

import pytest
from conftest import DEMO, LAB
from phase4_fixtures import grant_learning_consent, learning_data, scripted_lm, second_sealed

from replyops import (
    conversion,
    corrections,
    drafting,
    dspy_program,
    evaluation,
    optimizer,
    pii,
    program_release,
    programs,
)
from replyops.errors import ReplyOpsError
from replyops.registry import Workspace

pytestmark = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                reason=f"Presidio unavailable: {pii.unavailable_reason()}")


@pytest.fixture
def lws(home, config):
    grant_learning_consent(config)
    workspace = Workspace.open(home, config)
    yield workspace
    workspace.close()


@pytest.fixture
def data(lws):
    return learning_data(lws)


def run_job(ws, principal="alice", **kwargs):
    return optimizer.optimize(ws, principal=principal, account_id=DEMO, **kwargs)


def codes(fn, *args, **kwargs) -> str:
    with pytest.raises(ReplyOpsError) as err:
        fn(*args, **kwargs)
    return err.value.code


# ---- the optimization job ----------------------------------------------------------------
def test_job_is_durable_bounded_and_changes_only_the_writer(lws, data):
    job = run_job(lws)
    assert job["status"] == "completed" and job["promotable"]
    assert job["seed"] == 17 and job["component"] == "write"
    assert job["optimizer"]["id"] == "dspy.GEPA" and job["optimizer"]["use_merge"] is False
    assert job["budget"] == {"max_metric_calls": 100, "max_reflection_calls": 3,
                             "max_seconds": 900, "reflection_minibatch_size": 3,
                             "max_program_lm_calls": 200}
    usage = job["usage"]
    assert usage["rollouts"] <= 100 and usage["program_lm_calls"] <= 2 * usage["rollouts"]
    assert usage["reflection_calls"] <= 3 and usage["refused"] == 0 and usage["usd"] == 0.0
    # The fake LM ignores instructions: no candidate beats the baseline, nothing changes.
    assert job["result"]["changed"] is False and job["candidate_diff"] == []
    assert job["result"]["proposals"] and job["learning_cases"] == 5
    kinds = {(e["role"], e["kind"]) for e in job["cost_ledger"]}
    assert kinds == {("student", "reservation"), ("reflection", "reservation"),
                     ("student", "usage"), ("reflection", "usage")}
    student = [e for e in job["cost_ledger"] if e["role"] == "student" and e["kind"] == "usage"]
    assert student[0]["calls"] == usage["program_lm_calls"] and student[0]["usd"] == 0.0
    candidate = programs.load_artifact(lws, DEMO, job["candidate_digest"])
    baseline = programs.load_artifact(lws, DEMO, job["base_program_digest"])
    assert candidate["instructions"] == baseline["instructions"]
    assert candidate["learning_component"] == "write"
    assert candidate["lineage"]["snapshot_ids"] == [data.dev_snapshot]
    assert "note" in job and "no quality change" in job["note"]


def test_scripted_candidate_records_an_instruction_diff_without_source_data(lws, data):
    job = run_job(lws, lm_factory=scripted_lm, max_reflection_calls=1)
    assert job["status"] == "completed" and job["result"]["changed"] is True
    added = [line for line in job["candidate_diff"] if line.startswith("+")
             and not line.startswith("+++") and line.strip("+")]
    assert len(added) == 1 and added[0][1:] in {e for _, e in optimizer.EDITS}
    candidate = programs.load_artifact(lws, DEMO, job["candidate_digest"])
    baseline = programs.load_artifact(lws, DEMO, job["base_program_digest"])
    assert candidate["instructions"]["plan"] == baseline["instructions"]["plan"]
    assert candidate["instructions"]["write"] != baseline["instructions"]["write"]
    dumped = json.dumps(job) + json.dumps(candidate)
    for case, ref in _dev_material(lws, data):
        assert ref not in dumped and case["thread_id"] not in dumped


def _dev_material(ws, data):
    directory = ws.snapshot_dir(DEMO, data.dev_snapshot)
    refs = {json.loads(x)["reference_id"]: json.loads(x)["message"]["body_text"] for x in (
        directory / "references.jsonl").read_text(encoding="utf-8").splitlines() if x}
    cases = [json.loads(x) for x in (directory / "cases.jsonl").read_text(
        encoding="utf-8").splitlines() if x]
    return [(c, refs[c["reference_id"]]) for c in cases]


def test_optimizer_cannot_reach_sealed_or_raw_data(lws, data, monkeypatch):
    seen: list[str] = []
    original_load = Workspace.load_snapshot

    def spy_load(self, account_id, snapshot_id):
        seen.append(snapshot_id)
        return original_load(self, account_id, snapshot_id)

    original_extra = conversion.load_snapshot_extra

    def spy_extra(ws, snapshot, name, key):
        seen.append(snapshot.snapshot_id)
        return original_extra(ws, snapshot, name, key)

    def boom(*args, **kwargs):
        raise AssertionError("raw/private store or sealed path reached by the optimizer")

    monkeypatch.setattr(Workspace, "load_snapshot", spy_load)
    monkeypatch.setattr(conversion, "load_snapshot_extra", spy_extra)
    for name in ("read_private_records", "private_records_path", "private_import_file",
                 "private_correction_path"):
        monkeypatch.setattr(Workspace, name, boom)
    monkeypatch.setattr(conversion, "read_source_records", boom)
    monkeypatch.setattr("replyops.drafter.resolve_snapshot", boom)
    job = run_job(lws)
    assert job["status"] == "completed"
    assert seen and set(seen) == {data.dev_snapshot}
    assert data.sealed_snapshot not in seen


def test_optimizer_source_has_no_sealed_or_evaluator_route():
    tree = ast.parse((LAB / "replyops" / "optimizer.py").read_text(encoding="utf-8"))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not imported & {"replay", "evaluation", "drafter", "service"}
    source = (LAB / "replyops" / "optimizer.py").read_text(encoding="utf-8")
    for token in ("allow_sealed", "sealed_exposures", "read_private_records", "private/"):
        assert token not in source


def test_learning_consent_is_required(home, config):
    workspace = Workspace.open(home, config)  # the lab config has no learning consent
    try:
        assert codes(run_job, workspace) == "LEARNING_CONSENT_REQUIRED"
        for fn, kwargs in ((evaluation.evaluate, {"job_id": "opt-x", "dataset_id": "imp-x"}),
                           (program_release.release_candidate,
                            {"job_id": "opt-x", "evaluation_id": "evl-x"}),
                           (program_release.promote, {"release_id": "rel-x"})):
            assert codes(fn, workspace, principal="bob", account_id=DEMO,
                         **kwargs) == "LEARNING_CONSENT_REQUIRED"
        audit = workspace.conn.execute("SELECT code FROM audit WHERE action = 'optimize'"
                                       ).fetchall()
        assert [r["code"] for r in audit] == ["LEARNING_CONSENT_REQUIRED"]
    finally:
        workspace.close()


def test_insufficient_learning_data_and_network_lms_are_refused(lws, data, monkeypatch):
    class Networked:
        lm_id, network = "hosted", True
    assert codes(run_job, lws, lm_factory=Networked) == "NETWORK_LM_REFUSED"
    monkeypatch.setattr(conversion, "learning_examples", lambda ws, account_id: [])
    assert codes(run_job, lws) == "INSUFFICIENT_LEARNING_DATA"
    assert lws.conn.execute("SELECT COUNT(*) FROM optimization_jobs").fetchone()[0] == 0


def test_budget_caps_bound_rollouts_and_reflection(lws, data):
    job = run_job(lws, max_metric_calls=5, max_reflection_calls=1)
    assert job["status"] == "completed" and job["result"]["stop_reason"] == "metric_budget"
    assert job["usage"]["rollouts"] <= 5 and job["usage"]["program_lm_calls"] <= 10
    assert job["usage"]["reflection_calls"] == 0
    job = run_job(lws, max_reflection_calls=1)
    assert job["usage"]["reflection_calls"] == 1
    assert job["result"]["stop_reason"] == "reflection_budget"
    with pytest.raises(ReplyOpsError) as err:
        run_job(lws, max_metric_calls=100000)
    assert err.value.code == "BUDGET_INVALID"


def test_hard_gate_refuses_rollouts_beyond_the_cap(lws, data, monkeypatch):
    monkeypatch.setattr(optimizer.Meter, "stopper",
                        lambda self, n: (lambda state: False))  # a stopper that never stops
    job = run_job(lws, max_metric_calls=3)
    assert job["status"] == "incomplete" and job["code"] == "BUDGET_EXHAUSTED"
    assert job["usage"]["rollouts"] == 3 and job["usage"]["refused"] > 0
    assert job["usage"]["program_lm_calls"] <= 6 and not job["promotable"]
    assert job["candidate_digest"] is None


def test_deadline_marks_the_job_incomplete(lws, data, monkeypatch):
    clock = iter(range(0, 10**9, 1000))
    monkeypatch.setattr(optimizer.time, "monotonic", lambda: next(clock))
    job = run_job(lws, max_seconds=1)
    assert job["status"] == "incomplete" and job["code"] == "DEADLINE_EXCEEDED"
    assert not job["promotable"]


def test_one_learning_component_at_a_time(lws, data, monkeypatch):
    meter = optimizer.Meter(optimizer.resolve_budget(), 10**12)
    proposer = optimizer.FakeReflection(17, meter, set())
    with pytest.raises(ReplyOpsError) as err:
        proposer({"plan": "p", "write": "w"}, {}, ["plan"])
    assert err.value.code == "ONE_COMPONENT_VIOLATION"

    def plan_changed(*args, **kwargs):
        instructions = dict(dspy_program.baseline_instructions())
        instructions["plan"] += "\n\nAlso change the planner."
        return instructions, {}

    monkeypatch.setattr(optimizer, "_run_gepa", plan_changed)
    job = run_job(lws)
    assert job["status"] == "failed" and job["code"] == "ONE_COMPONENT_VIOLATION"
    assert job["candidate_digest"] is None and not job["promotable"]


def test_failed_aborted_and_crashed_jobs_are_never_promotable(lws, data, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(optimizer, "_run_gepa", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_job(lws)
    aborted = lws.conn.execute("SELECT * FROM optimization_jobs").fetchone()
    assert aborted["status"] == "aborted" and aborted["candidate_digest"] is None
    monkeypatch.undo()
    grant = lws  # a "crashed" process: a running row nobody in this process owns
    lws.conn.execute(
        "INSERT INTO optimization_jobs (job_id, account_id, operator, started_at, deadline_at,"
        " status, seed, component, budget, optimizer, learning_set_digest, learning_set,"
        " base_program_digest, candidate_digest) VALUES ('opt-crashed', ?, 'alice',"
        " '2026-01-01T00:00:00+00:00', '2026-01-01T00:15:00+00:00', 'running', 17, 'write',"
        " '{}', '{}', 'd', '[]', 'b', 'c')", (DEMO,))
    lws.conn.commit()
    status = optimizer.opt_status(grant, principal="bob", account_id=DEMO, job_id="opt-crashed")
    assert status["status"] == "aborted" and status["code"] == "CRASHED_OR_TIMED_OUT"
    assert not status["promotable"]
    for job_id in ("opt-crashed", aborted["job_id"]):
        assert codes(evaluation.evaluate, lws, principal="bob", account_id=DEMO, job_id=job_id,
                     dataset_id=data.sealed) == "JOB_NOT_PROMOTABLE"
        assert codes(program_release.release_candidate, lws, principal="bob", account_id=DEMO,
                     job_id=job_id, evaluation_id="evl-x") == "JOB_NOT_PROMOTABLE"


def test_a_running_job_blocks_a_second_one(lws, data):
    lws.conn.execute(
        "INSERT INTO optimization_jobs (job_id, account_id, operator, started_at, deadline_at,"
        " status, seed, component, budget, optimizer, learning_set_digest, learning_set,"
        " base_program_digest) VALUES ('opt-live', ?, 'alice', '2026-01-01T00:00:00+00:00',"
        " '2999-01-01T00:00:00+00:00', 'running', 17, 'write', '{}', '{}', 'd', '[]', 'b')",
        (DEMO,))
    lws.conn.commit()
    assert codes(run_job, lws) == "OPTIMIZATION_RUNNING"


def test_synthetic_feedback_is_the_only_feedback_route(lws, data, monkeypatch):
    calls = []
    original = corrections.synthetic_feedback

    def spy(ws, account_id):
        calls.append(account_id)
        return [{"reason_code": "tone"}, *original(ws, account_id)]

    monkeypatch.setattr(corrections, "synthetic_feedback", spy)
    job = run_job(lws, max_reflection_calls=1)
    assert calls == [DEMO] and job["result"]["synthetic_feedback"] == 1
    assert job["result"]["feedback_themes"] == ["STYLE"]


# ---- independent evaluation --------------------------------------------------------------
def test_fake_lm_evaluation_rejects_with_no_evidence(lws, data):
    job = run_job(lws)
    assert codes(evaluation.evaluate, lws, principal="alice", account_id=DEMO,
                 job_id=job["job_id"], dataset_id=data.sealed) == "EVALUATOR_NOT_INDEPENDENT"
    assert codes(evaluation.evaluate, lws, principal="bob", account_id=DEMO,
                 job_id=job["job_id"], dataset_id=data.dev) == "NOT_SEALED_TEST"
    report = evaluation.evaluate(lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
                                 dataset_id=data.sealed)
    assert report["decision"] == "reject" and report["passed"] is False
    assert report["gain"] == 0.0 and report["ci95"] == [0.0, 0.0]
    assert set(report["reasons"]) == {"NO_GAIN", "CI_LOWER_BOUND_NOT_ABOVE_ZERO"}
    assert report["counts"]["cases"] == report["counts"]["attempted"] == len(report["cases"])
    assert report["counts"]["ties"] == len(report["cases"]) >= 1
    assert report["evaluator"] == "bob" and report["optimizer_operator"] == "alice"
    assert report["scorer"] == "replyops.rubric/1" and report["holdout_fresh"] is True
    assert report["resamples"] == 10000 and report["bootstrap_seed"] == 17
    exposure = lws.conn.execute("SELECT * FROM sealed_exposures WHERE exposure_id = ?",
                                (report["exposure_id"],)).fetchone()
    assert exposure["status"] == "completed" and exposure["purpose"] == "evaluation"
    assert exposure["evaluation_id"] == report["evaluation_id"]
    stored = lws.evaluation_report_path(DEMO, report["evaluation_id"]).read_bytes()
    row = evaluation.evaluation_row(lws, DEMO, report["evaluation_id"])
    assert row["report_digest"] == report["report_digest"]
    sealed_dir = lws.snapshot_dir(DEMO, data.sealed_snapshot)
    for line in (sealed_dir / "references.jsonl").read_text(encoding="utf-8").splitlines():
        assert json.loads(line)["message"]["body_text"].encode() not in stored
    again = evaluation.evaluate(lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
                                dataset_id=data.sealed)
    assert again["holdout_fresh"] is False and "HOLDOUT_NOT_FRESH" in again["reasons"]


def test_exposure_is_recorded_before_any_sealed_lm_call(lws, data, home):
    job = run_job(lws)
    observed = []

    def responder(inputs, outputs):
        with sqlite3.connect(home / "registry.db") as conn:
            observed.append(conn.execute(
                "SELECT status, purpose FROM sealed_exposures WHERE purpose = 'evaluation'"
            ).fetchall())
        return dspy_program.fake_responder(inputs, outputs)

    evaluation.evaluate(lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
                        dataset_id=data.sealed,
                        lm_factory=lambda: dspy_program.FakeReplyLM(responder))
    assert observed and observed[0] == [("started", "evaluation")]


def test_evaluator_never_imports_the_optimizer(lws, data, monkeypatch):
    tree = ast.parse((LAB / "replyops" / "evaluation.py").read_text(encoding="utf-8"))
    modules = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert "optimizer" not in modules
    job = run_job(lws)
    monkeypatch.setitem(sys.modules, "replyops.optimizer", None)  # any import now fails
    report = evaluation.evaluate(lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
                                 dataset_id=data.sealed)
    assert report["decision"] == "reject"


def test_decision_rule_retains_only_a_clear_paired_gain():
    gain = evaluation.decide([0.2, 0.25, 0.1, 0.3, 0.15], holdout_fresh=True, new_critical=0,
                             frozen_scorer=True)
    assert gain["decision"] == "retain" and gain["ci95"][0] > 0 and gain["reasons"] == []
    mixed = evaluation.decide([0.4, -0.3, 0.2, -0.2, 0.05], holdout_fresh=True,
                              new_critical=0, frozen_scorer=True)
    assert mixed["decision"] == "reject" and mixed["gain"] > 0
    assert mixed["reasons"] == ["CI_LOWER_BOUND_NOT_ABOVE_ZERO"]
    none = evaluation.decide([0.0, 0.0], holdout_fresh=True, new_critical=0, frozen_scorer=True)
    assert none["decision"] == "reject" and "NO_GAIN" in none["reasons"]
    for kwargs, reason in (({"holdout_fresh": False}, "HOLDOUT_NOT_FRESH"),
                           ({"new_critical": 1}, "NEW_CRITICAL_FAILURE"),
                           ({"frozen_scorer": False}, "SCORER_NOT_FROZEN")):
        merged = {"holdout_fresh": True, "new_critical": 0, "frozen_scorer": True, **kwargs}
        result = evaluation.decide([0.2, 0.25, 0.1, 0.3], **merged)
        assert result["decision"] == "reject" and result["reasons"] == [reason]
    assert evaluation.paired_bootstrap([0.1, 0.2], seed=1) == evaluation.paired_bootstrap(
        [0.1, 0.2], seed=1)


def test_scripted_scorers_drive_the_gain_but_cannot_retain(lws, data):
    job = run_job(lws)
    from replyops import metric

    def gaining(arm, **kwargs):
        base = metric.score_draft(**kwargs)
        return metric.Score(min(1.0, base.score + (0.2 if arm == "candidate" else 0.0)),
                            base.dimensions, [], "")

    report = evaluation.evaluate(lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
                                 dataset_id=data.sealed, scorer=gaining)
    assert report["gain"] > 0 and report["ci95"][0] > 0
    assert report["reasons"] == ["HOLDOUT_NOT_FRESH", "SCORER_NOT_FROZEN"] or report[
        "reasons"] == ["SCORER_NOT_FROZEN"]
    assert report["decision"] == "reject" and report["scorer"] == "custom"


# ---- releases ----------------------------------------------------------------------------
def _retained(ws, data, sealed, *, reflections=1):
    job = run_job(ws, lm_factory=scripted_lm, max_reflection_calls=reflections)
    assert job["status"] == "completed" and job["result"]["changed"], job["result"]
    report = evaluation.evaluate(ws, principal="bob", account_id=DEMO, job_id=job["job_id"],
                                 dataset_id=sealed, lm_factory=scripted_lm)
    assert report["decision"] == "retain", report["reasons"]
    return job, report


def test_release_promotion_rollback_and_the_drafter(lws, data, store):
    job, report = _retained(lws, data, data.sealed)
    candidate = program_release.release_candidate(
        lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
        evaluation_id=report["evaluation_id"])
    release = candidate["release_id"]
    assert candidate["created_by"] == "alice"  # the job's operator, not the caller
    assert candidate["component"]["program_digest"] == job["candidate_digest"]
    assert candidate["evaluation_passed"] is True and candidate["integrity"] == "verified"
    assert codes(program_release.promote, lws, principal="alice", account_id=DEMO,
                 release_id=release) == "CREATOR_CANNOT_APPROVE"
    assert program_release.promote(lws, principal="bob", account_id=DEMO,
                                   release_id=release)["active_release"] == release

    case = _dev_material(lws, data)[0][0]
    drafted = drafting.draft_reply(lws, store, principal="alice", account_id=DEMO,
                                   dataset_id=data.dev, thread_id=case["thread_id"],
                                   message_id=case["target_message_id"])
    writer = drafted["draft"]["writer"]
    assert writer["program_release"] == release and drafted["release_id"] == release
    assert writer["program_digest"] == job["candidate_digest"]

    # A second job builds on the active release and needs its own fresh holdout.
    job2, report2 = _retained(lws, data, second_sealed(lws))
    assert job2["base_release_id"] == release
    second = program_release.release_candidate(
        lws, principal="dave", account_id=DEMO, job_id=job2["job_id"],
        evaluation_id=report2["evaluation_id"])["release_id"]
    program_release.promote(lws, principal="dave", account_id=DEMO, release_id=second)
    back = program_release.rollback(lws, principal="bob", account_id=DEMO)
    assert back["active_release"] == release  # the previous program again
    assert codes(program_release.rollback, lws, principal="bob",
                 account_id=DEMO) == "RELEASE_REFUSED"  # never re-activates the rolled back one
    listing = program_release.list_program_releases(lws, principal="bob", account_id=DEMO)
    assert listing["active_release"] == release
    assert [a["action"] for a in listing["audit"]] == ["promote", "promote", "rollback"]
    redraft = drafting.draft_reply(lws, store, principal="alice", account_id=DEMO,
                                   dataset_id=data.dev, thread_id=case["thread_id"],
                                   message_id=case["target_message_id"])
    assert redraft["job_id"] == drafted["job_id"]  # same program -> same job

    revoked = program_release.revoke_release(lws, principal="bob", account_id=DEMO,
                                             release_id=release)
    assert revoked["active_release"] is None  # back to the shipped baseline
    base = drafting.draft_reply(lws, store, principal="alice", account_id=DEMO,
                                dataset_id=data.dev, thread_id=case["thread_id"],
                                message_id=case["target_message_id"])
    assert base["draft"]["writer"]["program_release"] is None and base["release_id"] is None
    assert codes(program_release.promote, lws, principal="bob", account_id=DEMO,
                 release_id=release) == "RELEASE_REFUSED"


def test_promotion_needs_a_retained_untampered_evaluation(lws, data):
    job = run_job(lws)
    report = evaluation.evaluate(lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
                                 dataset_id=data.sealed)
    rejected = program_release.release_candidate(
        lws, principal="alice", account_id=DEMO, job_id=job["job_id"],
        evaluation_id=report["evaluation_id"])
    assert rejected["evaluation_passed"] is False
    assert codes(program_release.promote, lws, principal="bob", account_id=DEMO,
                 release_id=rejected["release_id"]) == "EVALUATION_NOT_PASSED"


def test_tampered_evaluation_or_artifact_blocks_promotion(lws, data):
    job, report = _retained(lws, data, data.sealed)
    release = program_release.release_candidate(
        lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
        evaluation_id=report["evaluation_id"])["release_id"]
    path = lws.evaluation_report_path(DEMO, report["evaluation_id"])
    original = path.read_bytes()
    path.write_bytes(original.replace(b'"evaluator":"bob"', b'"evaluator":"eve"'))
    assert codes(program_release.promote, lws, principal="bob", account_id=DEMO,
                 release_id=release) == "EVALUATION_REPORT_CHANGED"
    path.write_bytes(original)
    artifact = lws.program_path(DEMO, job["candidate_digest"])
    artifact.write_bytes(artifact.read_bytes() + b" ")
    assert codes(program_release.promote, lws, principal="bob", account_id=DEMO,
                 release_id=release) == "RELEASE_REFUSED"


def test_suspended_or_tampered_active_release_stops_drafting(lws, data, store):
    job, report = _retained(lws, data, data.sealed)
    release = program_release.release_candidate(
        lws, principal="bob", account_id=DEMO, job_id=job["job_id"],
        evaluation_id=report["evaluation_id"])["release_id"]
    program_release.promote(lws, principal="bob", account_id=DEMO, release_id=release)
    case = _dev_material(lws, data)[0][0]
    artifact = lws.program_path(DEMO, job["candidate_digest"])
    original = artifact.read_bytes()
    artifact.write_bytes(original + b" ")
    assert codes(drafting.draft_reply, lws, store, principal="alice", account_id=DEMO,
                 dataset_id=data.dev, thread_id=case["thread_id"],
                 message_id=case["target_message_id"]) == "RELEASE_INTEGRITY_FAILED"
    artifact.write_bytes(original)
    lws.conn.execute("INSERT INTO revoked_snapshots (snapshot_id, account_id, revoked_at)"
                     " VALUES (?, ?, 't')", (data.dev_snapshot, DEMO))
    lws.conn.commit()
    assert codes(programs.active_program, lws, DEMO) == "RELEASE_SUSPENDED"


# ---- CLI ---------------------------------------------------------------------------------
def test_cli_phase4_flow(home, config, tmp_path, monkeypatch, capsys):
    from replyops.cli import main

    grant_learning_consent(config)
    workspace = Workspace.open(home, config)
    try:
        prepared = learning_data(workspace)
    finally:
        workspace.close()

    def run(principal, *argv):
        monkeypatch.setattr("replyops.identity._provider", lambda: principal)
        code = main(["--profile", "ro-demo", "--home", str(home), "--state-db",
                     str(tmp_path / "ledger.db"), *argv])
        return code, json.loads(capsys.readouterr().out)

    code, job = run("alice", "optimize", "--max-reflection-calls", "1")
    assert code == 0 and job["status"] == "completed"
    code, status = run("bob", "opt-status", job["job_id"])
    assert code == 0 and status["candidate_digest"] == job["candidate_digest"]
    code, refused = run("alice", "evaluate", job["job_id"], "--dataset", prepared.sealed)
    assert code == 2 and refused["error"] == "EVALUATOR_NOT_INDEPENDENT"
    code, report = run("bob", "evaluate", job["job_id"], "--dataset", prepared.sealed)
    assert code == 0 and report["decision"] == "reject"
    code, candidate = run("bob", "release-candidate", job["job_id"], "--evaluation",
                          report["evaluation_id"])
    assert code == 0 and candidate["created_by"] == "alice"
    code, refused = run("bob", "promote", candidate["release_id"])
    assert code == 2 and refused["error"] == "EVALUATION_NOT_PASSED"
    code, listing = run("bob", "releases")
    assert code == 0 and listing["baseline_active"] is True
    code, refused = run("bob", "rollback")
    assert code == 2 and refused["error"] == "RELEASE_REFUSED"


def test_hermes_lab_config_has_no_learning_consent_by_default():
    accounts = json.loads(Path(LAB / "config" / "accounts.json").read_text(encoding="utf-8"))
    assert all(not a.get("learning_consent") for a in accounts["accounts"].values())
