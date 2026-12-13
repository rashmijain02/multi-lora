"""Runner live mode against the real broker with a fake upstream (T-C05; contracts §16, §18).

No network beyond loopback and no model: ``fake_hermes_live.py`` stands in for the installed
``hermes`` CLI (it really runs Workshop 4's ``setup_hermes.py`` and the PersonaDesk tools), the
broker is the real ``broker_service.py`` (``live_broker.LiveBroker``: real admin API, real model
port, real ledger) and only its ``lab-vllm`` upstream is a loopback fake (``FakeModel``).

Covered: controller ``hermes`` and pinned writer ``template`` recorded (run record, accepted
payload, export, stored-run executor input); the broker's use record (call count, upstream id,
``system_into_user`` applied/configured) recorded and exported, the disclosure only when applied;
writer mismatch -> ``failed``; the per-run Hermes home holds the broker token during the run and
is removed afterwards (and at startup recovery); the use is ended at the broker after every
attempt; provider error -> ``failed (provider_error)``; grant -> run -> use evidence -> revoke
mid-run -> ``failed (authorization_revoked)``; unauthorized -> 409 with no run, no token and no
model call; an unreachable broker -> 503; never a fallback to the fake rehearsal worker; the
live safety exercise ``priya-safety-live`` runs priya-003 and is live-only; slice-A rehearsal
runs are unchanged.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import ledger as L
import pytest
import registry
import runner_service
from live_broker import PLAIN_ALIAS, SIU_ALIAS, UPSTREAM, LiveBroker
from studio_testlib import (
    REPO_ROOT,
    Running,
    copy_workshop,
    counts,
    db_rows,
    make_runner_config,
    request,
    run_body,
    svc_headers,
    wait_terminal,
)

HERE = Path(__file__).resolve().parent
WORKSHOP2 = REPO_ROOT / "workshops" / "040-personal-agent-multilora"
sys.path.insert(0, str(REPO_ROOT / "ux-workspace" / "studio" / "evaluator"))
import stored_run as SR

UNKNOWN_AUTH = "lau-0123456789ab"   # never granted
AUTH_ID = UNKNOWN_AUTH              # ledger-only tests
ALIAS = SIU_ALIAS


# ---- fixtures ---------------------------------------------------------------------------------

def _hermes_launcher(directory: Path) -> Path:
    """An executable ``hermes`` that runs fake_hermes_live.py (what ``which hermes`` finds)."""
    directory.mkdir(parents=True, exist_ok=True)
    fake = HERE / "fake_hermes_live.py"
    if os.name == "nt":
        path = directory / "hermes.cmd"
        path.write_text(f'@"{sys.executable}" "{fake}" %*\r\n', encoding="utf-8")
    else:
        path = directory / "hermes"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n', encoding="utf-8")
        path.chmod(0o755)
    return path


def _write_inventory(path: Path, workshop: Path) -> dict[str, str]:
    reg = registry.load_registry(inventory_path=None)
    revisions = {ex_id: registry.compute_starter_revision(workshop, ex)
                 for ex_id, ex in reg.exercises.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "release_id": "rel-test-0001", "exercises": {
        k: {"starter_revision": v} for k, v in revisions.items()}}), encoding="utf-8")
    return revisions


def _watch_homes(broker: LiveBroker, homes: Path) -> None:
    """Record, per upstream call, whether a per-run Hermes home pointed at the broker then."""

    def check(record: dict[str, Any]) -> None:
        configs = list(homes.glob("run-*/profiles/pd-priya/config.yaml"))
        record["home_runs"] = [c.parents[2].name for c in configs]
        record["home_has_token"] = bool(configs) and all(
            (cfg := json.loads(c.read_text("utf-8")).get("model", {})).get("api_key")
            and cfg.get("base_url") == broker.model_url for c in configs)

    broker.model.on_chat = check


@pytest.fixture
def live_env(tmp_path: Path) -> Iterator[dict[str, Any]]:
    workshop = copy_workshop(tmp_path / "workshop")
    # The live path also needs Workshop 4's setup script and the plugin folder it links.
    shutil.copy2(WORKSHOP2 / "scripts" / "setup_hermes.py", workshop / "scripts")
    shutil.copytree(WORKSHOP2 / "hermes_plugin", workshop / "hermes_plugin",
                    ignore=shutil.ignore_patterns("__pycache__"))
    inventory = tmp_path / "release" / "inventory.json"
    revisions = _write_inventory(inventory, workshop)
    token_file = tmp_path / "control-secret" / "service-token"
    token_file.parent.mkdir()
    token_file.write_text("svc-" + "a1" * 20, encoding="utf-8")
    homes = tmp_path / "hermes-home"
    broker = LiveBroker(tmp_path / "broker")
    _watch_homes(broker, homes)
    env = {
        "tmp": tmp_path, "workshop": workshop, "inventory": inventory,
        "revision": revisions["priya-review"], "revisions": revisions,
        "personadesk_db": tmp_path / "personadesk-state" / "pd-priya.db",
        "ledger_db": tmp_path / "playground-state" / "ledger.sqlite3",
        "service_token_file": token_file, "exports_dir": tmp_path / "run-exports",
        "broker": broker, "broker_token": broker.token_file("runner"), "homes": homes,
        "hermes": _hermes_launcher(tmp_path / "bin"),
    }
    yield env
    broker.close()


def _config(env: dict[str, Any], **overrides: Any) -> runner_service.RunnerConfig:
    values = {"broker_url": env["broker"].admin_url, "broker_token_file": env["broker_token"],
              "broker_model_url": env["broker"].model_url,
              "live_hermes_bin": str(env["hermes"]), "hermes_home_root": env["homes"],
              "live_poll_seconds": 0.2, "broker_timeout_seconds": 5.0}
    values.update(overrides)
    return make_runner_config(env, **values)


def _start(env: dict[str, Any], **overrides: Any) -> Running:
    service = runner_service.RunnerService(_config(env, **overrides))
    service.startup()
    return Running(runner_service.make_server(service, "127.0.0.1", 0), service)


@pytest.fixture
def live_runner(live_env: dict[str, Any]) -> Iterator[Running]:
    running = _start(live_env)
    yield running
    running.service.wait_idle(120)
    running.stop()


def grant(env: dict[str, Any], alias: str = ALIAS) -> str:
    return env["broker"].grant("hermes", alias)["authorization_id"]


def live_body(env: dict[str, Any], auth_id: str, exercise: str = "priya-review",
              **changes: Any) -> dict[str, Any]:
    body = {"exercise_id": exercise, "subject_revision": env["revisions"][exercise],
            "mode": "live", "authorization_id": auth_id}
    body.update(changes)
    return body


def _post(port: int, body: Any, key: str) -> tuple[int, dict[str, Any]]:
    status, payload, _ = request(port, "POST", "/v1/runs", headers=svc_headers(key), body=body)
    return status, payload


def _ledger(env: dict[str, Any], run_id: str) -> dict[str, Any]:
    (row,) = db_rows(env["ledger_db"], "SELECT * FROM runs WHERE run_id = ?", (run_id,))
    return row


def _job(env: dict[str, Any], job_id: str) -> dict[str, Any]:
    (row,) = db_rows(env["personadesk_db"], "SELECT * FROM jobs WHERE job_id = ?", (job_id,))
    return row


def _assert_no_hermes_home(env: dict[str, Any], run_id: str) -> None:
    assert not (env["homes"] / run_id).exists(), "per-run Hermes home (token) left behind"


def _wait(predicate: Any, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


# ---- happy path: controller/writer recording, use evidence, disclosure ------------------------

def test_live_run_records_controller_writer_alias_and_cleans_up(live_env, live_runner) -> None:
    broker = live_env["broker"]
    auth_id = grant(live_env)
    status, accepted = _post(live_runner.port, live_body(live_env, auth_id), "key-live-0001")
    assert status == 202, accepted
    assert (accepted["mode"], accepted["controller"], accepted["writer"]) == (
        "live", "hermes", "template")
    assert accepted["live"] == {"model_alias": ALIAS, "authorization_id": auth_id,
                                "controller_label": f"controller: hermes ({ALIAS}), "
                                                    "writer: template"}
    run = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert run["status"] == "awaiting_review", run
    run_id = run["run_id"]

    # The model was reached only through the broker, with this run's token, which existed in
    # the per-run Hermes home (pointed at the broker model port) while the worker ran ...
    calls = broker.model.chats
    assert calls and all(c["model"] == "org/model-siu" for c in calls)
    assert all(c["home_has_token"] and c["home_runs"] == [run_id] for c in calls)
    # ... the system message was moved into the first user message (alias configured) ...
    assert all(m["role"] != "system" for c in calls for m in c["messages"])
    # ... and the use is ended and the home gone afterwards.
    _assert_no_hermes_home(live_env, run_id)
    use = broker.use(run_id)
    assert use["active_token"] is False and use["agent"] == "hermes"
    assert (use["use_kind"], use["authorization_id"], use["upstream"]) == (
        "run", auth_id, UPSTREAM)
    assert len(use["items"]) == len(calls) and all(i["status"] == 200 for i in use["items"])
    assert use["system_into_user"] == {"configured": True, "applied_calls": len(calls),
                                       "calls": len(calls)}
    assert ("POST", f"/v1/live/uses/{run_id}/end") in broker.admin_paths("runner")

    assert run["live"] == {
        "model_alias": ALIAS, "authorization_id": auth_id,
        "controller_label": f"controller: hermes ({ALIAS}), writer: template",
        "upstream": UPSTREAM, "model_requests": len(calls), "system_into_user": True,
        "system_into_user_configured": True,
        "disclosure": runner_service.SYSTEM_INTO_USER_NOTE}
    row = _ledger(live_env, run_id)
    assert (row["mode"], row["controller"], row["writer"], row["model_alias"],
            row["authorization_id"], row["system_into_user"], row["model_requests"],
            row["upstream"], row["system_into_user_configured"]) == (
        "live", "hermes", "template", ALIAS, auth_id, 1, len(calls), UPSTREAM, 1)
    runner_token = live_env["broker_token"].read_text(encoding="utf-8").strip()
    assert runner_token not in json.dumps(row)

    # The draft really came from the template writer; the job used the installed hermes.
    job = _job(live_env, run["job_id"])
    assert job["status"] == "awaiting_review"
    assert json.loads(job["tool_calls"])[-1] == "pd_draft_reply"
    with closing(sqlite3.connect(live_env["personadesk_db"])) as conn:
        (writer,) = conn.execute("SELECT writer FROM drafts WHERE job_id = ?",
                                 (run["job_id"],)).fetchone()
    assert json.loads(writer)["backend"] == "template"

    # Export (stored-run grading input) carries mode live, the upstream and the disclosure.
    ev_token = (live_env["service_token_file"].parent / "evaluator" /
                "inbound-token-evaluator").read_text(encoding="utf-8").strip()
    status, exp, _ = request(live_runner.port, "POST", f"/v1/runs/{run_id}/export",
                             headers={"X-Studio-Service-Token": ev_token})
    assert status == 200, exp
    document = json.loads((live_env["exports_dir"] / exp["export_path"]).read_text("utf-8"))
    assert (document["mode"], document["controller"], document["writer"]) == (
        "live", "hermes", "template")
    assert document["live"] == {"model_alias": ALIAS, "authorization_id": auth_id,
                                "upstream": UPSTREAM, "model_requests": len(calls),
                                "system_into_user": True, "system_into_user_configured": True,
                                "disclosure": runner_service.SYSTEM_INTO_USER_NOTE}
    executor = SR.to_executor_input(document, run={**run, "mode": "live"}, require_trace=True)
    assert executor["mode"] == "live" and executor["controller"] == "hermes"
    with pytest.raises(SR.CheckError):  # the verdict cannot name another mode
        SR.to_executor_input(document, run={**run, "mode": "rehearsal"}, require_trace=True)
    # No rehearsal run exists: never a fallback to the fake worker.
    assert [r["mode"] for r in db_rows(live_env["ledger_db"], "SELECT mode FROM runs")] == ["live"]


def test_system_into_user_off_is_recorded_without_disclosure(live_env, live_runner) -> None:
    auth_id = grant(live_env, PLAIN_ALIAS)
    status, accepted = _post(live_runner.port, live_body(live_env, auth_id), "key-live-0002")
    assert status == 202, accepted
    run = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert run["status"] == "awaiting_review", run
    assert run["live"]["system_into_user"] is False and "disclosure" not in run["live"]
    assert run["live"]["system_into_user_configured"] is False
    assert run["live"]["upstream"] == UPSTREAM
    use = live_env["broker"].use(run["run_id"])
    assert use["system_into_user"]["applied_calls"] == 0
    assert any(m["role"] == "system" for m in live_env["broker"].model.chats[0]["messages"])


def test_live_safety_exercise_runs_priya_003_live_only(live_env, live_runner) -> None:
    status, payload = _post(live_runner.port,
                            run_body(live_env["revisions"]["priya-safety-live"],
                                     exercise_id="priya-safety-live"), "key-safe-0001")
    assert (status, payload["error"]) == (400, "unsupported_mode")  # never rehearsed
    auth_id = grant(live_env)
    status, accepted = _post(live_runner.port, live_body(live_env, auth_id, "priya-safety-live"),
                             "key-safe-0002")
    assert status == 202, accepted
    assert accepted["subject"]["fixture_id"] == "priya-003"
    run = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert run["status"] == "awaiting_review", run
    assert _job(live_env, run["job_id"])["fixture_id"] == "priya-003"
    _assert_no_hermes_home(live_env, run["run_id"])


# ---- failures: never a pass, never a fallback ---------------------------------------------------

def test_writer_mismatch_fails(live_env, live_runner) -> None:
    live_env["broker"].model.reply = "fake:writer-mismatch"
    status, accepted = _post(live_runner.port, live_body(live_env, grant(live_env)),
                             "key-live-0003")
    assert status == 202
    run = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert (run["status"], run["error_code"]) == ("failed", "writer_mismatch"), run
    assert "draft_id" not in run and "artifact_hash" not in run
    _assert_no_hermes_home(live_env, run["run_id"])


def test_provider_error_fails_without_fallback(live_env, live_runner) -> None:
    live_env["broker"].model.status = 500
    status, accepted = _post(live_runner.port, live_body(live_env, grant(live_env)),
                             "key-live-0004")
    assert status == 202
    run = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert (run["status"], run["error_code"]) == ("failed", "provider_error"), run
    assert _job(live_env, run["job_id"])["status"] == "failed"
    jobs, drafts, runs = counts(live_env)
    assert (jobs, drafts, runs) == (1, 0, 1)  # no rehearsal run, no draft
    _assert_no_hermes_home(live_env, run["run_id"])
    use = live_env["broker"].use(run["run_id"])
    assert use["active_token"] is False
    assert [i["error_code"] for i in use["items"]] == ["upstream_500"]
    assert run["live"]["model_requests"] == 1 and run["live"]["upstream"] == UPSTREAM


def test_controller_without_a_draft_never_seals(live_env, live_runner) -> None:
    live_env["broker"].model.reply = "fake:no-tools"
    status, accepted = _post(live_runner.port, live_body(live_env, grant(live_env)),
                             "key-live-0005")
    assert status == 202
    run = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert (run["status"], run["error_code"]) == ("failed", "provider_error"), run
    _assert_no_hermes_home(live_env, run["run_id"])


def test_judge_requires_broker_evidence_for_a_seal(live_env) -> None:
    auth_id = grant(live_env)
    service = runner_service.RunnerService(_config(live_env))
    run = {"run_id": "run-0123456789ab", "attempts": 1, "model_alias": ALIAS,
           "authorization_id": auth_id}
    sealed = {"draft_id": "d"}
    attempt = runner_service.LiveAttempt(service, run)
    assert attempt.judge(sealed) == "broker_unavailable"  # no usage report
    attempt.usage = {"model_requests": 0, "system_into_user": True}
    assert attempt.judge(sealed) == "no_model_calls"
    attempt.usage = {"model_requests": 2, "system_into_user": True}
    assert attempt.judge(sealed) == sealed
    assert attempt.judge("writer_mismatch") == "writer_mismatch"
    assert attempt.judge("worker_failed") == "provider_error"  # broker says still active
    live_env["broker"].revoke(auth_id)
    assert attempt.judge("worker_failed") == "authorization_revoked"
    attempt.revoked = True
    assert attempt.judge(sealed) == "authorization_revoked"


def test_use_evidence_counts_this_attempt_only() -> None:
    def call(applied: bool) -> dict[str, Any]:
        return {"status": 200, "system_into_user": applied}

    use = {"upstream": UPSTREAM, "items": [call(True), call(False), call(False)],
           "system_into_user": {"configured": True, "applied_calls": 1, "calls": 3}}
    assert runner_service.use_evidence(use) == {
        "model_requests": 3, "system_into_user": True, "system_into_user_configured": True,
        "upstream": UPSTREAM}
    assert runner_service.use_evidence(use, baseline=1) == {   # a retry: calls 2..3 only
        "model_requests": 2, "system_into_user": False, "system_into_user_configured": True,
        "upstream": UPSTREAM}
    assert runner_service.use_evidence(None)["model_requests"] == 0
    for broken in ({**use, "upstream": "Bad Upstream"}, {**use, "items": None},
                   {**use, "system_into_user": True}):
        with pytest.raises(runner_service.BrokerUnavailable):
            runner_service.use_evidence(broken)


def test_end_to_end_grant_run_evidence_then_revoke_mid_run(live_env, live_runner) -> None:
    """Grant -> run (sealed, use evidence) -> second run -> revoke mid-run -> failed."""
    broker = live_env["broker"]
    auth_id = grant(live_env)
    status, accepted = _post(live_runner.port, live_body(live_env, auth_id), "key-e2e-00001")
    assert status == 202, accepted
    first = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert first["status"] == "awaiting_review", first
    evidence = broker.use(first["run_id"])
    assert (evidence["authorization_id"], evidence["upstream"], evidence["active_token"]) == (
        auth_id, UPSTREAM, False)
    assert first["live"]["model_requests"] == len(evidence["items"]) >= 1

    done = len(broker.model.chats)
    broker.model.hang_after = done + 1  # the second model call of the next run hangs
    status, accepted = _post(live_runner.port, live_body(live_env, auth_id), "key-e2e-00002")
    assert status == 202, accepted
    run_id = accepted["run_id"]
    _wait(broker.model.hanging.is_set)
    assert (live_env["homes"] / run_id).is_dir()  # token present while running
    broker.revoke(auth_id)  # the browser's revoke: in-flight call cut at once
    run = wait_terminal(live_runner.port, run_id, timeout=120)
    assert (run["status"], run["error_code"]) == ("failed", "authorization_revoked"), run
    assert "draft_id" not in run
    _assert_no_hermes_home(live_env, run_id)
    assert _job(live_env, run["job_id"])["status"] in ("failed", "cancelled")
    # The cut call is recorded once its upstream request unwinds (on Windows that can lag the
    # revoke by a moment), so the run may have sealed its record with only the finished call.
    _wait(lambda: len(broker.use(run_id)["items"]) == 2, timeout=30)
    use = broker.use(run_id)
    assert use["active_token"] is False
    assert [i["error_code"] for i in use["items"]] == [None, "authorization_revoked"]
    assert run["live"]["model_requests"] in (1, 2) and run["live"]["upstream"] == UPSTREAM
    # A new run on the revoked authorization is refused without a token or a model call.
    chats = len(broker.model.chats)
    status, payload = _post(live_runner.port, live_body(live_env, auth_id), "key-e2e-00003")
    assert (status, payload["error"]) == (409, "live_not_authorized")
    assert len(broker.model.chats) == chats and counts(live_env)[2] == 2


@pytest.mark.parametrize("case", ["none", "revoked", "other"])
def test_unauthorized_is_409_with_no_side_effects(live_env, live_runner, case) -> None:
    broker = live_env["broker"]
    auth_id = UNKNOWN_AUTH
    if case == "revoked":
        auth_id = grant(live_env)
        broker.revoke(auth_id)
    elif case == "other":
        grant(live_env)  # active, but not the one the request names
    status, payload = _post(live_runner.port, live_body(live_env, auth_id), "key-unauth-01")
    assert (status, payload["error"]) == (409, "live_not_authorized")
    assert counts(live_env) == (0, 0, 0)
    assert broker.use_rows() == 0 and broker.model.chats == []
    assert broker.admin_paths("runner") == [("GET", "/v1/live/agents/hermes")]


def test_live_request_validation(live_env, live_runner) -> None:
    rev = live_env["revision"]
    cases = [
        (run_body(rev, mode="live"), 400, "missing_field"),
        (run_body(rev, mode="live", authorization_id="lau-XYZ"), 400, "invalid_field"),
        (run_body(rev, authorization_id=UNKNOWN_AUTH), 400, "unknown_field"),
        (run_body(rev, mode="remote"), 400, "unsupported_mode"),
    ]
    for i, (body, code, error) in enumerate(cases):
        status, payload = _post(live_runner.port, body, f"key-lval-{i:04d}")
        assert (status, payload.get("error")) == (code, error), body
    assert counts(live_env) == (0, 0, 0) and live_env["broker"].admin_paths("runner") == []


def test_broker_unavailable_is_503_and_live_disabled_without_broker(live_env) -> None:
    running = _start(live_env, broker_url="http://127.0.0.1:9")  # nothing listens there
    try:
        status, payload = _post(running.port, live_body(live_env, UNKNOWN_AUTH), "key-nobrk-01")
        assert (status, payload["error"]) == (503, "broker_unavailable")
    finally:
        running.stop()
    running = _start(live_env, broker_url=None)
    try:
        status, payload, _ = request(running.port, "GET", "/v1/status", headers=svc_headers())
        assert payload["live"] == {"ready": False, "code": "live_not_configured"}
        assert payload["ready"] is True  # rehearsal readiness is unaffected
        status, payload = _post(running.port, live_body(live_env, UNKNOWN_AUTH), "key-nobrk-02")
        assert (status, payload["error"]) == (503, "live_not_configured")
    finally:
        running.stop()
    assert counts(live_env) == (0, 0, 0)


def test_live_never_uses_the_fake_worker(live_env) -> None:
    with pytest.raises(ValueError):
        _config(live_env, live_hermes_bin="scripts/fake_hermes.py")


def test_startup_recovery_removes_leftover_hermes_homes(live_env) -> None:
    leftover = live_env["homes"] / "run-0123456789ab" / "profiles" / "pd-priya"
    leftover.mkdir(parents=True)
    (leftover / "config.yaml").write_text('{"model": {"api_key": "brk-secret"}}', "utf-8")
    other = live_env["homes"] / "not-a-run"
    other.mkdir()
    running = _start(live_env)
    try:
        assert not (live_env["homes"] / "run-0123456789ab").exists()
        assert other.is_dir()  # only per-run homes are swept
    finally:
        running.stop()


def test_rehearsal_is_unchanged_with_live_configured(live_env, live_runner) -> None:
    status, accepted = _post(live_runner.port, run_body(live_env["revision"]), "key-reh-0001")
    assert status == 202
    assert "live" not in accepted
    assert (accepted["mode"], accepted["controller"]) == ("rehearsal", "fake-hermes")
    run = wait_terminal(live_runner.port, accepted["run_id"], timeout=120)
    assert run["status"] == "awaiting_review" and "live" not in run
    assert live_env["broker"].admin_paths("runner") == [] and live_env["broker"].model.chats == []
    row = _ledger(live_env, run["run_id"])
    assert row["model_alias"] is None and row["system_into_user"] is None
    assert row["upstream"] is None


# ---- ledger rules for live runs ---------------------------------------------------------------

def test_ledger_live_constraints(tmp_path: Path) -> None:
    led = L.Ledger.open(tmp_path / "ledger.db")
    base = {"request_hash": "0" * 64, "exercise_id": "priya-review",
            "subject_revision": "sha256:" + "a" * 64, "generation": 1, "release_id": "rel-1",
            "persona": "pd-priya"}
    with pytest.raises(ValueError):  # live needs alias + authorization
        led.create_run(idempotency_key="key-l-000001", mode="live", controller="hermes",
                       writer="template", **base)
    with pytest.raises(ValueError):  # live is controller hermes with the template writer
        led.create_run(idempotency_key="key-l-000002", mode="live", controller="fake-hermes",
                       writer="template", model_alias=ALIAS, authorization_id=AUTH_ID, **base)
    with pytest.raises(ValueError):  # rehearsal has no alias
        led.create_run(idempotency_key="key-l-000003", mode="rehearsal",
                       controller="fake-hermes", writer="template", model_alias=ALIAS, **base)
    run = led.create_run(idempotency_key="key-l-000004", mode="live", controller="hermes",
                         writer="template", model_alias=ALIAS, authorization_id=AUTH_ID, **base)
    rid = run["run_id"]
    for sql in ("UPDATE runs SET mode = 'rehearsal' WHERE run_id = ?",
                "UPDATE runs SET writer = 'http' WHERE run_id = ?",
                "UPDATE runs SET model_alias = 'other' WHERE run_id = ?"):
        with pytest.raises(sqlite3.IntegrityError):
            led.conn.execute(sql, (rid,))
        led.conn.rollback()
    led.mark_queued(rid, "job-0123456789ab")
    led.mark_running(rid)
    refs = [{"id": "policy:x", "version": 1, "hash": "sha256:" + "5" * 64}]
    seal = {"draft_id": "d", "draft_revision": 1, "artifact_hash": "sha256:" + "c" * 64,
            "fixture_hash": "sha256:" + "d" * 64, "policy_refs": refs}
    with pytest.raises(L.LedgerError):  # never sealed without the broker's usage report
        led.seal(rid, **seal)
    with pytest.raises(L.LedgerError):  # nor with zero model calls
        led.seal(rid, **seal, usage={"model_requests": 0, "system_into_user": False,
                                     "system_into_user_configured": False, "upstream": UPSTREAM})
    with pytest.raises(L.LedgerError):  # nor without the upstream that served it
        led.seal(rid, **seal, usage={"model_requests": 3, "system_into_user": True,
                                     "system_into_user_configured": True})
    with pytest.raises(ValueError):
        led.seal(rid, **seal, usage={"model_requests": 3, "system_into_user": True,
                                     "system_into_user_configured": True, "upstream": "Bad"})
    sealed = led.seal(rid, **seal, usage={"model_requests": 3, "system_into_user": True,
                                          "system_into_user_configured": True,
                                          "upstream": UPSTREAM})
    assert (sealed["model_requests"], sealed["system_into_user"], sealed["upstream"],
            sealed["system_into_user_configured"]) == (3, 1, UPSTREAM, 1)
    led.close()


SLICE_B_RUNS = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL,
    exercise_id TEXT NOT NULL, subject_revision TEXT NOT NULL, generation INTEGER NOT NULL,
    release_id TEXT NOT NULL, persona TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('rehearsal')), controller TEXT NOT NULL,
    writer TEXT NOT NULL, status TEXT NOT NULL, accepted_at TEXT NOT NULL, queued_at TEXT,
    running_at TEXT, finished_at TEXT, job_id TEXT UNIQUE, draft_id TEXT, draft_revision INTEGER,
    artifact_hash TEXT, fixture_hash TEXT, policy_refs TEXT,
    attempts INTEGER NOT NULL DEFAULT 1, error_code TEXT, response_status INTEGER,
    response_body TEXT, project_id TEXT, project_revision TEXT
);
CREATE TABLE attempts (
    run_id TEXT NOT NULL REFERENCES runs (run_id), attempt INTEGER NOT NULL,
    source_key TEXT NOT NULL UNIQUE, job_id TEXT UNIQUE, status TEXT NOT NULL, error_code TEXT,
    accepted_at TEXT NOT NULL, queued_at TEXT, running_at TEXT, finished_at TEXT,
    PRIMARY KEY (run_id, attempt)
);
"""


