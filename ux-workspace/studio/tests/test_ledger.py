"""Run ledger: every data-model Run field constraint and the state machine (T-A02, T-A10)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import ledger as L
import pytest
import studio_testlib  # noqa: F401  (puts the control modules on sys.path)

POLICY_REFS = [{"id": "policy:support-escalation", "version": 1, "hash": "sha256:" + "b" * 64}]


@pytest.fixture
def led(tmp_path: Path) -> L.Ledger:
    return L.Ledger.open(tmp_path / "state" / "ledger.db")


def _new(led: L.Ledger, key: str = "key-00000001", **changes) -> dict:
    values = {"idempotency_key": key, "request_hash": "0" * 64, "exercise_id": "priya-review",
              "subject_revision": "sha256:" + "a" * 64, "generation": 1, "release_id": "rel-1",
              "persona": "pd-priya", "mode": "rehearsal", "controller": "fake-hermes",
              "writer": "template"}
    values.update(changes)
    return led.create_run(**values)


def _seal(led: L.Ledger, run_id: str, job_id: str = "job-0123456789ab") -> dict:
    return led.seal(run_id, draft_id=f"{job_id}-r1", draft_revision=1,
                    artifact_hash="sha256:" + "c" * 64, fixture_hash="sha256:" + "d" * 64,
                    policy_refs=POLICY_REFS)


def test_fresh_ledger_is_empty(led: L.Ledger) -> None:
    assert led.count_runs() == 0
    assert led.list_runs(50) == []


def test_create_sets_accepted_with_generated_ids(led: L.Ledger) -> None:
    run = _new(led)
    assert L.RUN_ID_RE.match(run["run_id"])
    assert run["status"] == "accepted"
    assert run["accepted_at"] and not run["queued_at"] and not run["running_at"]
    assert not run["finished_at"]
    assert run["attempts"] == 1 and run["generation"] == 1
    assert run["job_id"] is None and run["error_code"] is None


@pytest.mark.parametrize("key", ["short", "x" * 65, "has space1", "under_score1", "", "ключ-12345"])
def test_idempotency_key_format(led: L.Ledger, key: str) -> None:
    with pytest.raises(ValueError):
        _new(led, key=key)


def test_idempotency_key_unique(led: L.Ledger) -> None:
    _new(led)
    with pytest.raises(L.DuplicateKey):
        _new(led)


@pytest.mark.parametrize("field,value", [
    ("mode", "live"), ("generation", 0), ("controller", ""), ("writer", ""),
    ("request_hash", "not-a-hash"), ("exercise_id", "Bad Id"),
])
def test_field_constraints(led: L.Ledger, field: str, value) -> None:
    with pytest.raises(ValueError):
        _new(led, **{field: value})


def test_sql_constraints_hold_even_without_python_checks(led: L.Ledger) -> None:
    run = _new(led)
    conn = led.conn
    bad_updates = [
        "UPDATE runs SET run_id = 'run-XYZ' WHERE run_id = ?",
        "UPDATE runs SET mode = 'live' WHERE run_id = ?",
        "UPDATE runs SET status = 'sent' WHERE run_id = ?",
        "UPDATE runs SET attempts = 2 WHERE run_id = ?",
        "UPDATE runs SET generation = 0 WHERE run_id = ?",
        "UPDATE runs SET idempotency_key = 'bad key!' WHERE run_id = ?",
        "UPDATE runs SET job_id = 'job-short' WHERE run_id = ?",
        # sealed fields only with awaiting_review
        "UPDATE runs SET artifact_hash = 'sha256:x' WHERE run_id = ?",
        # error code only with failed/interrupted
        "UPDATE runs SET error_code = 'runner_error' WHERE run_id = ?",
        # timestamps are written once
        "UPDATE runs SET accepted_at = '2000-01-01T00:00:00+00:00' WHERE run_id = ?",
    ]
    for sql in bad_updates:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, (run["run_id"],))
        conn.rollback()


def test_happy_path_transitions_and_timestamps(led: L.Ledger) -> None:
    run = _new(led)
    rid = run["run_id"]
    queued = led.mark_queued(rid, "job-0123456789ab")
    assert queued["status"] == "queued" and queued["queued_at"] and queued["job_id"]
    running = led.mark_running(rid)
    assert running["status"] == "running" and running["running_at"]
    sealed = _seal(led, rid)
    assert sealed["status"] == "awaiting_review" and sealed["finished_at"]
    assert sealed["draft_id"] == "job-0123456789ab-r1"
    assert json.loads(sealed["policy_refs"]) == POLICY_REFS
    assert sealed["accepted_at"] == run["accepted_at"]
    assert sealed["queued_at"] == queued["queued_at"]


def test_job_id_unique(led: L.Ledger) -> None:
    a = _new(led, key="key-aaaaaaaa")
    b = _new(led, key="key-bbbbbbbb")
    led.mark_queued(a["run_id"], "job-0123456789ab")
    with pytest.raises(L.LedgerError):
        led.mark_queued(b["run_id"], "job-0123456789ab")


@pytest.mark.parametrize("job_id", ["job-123", "JOB-0123456789ab", "job-0123456789aZ", None])
def test_job_id_format(led: L.Ledger, job_id) -> None:
    run = _new(led)
    with pytest.raises(ValueError):
        led.mark_queued(run["run_id"], job_id)


def test_invalid_transitions_rejected(led: L.Ledger) -> None:
    run = _new(led)
    rid = run["run_id"]
    with pytest.raises(L.InvalidTransition):
        led.mark_running(rid)  # accepted -> running skips queued
    with pytest.raises(L.InvalidTransition):
        _seal(led, rid)  # accepted -> awaiting_review
    led.mark_queued(rid, "job-0123456789ab")
    with pytest.raises(L.InvalidTransition):
        _seal(led, rid)  # queued -> awaiting_review skips running
    led.mark_running(rid)
    led.fail(rid, "worker_failed")
    for action in (lambda: led.mark_running(rid), lambda: _seal(led, rid),
                   lambda: led.interrupt(rid), lambda: led.fail(rid, "runner_error")):
        with pytest.raises(L.InvalidTransition):
            action()


def test_terminal_states_are_final_at_sql_level(led: L.Ledger) -> None:
    run = _new(led)
    led.fail(run["run_id"], "setup_failed")
    with pytest.raises(sqlite3.IntegrityError):
        led.conn.execute("UPDATE runs SET status = 'queued', error_code = NULL WHERE run_id = ?",
                         (run["run_id"],))
    led.conn.rollback()


def test_error_code_is_sanitized_enum(led: L.Ledger) -> None:
    run = _new(led)
    with pytest.raises(ValueError):
        led.fail(run["run_id"], "Traceback: secret stuff")
    failed = led.fail(run["run_id"], "worker_failed")
    assert failed["status"] == "failed" and failed["finished_at"]
    assert failed["error_code"] == "worker_failed"


def test_seal_requires_every_field(led: L.Ledger) -> None:
    run = _new(led)
    led.mark_queued(run["run_id"], "job-0123456789ab")
    led.mark_running(run["run_id"])
    with pytest.raises(ValueError):
        led.seal(run["run_id"], draft_id="", draft_revision=1, artifact_hash="sha256:" + "c" * 64,
                 fixture_hash="sha256:" + "d" * 64, policy_refs=POLICY_REFS)
    with pytest.raises(ValueError):
        led.seal(run["run_id"], draft_id="job-0123456789ab-r1", draft_revision=1,
                 artifact_hash="sha256:" + "c" * 64, fixture_hash="sha256:" + "d" * 64,
                 policy_refs=[])


def test_sweep_marks_nonterminal_interrupted(led: L.Ledger) -> None:
    accepted = _new(led, key="key-aaaaaaaa")
    queued = _new(led, key="key-bbbbbbbb")
    led.mark_queued(queued["run_id"], "job-aaaaaaaaaaaa")
    running = _new(led, key="key-cccccccc")
    led.mark_queued(running["run_id"], "job-bbbbbbbbbbbb")
    led.mark_running(running["run_id"])
    done = _new(led, key="key-dddddddd")
    led.mark_queued(done["run_id"], "job-cccccccccccc")
    led.mark_running(done["run_id"])
    _seal(led, done["run_id"], "job-cccccccccccc")

    swept = led.sweep_nonterminal()
    assert {r["run_id"] for r in swept} == {accepted["run_id"], queued["run_id"],
                                            running["run_id"]}
    for r in swept:
        row = led.get_run(r["run_id"])
        assert row["status"] == "interrupted"
        assert row["error_code"] == "interrupted_by_restart"
        assert row["finished_at"]
    assert led.get_run(done["run_id"])["status"] == "awaiting_review"
    assert led.sweep_nonterminal() == []


def test_list_runs_newest_first_and_limit(led: L.Ledger) -> None:
    ids = [_new(led, key=f"key-{i:08d}")["run_id"] for i in range(5)]
    for rid in ids:
        led.fail(rid, "runner_error")
    listed = [r["run_id"] for r in led.list_runs(3)]
    assert listed == list(reversed(ids))[:3]
    with pytest.raises(ValueError):
        led.list_runs(51)
    with pytest.raises(ValueError):
        led.list_runs(0)


def test_generation_starts_at_one(led: L.Ledger) -> None:
    assert led.generation("priya-review") == 1
    assert led.generation("priya-review") == 1


def test_stored_response_round_trip(led: L.Ledger) -> None:
    run = _new(led)
    led.store_response(run["run_id"], 202, {"run_id": run["run_id"], "status": "queued"})
    assert led.stored_response(run["run_id"]) == (202, {"run_id": run["run_id"],
                                                        "status": "queued"})


def test_request_hash_is_canonical() -> None:
    a = L.request_hash({"mode": "rehearsal", "exercise_id": "priya-review", "subject_revision": "x"})
    b = L.request_hash({"exercise_id": "priya-review", "subject_revision": "x", "mode": "rehearsal"})
    assert a == b and len(a) == 64
    assert a != L.request_hash({"exercise_id": "priya-review", "subject_revision": "y",
                                "mode": "rehearsal"})
