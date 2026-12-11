"""Runner lifecycle (contracts §13, T-B08): project-bound runs (association only, H7), learner
stop, retry as a new attempt with preserved evidence, and confirmed fixture-generation reset."""

from __future__ import annotations

import json
import time
from typing import Any

import ledger as L
import pytest
from studio_testlib import (
    counts,
    db_rows,
    request,
    run_body,
    start_runner,
    svc_headers,
    wait_terminal,
    workbench_drafts,
)

PRJ = "prj-0123456789ab"
SHA = "c" * 40
HEAD = "X-Studio-Project-Head"


def _post(port: int, path: str, body: Any, key: str, head: str | None = None
          ) -> tuple[int, dict, dict]:
    headers = svc_headers(key)
    if head is not None:
        headers[HEAD] = head
    return request(port, "POST", path, headers=headers, body=body)


def _get(port: int, run_id: str) -> dict:
    status, run, _ = request(port, "GET", f"/v1/runs/{run_id}", headers=svc_headers())
    assert status == 200, run
    return run


def _wait_status(port: int, run_id: str, want: str, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = _get(port, run_id)
        if run["status"] == want:
            return run
        time.sleep(0.05)
    raise AssertionError(f"{run_id} never reached {want}")


def _job(env: dict, job_id: str) -> dict:
    (row,) = db_rows(env["personadesk_db"], "SELECT * FROM jobs WHERE job_id = ?", (job_id,))
    return row


# ---- project-bound runs (association only) ---------------------------------------------------

def test_project_bound_run_is_association_only(studio_env, runner) -> None:
    rev = studio_env["revision"]
    body = run_body(rev, project_id=PRJ, project_revision=SHA)
    status, accepted, _ = _post(runner.port, "/v1/runs", body, "key-bound-0001", head=SHA)
    assert status == 202, accepted
    assert accepted["project"] == {"project_id": PRJ, "project_revision": SHA,
                                   "association": "context_only"}
    # Persona, fixture and task stay fixed by the registry.
    assert accepted["persona"] == "pd-priya"
    assert accepted["subject"]["fixture_id"] == "priya-001"
    run = wait_terminal(runner.port, accepted["run_id"])
    assert run["status"] == "awaiting_review"
    assert run["project"] == accepted["project"]
    job = _job(studio_env, run["job_id"])
    assert job["source_key"] == f"run:{run['run_id']}:g1:draft_reply"
    assert (job["fixture_id"], job["profile"]) == ("priya-001", "pd-priya")
    # An unbound run of the same exercise produces the same draft text.
    status, plain, _ = _post(runner.port, "/v1/runs", run_body(rev), "key-plain-0001")
    other = wait_terminal(runner.port, plain["run_id"])
    assert "project" not in other
    bodies = {d["job_id"]: d["body"] for d in db_rows(studio_env["personadesk_db"],
                                                      "SELECT job_id, body FROM drafts")}
    assert bodies[run["job_id"]] == bodies[other["job_id"]]


def test_project_binding_validation(studio_env, runner) -> None:
    rev = studio_env["revision"]
    port = runner.port
    cases = [
        (run_body(rev, project_id=PRJ), SHA, 400, "invalid_project_binding"),
        (run_body(rev, project_revision=SHA), SHA, 400, "invalid_project_binding"),
        (run_body(rev, project_id="prj-1", project_revision=SHA), SHA, 400,
         "invalid_project_binding"),
        (run_body(rev, project_id=PRJ, project_revision="z" * 40), SHA, 400,
         "invalid_project_binding"),
        (run_body(rev, project_id=PRJ, project_revision=SHA), None, 503, "projects_unavailable"),
        (run_body(rev, project_id=PRJ, project_revision=SHA), "unknown", 409, "unknown_project"),
        (run_body(rev, project_id=PRJ, project_revision=SHA), "d" * 40, 409, "stale_revision"),
        (run_body(rev, project_id=PRJ, project_revision=SHA), "not-a-sha", 503,
         "projects_unavailable"),
    ]
    for i, (body, head, code, error) in enumerate(cases):
        status, payload, _ = _post(port, "/v1/runs", body, f"key-pv-{i:06d}", head=head)
        assert (status, payload.get("error")) == (code, error), (body, head)
    assert counts(studio_env) == (0, 0, 0)


def test_project_bound_replay_wins_after_head_moves(studio_env, runner) -> None:
    body = run_body(studio_env["revision"], project_id=PRJ, project_revision=SHA)
    status, first, _ = _post(runner.port, "/v1/runs", body, "key-bound-rpl1", head=SHA)
    assert status == 202
    wait_terminal(runner.port, first["run_id"])
    # Head moved since: the replay still returns the stored response (key check first).
    assert _post(runner.port, "/v1/runs", body, "key-bound-rpl1", head="e" * 40)[:2] == (
        202, first)
    assert _post(runner.port, "/v1/runs", body, "key-bound-rpl1")[:2] == (202, first)


# ---- stop -------------------------------------------------------------------------------------

def test_learner_stop_interrupts_and_fails_the_native_job(studio_env) -> None:
    running = start_runner(studio_env, fake_hermes_mode="sleep")
    try:
        port = running.port
        status, accepted, _ = _post(port, "/v1/runs", run_body(studio_env["revision"]),
                                    "key-stop-00001")
        assert status == 202
        run_id = accepted["run_id"]
        _wait_status(port, run_id, "running")
        time.sleep(0.5)  # let the worker tree start
        started = time.monotonic()
        status, stopped, _ = _post(port, f"/v1/runs/{run_id}/stop", {}, "key-stop-req01")
        assert status == 200, stopped
        assert time.monotonic() - started < 20
        assert stopped == {"run_id": run_id, "status": "interrupted",
                           "error_code": "stopped_by_learner", "attempt": 1}
        run = _get(port, run_id)
        assert (run["status"], run["error_code"]) == ("interrupted", "stopped_by_learner")
        assert run["timeline"][-1]["label"] == "Interrupted — run again"
        assert "draft_id" not in run and "artifact_hash" not in run
        job = _job(studio_env, run["job_id"])
        assert (job["status"], job["error"]) == ("failed", "stopped_by_learner")
        assert workbench_drafts(studio_env) == []
        locks = studio_env["workshop"] / "artifacts" / "locks"
        assert not (locks / "personadesk-gpu.lock").exists()
        running.service.wait_idle(30)
        assert _get(port, run_id)["status"] == "interrupted"  # the worker thread did not reseal
        assert request(port, "GET", "/v1/status", headers=svc_headers())[1]["busy"] is False
        # Replay -> same response; a new key on a finished run -> not_running.
        assert _post(port, f"/v1/runs/{run_id}/stop", {}, "key-stop-req01")[:2] == (200, stopped)
        status, payload, _ = _post(port, f"/v1/runs/{run_id}/stop", {}, "key-stop-req02")
        assert (status, payload["error"]) == (409, "not_running")
    finally:
        running.service.wait_idle(30)
        running.stop()


def test_stop_validation(studio_env, runner) -> None:
    port = runner.port
    _, accepted, _ = _post(port, "/v1/runs", run_body(studio_env["revision"]), "key-stopv-001")
    run_id = accepted["run_id"]
    wait_terminal(port, run_id)
    status, payload, _ = _post(port, f"/v1/runs/{run_id}/stop", {}, "key-stopv-002")
    assert (status, payload["error"]) == (409, "not_running")
    assert _get(port, run_id)["status"] == "awaiting_review"
    status, payload, _ = _post(port, "/v1/runs/run-0123456789ab/stop", {}, "key-stopv-003")
    assert (status, payload["error"]) == (404, "unknown_run")
    status, payload, _ = _post(port, f"/v1/runs/{run_id}/stop", {"x": 1}, "key-stopv-004")
    assert (status, payload["error"]) == (400, "unknown_field")
    # A rejected stop stores nothing, so its key stays usable (slice A semantics).
    status, payload, _ = _post(port, "/v1/runs/run-0123456789ab/stop", {}, "key-stopv-002")
    assert (status, payload["error"]) == (404, "unknown_run")
    # A run key reused for a stop is a conflict, and vice versa.
    status, payload, _ = _post(port, f"/v1/runs/{run_id}/stop", {}, "key-stopv-001")
    assert (status, payload["error"]) == (409, "idempotency_conflict")
    assert request(port, "GET", f"/v1/runs/{run_id}/stop", headers=svc_headers())[0] == 405


# ---- retry ------------------------------------------------------------------------------------

def test_retry_is_a_new_attempt_with_preserved_evidence(studio_env) -> None:
    failing = start_runner(studio_env, fake_hermes_mode="error")
    try:
        _, accepted, _ = _post(failing.port, "/v1/runs", run_body(studio_env["revision"]),
                               "key-retry-0001")
        run_id = accepted["run_id"]
        first = wait_terminal(failing.port, run_id)
        assert first["status"] == "failed"
    finally:
        failing.service.wait_idle(30)
        failing.stop()
    first_job = first["job_id"]
    running = start_runner(studio_env)
    try:
        port = running.port
        status, retried, _ = _post(port, f"/v1/runs/{run_id}/retry", {}, "key-retry-req1")
        assert status == 202, retried
        assert retried == {"run_id": run_id, "attempt": 2, "status": "queued",
                           "status_url": f"runs/{run_id}"}
        run = wait_terminal(port, run_id)
        assert run["status"] == "awaiting_review" and run["attempts"] == 2
        assert run["job_id"] != first_job
        new_job = _job(studio_env, run["job_id"])
        assert new_job["source_key"] == f"run:{run_id}:g1:a2:draft_reply"
        draft = db_rows(studio_env["personadesk_db"], "SELECT * FROM drafts WHERE draft_id = ?",
                        (run["draft_id"],))[0]
        assert draft["job_id"] == run["job_id"]  # sealed only from the new attempt's job
        old_job = _job(studio_env, first_job)
        assert old_job["status"] == "failed"  # earlier native job preserved
        history = run["attempt_history"]
        assert [(a["attempt"], a["status"], a["job_id"], a.get("error_code"))
                for a in history] == [(1, "failed", first_job, first["error_code"]),
                                      (2, "awaiting_review", run["job_id"], None)]
        labels = [t["label"] for t in run["timeline"]]
        assert labels[0] == "Fixture selected" and labels[-1] == "Awaiting review"
        assert any(label.startswith("Run failed — ") for label in labels)
        assert [d["job_id"] for d in workbench_drafts(studio_env)] == [run["job_id"]]
        # Replay -> identical 202; a sealed run is not retryable.
        assert _post(port, f"/v1/runs/{run_id}/retry", {}, "key-retry-req1")[:2] == (
            202, retried)
        status, payload, _ = _post(port, f"/v1/runs/{run_id}/retry", {}, "key-retry-req2")
        assert (status, payload["error"]) == (409, "not_retryable")
        jobs, _, runs = counts(studio_env)
        assert (jobs, runs) == (2, 1)  # one run, two native jobs, nothing deleted
    finally:
        running.service.wait_idle(30)
        running.stop()


def test_stopped_run_can_be_retried(studio_env) -> None:
    sleeping = start_runner(studio_env, fake_hermes_mode="sleep")
    try:
        _, accepted, _ = _post(sleeping.port, "/v1/runs", run_body(studio_env["revision"]),
                               "key-sr-000001")
        run_id = accepted["run_id"]
        _wait_status(sleeping.port, run_id, "running")
        assert _post(sleeping.port, f"/v1/runs/{run_id}/stop", {}, "key-sr-000002")[0] == 200
    finally:
        sleeping.service.wait_idle(30)
        sleeping.stop()
    running = start_runner(studio_env)
    try:
        assert _post(running.port, f"/v1/runs/{run_id}/retry", {}, "key-sr-000003")[0] == 202
        run = wait_terminal(running.port, run_id)
        assert run["status"] == "awaiting_review"
        assert run["attempt_history"][0]["error_code"] == "stopped_by_learner"
    finally:
        running.service.wait_idle(30)
        running.stop()


def test_retry_rejections(studio_env, runner) -> None:
    port = runner.port
    status, payload, _ = _post(port, "/v1/runs/run-0123456789ab/retry", {}, "key-rr-000001")
    assert (status, payload["error"]) == (404, "unknown_run")
    _, accepted, _ = _post(port, "/v1/runs", run_body(studio_env["revision"]), "key-rr-000002")
    run_id = accepted["run_id"]
    wait_terminal(port, run_id)
    status, payload, _ = _post(port, f"/v1/runs/{run_id}/retry", {"attempt": 3},
                               "key-rr-000003")
    assert (status, payload["error"]) == (400, "unknown_field")
    status, payload, _ = _post(port, f"/v1/runs/{run_id}/retry", {}, "key-rr-000004")
    assert (status, payload["error"]) == (409, "not_retryable")


def test_retry_busy_and_stale_generation(studio_env) -> None:
    failing = start_runner(studio_env, fake_hermes_mode="nonzero")
    try:
        _, accepted, _ = _post(failing.port, "/v1/runs", run_body(studio_env["revision"]),
                               "key-rb-000001")
        run_id = accepted["run_id"]
        assert wait_terminal(failing.port, run_id)["status"] == "failed"
        assert failing.service.try_claim_slot()
        try:
            status, payload, _ = _post(failing.port, f"/v1/runs/{run_id}/retry", {},
                                       "key-rb-000002")
            assert (status, payload["error"]) == (409, "runner_busy")
        finally:
            failing.service.release_slot()
        reset = {"confirm": "reset priya-review"}
        assert _post(failing.port, "/v1/exercises/priya-review/reset", reset,
                     "key-rb-000003")[0] == 200
        status, payload, _ = _post(failing.port, f"/v1/runs/{run_id}/retry", {},
                                   "key-rb-000004")
        assert (status, payload["error"]) == (409, "stale_generation")
        assert len(_get(failing.port, run_id)["attempt_history"]) == 1
    finally:
        failing.service.wait_idle(30)
        failing.stop()


# ---- reset ------------------------------------------------------------------------------------

def test_confirmed_reset_increments_generation_and_keeps_everything(studio_env, runner) -> None:
    port = runner.port
    _, first, _ = _post(port, "/v1/runs", run_body(studio_env["revision"]), "key-rs-000001")
    first_run = wait_terminal(port, first["run_id"])
    before = counts(studio_env)
    path = "/v1/exercises/priya-review/reset"
    for i, body in enumerate([{}, {"confirm": "reset"}, {"confirm": "reset daniel-review"},
                              {"confirm": "reset priya-review", "x": 1}, "[]"]):
        status, payload, _ = _post(port, path, body, f"key-rs-bad{i:03d}")
        assert status == 400, (body, payload)
    status, payload, _ = _post(port, "/v1/exercises/nope-review/reset",
                               {"confirm": "reset nope-review"}, "key-rs-000002")
    assert (status, payload["error"]) == (404, "unknown_exercise")
    status, reset, _ = _post(port, path, {"confirm": "reset priya-review"}, "key-rs-000003")
    assert (status, reset) == (200, {"exercise_id": "priya-review", "generation": 2})
    assert _post(port, path, {"confirm": "reset priya-review"}, "key-rs-000003")[:2] == (
        200, reset)
    assert counts(studio_env) == before  # nothing deleted or truncated
    again = _get(port, first["run_id"])
    assert again["status"] == "awaiting_review" and again["generation"] == 1
    assert again["artifact_hash"] == first_run["artifact_hash"]
    # Later runs use the new generation's source keys.
    _, second, _ = _post(port, "/v1/runs", run_body(studio_env["revision"]), "key-rs-000004")
    run = wait_terminal(port, second["run_id"])
    assert run["generation"] == 2
    assert _job(studio_env, run["job_id"])["source_key"] == \
        f"run:{run['run_id']}:g2:draft_reply"
    history = db_rows(studio_env["ledger_db"], "SELECT * FROM generation_history")
    assert [h["generation"] for h in history] == [2]


def test_reset_is_refused_while_busy(studio_env, runner) -> None:
    assert runner.service.try_claim_slot()
    try:
        status, payload, _ = _post(runner.port, "/v1/exercises/priya-review/reset",
                                   {"confirm": "reset priya-review"}, "key-rbusy-001")
        assert (status, payload["error"]) == (409, "runner_busy")
    finally:
        runner.service.release_slot()
    led = L.Ledger.open(studio_env["ledger_db"])
    try:
        assert led.generation("priya-review") == 1
    finally:
        led.close()


@pytest.mark.parametrize("path", ["/v1/runs/run-0123456789ab/retry",
                                  "/v1/runs/run-0123456789ab/stop",
                                  "/v1/exercises/priya-review/reset"])
def test_lifecycle_writes_need_json_and_key(runner, path) -> None:
    headers = svc_headers()
    headers["Content-Type"] = "application/json"
    status, payload, _ = request(runner.port, "POST", path, headers=headers, body="{}")
    assert (status, payload["error"]) == (400, "invalid_idempotency_key")
    headers = svc_headers("key-lw-000001")
    headers["Content-Type"] = "text/plain"
    assert request(runner.port, "POST", path, headers=headers, body="{}")[0] == 415
    assert request(runner.port, "POST", path, headers=svc_headers("key-lw-000002"),
                   body="x" * 5000)[0] == 413
    assert json.loads("{}") == {}