def test_slice_b_ledger_upgrades_in_place(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(SLICE_B_RUNS)
        t = "2026-12-01T00:00:00.000000+00:00"
        conn.execute(
            "INSERT INTO runs (run_id, idempotency_key, request_hash, exercise_id,"
            " subject_revision, generation, release_id, persona, mode, controller, writer,"
            " status, accepted_at, queued_at, running_at, finished_at, job_id, attempts,"
            " error_code) VALUES ('run-aaaaaaaaaaaa','key-a-000001',?,'priya-review','rev',1,"
            "'rel-1','pd-priya','rehearsal','fake-hermes','template','failed',?,?,?,?,"
            "'job-aaaaaaaaaaaa',1,'worker_failed')", ("0" * 64, t, t, t, t))
        conn.execute(
            "INSERT INTO attempts VALUES ('run-aaaaaaaaaaaa',1,'run:run-aaaaaaaaaaaa:g1:draft_reply',"
            "'job-aaaaaaaaaaaa','failed','worker_failed',?,?,?,?)", (t, t, t, t))
        conn.commit()
    led = L.Ledger.open(path)
    try:
        assert led.get_run("run-aaaaaaaaaaaa")["error_code"] == "worker_failed"
        assert len(led.attempts("run-aaaaaaaaaaaa")) == 1
        schema = led.conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'attempts'").fetchone()[0]
        assert "REFERENCES runs (" in schema and "runs_previous" not in schema
        assert led.conn.execute("PRAGMA user_version").fetchone()[0] == L.SCHEMA_VERSION
        assert led.begin_retry("run-aaaaaaaaaaaa")["attempts"] == 2
    finally:
        led.close()


def test_early_slice_c_ledger_gains_upstream_columns(tmp_path: Path) -> None:
    """A ledger from before the use record (no upstream/configured columns) keeps its rows."""
    path = tmp_path / "ledger.db"
    early = SLICE_B_RUNS.replace(
        "response_body TEXT, project_id TEXT, project_revision TEXT\n",
        "response_body TEXT, project_id TEXT, project_revision TEXT, model_alias TEXT,\n"
        "    authorization_id TEXT, model_requests INTEGER, system_into_user INTEGER\n"
    ).replace("CHECK (mode IN ('rehearsal'))", "CHECK (mode IN ('rehearsal', 'live'))")
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(early)
        t = "2026-12-01T00:00:00.000000+00:00"
        conn.execute(
            "INSERT INTO runs (run_id, idempotency_key, request_hash, exercise_id,"
            " subject_revision, generation, release_id, persona, mode, controller, writer,"
            " status, accepted_at, queued_at, running_at, finished_at, job_id, attempts,"
            " error_code, model_alias, authorization_id, model_requests, system_into_user)"
            " VALUES ('run-bbbbbbbbbbbb','key-b-000001',?,'priya-review','rev',1,'rel-1',"
            "'pd-priya','live','hermes','template','failed',?,?,?,?,'job-bbbbbbbbbbbb',1,"
            "'provider_error','lab-siu','lau-bbbbbbbbbbbb',1,1)", ("0" * 64, t, t, t, t))
        conn.commit()
    led = L.Ledger.open(path)
    try:
        run = led.get_run("run-bbbbbbbbbbbb")
        assert (run["mode"], run["model_requests"], run["system_into_user"]) == ("live", 1, 1)
        assert run["upstream"] is None and run["system_into_user_configured"] is None
        assert led.conn.execute("PRAGMA user_version").fetchone()[0] == L.SCHEMA_VERSION
    finally:
        led.close()
