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


# ---- slice B: project binding, attempts, stop, reset, exports, migration (T-B08) -------------

PRJ = "prj-0123456789ab"
SHA = "a" * 40


def _fail_running(led: L.Ledger, run_id: str, job_id: str, code: str = "worker_failed") -> dict:
    led.mark_queued(run_id, job_id)
    led.mark_running(run_id)
    return led.fail(run_id, code)


def test_project_binding_is_a_pair_with_formats(led: L.Ledger) -> None:
    run = _new(led, project_id=PRJ, project_revision=SHA)
    assert (run["project_id"], run["project_revision"]) == (PRJ, SHA)
    unbound = _new(led, key="key-unbound1")
    assert unbound["project_id"] is None and unbound["project_revision"] is None
    for i, bad in enumerate([{"project_id": PRJ}, {"project_revision": SHA},
                             {"project_id": "prj-xyz", "project_revision": SHA},
                             {"project_id": PRJ, "project_revision": "A" * 40},
                             {"project_id": PRJ, "project_revision": "a" * 39}]):
        with pytest.raises(ValueError):
            _new(led, key=f"key-badprj{i:02d}", **bad)


def test_project_binding_is_immutable_at_sql_level(led: L.Ledger) -> None:
    run = _new(led, project_id=PRJ, project_revision=SHA)
    unbound = _new(led, key="key-unbound1")
    for sql, rid in (
        ("UPDATE runs SET project_revision = '" + "b" * 40 + "' WHERE run_id = ?", run["run_id"]),
        ("UPDATE runs SET project_id = NULL, project_revision = NULL WHERE run_id = ?",
         run["run_id"]),
        ("UPDATE runs SET project_id = '" + PRJ + "' WHERE run_id = ?", unbound["run_id"]),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            led.conn.execute(sql, (rid,))
        led.conn.rollback()


def test_first_attempt_recorded_with_slice_a_source_key(led: L.Ledger) -> None:
    run = _new(led)
    attempts = led.attempts(run["run_id"])
    assert [(a["attempt"], a["status"], a["source_key"]) for a in attempts] == [
        (1, "accepted", f"run:{run['run_id']}:g1:draft_reply")]
    led.mark_queued(run["run_id"], "job-0123456789ab")
    led.mark_running(run["run_id"])
    _seal(led, run["run_id"])
    (only,) = led.attempts(run["run_id"])
    assert (only["status"], only["job_id"]) == ("awaiting_review", "job-0123456789ab")
    assert only["queued_at"] and only["running_at"] and only["finished_at"]


def test_retry_is_a_new_attempt_and_keeps_earlier_evidence(led: L.Ledger) -> None:
    run = _new(led)
    rid = run["run_id"]
    failed = _fail_running(led, rid, "job-aaaaaaaaaaaa")
    retried = led.begin_retry(rid)
    assert retried["status"] == "accepted" and retried["attempts"] == 2
    assert retried["job_id"] is None and retried["error_code"] is None
    assert retried["accepted_at"] == failed["accepted_at"]  # the run's acceptance is kept
    assert retried["queued_at"] is None and retried["finished_at"] is None
    first, second = led.attempts(rid)
    assert (first["status"], first["job_id"], first["error_code"]) == (
        "failed", "job-aaaaaaaaaaaa", "worker_failed")
    assert first["finished_at"] == failed["finished_at"]
    assert second["source_key"] == f"run:{rid}:g1:a2:draft_reply"
    assert second["status"] == "accepted" and second["job_id"] is None
    # The new attempt binds a new job and is sealed from that attempt only.
    led.mark_queued(rid, "job-bbbbbbbbbbbb")
    led.mark_running(rid)
    sealed = _seal(led, rid, "job-bbbbbbbbbbbb")
    assert sealed["job_id"] == "job-bbbbbbbbbbbb" and sealed["attempts"] == 2
    first, second = led.attempts(rid)
    assert first["status"] == "failed" and first["job_id"] == "job-aaaaaaaaaaaa"
    assert second["status"] == "awaiting_review"
    # The earlier job id can never be bound again (it belongs to attempt 1).
    other = _new(led, key="key-other0001")
    with pytest.raises(L.LedgerError):
        led.mark_queued(other["run_id"], "job-aaaaaaaaaaaa")


def test_retry_after_interrupt_and_attempt_numbering(led: L.Ledger) -> None:
    run = _new(led)
    rid = run["run_id"]
    led.mark_queued(rid, "job-aaaaaaaaaaaa")
    led.mark_running(rid)
    led.interrupt(rid, "stopped_by_learner")
    assert led.get_run(rid)["error_code"] == "stopped_by_learner"
    led.begin_retry(rid)
    led.fail(rid, "setup_failed")
    third = led.begin_retry(rid)
    assert third["attempts"] == 3
    assert [a["source_key"] for a in led.attempts(rid)] == [
        f"run:{rid}:g1:draft_reply", f"run:{rid}:g1:a2:draft_reply",
        f"run:{rid}:g1:a3:draft_reply"]
    assert [a["error_code"] for a in led.attempts(rid)] == [
        "stopped_by_learner", "setup_failed", None]


@pytest.mark.parametrize("state", ["accepted", "queued", "running", "awaiting_review"])
def test_retry_only_from_failed_or_interrupted(led: L.Ledger, state: str) -> None:
    run = _new(led)
    rid = run["run_id"]
    if state != "accepted":
        led.mark_queued(rid, "job-0123456789ab")
    if state in ("running", "awaiting_review"):
        led.mark_running(rid)
    if state == "awaiting_review":
        _seal(led, rid)
    with pytest.raises(L.InvalidTransition):
        led.begin_retry(rid)
    assert len(led.attempts(rid)) == 1


def test_attempt_evidence_is_immutable_and_never_deleted(led: L.Ledger) -> None:
    run = _new(led)
    rid = run["run_id"]
    _fail_running(led, rid, "job-aaaaaaaaaaaa")
    led.begin_retry(rid)
    conn = led.conn
    for sql in (
        "UPDATE attempts SET error_code = 'runner_error' WHERE run_id = ? AND attempt = 1",
        "UPDATE attempts SET job_id = 'job-cccccccccccc' WHERE run_id = ? AND attempt = 1",
        "DELETE FROM attempts WHERE run_id = ?",
        "DELETE FROM runs WHERE run_id = ?",
        # attempts only move forward by one, and only through a retry
        "UPDATE runs SET attempts = 5 WHERE run_id = ?",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, (rid,))
        conn.rollback()
    assert len(led.attempts(rid)) == 2


def test_sweep_interrupts_the_current_attempt(led: L.Ledger) -> None:
    run = _new(led)
    rid = run["run_id"]
    _fail_running(led, rid, "job-aaaaaaaaaaaa")
    led.begin_retry(rid)
    led.mark_queued(rid, "job-bbbbbbbbbbbb")
    led.mark_running(rid)
    swept = led.sweep_nonterminal()
    assert [r["run_id"] for r in swept] == [rid]
    first, second = led.attempts(rid)
    assert first["error_code"] == "worker_failed"
    assert (second["status"], second["error_code"]) == ("interrupted", "interrupted_by_restart")
    assert led.current_attempt(rid)["source_key"] == f"run:{rid}:g1:a2:draft_reply"


def test_generation_reset_increments_with_history_and_never_deletes(led: L.Ledger) -> None:
    run = _new(led)
    _fail_running(led, run["run_id"], "job-aaaaaaaaaaaa")
    assert led.generation("priya-review") == 1
    assert led.reset_generation("priya-review") == 2
    assert led.reset_generation("priya-review") == 3
    assert led.generation("priya-review") == 3
    history = led.generation_history("priya-review")
    assert [h["generation"] for h in history] == [2, 3] and all(h["reset_at"] for h in history)
    # Earlier runs and attempts are untouched.
    assert led.count_runs() == 1 and led.get_run(run["run_id"])["generation"] == 1
    assert len(led.attempts(run["run_id"])) == 1
    for sql in ("UPDATE fixture_generations SET generation = 1",
                "UPDATE fixture_generations SET generation = 9",
                "DELETE FROM fixture_generations", "DELETE FROM generation_history",
                "UPDATE generation_history SET generation = 7"):
        with pytest.raises(sqlite3.IntegrityError):
            led.conn.execute(sql)
        led.conn.rollback()
    with pytest.raises(ValueError):
        led.reset_generation("Bad Id")


def test_export_records_only_for_sealed_runs(led: L.Ledger) -> None:
    run = _new(led)
    rid = run["run_id"]
    with pytest.raises(L.LedgerError):
        led.record_export(rid, "sha256:" + "c" * 64, f"{rid}/{'c' * 64}.json")
    led.mark_queued(rid, "job-0123456789ab")
    led.mark_running(rid)
    _seal(led, rid)
    with pytest.raises(L.LedgerError):
        led.record_export(rid, "sha256:" + "e" * 64, f"{rid}/{'e' * 64}.json")  # not the seal
    rec = led.record_export(rid, "sha256:" + "c" * 64, f"{rid}/{'c' * 64}.json")
    again = led.record_export(rid, "sha256:" + "c" * 64, f"{rid}/{'c' * 64}.json")
    assert rec == again and rec["attempt"] == 1 and rec["exported_at"]
    assert led.exports(rid) == [rec]
    with pytest.raises(sqlite3.IntegrityError):
        led.conn.execute("DELETE FROM exports")
    led.conn.rollback()


def test_write_requests_share_the_key_space_with_runs(led: L.Ledger) -> None:
    run = _new(led, key="key-shared-01")
    assert led.find_key("key-shared-01")[0] == "run"
    led.store_write("key-write-0001", "stop", "1" * 64, 200, {"ok": True})
    kind, row = led.find_key("key-write-0001")
    assert kind == "write" and row["op"] == "stop" and row["request_hash"] == "1" * 64
    assert led.find_key("key-missing-1") is None
    with pytest.raises(L.DuplicateKey):
        led.store_write("key-shared-01", "stop", "1" * 64, 200, {})
    with pytest.raises(L.DuplicateKey):
        _new(led, key="key-write-0001")
    assert led.get_run(run["run_id"]) is not None


SLICE_A_SCHEMA = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL,
    exercise_id TEXT NOT NULL, subject_revision TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK (generation >= 1), release_id TEXT NOT NULL,
    persona TEXT NOT NULL, mode TEXT NOT NULL CHECK (mode IN ('rehearsal')),
    controller TEXT NOT NULL, writer TEXT NOT NULL, status TEXT NOT NULL,
    accepted_at TEXT NOT NULL, queued_at TEXT, running_at TEXT, finished_at TEXT,
    job_id TEXT UNIQUE, draft_id TEXT, draft_revision INTEGER, artifact_hash TEXT,
    fixture_hash TEXT, policy_refs TEXT,
    attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts = 1), error_code TEXT,
    response_status INTEGER, response_body TEXT
);
CREATE INDEX runs_accepted ON runs (accepted_at);
CREATE TABLE fixture_generations (exercise_id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
    created_at TEXT NOT NULL);
