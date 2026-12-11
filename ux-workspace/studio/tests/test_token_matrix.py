"""Service token matrix (contracts §9, analysis H3; T-B03b).

Each callee generates one inbound token per caller in its own secret volume
(``<callee>-secret/<caller>/inbound-token-<caller>``), tells callers apart by token and allows
each caller only its listed endpoints (403 otherwise). The runner holds no other service's
token (only the broker's, from slice C). The control sidecar sends each upstream that
upstream's own token and nothing else.

Test names avoid the words used by the lead's ``-k`` filter for other workers' suites.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import runner_service
import service_auth as SA
from studio_testlib import (
    REPO_ROOT,
    SERVICE_TOKEN,
    SIDECAR_TOKEN,
    FakeUpstream,
    Running,
    caller_token,
    control_sidecar,
    make_runner_config,
    request,
    run_body,
)

RUN = "run-0123456789ab"
PRJ = "prj-0123456789ab"
SHA = "f" * 40

# (method, path, body) for every runner endpoint; bodies are valid enough to pass transport
# checks but never create a run, so in-scope calls answer 2xx/400/404/409, never 401/403.
RUNNER_ENDPOINTS: dict[str, tuple[str, str, Any]] = {
    "status": ("GET", "/v1/status", None),
    "list": ("GET", "/v1/runs", None),
    "start": ("POST", "/v1/runs", {"exercise_id": "nope"}),
    "get": ("GET", f"/v1/runs/{RUN}", None),
    "stop": ("POST", f"/v1/runs/{RUN}/stop", {}),
    "retry": ("POST", f"/v1/runs/{RUN}/retry", {}),
    "reset": ("POST", "/v1/exercises/priya-review/reset", {}),
    "export": ("POST", f"/v1/runs/{RUN}/export", {}),
}
RUNNER_SCOPE = {
    "control": {"status", "list", "start", "get", "stop", "retry", "reset"},
    "evaluator": {"get", "export"},
    "connector": {"get"},
}


# ---- the declared matrix ---------------------------------------------------------------------

def test_every_scoped_caller_mounts_that_callee_token() -> None:
    for callee, callers in SA.SCOPES.items():
        for caller in callers:
            assert callee in SA.CALLER_MOUNTS[caller], (caller, callee)


def test_runner_mounts_only_the_broker_token() -> None:
    assert SA.CALLER_MOUNTS["runner"] == ("broker",)


def test_runner_scope_table_matches_contract() -> None:
    assert set(SA.SCOPES["runner"]) == set(RUNNER_SCOPE)
    for caller, names in RUNNER_SCOPE.items():
        for name, (method, path, _) in RUNNER_ENDPOINTS.items():
            assert SA.in_scope("runner", caller, method, path) is (name in names), (caller, name)


@pytest.mark.parametrize("callee,caller,method,path,allowed", [
    ("projects", "control", "POST", f"/v1/projects/{PRJ}/revisions", True),
    ("projects", "control", "GET", f"/v1/projects/{PRJ}/revisions/{SHA}/diff", True),
    ("projects", "evaluator", "GET", f"/v1/projects/{PRJ}/revisions/{SHA}", True),
    ("projects", "evaluator", "POST", f"/v1/projects/{PRJ}/revisions", False),
    ("projects", "connector", "GET", f"/v1/projects/{PRJ}", True),
    ("projects", "connector", "POST", f"/v1/projects/{PRJ}/delete", False),
    ("projects", "runner", "GET", "/v1/status", False),
    ("evaluator", "control", "POST", "/v1/checks", True),
    ("evaluator", "control", "GET", "/v1/checks/evl-0123456789ab", True),
    ("evaluator", "projects", "POST", f"/v1/subjects/{PRJ}/deleted", True),
    ("evaluator", "projects", "POST", "/v1/checks", False),
    ("evaluator", "connector", "GET", "/v1/checks", True),
    ("evaluator", "runner", "GET", "/v1/checks", False),
    ("evaluator", "control", "GET", "/v1/eligibility", True),
    ("evaluator", "connector", "GET", "/v1/eligibility", True),
    ("evaluator", "connector", "GET", "/v1/status", True),
    ("evaluator", "connector", "GET", "/v1/checks/evl-0123456789ab", True),
    ("evaluator", "connector", "POST", "/v1/checks", False),
    ("evaluator", "projects", "GET", "/v1/eligibility", False),
    ("runner", "control", "GET", f"/v1/runs/{RUN}/../../status", False),
    ("runner", "control", "GET", f"/v1/runs/{RUN}x", False),
], ids=lambda v: str(v)[:12].replace("projects", "prj").replace("evaluator", "evl"))
def test_scope_matcher(callee, caller, method, path, allowed) -> None:
    assert SA.in_scope(callee, caller, method, path) is allowed


def test_grading_callee_table_agrees_with_its_service() -> None:
    """``SCOPES["evaluator"]`` must equal the grading service's own CALLER_SCOPES."""
    import sys

    service_dir = REPO_ROOT / "ux-workspace" / "studio" / "evaluator"
    if str(service_dir) not in sys.path:
        sys.path.insert(0, str(service_dir))
    service = pytest.importorskip("evaluator_service")
    samples = {"status": "/v1/status", "checks": "/v1/checks",
               "check": "/v1/checks/evl-0123456789ab", "eligibility": "/v1/eligibility",
               "deleted": f"/v1/subjects/{PRJ}/deleted"}
    declared = service.CALLER_SCOPES
    assert set(SA.SCOPES["evaluator"]) == set(declared)
    for caller, pairs in declared.items():
        for method in ("GET", "POST"):
            for name, path in samples.items():
                assert SA.in_scope("evaluator", caller, method, path) is (
                    (method, name) in pairs), (caller, method, name)


