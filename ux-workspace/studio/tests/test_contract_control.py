"""Control sidecar: browser-facing contract §1 behind the WebUI proxy (T-A02, T-A15, T-A22)."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest
import registry
from studio_testlib import (
    REPO_ROOT,
    SERVICE_TOKEN,
    SIDECAR_TOKEN,
    Running,
    control_sidecar,
    counts,
    request,
    run_body,
    start_runner,
)

TOKEN_HEADER = "X-Hermes-Sidecar-Token"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_sidecar(env: dict[str, Any], runner_url: str, *, token: str | None = SIDECAR_TOKEN,
                   service_token_file: Path | None = None) -> Running:
    token_file = env["tmp"] / "webui-state" / "sidecar-auth" / "aetherworks-studio.token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    if token is not None:
        token_file.write_text(token, encoding="utf-8")
    config = control_sidecar.SidecarConfig(
        token_file=token_file,
        runner_url=runner_url,
        service_token_file=service_token_file or env["service_token_file"],
        repo_root=REPO_ROOT,
        inventory_path=env["inventory"],
        personadesk_db=env["personadesk_db"],
    )
    return Running(control_sidecar.make_server(config, 0))


@pytest.fixture
def stack(studio_env, runner):
    sidecar = _start_sidecar(studio_env, f"http://127.0.0.1:{runner.port}")
    yield {"env": studio_env, "runner": runner, "sidecar": sidecar}
    sidecar.stop()


def h(key: str | None = None, token: str = SIDECAR_TOKEN) -> dict[str, str]:
    headers = {TOKEN_HEADER: token}
    if key is not None:
        headers.update({"Content-Type": "application/json", "Idempotency-Key": key})
    return headers


def _wait(port: int, run_id: str) -> dict[str, Any]:
    import time

    for _ in range(1200):
        status, run, _ = request(port, "GET", f"/v1/runs/{run_id}", headers=h())
        assert status == 200
        if run["status"] in ("awaiting_review", "failed", "interrupted"):
            return run
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_token_file_location_matches_webui_convention(tmp_path: Path) -> None:
    env = {"HERMES_WEBUI_STATE_DIR": str(tmp_path)}
    assert control_sidecar.resolve_token_file(env) == (
        tmp_path / "sidecar-auth" / "aetherworks-studio.token")
    explicit = {"HERMES_EXT_SIDECAR_TOKEN_FILE": str(tmp_path / "x.token"),
                "HERMES_WEBUI_STATE_DIR": str(tmp_path / "ignored")}
    assert control_sidecar.resolve_token_file(explicit) == tmp_path / "x.token"
    assert control_sidecar.TOKEN_HEADER == TOKEN_HEADER
    assert control_sidecar.DEFAULT_PORT == 8767


def test_sidecar_binds_loopback_only(studio_env) -> None:
    sidecar = _start_sidecar(studio_env, "http://127.0.0.1:9")
    try:
        assert sidecar.server.server_address[0] == "127.0.0.1"
    finally:
        sidecar.stop()


@pytest.mark.parametrize("headers", [{}, {TOKEN_HEADER: "wrong-token-123456"},
                                     {TOKEN_HEADER: SIDECAR_TOKEN + "x"},
                                     {"X-Studio-Service-Token": SERVICE_TOKEN}])
def test_token_v1_required(stack, headers) -> None:
    port = stack["sidecar"].port
    for method, path in (("GET", "/v1/catalog"), ("GET", "/v1/readiness"), ("GET", "/v1/runs"),
                         ("GET", "/v1/runs/run-0123456789ab"), ("POST", "/v1/runs")):
        status, payload, _ = request(port, method, path, headers=headers)
        assert status == 401, (method, path, payload)
    status, payload, hdrs = request(port, "GET", "/health")
    assert status == 200 and hdrs.get("Access-Control-Allow-Origin") == "*"
    assert counts(stack["env"]) == (0, 0, 0)


def test_token_not_provisioned_is_503(studio_env) -> None:
    sidecar = _start_sidecar(studio_env, "http://127.0.0.1:9", token=None)
    try:
        assert request(sidecar.port, "GET", "/v1/catalog", headers=h())[0] == 503
    finally:
        sidecar.stop()


def test_allowlist_404_and_405(stack) -> None:
    port = stack["sidecar"].port
    for path in ("/v1/nope", "/v1/runs/../catalog", "/v1/runs/not-a-run", "/v1/status",
                 "/v1/workshops", "/v2/catalog"):
        assert request(port, "GET", path, headers=h())[0] == 404, path
    for method in ("PUT", "PATCH", "DELETE"):
        for path in ("/v1/catalog", "/v1/runs", "/v1/runs/run-0123456789ab"):
            status, _, headers = request(port, method, path, headers=h())
            assert status == 405, (method, path)
    for path in ("/v1/catalog", "/v1/readiness", "/v1/runs/run-0123456789ab"):
        status, _, headers = request(port, "POST", path, headers=h("key-00000001"), body="{}")
        assert status == 405, path
        assert headers.get("Allow") == "GET"
    assert request(port, "GET", "/v1/runs/run-0123456789ab", headers=h())[0] == 404


def test_post_requires_json_and_key_before_forwarding(stack) -> None:
    port = stack["sidecar"].port
    rev = stack["env"]["revision"]
    headers = h("key-00000001")
    headers["Content-Type"] = "text/plain"
    assert request(port, "POST", "/v1/runs", headers=headers, body=run_body(rev))[0] == 415
    headers = h()
    headers["Content-Type"] = "application/json"
    status, payload, _ = request(port, "POST", "/v1/runs", headers=headers, body=run_body(rev))
    assert (status, payload["error"]) == (400, "invalid_idempotency_key")
    assert request(port, "POST", "/v1/runs", headers=h("bad key"), body=run_body(rev))[0] == 400
    status, _, _ = request(port, "POST", "/v1/runs", headers=h("key-big-000001"),
                           body="{" + " " * 5000 + "}")
    assert status == 413
    assert counts(stack["env"]) == (0, 0, 0)


def test_contract_status_codes_through_sidecar(stack) -> None:
    port = stack["sidecar"].port
    rev = stack["env"]["revision"]
    cases = [
        (run_body(rev, extra=1), 400, "unknown_field"),
        (run_body(rev, exercise_id="nope"), 400, "unknown_exercise"),
        (run_body(rev, mode="live"), 400, "unsupported_mode"),
        (run_body("sha256:" + "f" * 64), 409, "stale_revision"),
    ]
    for i, (body, code, error) in enumerate(cases):
        status, payload, _ = request(port, "POST", "/v1/runs", headers=h(f"key-sc-{i:06d}"),
                                     body=body)
        assert (status, payload.get("error")) == (code, error)
    assert counts(stack["env"]) == (0, 0, 0)


def test_run_through_sidecar_replay_and_conflict(stack) -> None:
    port = stack["sidecar"].port
    env = stack["env"]
    rev = env["revision"]
    status, first, _ = request(port, "POST", "/v1/runs", headers=h("key-side-00001"),
                               body=run_body(rev))
    assert status == 202 and first["status"] == "queued" and first["persona"] == "pd-priya"
    run = _wait(port, first["run_id"])
    assert run["status"] == "awaiting_review" and run["job_id"].startswith("job-")
    status, again, _ = request(port, "POST", "/v1/runs", headers=h("key-side-00001"),
                               body=run_body(rev))
    assert (status, again) == (202, first)
    status, conflict, _ = request(port, "POST", "/v1/runs", headers=h("key-side-00001"),
                                  body=run_body("sha256:" + "e" * 64))
    assert (status, conflict["error"]) == (409, "idempotency_conflict")
    status, listed, _ = request(port, "GET", "/v1/runs?limit=10", headers=h())
    assert status == 200 and [r["run_id"] for r in listed["runs"]] == [first["run_id"]]
    assert request(port, "GET", "/v1/runs?limit=99", headers=h())[0] == 400
    assert counts(env)[0] == 1 and counts(env)[2] == 1


def test_runner_busy_through_sidecar(stack) -> None:
    runner = stack["runner"]
    assert runner.service.try_claim_slot()
    try:
        status, payload, _ = request(stack["sidecar"].port, "POST", "/v1/runs",
                                     headers=h("key-busy-side1"),
                                     body=run_body(stack["env"]["revision"]))
        assert (status, payload["error"]) == (409, "runner_busy")
    finally:
        runner.service.release_slot()
    assert counts(stack["env"])[2] == 0


def test_wrong_service_token_is_not_reported_as_browser_auth(studio_env, runner) -> None:
    bad = studio_env["tmp"] / "bad.token"
    bad.write_text("not-the-service-token-xx", encoding="utf-8")
    sidecar = _start_sidecar(studio_env, f"http://127.0.0.1:{runner.port}",
                             service_token_file=bad)
    try:
        status, payload, _ = request(sidecar.port, "GET", "/v1/runs", headers=h())
        assert (status, payload["error"]) == (502, "runner_auth_failed")
    finally:
        sidecar.stop()


def test_runner_unavailable(studio_env) -> None:
    sidecar = _start_sidecar(studio_env, f"http://127.0.0.1:{_free_port()}")
    try:
        port = sidecar.port
        status, payload, _ = request(port, "POST", "/v1/runs", headers=h("key-down-00001"),
                                     body=run_body(studio_env["revision"]))
        assert status == 503 and payload["error"] == "runner_unavailable" and payload["reason"]
        assert request(port, "GET", "/v1/runs", headers=h())[0] == 503
        status, ready, _ = request(port, "GET", "/v1/readiness", headers=h())
        assert status == 200
        assert ready["rehearsal"]["state"] == "error"
        assert ready["rehearsal"]["code"] == "runner_unavailable"
        status, cat, _ = request(port, "GET", "/v1/catalog", headers=h())
        assert status == 200 and cat["kpis"]["live_runnable"]["value"] == 0
    finally:
        sidecar.stop()


def test_readiness_and_catalog_when_ready(stack) -> None:
    port = stack["sidecar"].port
    status, ready, _ = request(port, "GET", "/v1/readiness", headers=h())
    assert status == 200, ready
    assert ready["release_id"] == "rel-test-0001"
    assert ready["rehearsal"] == {"state": "ready", "code": "ok", "repair": None}
    for area in ("authoring", "evaluation", "live", "telemetry", "quota"):
        assert ready[area]["state"] == "disabled"
    status, cat, _ = request(port, "GET", "/v1/catalog", headers=h())
    assert status == 200
    live = [e for e in cat["entries"] if e["launchable"]]
    assert [e["exercise_id"] for e in live] == ["priya-review"]
    reg = registry.load_registry(inventory_path=stack["env"]["inventory"])
    assert live[0]["starter_revision"] == reg.exercises["priya-review"].starter_revision
    assert cat["release_id"] == "rel-test-0001"


def test_browsing_never_changes_counts(stack) -> None:
    port = stack["sidecar"].port
    env = stack["env"]
    request(port, "POST", "/v1/runs", headers=h("key-brw-000001"), body=run_body(env["revision"]))
    run_id = request(port, "GET", "/v1/runs", headers=h())[1]["runs"][0]["run_id"]
    _wait(port, run_id)
    before = counts(env)
    for _ in range(3):
        for path in ("/v1/catalog", "/v1/readiness", "/v1/runs", f"/v1/runs/{run_id}", "/health"):
            assert request(port, "GET", path, headers=h())[0] == 200, path
    assert counts(env) == before


def test_responses_are_small_and_never_carry_secrets(stack) -> None:
    port = stack["sidecar"].port
    env = stack["env"]
    request(port, "POST", "/v1/runs", headers=h("key-sec-000001"), body=run_body(env["revision"]))
    run_id = request(port, "GET", "/v1/runs", headers=h())[1]["runs"][0]["run_id"]
    _wait(port, run_id)
    for path in ("/v1/catalog", "/v1/readiness", "/v1/runs", f"/v1/runs/{run_id}"):
        import json

        _, payload, _ = request(port, "GET", path, headers=h())
        text = json.dumps(payload)
        assert len(text.encode()) < 64 * 1024
        assert SERVICE_TOKEN not in text and SIDECAR_TOKEN not in text
        assert str(env["tmp"]) not in text and "KI-2211" not in text


def test_runner_never_calls_reconcile() -> None:
    source = (REPO_ROOT / "ux-workspace" / "studio" / "control" / "runner_service.py").read_text(
        encoding="utf-8")
    assert "reconcile(" not in source and "import reconcile" not in source


def test_start_runner_helper_uses_service_token(studio_env) -> None:
    # Sanity: a runner started with another token file rejects the sidecar's token.
    other = studio_env["tmp"] / "other.token"
    other.write_text("another-service-token-xx", encoding="utf-8")
    running = start_runner(studio_env, service_token_file=other)
    sidecar = _start_sidecar(studio_env, f"http://127.0.0.1:{running.port}")
    try:
        assert request(sidecar.port, "GET", "/v1/runs", headers=h())[0] == 502
    finally:
        sidecar.stop()
        running.stop()