CREATE TRIGGER runs_job_once BEFORE UPDATE OF job_id ON runs
WHEN OLD.job_id IS NOT NULL AND NEW.job_id IS NOT OLD.job_id
BEGIN SELECT RAISE(ABORT, 'job_id is written once'); END;
"""


def test_opens_a_slice_a_ledger_without_losing_runs(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    conn = sqlite3.connect(path)
    conn.executescript(SLICE_A_SCHEMA)
    t = "2026-12-01T00:00:00.000000+00:00"
    refs = json.dumps(POLICY_REFS)
    conn.execute(
        "INSERT INTO runs VALUES ('run-aaaaaaaaaaaa','key-a-000001',?, 'priya-review','rev',1,"
        "'rel-1','pd-priya','rehearsal','fake-hermes','template','awaiting_review',?,?,?,?,"
        "'job-aaaaaaaaaaaa','job-aaaaaaaaaaaa-r1',1,?,?,?,1,NULL,202,'{}')",
        ("0" * 64, t, t, t, t, "sha256:" + "c" * 64, "sha256:" + "d" * 64, refs))
    conn.execute(
        "INSERT INTO runs VALUES ('run-bbbbbbbbbbbb','key-b-000001',?, 'priya-review','rev',1,"
        "'rel-1','pd-priya','rehearsal','fake-hermes','template','failed',?,?,?,?,"
        "'job-bbbbbbbbbbbb',NULL,NULL,NULL,NULL,NULL,1,'worker_failed',202,'{}')",
        ("0" * 64, t, t, t, t))
    conn.execute("INSERT INTO fixture_generations VALUES ('priya-review', 1, ?)", (t,))
    conn.commit()
    conn.close()

    led = L.Ledger.open(path)
    try:
        assert led.count_runs() == 2
        sealed = led.get_run("run-aaaaaaaaaaaa")
        assert sealed["artifact_hash"] == "sha256:" + "c" * 64 and sealed["project_id"] is None
        (a1,) = led.attempts("run-bbbbbbbbbbbb")
        assert (a1["status"], a1["job_id"], a1["error_code"], a1["source_key"]) == (
            "failed", "job-bbbbbbbbbbbb", "worker_failed", "run:run-bbbbbbbbbbbb:g1:draft_reply")
        assert led.begin_retry("run-bbbbbbbbbbbb")["attempts"] == 2
        assert led.stored_response("run-aaaaaaaaaaaa") == (202, {})
    finally:
        led.close()
    again = L.Ledger.open(path)  # idempotent re-open
    assert again.count_runs() == 2 and len(again.attempts("run-bbbbbbbbbbbb")) == 2
    again.close()
