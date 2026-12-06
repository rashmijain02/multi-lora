# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 3 point-in-time replay and the end-to-end conversion route:

real import -> quarantine -> split -> convert -> gates -> second-operator approval ->
Phase 2 DSPy draft on the converted snapshot -> replay report, with the raw store unreadable
during drafting and replay, and the hidden reference reply never in any LM prompt.
"""

from __future__ import annotations

import json

import pytest
from conftest import DEMO
from phase3_fixtures import THREADS, approve, real_import, split_and_convert

from replyops import conversion, drafting, dspy_program, pii, replay
from replyops.errors import ReplyOpsError
from replyops.registry import Workspace

pytestmark = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                reason=f"Presidio unavailable: {pii.unavailable_reason()}")


def forbid_raw_store(monkeypatch):
    """Any read of the private (raw/candidate) store fails the test."""
    def boom(*args, **kwargs):
        raise AssertionError("raw store accessed downstream of conversion")

    for name in ("read_private_records", "private_records_path", "private_import_file",
                 "private_correction_path"):
        monkeypatch.setattr(Workspace, name, boom)
    monkeypatch.setattr(conversion, "read_source_records", boom)


@pytest.fixture
def converted(ws):
    dataset = real_import(ws)
    receipt = split_and_convert(ws, dataset)
    return dataset, receipt, approve(ws, receipt)


def snapshot_files(ws, approved):
    directory = ws.snapshot_dir(DEMO, approved["snapshot"]["snapshot_id"])
    cases = [json.loads(x) for x in (directory / "cases.jsonl").read_text(
        encoding="utf-8").splitlines() if x]
    refs = {json.loads(x)["reference_id"]: json.loads(x)["message"] for x in (
        directory / "references.jsonl").read_text(encoding="utf-8").splitlines() if x}
    messages = (directory / "messages.jsonl").read_text(encoding="utf-8")
    return cases, refs, messages


def test_end_to_end_conversion_draft_and_replay(ws, store, converted, monkeypatch):
    dataset, receipt, approved = converted
    assert ws.get_import(dataset, DEMO)["stage"] == "quarantined"  # the source stays put
    cases, refs, messages = snapshot_files(ws, approved)
    for ref in refs.values():  # hidden replies are not part of the drafting snapshot
        assert ref["body_text"] not in messages and ref["message_id"] not in messages

    forbid_raw_store(monkeypatch)
    lms = []

    def factory():
        lm = dspy_program.FakeReplyLM()
        lms.append(lm)
        return lm

    case = cases[0]
    draft = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                 dataset_id=approved["dataset_id"],
                                 thread_id=case["thread_id"],
                                 message_id=case["target_message_id"], lm=factory())
    assert draft["status"] == "awaiting_review"
    assert draft["draft"]["writer"]["input_snapshot_digest"] == approved["snapshot"][
        "snapshot_digest"]

    report = replay.replay(ws, principal="bob", account_id=DEMO,
                           dataset_id=approved["dataset_id"], lm_factory=factory)
    assert report["ok"] and report["leakage_free"] and report["mode"] == "historical_fidelity"
    assert report["counts"]["cases"] == 5 and report["counts"]["families"] == 5
    assert report["splits"] == ["train", "validation"] and not report["sealed_test_exposure"]
    prompts = [p for lm in lms for p in lm.prompts]
    assert prompts
    for ref in refs.values():
        assert all(ref["body_text"] not in p and ref["message_id"] not in p for p in prompts)
    followups = [c for c in cases if c["scenario"]["followup_after"]]
    assert followups
    for c in followups:  # the later message is in the snapshot but never in a prompt
        assert any(r["excluded_after_cutoff"] for r in report["cases"]
                   if r["case_id"] == c["case_id"])
    dumped = json.dumps(report)
    for ref in refs.values():
        assert ref["body_text"] not in dumped
    for _, subject, body, reply, _ in THREADS:
        assert subject not in dumped
        assert body not in dumped and reply not in dumped
    stored = ws.replay_report_path(DEMO, report["replay_id"])
    assert stored.is_file() and "replays" in stored.parts
    row = ws.conn.execute("SELECT * FROM replay_runs").fetchone()
    assert row["report_digest"] == report["report_digest"]


def test_replay_metrics_are_per_case_metadata_only(ws, converted):
    _, _, approved = converted
    report = replay.replay(ws, principal="alice", account_id=DEMO,
                           dataset_id=approved["dataset_id"], split="validation")
    assert [r["split"] for r in report["cases"]] == ["validation"]
    entry = report["cases"][0]
    assert set(entry) == {"case_id", "family", "split", "cutoff", "context_messages",
                          "excluded_after_cutoff", "context_digest", "lm_calls",
                          "reference_digest", "hidden_in_prompt", "metrics"}
    assert entry["lm_calls"] == 2 and entry["hidden_in_prompt"] is False
    assert 0.0 <= entry["metrics"]["reference_token_f1"] <= 1.0


def test_replay_detects_hindsight_leakage(ws, converted, monkeypatch):
    _, _, approved = converted
    from replyops import context as context_module

    original = context_module.build_context

    def leaky(snapshot, thread_id, target_message_id=None):
        ctx = original(snapshot, thread_id, target_message_id)
        later = [m for m in snapshot.thread(thread_id) if m not in ctx.messages]
        return context_module.DraftContext(
            snapshot_id=ctx.snapshot_id, snapshot_digest=ctx.snapshot_digest,
            thread_id=ctx.thread_id, target=ctx.target,
            messages=(*ctx.messages[:-1], *later, ctx.target), excluded_count=0)

    cases, _, _ = snapshot_files(ws, approved)
    assert any(c["scenario"]["followup_after"] for c in cases)
    monkeypatch.setattr(replay, "build_context", leaky)
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="alice", account_id=DEMO,
                      dataset_id=approved["dataset_id"])
    assert err.value.code == "HINDSIGHT_LEAK"


def test_sealed_test_replay_needs_explicit_evaluation_and_is_recorded(ws):
    dataset = real_import(ws)
    split_and_convert(ws, dataset)
    sealed = conversion.convert(ws, principal="bob", account_id=DEMO, import_id=dataset,
                                scope="sealed_test")
    approved = approve(ws, sealed, principal="dave")  # alice ran the development conversion
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=approved["dataset_id"])
    assert err.value.code == "SEALED_TEST_REPLAY_REFUSED"
    report = replay.replay(ws, principal="alice", account_id=DEMO,
                           dataset_id=approved["dataset_id"], sealed_evaluation=True)
    assert report["sealed_test_exposure"] is True and report["splits"] == ["test"]


def test_replay_refuses_family_contamination(ws, converted):
    dataset, receipt, approved = converted
    cases, _, _ = snapshot_files(ws, approved)
    fake = {"cases": [{"family": cases[0]["family"]}]}
    ws.conn.execute(
        "INSERT INTO conversions (conversion_id, account_id, source_import_id, scope,"
        " converter, started_at, status, recipe_digest, manifest_digest, report)"
        " VALUES ('conv-other', ?, ?, 'sealed_test', 'bob', 't', 'candidate', 'r', 'm', ?)",
        (DEMO, dataset, json.dumps(fake)))
    ws.conn.commit()
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=approved["dataset_id"])
    assert err.value.code == "SPLIT_CONTAMINATION"


def test_replay_needs_a_converted_dataset(ws):
    from conftest import approved_dataset

    declared = approved_dataset(ws)
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=declared["dataset_id"])
    assert err.value.code == "REPLAY_CASES_MISSING"


def test_replay_refuses_a_tampered_snapshot(ws, converted):
    _, _, approved = converted
    path = ws.snapshot_dir(DEMO, approved["snapshot"]["snapshot_id"]) / "references.jsonl"
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=approved["dataset_id"])
    assert err.value.code == "SYNTHETIC_DATA_NOT_READY"


def test_replay_refuses_real_and_candidate_datasets(ws):
    dataset = real_import(ws)
    receipt = split_and_convert(ws, dataset)
    for handle, code in ((dataset, "REAL_INPUT_QUARANTINED"),
                         (receipt["output_dataset_id"], "SYNTHETIC_DATA_NOT_READY")):
        with pytest.raises(ReplyOpsError) as err:
            replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=handle)
        assert err.value.code == code


# ---- CLI ---------------------------------------------------------------------------------
def test_cli_phase3_flow(home, config, tmp_path, monkeypatch, capsys):
    from conftest import CSV_MAPPING, csv_bytes
    from phase3_fixtures import conversion_rows

    from replyops.cli import main

    def run(principal, *argv):
        monkeypatch.setattr("replyops.identity._provider", lambda: principal)
        code = main(["--profile", "ro-demo", "--home", str(home), "--state-db",
                     str(tmp_path / "ledger.db"), *argv])
        return code, json.loads(capsys.readouterr().out)

    export = tmp_path / "export.csv"
    export.write_bytes(csv_bytes(conversion_rows()))
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(CSV_MAPPING), encoding="utf-8")
    code, imported = run("alice", "import", str(export), "--mapping", str(mapping))
    assert code == 0 and imported["stage"] == "quarantined"
    dataset = imported["dataset_id"]
    code, split = run("alice", "split", dataset)
    assert code == 0 and split["counts"]["test"] == 1
    code, conv = run("alice", "convert", dataset, "--scope", "development")
    assert code == 0 and conv["status"] == "candidate"
    code, gates = run("bob", "gates", conv["conversion_id"])
    assert code == 0 and gates["budget_ledger"] and "cases" in gates
    code, refused = run("alice", "approve-conversion", conv["conversion_id"],
                        "--confirm-digest", conv["records_digest"])
    assert code == 2 and refused["error"] == "SELF_APPROVAL"
    code, approved = run("bob", "approve-conversion", conv["conversion_id"],
                         "--confirm-digest", conv["records_digest"])
    assert code == 0 and approved["stage"] == "approved"
    code, report = run("alice", "replay", approved["dataset_id"])
    assert code == 0 and report["leakage_free"]
    code, refused = run("alice", "replay", approved["dataset_id"], "--split", "test")
    assert code == 2 and refused["error"] == "INVALID_SPLIT"
    code, status = run("alice", "status", approved["dataset_id"])
    assert code == 0 and status["conversion"]["status"] == "approved"
