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
        (run_body(rev, mode="live"), 400, "missing_field"),  # slice C: needs authorization_id
        (run_body(rev, mode="remote"), 400, "unsupported_mode"),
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


# ---- slice B: upstream table §9, new paths and methods (T-B18) ---------------------------------

PRJ = "prj-0123456789ab"
SHA = "a" * 40
EVL = "evl-0123456789ab"


@pytest.fixture
def b_stack(studio_env):
    from studio_testlib import FakeUpstream

    fake_runner, prj, evl = FakeUpstream(), FakeUpstream(), FakeUpstream()
    tmp = studio_env["tmp"]
    token_file = tmp / "webui-state" / "sidecar-auth" / "aetherworks-studio.token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(SIDECAR_TOKEN, encoding="utf-8")
    prj_tok = tmp / "prj-secret" / "inbound-token-control"
    evl_tok = tmp / "evl-secret" / "inbound-token-control"
    for path, value in ((prj_tok, "prj-token-" + "1" * 30), (evl_tok, "evl-token-" + "2" * 30)):
        path.parent.mkdir(parents=True)
        path.write_text(value, encoding="utf-8")
    config = control_sidecar.SidecarConfig(
        token_file=token_file, runner_url=fake_runner.url,
        service_token_file=studio_env["service_token_file"], repo_root=REPO_ROOT,
        inventory_path=studio_env["inventory"], personadesk_db=studio_env["personadesk_db"],
        projects_url=prj.url, projects_token_file=prj_tok,
        evaluator_url=evl.url, evaluator_token_file=evl_tok)
    sidecar = Running(control_sidecar.make_server(config, 0))
    yield {"port": sidecar.port, "runner": fake_runner, "prj": prj, "evl": evl}
    sidecar.stop()
    for fake in (fake_runner, prj, evl):
        fake.stop()


# (method, browser path, upstream name, upstream path)
B_ROUTES = [
    ("POST", "/v1/runs/run-0123456789ab/stop", "runner", None),
    ("POST", "/v1/runs/run-0123456789ab/retry", "runner", None),
    ("POST", "/v1/exercises/priya-review/reset", "runner", None),
    ("GET", "/v1/starters", "prj", None),
    ("GET", "/v1/forge", "prj", None),
    ("GET", "/v1/projects", "prj", None),
    ("POST", "/v1/projects", "prj", None),
    ("GET", f"/v1/projects/{PRJ}", "prj", None),
    ("POST", f"/v1/projects/{PRJ}/revisions", "prj", None),
    ("GET", f"/v1/projects/{PRJ}/revisions/{SHA}/diff?against=parent",
     "prj", f"/v1/projects/{PRJ}/revisions/{SHA}/diff?against=parent"),
    ("GET", f"/v1/projects/{PRJ}/revisions/{SHA}/diff?against=starter", "prj", None),
    ("GET", f"/v1/projects/{PRJ}/revisions/{SHA}/preview", "prj", None),
    ("POST", f"/v1/projects/{PRJ}/export", "prj", None),
    ("POST", f"/v1/projects/{PRJ}/delete-preview", "prj", None),
    ("POST", f"/v1/projects/{PRJ}/delete", "prj", None),
    ("POST", "/v1/checks", "evl", None),
    ("GET", f"/v1/checks/{EVL}", "evl", None),
    ("GET", f"/v1/checks?project_id={PRJ}&revision={SHA}", "evl", None),
    ("GET", "/v1/checks?run_id=run-0123456789ab", "evl", None),
    ("GET", f"/v1/eligibility?project_id={PRJ}&revision={SHA}", "evl", None),
    ("GET", f"/v1/eligibility?project_id={PRJ}&revision={SHA}&run_id=run-0123456789ab",
     "evl", None),
]


