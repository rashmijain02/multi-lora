"""Runner service: contract §1 status codes at the service boundary, §2 service token, §3 fixed
argv, real end-to-end PersonaDesk runs, failure honesty and startup recovery (T-A02, T-A17)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import ledger as L
import pytest
import runner_service
from studio_testlib import (
    SERVICE_TOKEN,
    counts,
    db_rows,
    make_runner_config,
    request,
    run_body,
    start_runner,
    svc_headers,
    wait_terminal,
    workbench_drafts,
    write_inventory,
)

TIMINGS: dict[str, float] = {}


def _post(port: int, body: Any, key: str = "key-00000001", **kw) -> tuple[int, dict, dict]:
    return request(port, "POST", "/v1/runs", headers=kw.pop("headers", svc_headers(key)),
                   body=body)


def _native_job(env: dict, job_id: str) -> dict:
    rows = db_rows(env["personadesk_db"], "SELECT * FROM jobs WHERE job_id = ?", (job_id,))
    assert len(rows) == 1
    return rows[0]


def _ledger_row(env: dict, run_id: str) -> dict:
    rows = db_rows(env["ledger_db"], "SELECT * FROM runs WHERE run_id = ?", (run_id,))
    assert len(rows) == 1
    return rows[0]


# ---- fresh state, auth, routing -------------------------------------------------------------

def test_fresh_state_has_zero_jobs_and_runs(studio_env, runner) -> None:
    assert counts(studio_env) == (0, 0, 0)
    status, payload, _ = request(runner.port, "GET", "/v1/runs", headers=svc_headers())
    assert status == 200 and payload["runs"] == []


@pytest.mark.parametrize("headers", [{}, {"X-Studio-Service-Token": "wrong-token-value-xx"},
                                     {"X-Studio-Service-Token": SERVICE_TOKEN + "x"}])
def test_service_token_required(runner, headers) -> None:
    for method, path in (("GET", "/v1/runs"), ("GET", "/v1/status"),
                         ("GET", "/v1/runs/run-0123456789ab"), ("POST", "/v1/runs")):
        status, payload, _ = request(runner.port, method, path, headers=headers)
        assert status == 401, (method, path, payload)
    assert request(runner.port, "GET", "/health")[0] == 200


def test_unknown_path_and_method(runner) -> None:
    h = svc_headers()
    assert request(runner.port, "GET", "/v1/nope", headers=h)[0] == 404
    assert request(runner.port, "GET", "/v1/runs/not-a-run-id", headers=h)[0] == 404
    assert request(runner.port, "GET", "/v1/runs/run-0123456789ab", headers=h)[0] == 404
    for method in ("PUT", "PATCH", "DELETE"):
        assert request(runner.port, method, "/v1/runs", headers=h)[0] == 405
    assert request(runner.port, "POST", "/v1/runs/run-0123456789ab", headers=h)[0] == 405
    assert request(runner.port, "POST", "/v1/status", headers=h)[0] == 405


def test_status_reports_release_and_readiness(studio_env, runner) -> None:
    status, payload, _ = request(runner.port, "GET", "/v1/status", headers=svc_headers())
    assert status == 200
    assert payload == {"ok": True, "ready": True, "code": "ok", "busy": False,
                       "release_id": "rel-test-0001"}


# ---- request validation -----------------------------------------------------------------------

def test_post_validation_codes(studio_env, runner) -> None:
    rev = studio_env["revision"]
    port = runner.port
    cases = [
        (run_body(rev, extra="x"), 400, "unknown_field"),
        ({"exercise_id": "priya-review", "mode": "rehearsal"}, 400, "missing_field"),
        (run_body(rev, exercise_id="daniel-review"), 400, "unknown_exercise"),
        (run_body(rev, mode="live"), 400, "unsupported_mode"),
        (run_body(rev, mode=1), 400, "invalid_field"),
        ("[1, 2]", 400, "invalid_body"),
        ("{not json", 400, "invalid_json"),
        (run_body("sha256:" + "0" * 64), 409, "stale_revision"),
    ]
    for i, (body, code, error) in enumerate(cases):
        status, payload, _ = _post(port, body, key=f"key-valid-{i:04d}")
        assert (status, payload.get("error")) == (code, error), body

    headers = svc_headers("key-00000001")
    headers["Content-Type"] = "text/plain"
    assert _post(port, run_body(rev), headers=headers)[0] == 415
    for bad_key in ("short", "has space-123", "x" * 65):
        status, payload, _ = _post(port, run_body(rev), key=bad_key)
        assert (status, payload["error"]) == (400, "invalid_idempotency_key")
    no_key = svc_headers()
    no_key["Content-Type"] = "application/json"
    assert _post(port, run_body(rev), headers=no_key)[1]["error"] == "invalid_idempotency_key"
    status, payload, _ = _post(port, "x" * 5000, key="key-toolarge1")
    assert status == 413
    assert counts(studio_env) == (0, 0, 0)


def test_argv_and_environment_are_fixed(studio_env, monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("FAKE_HERMES_MODE", "error")  # never inherited
    cfg = make_runner_config(studio_env)
    argv = runner_service.build_argv(cfg, profile="pd-priya", fixture_id="priya-001",
                                     task="draft_reply", run_id="run-0123456789ab",
                                     generation=1, no_execute=True)
    tail = argv[argv.index("--profile"):]
    assert tail == [
        "--profile", "pd-priya", "--state-db", str(studio_env["personadesk_db"].resolve()),
        "--hermes-bin", "scripts/fake_hermes.py", "run", "--fixture", "priya-001",
        "--task", "draft_reply", "--source-key", "run:run-0123456789ab:g1:draft_reply",
        "--no-execute",
    ]
    env = runner_service.child_env(cfg)
    assert env["PERSONADESK_WRITER_BACKEND"] == "template"
    assert "FAKE_HERMES_MODE" not in env
    assert not any(k.upper().endswith("_PROXY") for k in env)
    assert "OPENAI_API_KEY" not in env
    assert env["PERSONADESK_ROOT"] == str(studio_env["workshop"].resolve())
    assert env["LOGNAME"] == env["USER"] == env["USERNAME"] == cfg.operator
    failing = make_runner_config(studio_env, fake_hermes_mode="nonzero")
    assert runner_service.child_env(failing)["FAKE_HERMES_MODE"] == "nonzero"


# ---- real end-to-end runs ---------------------------------------------------------------------

def test_end_to_end_run_seals_awaiting_review(studio_env, runner) -> None:
    rev = studio_env["revision"]
    started = time.perf_counter()
    status, accepted, _ = _post(runner.port, run_body(rev), key="key-e2e-00001")
    post_s = time.perf_counter() - started
    assert status == 202, accepted
    run_id = accepted["run_id"]
    assert L.RUN_ID_RE.match(run_id)
    assert accepted == {
        "run_id": run_id, "status": "queued", "status_url": f"runs/{run_id}",
        "release_id": "rel-test-0001", "exercise_id": "priya-review", "persona": "pd-priya",
        "mode": "rehearsal", "controller": "fake-hermes", "writer": "template",
        "subject": {"workshop_id": "personal-agent-multilora", "fixture_id": "priya-001",
                    "task": "draft_reply", "revision": rev},
    }
    run = wait_terminal(runner.port, run_id)
    total_s = time.perf_counter() - started
    TIMINGS.update(post_202_s=round(post_s, 3), run_total_s=round(total_s, 3))
    print(f"\nE2E timing: POST->202 {post_s:.3f}s, POST->awaiting_review {total_s:.3f}s")

    assert run["status"] == "awaiting_review", run
    assert set(run["timestamps"]) == {"accepted_at", "queued_at", "running_at", "finished_at"}
    assert all(run["timestamps"].values())
    assert [t["label"] for t in run["timeline"]] == [
        "Fixture selected", "Job running", "Awaiting review"]
    assert run["attempts"] == 1 and run["generation"] == 1
    assert "body" not in json.dumps(run) and "stdout" not in run

    job = _native_job(studio_env, run["job_id"])
    assert job["status"] == "awaiting_review"
    assert job["source_key"] == f"run:{run_id}:g1:draft_reply"
    assert job["principal"] == "studio-runner"
    draft = db_rows(studio_env["personadesk_db"], "SELECT * FROM drafts WHERE job_id = ?",
                    (run["job_id"],))[0]
    assert run["draft_id"] == draft["draft_id"] and run["draft_revision"] == draft["revision"]
    from hermes_plugin.store import draft_hash

    evidence = json.loads(draft["evidence"])
    assert run["artifact_hash"] == draft["artifact_hash"] == draft_hash(
        draft["job_id"], draft["revision"], draft["client_id"], draft["body"], evidence)
    fixture_ref = next(e for e in evidence if e["kind"] == "fixture")
    assert run["fixture_hash"] == fixture_ref["content_hash"]
    policy = next(p for p in run["policy_refs"] if p["id"] == "policy:support-escalation")
    assert policy["version"] == 1 and policy["hash"].startswith("sha256:")
    assert json.loads(draft["writer"])["backend"] == "template"
    assert "KI-2211" in draft["body"] and "ESC-PRIYA-001" in draft["body"]

    # The read-only Workbench sees exactly this job's draft.
    assert [d["job_id"] for d in workbench_drafts(studio_env)] == [run["job_id"]]
    # The ledger row matches what the API reports.
    row = _ledger_row(studio_env, run_id)
    assert (row["job_id"], row["artifact_hash"], row["status"]) == (
        run["job_id"], run["artifact_hash"], "awaiting_review")


def test_replay_returns_identical_202_and_conflict_409(studio_env, runner) -> None:
    rev = studio_env["revision"]
    status, first, _ = _post(runner.port, run_body(rev), key="key-replay-0001")
    assert status == 202
    wait_terminal(runner.port, first["run_id"])
    # Key order and whitespace do not matter; the body is the same request.
    same = json.dumps({"mode": "rehearsal", "subject_revision": rev,
                       "exercise_id": "priya-review"}, indent=2)
    status, again, _ = _post(runner.port, same, key="key-replay-0001")
    assert (status, again) == (202, first)
    status, conflict, _ = _post(runner.port, run_body("sha256:" + "1" * 64),
                                key="key-replay-0001")
    assert (status, conflict["error"]) == (409, "idempotency_conflict")
    assert counts(studio_env)[2] == 1 and counts(studio_env)[0] == 1


def test_key_check_runs_first(studio_env, runner) -> None:
    """Contract §1: a replay wins over later revision, busy and body checks."""
    rev = studio_env["revision"]
    status, first, _ = _post(runner.port, run_body(rev), key="key-first-00001")
    assert status == 202
    wait_terminal(runner.port, first["run_id"])
    # Same key, invalid or different bodies -> conflict, never 400.
    for body in ("{not json", run_body(rev, extra=1), run_body(rev, mode="live")):
        status, payload, _ = _post(runner.port, body, key="key-first-00001")
        assert (status, payload["error"]) == (409, "idempotency_conflict"), body
    # Replay while the runner is busy -> identical 202, nothing created.
    assert runner.service.try_claim_slot()
    try:
        assert _post(runner.port, run_body(rev), key="key-first-00001")[:2] == (202, first)
    finally:
        runner.service.release_slot()
    # The release moves on to a new starter revision: the replay still returns the stored 202,
    # while a new key with the old revision is stale.
    soul = studio_env["workshop"] / "profiles" / "pd-priya" / "SOUL.md"
    soul.write_text(soul.read_text(encoding="utf-8") + "\nrevised\n", encoding="utf-8")
    new_rev = write_inventory(studio_env["inventory"], studio_env["workshop"])
    assert new_rev != rev
    assert _post(runner.port, run_body(rev), key="key-first-00001")[:2] == (202, first)
    status, payload, _ = _post(runner.port, run_body(rev), key="key-first-00002")
    assert (status, payload["error"]) == (409, "stale_revision")
    assert counts(studio_env)[2] == 1


def test_two_runs_give_distinct_jobs_with_identical_draft(studio_env, runner) -> None:
    rev = studio_env["revision"]
    runs = []
    for key in ("key-twice-00001", "key-twice-00002"):
        status, accepted, _ = _post(runner.port, run_body(rev), key=key)
        assert status == 202
        runs.append(wait_terminal(runner.port, accepted["run_id"]))
    a, b = runs
    assert a["run_id"] != b["run_id"] and a["job_id"] != b["job_id"]
    assert a["status"] == b["status"] == "awaiting_review"
    drafts = {d["job_id"]: d for d in db_rows(studio_env["personadesk_db"],
                                              "SELECT * FROM drafts")}
    assert drafts[a["job_id"]]["body"] == drafts[b["job_id"]]["body"]
    assert drafts[a["job_id"]]["evidence"] == drafts[b["job_id"]]["evidence"]
    assert a["fixture_hash"] == b["fixture_hash"] and a["policy_refs"] == b["policy_refs"]
    assert a["artifact_hash"] != b["artifact_hash"]  # the hash covers job_id
    status, listed, _ = request(runner.port, "GET", "/v1/runs?limit=50", headers=svc_headers())
    assert [r["run_id"] for r in listed["runs"]] == [b["run_id"], a["run_id"]]
    assert request(runner.port, "GET", "/v1/runs?limit=1", headers=svc_headers())[1]["runs"][0][
        "run_id"] == b["run_id"]
    for bad in ("0", "51", "x", "5&limit=6"):
        assert request(runner.port, "GET", f"/v1/runs?limit={bad}", headers=svc_headers())[0] \
            == 400
    assert request(runner.port, "GET", "/v1/runs?other=1", headers=svc_headers())[0] == 400


def test_busy_runner_rejects_without_creating_a_run(studio_env, runner) -> None:
    assert runner.service.try_claim_slot()
    try:
        before = counts(studio_env)
        status, payload, _ = _post(runner.port, run_body(studio_env["revision"]),
                                   key="key-busy-00001")
        assert (status, payload["error"]) == (409, "runner_busy")
        assert counts(studio_env) == before
        assert request(runner.port, "GET", "/v1/status", headers=svc_headers())[1]["busy"]
    finally:
        runner.service.release_slot()
    status, _, _ = _post(runner.port, run_body(studio_env["revision"]), key="key-busy-00001")
    assert status == 202  # the rejected key was never stored


def test_browsing_never_changes_job_or_run_counts(studio_env, runner) -> None:
    _, accepted, _ = _post(runner.port, run_body(studio_env["revision"]),
                           key="key-browse-0001")
    wait_terminal(runner.port, accepted["run_id"])
    before = counts(studio_env)
    for _ in range(3):
        for path in ("/v1/status", "/v1/runs", "/v1/runs?limit=5",
                     f"/v1/runs/{accepted['run_id']}", "/health"):
            assert request(runner.port, "GET", path, headers=svc_headers())[0] == 200
    assert counts(studio_env) == before


def test_runner_unavailable_preconditions_return_503(studio_env) -> None:
    studio_env["inventory"].unlink()
    running = start_runner(studio_env)
    try:
        status, payload, _ = request(running.port, "GET", "/v1/status", headers=svc_headers())
        assert payload["ready"] is False and payload["code"] == "release_inventory_missing"
        status, payload, _ = _post(running.port, run_body(studio_env["revision"]))
        assert (status, payload["error"]) == (503, "release_inventory_missing")
        assert counts(studio_env)[2] == 0
    finally:
        running.stop()


def test_changed_starter_files_block_runs(studio_env) -> None:
    soul = studio_env["workshop"] / "profiles" / "pd-priya" / "SOUL.md"
    soul.write_text(soul.read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8")
    running = start_runner(studio_env)
    try:
        status, payload, _ = _post(running.port, run_body(studio_env["revision"]))
        assert (status, payload["error"]) == (503, "starter_changed")
        assert counts(studio_env)[2] == 0
    finally:
        running.stop()


# ---- failure honesty (T-A17) ------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["error", "nonzero", "no_result", "no_draft", "malformed"])
def test_worker_failure_is_failed_never_awaiting_review(studio_env, mode) -> None:
    running = start_runner(studio_env, fake_hermes_mode=mode)
    try:
        status, accepted, _ = _post(running.port, run_body(studio_env["revision"]),
                                    key=f"key-fail-{mode.replace('_', '-')}")
        assert status == 202
        run = wait_terminal(running.port, accepted["run_id"])
        assert run["status"] == "failed", run
        assert run["error_code"] in L.ERROR_CODES and run["error_code"] != "interrupted_by_restart"
        assert run["timeline"][-1]["label"].startswith("Run failed — ")
        for key in ("draft_id", "artifact_hash", "fixture_hash", "policy_refs"):
            assert key not in run
        # The bound job id is a reference, not a result; it stays visible when known.
        if "job_id" in run:
            assert run["job_id"].startswith("job-")
        row = _ledger_row(studio_env, accepted["run_id"])
        assert row["artifact_hash"] is None and row["draft_id"] is None
        assert _native_job(studio_env, row["job_id"])["status"] == "failed"
        assert workbench_drafts(studio_env) == []
    finally:
        running.service.wait_idle(60)
        running.stop()


def test_worker_timeout_kills_the_tree_and_fails_the_job(studio_env) -> None:
    running = start_runner(studio_env, fake_hermes_mode="sleep", run_timeout_seconds=4)
    try:
        status, accepted, _ = _post(running.port, run_body(studio_env["revision"]),
                                    key="key-timeout-001")
        assert status == 202
        run = wait_terminal(running.port, accepted["run_id"], timeout=60)
        assert (run["status"], run["error_code"]) == ("failed", "worker_timeout")
        row = _ledger_row(studio_env, accepted["run_id"])
        assert _native_job(studio_env, row["job_id"])["status"] == "failed"
        locks = studio_env["workshop"] / "artifacts" / "locks"
        assert not (locks / "personadesk-gpu.lock").exists()
        assert workbench_drafts(studio_env) == []
        # The slot is free again.
        assert request(running.port, "GET", "/v1/status", headers=svc_headers())[1]["busy"] \
            is False
    finally:
        running.service.wait_idle(60)
        running.stop()


def _simulate_crash(env: dict) -> dict[str, Any]:
    """Leave state exactly as a runner killed mid-run would: ledger rows nonterminal, native jobs
    queued/running, a partial draft saved, and the PersonaDesk global lock still on disk."""
    from hermes_plugin.store import open_store

    led = L.Ledger.open(env["ledger_db"])
    store = open_store(env["personadesk_db"])
    common = {"request_hash": "0" * 64, "exercise_id": "priya-review",
              "subject_revision": env["revision"], "generation": 1,
              "release_id": "rel-test-0001", "persona": "pd-priya", "mode": "rehearsal",
              "controller": "fake-hermes", "writer": "template"}

    def native(run_id: str) -> dict:
        job, _ = store.create_job(source_key=f"run:{run_id}:g1:draft_reply",
                                  principal="studio-runner", client_id="priya-raman-support",
                                  profile="pd-priya", fixture_id="priya-001",
                                  task="draft_reply", release_id=None)
        return job

    running = led.create_run(idempotency_key="key-crash-run1", **common)
    job_r = native(running["run_id"])
    led.mark_queued(running["run_id"], job_r["job_id"])
    led.mark_running(running["run_id"])
    store.transition(job_r["job_id"], "running")
    store.save_draft(job_id=job_r["job_id"], client_id="priya-raman-support",
                     body="partial draft", evidence=[], uncertainties=[], blocked_actions=[],
                     writer={"backend": "template"})

    queued = led.create_run(idempotency_key="key-crash-que1", **common)
    job_q = native(queued["run_id"])
    led.mark_queued(queued["run_id"], job_q["job_id"])

    accepted = led.create_run(idempotency_key="key-crash-acc1", **common)

    locks = env["workshop"] / "artifacts" / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    (locks / "personadesk-gpu.lock").write_text("12345", encoding="utf-8")
    store.conn.close()
    led.conn.close()
    return {"running": (running["run_id"], job_r["job_id"]),
            "queued": (queued["run_id"], job_q["job_id"]), "accepted": accepted["run_id"]}


def test_startup_recovery_interrupts_and_never_promotes(studio_env, monkeypatch) -> None:
    crash = _simulate_crash(studio_env)

    import hermes_plugin.tasks as pd_tasks

    def forbidden(*_a, **_k):
        raise AssertionError("reconcile must never be called")

    monkeypatch.setattr(pd_tasks, "reconcile", forbidden)
    running = start_runner(studio_env)
    try:
        for name in ("running", "queued"):
            run_id, _ = crash[name]
            run = request(running.port, "GET", f"/v1/runs/{run_id}", headers=svc_headers())[1]
            assert (run["status"], run["error_code"]) == ("interrupted", "interrupted_by_restart")
            assert run["timeline"][-1]["label"] == "Interrupted — run again"
            assert "draft_id" not in run and "artifact_hash" not in run
            # The bound native job id stays visible (last known job id), never a draft.
            assert run["job_id"] == crash[name][1]
        assert _native_job(studio_env, crash["running"][1])["status"] == "failed"
        assert _native_job(studio_env, crash["running"][1])["error"] == "interrupted_by_restart"
        # queued -> failed is not a legal PersonaDesk transition; a never-started job is cancelled.
        assert _native_job(studio_env, crash["queued"][1])["status"] == "cancelled"
        accepted = _ledger_row(studio_env, crash["accepted"])
        assert accepted["status"] == "interrupted" and accepted["job_id"] is None
        assert not (studio_env["workshop"] / "artifacts" / "locks" / "personadesk-gpu.lock"
                    ).exists()
        # The partial draft is still in the DB but the Workbench never lists it.
        assert db_rows(studio_env["personadesk_db"], "SELECT draft_id FROM drafts")
        assert workbench_drafts(studio_env) == []
        # The runner works normally afterwards.
        status, accepted_run, _ = _post(running.port, run_body(studio_env["revision"]),
                                        key="key-after-crash")
        assert status == 202
        assert wait_terminal(running.port, accepted_run["run_id"])["status"] == "awaiting_review"
    finally:
        running.service.wait_idle(60)
        running.stop()


def test_service_token_generated_when_missing(studio_env) -> None:
    token_file: Path = studio_env["tmp"] / "fresh-secret" / "service.token"
    cfg = make_runner_config(studio_env, service_token_file=token_file)
    service = runner_service.RunnerService(cfg)
    service.startup()
    token = token_file.read_text(encoding="utf-8").strip()
    assert len(token) >= 32
    service.startup()
    assert token_file.read_text(encoding="utf-8").strip() == token  # generated once


def test_config_from_env_matches_runtime_contract(tmp_path: Path) -> None:
    defaults = runner_service.RunnerConfig.from_env({})
    assert defaults.personadesk_db.name == "pd-priya.db"
    assert defaults.ledger_db.name == "ledger.sqlite3"
    assert defaults.service_token_file.name == "service-token"
    assert (defaults.host, defaults.port, defaults.fake_hermes_mode) == ("0.0.0.0", 8780, None)
    assert defaults.workshop_root.name == "personal-agent-multilora"
    env = {
        "STUDIO_WORKSHOP_ROOT": str(tmp_path / "w"),
        "STUDIO_PERSONADESK_DB": str(tmp_path / "pd" / "pd-priya.db"),
        "STUDIO_LEDGER_DB": str(tmp_path / "pg" / "ledger.sqlite3"),
        "STUDIO_SERVICE_TOKEN_FILE": str(tmp_path / "cs" / "service-token"),
        "STUDIO_RELEASE_INVENTORY": str(tmp_path / "inv.json"),
        "STUDIO_TEST_FAKE_HERMES_MODE": "sleep",
        "STUDIO_RUNNER_PORT": "9999",
    }
    cfg = runner_service.RunnerConfig.from_env(env)
    assert cfg.workshop_root == tmp_path / "w"
    assert cfg.ledger_db == tmp_path / "pg" / "ledger.sqlite3"
    assert cfg.inventory_path == tmp_path / "inv.json"
    assert (cfg.fake_hermes_mode, cfg.port) == ("sleep", 9999)
    with pytest.raises(ValueError):
        runner_service.RunnerConfig.from_env({**env, "STUDIO_TEST_FAKE_HERMES_MODE": "ok"})
    with pytest.raises(ValueError):
        runner_service.RunnerConfig.from_env({**env, "STUDIO_HERMES_BIN": "../x.py"})