def test_token_files_live_in_per_caller_directories(tmp_path: Path) -> None:
    files = SA.token_files("runner", tmp_path / "runner-secret")
    assert set(files) == {"control", "evaluator", "connector"}
    for caller, path in files.items():
        assert path == tmp_path / "runner-secret" / caller / f"inbound-token-{caller}"


def test_inbound_tokens_generated_once_distinct_and_private(tmp_path: Path) -> None:
    tokens = SA.InboundTokens("runner", SA.token_files("runner", tmp_path))
    tokens.ensure()
    values = {c: SA.read_token(p) for c, p in tokens.files.items()}
    assert all(values.values()) and len(set(values.values())) == 3
    tokens.ensure()
    assert {c: SA.read_token(p) for c, p in tokens.files.items()} == values
    for caller, value in values.items():
        assert tokens.identify(value) == caller
    assert tokens.identify("") is None and tokens.identify(values["control"] + "x") is None
    if os.name != "nt":
        for path in tokens.files.values():
            assert path.stat().st_mode & 0o777 == 0o400


# ---- the runner enforces it -------------------------------------------------------------------

@pytest.mark.parametrize("caller", sorted(RUNNER_SCOPE))
def test_runner_allows_each_caller_only_its_endpoints(studio_env, runner, caller) -> None:
    token = caller_token(studio_env, caller)
    for name, (method, path, body) in RUNNER_ENDPOINTS.items():
        headers = {"X-Studio-Service-Token": token}
        if method == "POST":
            headers.update({"Content-Type": "application/json",
                            "Idempotency-Key": f"key-{caller[:4]}-{name}"})
        status, payload, _ = request(runner.port, method, path, headers=headers, body=body)
        if name in RUNNER_SCOPE[caller]:
            assert status not in (401, 403), (caller, name, payload)
        else:
            assert (status, payload.get("error")) == (403, "out_of_scope"), (caller, name)


def test_runner_rejects_unknown_tokens(studio_env, runner) -> None:
    for token in ("", "x" * 40, SIDECAR_TOKEN, caller_token(studio_env, "evaluator")[:-1]):
        for method, path, _ in RUNNER_ENDPOINTS.values():
            status, _, _ = request(runner.port, method, path,
                                   headers={"X-Studio-Service-Token": token})
            assert status == 401, (token, path)


def test_runner_secret_dir_layout_and_slice_a_migration(studio_env, tmp_path: Path) -> None:
    legacy = tmp_path / "control-secret" / "service-token"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_text(SERVICE_TOKEN, encoding="utf-8")
    env = {"STUDIO_WORKSHOP_ROOT": str(studio_env["workshop"]),
           "STUDIO_RUNNER_SECRET_DIR": str(tmp_path / "runner-secret"),
           "STUDIO_LEGACY_SERVICE_TOKEN_FILE": str(legacy)}
    cfg = runner_service.RunnerConfig.from_env(env)
    assert cfg.service_token_file == tmp_path / "runner-secret" / "control" / \
        "inbound-token-control"
    service = runner_service.RunnerService(make_runner_config(
        studio_env, service_token_file=cfg.service_token_file,
        secret_dir=cfg.secret_dir, legacy_token_file=legacy))
    service.startup()
    # The slice-A token keeps working for the control sidecar after the move.
    assert SA.read_token(cfg.service_token_file) == SERVICE_TOKEN
    for caller in ("evaluator", "connector"):
        assert (tmp_path / "runner-secret" / caller / f"inbound-token-{caller}").is_file()
    assert service.caller_for(SERVICE_TOKEN) == "control"