def test_b_routes_reach_their_upstream_with_the_same_path(b_stack) -> None:
    port = b_stack["port"]
    for i, (method, path, name, upstream_path) in enumerate(B_ROUTES):
        before = {n: len(b_stack[n].calls) for n in ("runner", "prj", "evl")}
        headers = h(f"key-route-{i:04d}") if method == "POST" else h()
        status, payload, _ = request(port, method, path, headers=headers,
                                     body="{}" if method == "POST" else None)
        assert status == 200, (path, payload)
        after = {n: len(b_stack[n].calls) for n in ("runner", "prj", "evl")}
        assert after[name] == before[name] + 1, path
        assert all(after[n] == before[n] for n in after if n != name), path
        call = b_stack[name].calls[-1]
        assert (call["method"], call["path"]) == (method, upstream_path or path)
        if method == "POST":
            assert call["headers"]["Idempotency-Key"] == f"key-route-{i:04d}"
            assert call["body"] == b"{}"
        assert "X-Hermes-Sidecar-Token" not in call["headers"]


@pytest.mark.parametrize("path", [
    f"/v1/projects/{PRJ}/revisions/{SHA}/diff",
    f"/v1/projects/{PRJ}/revisions/{SHA}/diff?against=head",
    f"/v1/projects/{PRJ}/revisions/{SHA}/diff?against=parent&against=starter",
    f"/v1/projects/{PRJ}/revisions/{SHA}/diff?against=parent&x=1",
    "/v1/checks?project_id=" + PRJ,
    f"/v1/checks?project_id={PRJ}&revision=xyz",
    f"/v1/checks?run_id=run-0123456789ab&project_id={PRJ}&revision={SHA}",
    "/v1/checks?run_id=bad",
    "/v1/starters?x=1",
    f"/v1/projects/{PRJ}?verbose=1",
    "/v1/eligibility",
    f"/v1/eligibility?project_id={PRJ}",
    f"/v1/eligibility?project_id={PRJ}&revision={SHA}&run_id=x",
    f"/v1/eligibility?project_id={PRJ}&revision={SHA}&destination=x",
], ids=lambda p: f"q{len(p)}-{sum(map(ord, p)) % 9973}")
def test_b_queries_are_strict(b_stack, path) -> None:
    status, payload, _ = request(b_stack["port"], "GET", path, headers=h())
    assert status == 400, (path, payload)
    assert not b_stack["prj"].calls and not b_stack["evl"].calls


def test_b_unknown_paths_and_methods(b_stack) -> None:
    port = b_stack["port"]
    for path in ("/v1/projects/prj-XYZ", f"/v1/projects/{PRJ}/revisions/{SHA[:-1]}/diff",
                 f"/v1/projects/{PRJ}/../{PRJ}", "/v1/checks/evl-1", "/v1/proposals",
                 "/v1/exercises/priya-review", "/v1/exercises/Bad/reset",
                 f"/v1/projects/{PRJ}/revisions/{SHA}", "/v1/live", "/v1/deliveries",
                 "/v1/runs/run-0123456789ab/export", "/v1/subjects/x/deleted"):
        assert request(port, "GET", path, headers=h())[0] == 404, path
    for method, path, allow in (
        ("GET", "/v1/runs/run-0123456789ab/stop", "POST"),
        ("GET", "/v1/exercises/priya-review/reset", "POST"),
        ("POST", "/v1/starters", "GET"),
        ("DELETE", f"/v1/projects/{PRJ}", "GET"),
        ("PUT", "/v1/projects", "GET, POST"),
        ("GET", f"/v1/projects/{PRJ}/delete", "POST"),
        ("POST", f"/v1/checks/{EVL}", "GET"),
    ):
        status, _, headers = request(port, method, path, headers=h("key-mth-00001"), body="{}")
        assert status == 405 and headers.get("Allow") == allow, (method, path)
    assert not b_stack["prj"].calls and not b_stack["evl"].calls
    assert not b_stack["runner"].calls


