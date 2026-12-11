"""Packaging contract tests for slice B (T-B32, T-B32a, T-B33, T-B34).

They check the *resolved* Compose model (``docker compose config --format json``), the image
Dockerfiles, the one-shot secret-permission script, the review supervisor's per-child
environment, the runner entrypoint, ``show_login.py`` and the image pins shared by
``prepare.py``/``preflight.py``. Compose-model tests skip when the Docker CLI is unavailable;
nothing here starts a container, pulls or builds.

Sources: constitution v1.1.0 principle VI; contracts §9–§11, §20; data-model "Volumes (B–D)";
research R10–R16.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

STUDIO = Path(__file__).resolve().parents[1]
IMAGES = STUDIO / "images"
SCRIPTS = STUDIO / "scripts"
COMPOSE = STUDIO / "compose.yaml"
DIGEST_RE = re.compile(r"^[^\s@]+:[^\s@]+@sha256:[0-9a-f]{64}$")
LOCAL_RE = re.compile(r"^aetherworks-studio/[a-z-]+:slice-[ab]$")

B_SERVICES = ("forgejo", "projects", "ide", "preview", "evaluator")
SECRET_VOLUMES = ("runner-secret", "projects-secret", "evaluator-secret", "forge-secret")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


secret_perms = _load("studio_secret_perms", IMAGES / "secret_perms.py")
supervisor = _load("studio_review_supervisor", IMAGES / "review_supervisor.py")
entrypoint = _load("studio_runner_entrypoint", IMAGES / "runner_entrypoint.py")
show_login = _load("studio_show_login", SCRIPTS / "show_login.py")
prepare = _load("studio_prepare", SCRIPTS / "prepare.py")
preflight = _load("studio_preflight", SCRIPTS / "preflight.py")
sys.path.insert(0, str(STUDIO / "control"))
import service_auth as SA

# ---------------------------------------------------------------------- resolved compose model

@pytest.fixture(scope="module")
def model() -> dict:
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available")
    proc = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "-p", "aetherworks-studio",
         "--profile", "acceptance", "config", "--format", "json"],
        capture_output=True, text=True, encoding="utf-8", check=False, timeout=60)
    if proc.returncode != 0 and "Cannot connect" in proc.stderr:
        pytest.skip("docker compose unavailable")
    assert proc.returncode == 0, proc.stderr[-800:]
    return json.loads(proc.stdout)


def _svc(model: dict, name: str) -> dict:
    assert name in model["services"], f"service {name} missing"
    return model["services"][name]


def _volumes(svc: dict) -> list[dict]:
    return [v for v in svc.get("volumes") or [] if v.get("type") == "volume"]


def _mount(svc: dict, source: str) -> list[dict]:
    return [v for v in _volumes(svc) if v.get("source") == source]


def _env(svc: dict) -> dict:
    return svc.get("environment") or {}


def test_b_services_are_real_not_stubs(model) -> None:
    for name in B_SERVICES:
        svc = _svc(model, name)
        cmd = " ".join(svc.get("command") or [])
        assert "stub" not in cmd.lower() and "STUDIO_STUB" not in json.dumps(_env(svc)), name


def test_every_image_is_pinned_by_digest_or_built_locally(model) -> None:
    for name, svc in model["services"].items():
        image = svc.get("image", "")
        if svc.get("build"):
            assert LOCAL_RE.match(image), f"{name}: built image tag {image!r}"
        else:
            assert DIGEST_RE.match(image), f"{name}: image {image!r} is not pinned by digest"
        assert svc.get("pull_policy", "never") in ("never", "build"), name


def test_dockerfile_bases_are_pinned_by_digest() -> None:
    for dockerfile in sorted(IMAGES.glob("*.Dockerfile")):
        stages: set[str] = set()
        for line in dockerfile.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^FROM\s+(\S+)(?:\s+AS\s+(\S+))?", line, re.IGNORECASE)
            if not m:
                continue
            ref = m.group(1)
            if ref not in stages:
                assert DIGEST_RE.match(ref), f"{dockerfile.name}: FROM {ref} not pinned"
            if m.group(2):
                stages.add(m.group(2))
        for m in re.finditer(r"--from=(\S+)", dockerfile.read_text(encoding="utf-8")):
            ref = m.group(1)
            assert ref in stages or ref in ("wheelhouse", "vendor") or DIGEST_RE.match(ref), (
                f"{dockerfile.name}: COPY --from={ref} not pinned")


def test_only_ingress_publishes_and_only_on_loopback(model) -> None:
    published = {}
    for name, svc in model["services"].items():
        if svc.get("ports"):
            published[name] = svc["ports"]
    assert set(published) == {"ingress"}, f"services with host ports: {sorted(published)}"
    ports = published["ingress"]
    assert all(p.get("host_ip") == "127.0.0.1" for p in ports), ports
    assert sorted((int(p["published"]), int(p["target"])) for p in ports) == [
        (8787, 8787), (8788, 8788), (8789, 8789), (8790, 8790)]


def test_ingress_selects_all_four_routes(model) -> None:
    env = _env(_svc(model, "ingress"))
    assert "STUDIO_INGRESS_TARGET" not in env, "legacy target selects only 8787"
    assert env.get("STUDIO_INGRESS_PORTS") == "8787,8788,8789,8790"
    assert set(_svc(model, "ingress")["networks"]) == {
        "studio-publish", "studio-internal", "forge-net", "ide-net", "preview-net"}


def test_networks_internal_except_publish(model) -> None:
    for name, net in model["networks"].items():
        if name == "studio-publish":
            continue
        assert net.get("internal") is True, f"network {name} must be internal"
    for name, svc in model["services"].items():
        if "studio-publish" in (svc.get("networks") or {}):
            assert name == "ingress", f"{name} on the publish network"


@pytest.mark.parametrize("name,networks", [
    ("forgejo", {"forge-net"}),
    ("projects", {"studio-internal", "forge-net"}),
    ("ide", {"ide-net"}),
    ("preview", {"preview-net"}),
    ("evaluator", {"studio-internal"}),
    ("runner", {"studio-internal"}),
    ("review", {"studio-internal"}),
])
def test_service_networks(model, name, networks) -> None:
    assert set(_svc(model, name).get("networks") or {}) == networks


def test_one_shots_have_no_network(model) -> None:
    for name in ("secret-init", "secret-grant"):
        svc = _svc(model, name)
        assert svc.get("network_mode") == "none", name
        assert svc.get("user") == "0:0", name
        assert set(svc.get("cap_add") or []) <= {"CHOWN", "FOWNER", "DAC_OVERRIDE"}, name
        assert "ALL" in (svc.get("cap_drop") or []), name


def test_hardening_on_long_running_services(model) -> None:
    for name in ("forgejo", "projects", "ide", "preview", "evaluator", "runner", "ingress"):
        svc = _svc(model, name)
        assert "ALL" in (svc.get("cap_drop") or []), name
        assert not svc.get("cap_add"), name
        assert "no-new-privileges:true" in (svc.get("security_opt") or []), name
        assert svc.get("read_only") is True, name
        assert not svc.get("privileged"), name
    for name, user in (("projects", "1000:1000"), ("ide", "1000:1000"),
                       ("evaluator", "10104:10104"), ("forgejo", "1000:1000")):
        assert _svc(model, name).get("user") == user, name


# Expected secret mounts per service: volume -> (target, read_only, subpath or None).
EXPECTED_SECRETS = {
    "review": {
        "runner-secret": ("/run/studio/runner-secret", True, "control"),
        "projects-secret": ("/run/studio/projects-secret", True, "control"),
        "evaluator-secret": ("/run/studio/evaluator-secret", True, "control"),
    },
    "runner": {"runner-secret": ("/run/studio/runner-secret", False, None)},
    "projects": {
        "projects-secret": ("/run/studio/projects-secret", False, None),
        "forge-secret": ("/run/studio/forge-secret", True, None),
        "evaluator-secret": ("/run/studio/evaluator-secret", True, "projects"),
    },
    "evaluator": {
        "evaluator-secret": ("/run/studio/evaluator-secret", False, None),
        "runner-secret": ("/run/studio/runner-secret", True, "evaluator"),
        "projects-secret": ("/run/studio/projects-secret", True, "evaluator"),
    },
    "forgejo": {"forge-secret": ("/run/studio/forge-secret", False, None)},
    "ide": {}, "preview": {}, "ingress": {},
}


@pytest.mark.parametrize("name", sorted(EXPECTED_SECRETS))
def test_secret_mounts_match_token_matrix(model, name) -> None:
    svc = _svc(model, name)
    found = {}
    for v in _volumes(svc):
        if v["source"] in SECRET_VOLUMES:
            assert v["source"] not in found, f"{name}: {v['source']} mounted twice"
            found[v["source"]] = (v["target"], bool(v.get("read_only")),
                                  (v.get("volume") or {}).get("subpath"))
    assert found == EXPECTED_SECRETS[name]


def test_secret_subpaths_follow_service_auth_caller_mounts(model) -> None:
    callers = {"review": "control", "projects": "projects", "evaluator": "evaluator"}
    for svc_name, caller in callers.items():
        for v in _volumes(_svc(model, svc_name)):
            sub = (v.get("volume") or {}).get("subpath")
            if sub is None:
                continue
            callee = v["source"].removesuffix("-secret")
            assert sub == caller
            assert callee in SA.CALLER_MOUNTS[caller], (caller, callee)
            assert caller in SA.SCOPES[callee], (caller, callee)


def test_token_file_env_points_into_the_subpath_mounts(model) -> None:
    review = _env(_svc(model, "review"))
    assert review["STUDIO_RUNNER_TOKEN_FILE"] == "/run/studio/runner-secret/inbound-token-control"
    assert review["STUDIO_PROJECTS_TOKEN_FILE"] == \
        "/run/studio/projects-secret/inbound-token-control"
    assert review["STUDIO_EVALUATOR_TOKEN_FILE"] == \
        "/run/studio/evaluator-secret/inbound-token-control"
    assert review["STUDIO_PROJECTS_URL"] == "http://projects:8781"
    assert review["STUDIO_EVALUATOR_URL"] == "http://evaluator:8782"
    assert "STUDIO_SERVICE_TOKEN_FILE" not in review
    projects = _env(_svc(model, "projects"))
    assert projects["STUDIO_EVALUATOR_TOKEN_FILE"] == \
        "/run/studio/evaluator-secret/inbound-token-projects"
    assert projects["STUDIO_EVALUATOR_URL"] == "http://evaluator:8782"
    assert projects["STUDIO_FORGE_URL"] == "http://forgejo:3000"
    assert projects["STUDIO_WORKTREE_OWNER"] == "1000:1000"
    evaluator = _env(_svc(model, "evaluator"))
    assert evaluator["STUDIO_RUNNER_TOKEN_FILE"] == \
        "/run/studio/runner-secret/inbound-token-evaluator"
    assert evaluator["STUDIO_PROJECTS_TOKEN_FILE"] == \
        "/run/studio/projects-secret/inbound-token-evaluator"
    runner = _env(_svc(model, "runner"))
    assert runner["STUDIO_RUNNER_SECRET_DIR"] == "/run/studio/runner-secret"
    assert runner["STUDIO_SERVICE_TOKEN_FILE"] == \
        "/run/studio/runner-secret/control/inbound-token-control"


def test_review_frames_ide_and_preview_only(model) -> None:
    env = _env(_svc(model, "review"))
    assert env["HERMES_WEBUI_CSP_FRAME_EXTRA"] == "http://127.0.0.1:8789 http://127.0.0.1:8790"


def test_review_probes_ide_and_preview_through_a_reachable_ingress(model) -> None:
    env = _env(_svc(model, "review"))
    assert env["STUDIO_IDE_PROBE_URL"] == "http://ingress:8789/healthz"
    assert env["STUDIO_PREVIEW_PROBE_URL"] == "http://ingress:8790/"
    shared = set(_svc(model, "review")["networks"]) & set(_svc(model, "ingress")["networks"])
    assert shared, "review cannot reach ingress"
    assert "8789" in _env(_svc(model, "ingress"))["STUDIO_INGRESS_PORTS"]


def test_ide_flags_are_visible_and_enforced() -> None:
    text = (IMAGES / "ide.Dockerfile").read_text(encoding="utf-8")
    entry = re.search(r"^ENTRYPOINT (\[.*?\])\s*$", text.replace("\\\n", ""), re.MULTILINE | re.DOTALL)
    args = json.loads(entry.group(1))
    assert args[0] == "/opt/aetherworks/ide/start.sh"
    required = re.search(r'^REQUIRED="([^"]+)"', text, re.MULTILINE).group(1)
    assert " ".join(args[1:]) == required
    for flag in ("--auth", "--disable-telemetry", "--disable-update-check",
                 "--disable-file-downloads", "--disable-proxy"):
        assert flag in args
    assert "--disable-workspace-trust" not in args


def test_slice_a_control_secret_is_only_a_read_only_migration_source(model) -> None:
    for name, svc in model["services"].items():
        for v in _mount(svc, "control-secret"):
            assert name == "runner" and v.get("read_only") is True, name
    assert _env(_svc(model, "runner"))["STUDIO_LEGACY_SERVICE_TOKEN_FILE"] == \
        "/run/studio/control-secret/service-token"


# data-model "Volumes (B–D)": volume -> {service: read_only}
DATA_VOLUMES = {
    "forgejo-data": {"forgejo": False},
    "project-state": {"projects": False, "acceptance": True},
    "project-git": {"projects": False},
    "learner-projects": {"projects": False, "ide": False},
    "revision-snapshots": {"projects": False, "preview": True, "evaluator": True},
    "run-exports": {"runner": False, "evaluator": True, "acceptance": True},
    "evaluation-state": {"evaluator": False, "acceptance": True},
    "ide-state": {"ide": False},
}


@pytest.mark.parametrize("volume", sorted(DATA_VOLUMES))
def test_data_volume_writers_and_readers(model, volume) -> None:
    found = {}
    for name, svc in model["services"].items():
        for v in _mount(svc, volume):
            found[name] = bool(v.get("read_only"))
    assert found == DATA_VOLUMES[volume]


def test_ide_is_the_contained_learner_workspace(model) -> None:
    ide = _svc(model, "ide")
    assert {v["source"] for v in _volumes(ide)} == {"learner-projects", "ide-state"}
    assert not [v for v in ide.get("volumes") or [] if v.get("type") == "bind"]
    assert not any("docker.sock" in json.dumps(v) for v in ide.get("volumes") or [])
    env = json.dumps(_env(ide)).lower()
    assert "token" not in env and "secret" not in env


def test_start_order(model) -> None:
    def deps(name):
        return {k: v.get("condition") for k, v in (_svc(model, name).get("depends_on") or {}).items()}

    done = "service_completed_successfully"
    assert deps("forgejo") == {"secret-init": done}
    assert deps("runner") == {"secret-init": done}
    assert deps("projects") == {"secret-init": done, "forgejo": "service_healthy"}
    assert deps("evaluator") == {"secret-init": done, "projects": "service_healthy",
                                 "runner": "service_healthy"}
    assert deps("preview") == {"projects": "service_healthy"}
    assert deps("secret-grant") == {"runner": "service_healthy", "projects": "service_healthy",
                                    "evaluator": "service_healthy"}
    assert deps("review") == {"secret-grant": done, "runner": "service_healthy",
                              "projects": "service_healthy", "evaluator": "service_healthy"}
    assert set(deps("ingress")) == {"review", "forgejo", "ide", "preview"}


def test_every_long_running_b_service_has_a_healthcheck(model) -> None:
    for name in B_SERVICES + ("runner", "review", "ingress"):
        assert (_svc(model, name).get("healthcheck") or {}).get("test"), name


def test_callee_healthchecks_wait_for_their_inbound_tokens(model) -> None:
    for callee in ("runner", "projects", "evaluator"):
        test = " ".join(_svc(model, callee)["healthcheck"]["test"])
        for caller in secret_perms.GRANTS[callee]:
            assert f"/run/studio/{callee}-secret/{caller}/inbound-token-{caller}" in test, callee


# ------------------------------------------------------------------------ secret permissions

def test_secret_perms_table_matches_service_auth() -> None:
    for callee, callers in secret_perms.GRANTS.items():
        for caller in callers:
            assert caller in SA.SCOPES[callee], (callee, caller)
            assert callee in SA.CALLER_MOUNTS[caller], (callee, caller)
    # Every slice-B pair from service_auth is granted, plus the slice-C callees (broker,
    # opencode) with all their callers; slice-D callers (connector) are not granted yet.
    b_callers = {"control", "evaluator", "projects"}
    c_callees = {"broker", "opencode"}
    for callee, scopes in SA.SCOPES.items():
        expected = set(scopes) if callee in c_callees else set(scopes) & b_callers
        assert set(secret_perms.GRANTS[callee]) == expected, callee
    assert set(secret_perms.GRANTS["broker"]) == {"control", "projects", "runner"}
    assert set(secret_perms.GRANTS["opencode"]) == {"projects"}
    assert (secret_perms.CALLEES["broker"], secret_perms.CALLEES["opencode"]) == (10106, 1001)


class FakeOwner:
    def __init__(self) -> None:
        self.calls: dict[str, tuple[int, int]] = {}

    def __call__(self, path, uid, gid, **_kw) -> None:
        self.calls[Path(path).as_posix()] = (uid, gid)


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o7777


def test_init_prepares_roots_and_caller_dirs_without_touching_existing(tmp_path) -> None:
    owner = FakeOwner()
    existing = tmp_path / "runner-secret" / "control"
    existing.mkdir(parents=True)
    os.chmod(existing, 0o750)
    secret_perms.init(tmp_path, chown=owner)
    assert owner.calls[(tmp_path / "forge-secret").as_posix()] == (1000, 1000)
    for callee, uid in secret_perms.CALLEES.items():
        root = tmp_path / f"{callee}-secret"
        assert owner.calls[root.as_posix()] == (uid, uid)
        for caller in secret_perms.GRANTS[callee]:
            assert (root / caller).is_dir()
    assert existing.as_posix() not in owner.calls          # a granted dir is never revoked
    if os.name != "nt":
        assert _mode(existing) == 0o750
        assert _mode(tmp_path / "projects-secret" / "control") == 0o700


def _tokens(tmp_path: Path) -> None:
    for callee, callers in secret_perms.GRANTS.items():
        for caller in callers:
            SA.write_token_once(SA.token_file(tmp_path / f"{callee}-secret", caller))


def test_grant_gives_each_caller_group_read_on_its_own_token_only(tmp_path) -> None:
    owner = FakeOwner()
    _tokens(tmp_path)
    SA.write_token_once(SA.token_file(tmp_path / "runner-secret", "connector"))
    secret_perms.grant(tmp_path, chown=owner)
    for callee, callers in secret_perms.GRANTS.items():
        uid = secret_perms.CALLEES[callee]
        for caller in callers:
            gid = secret_perms.CALLER_GIDS[caller]
            d = tmp_path / f"{callee}-secret" / caller
            f = d / f"inbound-token-{caller}"
            assert owner.calls[d.as_posix()] == (uid, gid)
            assert owner.calls[f.as_posix()] == (uid, gid)
            if os.name != "nt":
                assert _mode(d) == 0o750 and _mode(f) == 0o440
    connector = tmp_path / "runner-secret" / "connector"
    assert connector.as_posix() not in owner.calls          # not a slice-B caller


def test_grant_fails_closed_on_missing_token(tmp_path) -> None:
    (tmp_path / "runner-secret" / "control").mkdir(parents=True)
    with pytest.raises(secret_perms.PermsError, match="runner-secret/control"):
        secret_perms.grant(tmp_path, chown=FakeOwner())


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_grant_refuses_symlinks(tmp_path) -> None:
    _tokens(tmp_path)
    token = SA.token_file(tmp_path / "projects-secret", "evaluator")
    token.unlink()
    token.symlink_to("/etc/passwd")
    with pytest.raises(secret_perms.PermsError, match="symlink"):
        secret_perms.grant(tmp_path, chown=FakeOwner())


def test_secret_perms_cli_rejects_unknown_phase(tmp_path) -> None:
    with pytest.raises(SystemExit) as exc:
        secret_perms.main(["revoke", str(tmp_path)])
    assert exc.value.code == 2


# -------------------------------------------------------------------- review and runner images

def test_supervisor_selects_only_the_studio_sidecars() -> None:
    webui = next(c for c in supervisor.children("pw") if c.name == "webui")
    manifest_path = (STUDIO.parents[1] / "external" / "hermes-webui" / "extensions"
                     / webui.env["HERMES_WEBUI_EXTENSION_MANIFEST"])
    if not manifest_path.is_file():
        pytest.skip("external/hermes-webui is not initialized")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    origins = {e["id"]: e["sidecar"]["origin"] for e in manifest["extensions"]}
    assert origins == {
        "workshop-hub": "http://127.0.0.1:8766",
        "personadesk": "http://127.0.0.1:8765",
        "aetherworks-studio": "http://127.0.0.1:8767",
    }


def test_supervisor_gives_upstream_tokens_to_the_control_sidecar_only(monkeypatch) -> None:
    env = {
        "STUDIO_RUNNER_URL": "http://runner:8780",
        "STUDIO_RUNNER_TOKEN_FILE": "/run/studio/runner-secret/inbound-token-control",
        "STUDIO_PROJECTS_URL": "http://projects:8781",
        "STUDIO_PROJECTS_TOKEN_FILE": "/run/studio/projects-secret/inbound-token-control",
        "STUDIO_EVALUATOR_URL": "http://evaluator:8782",
        "STUDIO_EVALUATOR_TOKEN_FILE": "/run/studio/evaluator-secret/inbound-token-control",
        "HERMES_WEBUI_CSP_FRAME_EXTRA": "http://127.0.0.1:8789 http://127.0.0.1:8790",
        "STUDIO_RELEASE_INVENTORY": "/opt/studio/release/inventory.json",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    kids = {c.name: c for c in supervisor.children("pw")}
    for child in kids.values():
        full = supervisor.child_env(child)
        upstream = {k for k in full if k.startswith(("STUDIO_RUNNER", "STUDIO_PROJECTS",
                                                       "STUDIO_EVALUATOR"))}
        if child.name == "control-sidecar":
            assert upstream == {k for k in env if k.startswith(
                ("STUDIO_RUNNER", "STUDIO_PROJECTS", "STUDIO_EVALUATOR"))}
        else:
            assert not upstream, child.name
        if child.name == "webui":
            assert full["HERMES_WEBUI_CSP_FRAME_EXTRA"] == env["HERMES_WEBUI_CSP_FRAME_EXTRA"]
        else:
            assert "HERMES_WEBUI_CSP_FRAME_EXTRA" not in full, child.name


def test_supervisor_rejects_a_widened_frame_allowlist(monkeypatch) -> None:
    monkeypatch.setenv("HERMES_WEBUI_CSP_FRAME_EXTRA", "http://127.0.0.1:8789 https://evil.test")
    webui = next(c for c in supervisor.children("pw") if c.name == "webui")
    with pytest.raises(ValueError):
        supervisor.child_env(webui)


def test_runner_entrypoint_uses_runner_secret_and_exports(tmp_path, monkeypatch) -> None:
    assert entrypoint.SECRET_DIR == Path("/run/studio/runner-secret")
    assert entrypoint.EXPORTS_DIR == Path("/var/lib/studio/run-exports")
    text = (IMAGES / "runner.Dockerfile").read_text(encoding="utf-8")
    assert "STUDIO_LEGACY_SERVICE_TOKEN_FILE=/run/studio/control-secret/service-token" in text
    assert "STUDIO_RUNNER_SECRET_DIR=/run/studio/runner-secret" in text
    assert "STUDIO_RUN_EXPORTS_DIR=/var/lib/studio/run-exports" in text
    assert "STUDIO_SERVICE_TOKEN_FILE=/run/studio/control-secret" not in text


def test_review_image_has_no_slice_a_token_default() -> None:
    text = "\n".join(ln for ln in (IMAGES / "review.Dockerfile").read_text(
        encoding="utf-8").splitlines() if not ln.startswith("#"))
    assert "control-secret" not in text
    for callee in ("runner", "projects", "evaluator"):
        assert f"/run/studio/{callee}-secret" in text


# -------------------------------------------------------------------------------- show_login

def test_show_login_rejects_unknown_arguments(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        show_login.main(["--bogus"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        show_login.main(["extra"])
    assert exc.value.code == 2


def test_show_login_prints_all_three_by_default(monkeypatch, capsys) -> None:
    values = {"webui": "w" * 20, "forge": "f" * 20, "ide": "i" * 20}
    monkeypatch.setattr(show_login, "read_secret", lambda which: values.get(which, "learner"))
    assert show_login.main([]) == 0
    out = capsys.readouterr().out
    assert values["webui"] in out and values["forge"] in out and values["ide"] in out
    assert "http://127.0.0.1:8787" in out and "http://127.0.0.1:8788" in out
    assert "http://127.0.0.1:8789" in out and "learner" in out


def test_show_login_honors_selection(monkeypatch, capsys) -> None:
    asked = []
    monkeypatch.setattr(show_login, "read_secret", lambda which: asked.append(which) or "x" * 20)
    assert show_login.main(["--ide"]) == 0
    assert asked == ["ide"]
    assert "8787" not in capsys.readouterr().out


def test_show_login_fails_when_a_selected_password_is_missing(monkeypatch, capsys) -> None:
    monkeypatch.setattr(show_login, "read_secret", lambda which: "" if which == "forge" else "y" * 20)
    assert show_login.main([]) == 1
    captured = capsys.readouterr()
    assert "Forgejo" in captured.err


# ------------------------------------------------------------------------ prepare / preflight

def test_prepare_pins_match_compose_and_dockerfiles(model) -> None:
    assert _svc(model, "forgejo")["image"] == prepare.FORGEJO
    for ref in (prepare.PY_BASE, prepare.FORGEJO, prepare.CODE_SERVER, prepare.NODE_BASE,
                prepare.PLAYWRIGHT_BASE, prepare.DIND):
        assert DIGEST_RE.match(ref), ref
    for ref in (prepare.PY_BASE, prepare.CODE_SERVER, prepare.NODE_BASE):
        assert any(ref in p.read_text(encoding="utf-8") for p in IMAGES.glob("*.Dockerfile")), ref
    for name in ("projects", "ide", "preview", "evaluator", "runner", "review", "ingress"):
        assert prepare.IMAGES[name] == _svc(model, name)["image"], name


def test_prepare_accepts_slice_b_only() -> None:
    with pytest.raises(SystemExit) as exc:
        prepare.parse_args(["--slice", "c"])
    assert exc.value.code == 2
    assert prepare.parse_args(["--slice", "b"]).slice == "b"


def test_prepare_digest_verification() -> None:
    ref = "python:3.12.16-slim@sha256:" + "a" * 64
    assert prepare.split_pin(ref) == ("python:3.12.16-slim", "python", "sha256:" + "a" * 64)
    assert prepare.digest_matches(ref, ["python@sha256:" + "a" * 64])
    assert not prepare.digest_matches(ref, ["python@sha256:" + "b" * 64])
    forge = "codeberg.org/forgejo/forgejo:15.0.12-rootless@sha256:" + "c" * 64
    assert prepare.digest_matches(forge, ["codeberg.org/forgejo/forgejo@sha256:" + "c" * 64])


def test_preflight_checks_all_four_ports_and_subpath_engine() -> None:
    assert preflight.PORTS == (8787, 8788, 8789, 8790)
    assert preflight.MIN_ENGINE >= (26, 0)


# ------------------------------------------------------- acceptance: operator-side Forgejo reads

acceptance_runner = _load("studio_run_acceptance", STUDIO / "acceptance" / "run_acceptance.py")


class _FakeEngine:
    def __init__(self, out: bytes = b"", rc: int = 0):
        self.calls: list[tuple] = []
        self.out, self.rc = out, rc

    def compose(self, *args, **kw):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, self.rc, self.out, b"")


@pytest.mark.parametrize("op,args", [
    ("rm", ["x"]), ("head", ["starters", "review-panel"]), ("head", ["../x", "r", "main"]),
    ("raw", ["starters", "review-panel", "main", "../../etc/passwd"]),
    ("raw", ["starters", "review-panel", "main", "a/../b"]), ("repos", ["-rf"]),
    ("log", ["anything the test wants"]), ("repos", [1]),
])
def test_forge_read_rejects_unlisted_ops_and_unsafe_args(op, args) -> None:
    engine = _FakeEngine()
    with pytest.raises(ValueError):
        acceptance_runner.forge_read(engine, op, args, 0.0)
    assert engine.calls == []


def test_forge_read_uses_read_only_exec_in_forgejo() -> None:
    engine = _FakeEngine(b"bf1cf75281af9c46a01ad56e5d68b18611830d41\n")
    sha = acceptance_runner.forge_read(engine, "head", ["Starters", "Review-Panel", "main"], 0.0)
    assert sha == "bf1cf75281af9c46a01ad56e5d68b18611830d41"
    (call,) = engine.calls
    assert call[:4] == ("exec", "-T", "forgejo", "sh")
    assert call[-4:] == ("head", "starters", "review-panel", "main")
    script = acceptance_runner.FORGE_READ_SH
    for verb in ("push", "update-ref", "commit-tree", " commit ", "rm ", "admin user create",
                 "write-tree", "gc", "> \"$"):
        assert verb not in script
    assert acceptance_runner.forge_read(_FakeEngine(b"MISSING\n"), "head",
                                        ["starters", "x", "main"], 0.0) is None


def test_forge_relay_answers_requests_and_logs_operator_reads(tmp_path) -> None:
    engine = _FakeEngine(b"review-panel\n")
    relay = acceptance_runner.ForgeRelay(engine, tmp_path, 0.0, "b-main")
    rid = "0" * 32
    (relay.dir / f"{rid}.req.json").write_text(json.dumps({"op": "repos", "args": ["starters"]}))
    (relay.dir / "not-an-id.req.json").write_text("{}")
    relay.serve()
    resp = json.loads((relay.dir / f"{rid}.resp.json").read_text())
    assert resp == {"ok": True, "value": ["review-panel"]}
    assert not list(relay.dir.glob("*.req.json"))
    log = json.loads((tmp_path / "forge-reads.json").read_text())
    assert log == [{"phase": "b-main", "op": "repos", "args": ["starters"], "ok": True,
                    "reader": acceptance_runner.FORGE_READER}]