def test_runner_holds_no_other_service_token(studio_env, monkeypatch) -> None:
    for name in ("STUDIO_PROJECTS_TOKEN_FILE", "STUDIO_EVALUATOR_TOKEN_FILE",
                 "STUDIO_CONNECTOR_TOKEN_FILE", "STUDIO_FORGE_TOKEN_FILE"):
        monkeypatch.setenv(name, str(studio_env["tmp"] / "should-not-be-read"))
    cfg = runner_service.RunnerConfig.from_env()
    token_fields = {k for k in vars(cfg) if "token" in k}
    # Slice C (contracts §9): the only other token the runner may hold is the broker's.
    assert token_fields == {"service_token_file", "legacy_token_file", "broker_token_file"}
    source = (REPO_ROOT / "ux-workspace" / "studio" / "control" / "runner_service.py"
              ).read_text(encoding="utf-8")
    for other in ("projects-secret", "evaluator-secret", "connector-secret", "forge-secret",
                  "mockdest-secret", "opencode-secret", "PROJECTS_TOKEN", "EVALUATOR_TOKEN"):
        assert other not in source
    env = runner_service.child_env(make_runner_config(studio_env))
    assert not any("TOKEN" in k.upper() or "SECRET" in k.upper() for k in env)


# ---- the control sidecar sends each callee its own token --------------------------------------

def _write(path: Path, value: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    return path


@pytest.fixture
def upstream_pair(studio_env):
    prj, evl = FakeUpstream(), FakeUpstream()
    tmp = studio_env["tmp"]
    tokens = {
        "runner": SERVICE_TOKEN,
        "prj": "prj-token-" + "1" * 30,
        "evl": "evl-token-" + "2" * 30,
    }
    token_file = _write(tmp / "webui" / "aetherworks-studio.token", SIDECAR_TOKEN)
    config = control_sidecar.SidecarConfig(
        token_file=token_file, runner_url=prj.url,  # the runner is never called below
        service_token_file=studio_env["service_token_file"], repo_root=REPO_ROOT,
        inventory_path=studio_env["inventory"], personadesk_db=studio_env["personadesk_db"],
        projects_url=prj.url,
        projects_token_file=_write(tmp / "prj-secret" / "inbound-token-control", tokens["prj"]),
        evaluator_url=evl.url,
        evaluator_token_file=_write(tmp / "evl-secret" / "inbound-token-control",
                                    tokens["evl"]),
    )
    sidecar = Running(control_sidecar.make_server(config, 0))
    yield {"sidecar": sidecar, "prj": prj, "evl": evl, "tokens": tokens}
    sidecar.stop()
    prj.stop()
    evl.stop()


def test_sidecar_sends_each_upstream_only_its_own_token(upstream_pair) -> None:
    port = upstream_pair["sidecar"].port
    h = {"X-Hermes-Sidecar-Token": SIDECAR_TOKEN}
    assert request(port, "GET", "/v1/starters", headers=h)[0] == 200
    assert request(port, "GET", "/v1/checks/evl-0123456789ab", headers=h)[0] == 200
    tokens = upstream_pair["tokens"]
    (p_call,) = upstream_pair["prj"].calls
    (e_call,) = upstream_pair["evl"].calls
    assert p_call["headers"]["X-Studio-Service-Token"] == tokens["prj"]
    assert e_call["headers"]["X-Studio-Service-Token"] == tokens["evl"]
    for call in (p_call, e_call):
        text = repr(call)
        assert SIDECAR_TOKEN not in text and SERVICE_TOKEN not in text
    assert tokens["evl"] not in repr(p_call) and tokens["prj"] not in repr(e_call)


def test_missing_callee_token_only_disables_that_upstream(studio_env, runner) -> None:
    tmp = studio_env["tmp"]
    token_file = _write(tmp / "webui" / "aetherworks-studio.token", SIDECAR_TOKEN)
    config = control_sidecar.SidecarConfig(
        token_file=token_file, runner_url=f"http://127.0.0.1:{runner.port}",
        service_token_file=studio_env["service_token_file"], repo_root=REPO_ROOT,
        inventory_path=studio_env["inventory"], personadesk_db=studio_env["personadesk_db"],
        projects_url="http://127.0.0.1:9", projects_token_file=tmp / "absent" / "token",
        evaluator_url=None, evaluator_token_file=None,
    )
    sidecar = Running(control_sidecar.make_server(config, 0))
    try:
        h = {"X-Hermes-Sidecar-Token": SIDECAR_TOKEN}
        status, payload, _ = request(sidecar.port, "GET", "/v1/starters", headers=h)
        assert (status, payload["error"]) == (503, "projects_unavailable")
        status, payload, _ = request(sidecar.port, "GET", "/v1/checks/evl-0123456789ab",
                                     headers=h)
        assert (status, payload["error"]) == (503, "evaluator_unavailable")
        assert request(sidecar.port, "GET", "/v1/runs", headers=h)[0] == 200  # FR-212
        hk = {**h, "Content-Type": "application/json", "Idempotency-Key": "key-mt-000001"}
        status, payload, _ = request(sidecar.port, "POST", "/v1/runs", headers=hk,
                                     body=run_body(studio_env["revision"], extra=1))
        assert (status, payload["error"]) == (400, "unknown_field")
    finally:
        sidecar.stop()