def test_b_posts_need_json_key_and_size(b_stack) -> None:
    port = b_stack["port"]
    path = f"/v1/projects/{PRJ}/revisions"
    headers = h()
    headers["Content-Type"] = "application/json"
    assert request(port, "POST", path, headers=headers, body="{}")[1]["error"] == \
        "invalid_idempotency_key"
    headers = h("key-size-00001")
    headers["Content-Type"] = "text/plain"
    assert request(port, "POST", path, headers=headers, body="{}")[0] == 415
    # A brief + criteria body fits; the cap for authoring bodies is 16 KiB, runs keep 1 KiB.
    assert request(port, "POST", "/v1/projects", headers=h("key-size-00002"),
                   body="{" + " " * 8000 + "}")[0] == 200
    assert request(port, "POST", "/v1/projects", headers=h("key-size-00003"),
                   body="{" + " " * 17000 + "}")[0] == 413
    assert request(port, "POST", "/v1/runs/run-0123456789ab/retry",
                   headers=h("key-size-00004"), body="{" + " " * 2000 + "}")[0] == 413
    assert len(b_stack["prj"].calls) == 1


def test_b_response_caps(b_stack) -> None:
    port = b_stack["port"]
    diff = f"/v1/projects/{PRJ}/revisions/{SHA}/diff"
    b_stack["prj"].responses[("GET", diff)] = (200, {"diff": "x" * 200_000})
    assert request(port, "GET", diff + "?against=parent", headers=h())[0] == 200
    b_stack["prj"].responses[("GET", diff)] = (200, {"diff": "x" * 300_000})
    status, payload, _ = request(port, "GET", diff + "?against=parent", headers=h())
    assert (status, payload["error"]) == (502, "projects_response_too_large")
    b_stack["prj"].responses[("GET", "/v1/starters")] = (200, {"x": "y" * 70_000})
    status, payload, _ = request(port, "GET", "/v1/starters", headers=h())
    assert (status, payload["error"]) == (502, "projects_response_too_large")


def test_b_upstream_statuses_are_sanitized(b_stack) -> None:
    port = b_stack["port"]
    prj = b_stack["prj"]
    for upstream, expected in ((201, 201), (409, 409), (422, 422), (404, 404),
                               (401, 502), (403, 502), (500, 502), (418, 502)):
        prj.responses[("GET", "/v1/forge")] = (upstream, {"error": "e", "secret": "s"})
        status, payload, _ = request(port, "GET", "/v1/forge", headers=h())
        assert status == expected, upstream
        if expected == 502:
            assert "secret" not in payload
    prj.responses[("GET", "/v1/forge")] = (200, b"not json")
    status, payload, _ = request(port, "GET", "/v1/forge", headers=h())
    assert (status, payload["error"]) == (502, "projects_bad_response")


def test_bound_run_gets_the_head_from_the_project_service(b_stack) -> None:
    port = b_stack["port"]
    fake_runner, prj = b_stack["runner"], b_stack["prj"]
    fake_runner.responses[("POST", "/v1/runs")] = (202, {"run_id": "run-0123456789ab"})
    body = {"exercise_id": "priya-review", "subject_revision": "r", "mode": "rehearsal",
            "project_id": PRJ, "project_revision": SHA}
    prj.responses[("GET", f"/v1/projects/{PRJ}")] = (200, {"project_id": PRJ,
                                                          "head_revision": "b" * 40})
    spoof = h("key-head-00001")
    spoof["X-Studio-Project-Head"] = SHA  # never trusted from the browser
    assert request(port, "POST", "/v1/runs", headers=spoof, body=body)[0] == 202
    call = fake_runner.calls[-1]
    assert call["headers"]["X-Studio-Project-Head"] == "b" * 40
    assert prj.calls[-1]["path"] == f"/v1/projects/{PRJ}"
    prj.responses[("GET", f"/v1/projects/{PRJ}")] = (404, {"error": "unknown_project"})
    request(port, "POST", "/v1/runs", headers=h("key-head-00002"), body=body)
    assert fake_runner.calls[-1]["headers"]["X-Studio-Project-Head"] == "unknown"
    prj.responses[("GET", f"/v1/projects/{PRJ}")] = (500, {})
    request(port, "POST", "/v1/runs", headers=h("key-head-00003"), body=body)
    assert "X-Studio-Project-Head" not in fake_runner.calls[-1]["headers"]
    # Unbound runs never consult the project service.
    calls = len(prj.calls)
    request(port, "POST", "/v1/runs", headers=h("key-head-00004"),
            body={"exercise_id": "priya-review", "subject_revision": "r", "mode": "rehearsal"})
    assert len(prj.calls) == calls
    assert "X-Studio-Project-Head" not in fake_runner.calls[-1]["headers"]


# ---- project export: the one binary response (application/zip) --------------------------------

def _raw_post(port: int, path: str, key: str) -> tuple[int, bytes, dict[str, str]]:
    import http.client
    from contextlib import closing
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=30)) as conn:
        conn.request("POST", path, body=b"{}", headers=h(key))
        resp = conn.getresponse()
        return resp.status, resp.read(), dict(resp.getheaders())


def test_export_zip_is_relayed_as_bytes_with_a_route_derived_filename(b_stack) -> None:
    data = b"PK" + bytes(range(256)) * 8
    b_stack["prj"].responses[("POST", f"/v1/projects/{PRJ}/export")] = (
        200, data, "application/zip")
    status, body, headers = _raw_post(b_stack["port"], f"/v1/projects/{PRJ}/export", "key-exp-1")
    assert status == 200 and body == data
    assert headers["Content-Type"] == "application/zip"
    assert headers["Content-Disposition"] == f'attachment; filename="{PRJ}.zip"'
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_export_error_stays_json(b_stack) -> None:
    b_stack["prj"].responses[("POST", f"/v1/projects/{PRJ}/export")] = (
        404, {"error": "project_not_found"})
    status, payload, _ = request(b_stack["port"], "POST", f"/v1/projects/{PRJ}/export",
                                 headers=h("key-exp-2"), body="{}")
    assert (status, payload) == (404, {"error": "project_not_found"})


def test_zip_is_relayed_only_on_the_export_route(b_stack) -> None:
    b_stack["prj"].responses[("POST", f"/v1/projects/{PRJ}/delete")] = (
        200, b"PKzip", "application/zip")
    status, payload, _ = request(b_stack["port"], "POST", f"/v1/projects/{PRJ}/delete",
                                 headers=h("key-exp-3"), body="{}")
    assert (status, payload) == (502, {"error": "projects_bad_response"})


def test_oversize_export_is_refused(b_stack) -> None:
    big = b"PK" + b"x" * (control_sidecar.MAX_EXPORT_RESPONSE_BYTES + 1)
    b_stack["prj"].responses[("POST", f"/v1/projects/{PRJ}/export")] = (
        200, big, "application/zip")
    status, payload, _ = request(b_stack["port"], "POST", f"/v1/projects/{PRJ}/export",
                                 headers=h("key-exp-4"), body="{}")
    assert (status, payload["error"]) == (502, "projects_response_too_large")


def test_readiness_probes_the_slice_b_upstreams(b_stack) -> None:
    before = (len(b_stack["prj"].calls), len(b_stack["evl"].calls))
    status, payload, _ = request(b_stack["port"], "GET", "/v1/readiness", headers=h())
    assert status == 200
    assert len(b_stack["prj"].calls) > before[0] and len(b_stack["evl"].calls) > before[1]
    assert {"forge", "ide", "preview", "evaluation"} <= set(payload.get("areas", payload))


def test_starters_bare_list_is_relayed(b_stack) -> None:
    # contracts §10: GET starters answers a bare array.
    starters = [{"starter_id": "review-panel", "starter_commit": "b" * 40}]
    b_stack["prj"].responses[("GET", "/v1/starters")] = (200, starters)
    status, payload, _ = request(b_stack["port"], "GET", "/v1/starters", headers=h())
    assert (status, payload) == (200, starters)


@pytest.mark.parametrize("path,body", [
    ("/v1/projects", [{"project_id": PRJ}]),       # list only where the contract says so
    ("/v1/starters", ["not-an-object"]),
    ("/v1/starters", 42),
])
def test_unexpected_json_shapes_are_bad_responses(b_stack, path, body) -> None:
    b_stack["prj"].responses[("GET", path)] = (200, body)
    status, payload, _ = request(b_stack["port"], "GET", path, headers=h())
    assert (status, payload) == (502, {"error": "projects_bad_response"})
