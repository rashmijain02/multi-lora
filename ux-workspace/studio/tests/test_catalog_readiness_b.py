"""Slice-B readiness areas and catalog additions (T-B31; contracts §20, SELECTORS.md slice B).

Readiness gains ``forge``, ``ide``, ``preview`` and ``evaluation``; ``authoring`` is ``ready``
(manual) only when forge + projects + IDE are ready; live areas stay disabled "not configured".
The catalog gains the ``review-panel`` starter (``kind: starter``) and the ``internal_repos``
KPI = number of repositories in the Forgejo org ``starters`` (``null`` with a reason otherwise).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import catalog
import pytest
import registry
from studio_testlib import REPO_ROOT, copy_workshop, write_inventory

RUNNER_OK = {"reachable": True, "ready": True, "code": "ok", "busy": False}
STARTER_COMMIT = "c" * 40
PREVIEW_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
               "connect-src 'none'; form-action 'none'; frame-ancestors http://127.0.0.1:8787; "
               "sandbox allow-scripts")
B_ENV = ("STUDIO_PROJECTS_URL", "STUDIO_PROJECTS_TOKEN_FILE", "STUDIO_EVALUATOR_URL",
         "STUDIO_EVALUATOR_TOKEN_FILE", "STUDIO_IDE_PROBE_URL", "STUDIO_PREVIEW_PROBE_URL")


@pytest.fixture(autouse=True)
def _no_b_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in B_ENV:
        monkeypatch.delenv(name, raising=False)


def _reg(tmp_path: Path) -> registry.Registry:
    workshop = copy_workshop(tmp_path / "w")
    inv = tmp_path / "inventory.json"
    write_inventory(inv, workshop, release_id="rel-b")
    return registry.load_registry(inventory_path=inv)


def _db(tmp_path: Path) -> Path:
    db = tmp_path / "pd" / "pd-priya.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE jobs (job_id TEXT)")
    conn.commit()
    conn.close()
    return db


def _svc(ready: bool = True, code: str = "ok", **payload: Any) -> dict[str, Any]:
    return {"configured": True, "reachable": True, "ready": ready, "code": code,
            "payload": payload}


def projects_ok(count: int = 1) -> dict[str, Any]:
    return _svc(starter_commit=STARTER_COMMIT,
                forge={"reachable": True, "starters_repo_count": count,
                       "starter_head": STARTER_COMMIT})


DOWN = {"configured": True, "reachable": False, "ready": False, "code": "unavailable",
        "payload": {}}
NOT_CONFIGURED = {"configured": False, "reachable": False, "ready": False,
                  "code": "not_configured", "payload": {}}


def all_up(**over: dict[str, Any]) -> dict[str, dict[str, Any]]:
    ups = {"projects": projects_ok(), "evaluator": _svc(code="ready"),
           "ide": _svc(), "preview": _svc()}
    ups.update(over)
    return ups


def _ready(tmp_path: Path, upstreams: dict[str, Any]) -> dict[str, Any]:
    return catalog.build_readiness(_reg(tmp_path), _db(tmp_path), RUNNER_OK, upstreams)


# ---- readiness -----------------------------------------------------------------------------

def test_all_b_areas_ready_and_authoring_manual(tmp_path: Path) -> None:
    ready = _ready(tmp_path, all_up())
    for area in ("rehearsal", "forge", "ide", "preview", "evaluation", "authoring"):
        assert ready[area]["state"] == "ready", (area, ready[area])
    assert ready["rehearsal"] == {"state": "ready", "code": "ok", "repair": None}
    assert "manual" in json.dumps(ready["authoring"]).lower()
    for area in ("live", "telemetry", "quota"):
        assert ready[area]["state"] == "disabled"
        assert "not configured" in json.dumps(ready[area]).lower()
    assert ready["forge"]["starters_repo_count"] == 1


def test_slice_a_stack_keeps_b_areas_disabled(tmp_path: Path) -> None:
    """No B upstream configured (slice-A stack): disabled with a reason, never ready or error."""
    ups = {name: NOT_CONFIGURED for name in ("projects", "evaluator", "ide", "preview")}
    ready = _ready(tmp_path, ups)
    for area in ("forge", "ide", "preview", "evaluation", "authoring"):
        assert ready[area]["state"] == "disabled", (area, ready[area])
        assert ready[area]["code"] and ready[area]["repair"]
    assert ready["rehearsal"]["state"] == "ready"


def test_default_probe_reads_env_and_never_guesses(tmp_path: Path) -> None:
    """Without upstreams the module probes from the environment; unset means not configured."""
    ready = catalog.build_readiness(_reg(tmp_path), _db(tmp_path), RUNNER_OK)
    for area in ("forge", "ide", "preview", "evaluation", "authoring"):
        assert ready[area]["state"] == "disabled"


@pytest.mark.parametrize(("stopped", "area", "authoring_ready"), [
    ("ide", "ide", False),
    ("evaluator", "evaluation", True),
    ("preview", "preview", True),
])
def test_one_service_down_only_its_area_leaves_ready(tmp_path: Path, stopped: str, area: str,
                                                     authoring_ready: bool) -> None:
    ready = _ready(tmp_path, all_up(**{stopped: DOWN}))
    assert ready[area]["state"] == "error"
    assert ready[area]["code"] == f"{stopped}_unavailable"
    assert ready[area]["repair"]
    for other in {"ide", "evaluation", "forge", "preview", "rehearsal"} - {area}:
        assert ready[other]["state"] == "ready", (other, ready[other])
    assert (ready["authoring"]["state"] == "ready") is authoring_ready
    if not authoring_ready:
        assert ready["authoring"]["repair"]


def test_forgejo_down_seen_through_projects_status(tmp_path: Path) -> None:
    prj = _svc(ready=False, code="forge_unavailable", starter_commit=STARTER_COMMIT,
               forge={"reachable": False})
    ready = _ready(tmp_path, all_up(projects=prj))
    assert ready["forge"]["state"] == "error"
    assert ready["forge"]["code"] == "forge_unavailable" and ready["forge"]["repair"]
    assert ready["forge"].get("starters_repo_count") is None
    assert ready["authoring"]["state"] != "ready"
    for other in ("ide", "evaluation", "preview", "rehearsal"):
        assert ready[other]["state"] == "ready"


def test_projects_service_down_is_a_forge_error(tmp_path: Path) -> None:
    ready = _ready(tmp_path, all_up(projects=DOWN))
    assert ready["forge"]["state"] == "error"
    assert ready["forge"]["code"] == "projects_unavailable"
    assert ready["authoring"]["state"] != "ready"


@pytest.mark.parametrize("code", ["starter_changed", "starter_not_seeded"])
def test_projects_not_ready_reports_its_code(tmp_path: Path, code: str) -> None:
    prj = _svc(ready=False, code=code, starter_commit=None,
               forge={"reachable": True, "starters_repo_count": 1})
    ready = _ready(tmp_path, all_up(projects=prj))
    assert ready["forge"]["state"] == "error" and ready["forge"]["code"] == code
    assert ready["forge"]["repair"]


def test_evaluator_reachable_but_not_ready(tmp_path: Path) -> None:
    evl = _svc(ready=False, code="grader_hash_mismatch")
    ready = _ready(tmp_path, all_up(evaluator=evl))
    assert ready["evaluation"]["state"] == "error"
    assert ready["evaluation"]["code"] == "grader_hash_mismatch"
    assert ready["evaluation"]["repair"]


def test_rehearsal_does_not_depend_on_b_services(tmp_path: Path) -> None:
    ready = _ready(tmp_path, {name: DOWN for name in ("projects", "evaluator", "ide", "preview")})
    assert ready["rehearsal"]["state"] == "ready"


def test_readiness_never_carries_secrets_or_urls(tmp_path: Path) -> None:
    text = json.dumps(_ready(tmp_path, all_up()))
    for leak in ("token", "password", "http://", "https://"):
        assert leak not in text.lower(), leak


# ---- catalog --------------------------------------------------------------------------------

def _catalog(tmp_path: Path, upstreams: dict[str, Any]) -> dict[str, Any]:
    reg = _reg(tmp_path)
    ready = catalog.build_readiness(reg, _db(tmp_path), RUNNER_OK, upstreams)
    return catalog.build_catalog(REPO_ROOT, reg, ready)


def test_starter_entry_and_filter(tmp_path: Path) -> None:
    cat = _catalog(tmp_path, all_up())
    starters = [e for e in cat["entries"] if e["kind"] == "starter"]
    assert len(starters) == 1
    s = starters[0]
    assert s["starter_id"] == "review-panel" and s["exercise_id"] is None
    assert s["starter_commit"] == STARTER_COMMIT
    assert s["extendable"] is True and s["disabled_reason"] is None
    assert s["launchable"] is False  # a starter is copied, never run
    assert s["mode"] is None and s["maturity"] == "built"
    filters = {f["id"]: f["count"] for f in cat["filters"]}
    assert filters["starter"] == 1
    assert cat["kpis"]["live_runnable"]["value"] == 1  # the starter does not count


def test_internal_repos_kpi_is_forgejo_starters_count(tmp_path: Path) -> None:
    cat = _catalog(tmp_path, all_up(projects=projects_ok(count=3)))
    assert cat["kpis"]["internal_repos"] == {"value": 3}


def test_forgejo_down_starter_not_extendable_kpi_null(tmp_path: Path) -> None:
    prj = _svc(ready=False, code="forge_unavailable", starter_commit=STARTER_COMMIT,
               forge={"reachable": False})
    cat = _catalog(tmp_path, all_up(projects=prj))
    s = next(e for e in cat["entries"] if e["kind"] == "starter")
    assert s["extendable"] is False and s["disabled_reason"]
    kpi = cat["kpis"]["internal_repos"]
    assert kpi["value"] is None and kpi["reason"]
    live = next(e for e in cat["entries"] if e.get("exercise_id") == "priya-review")
    assert live["launchable"] is True  # other areas keep working


def test_slice_a_stack_has_no_starter_and_kpi_not_configured(tmp_path: Path) -> None:
    ups = {name: NOT_CONFIGURED for name in ("projects", "evaluator", "ide", "preview")}
    cat = _catalog(tmp_path, ups)
    assert not [e for e in cat["entries"] if e["kind"] == "starter"]
    assert cat["kpis"]["internal_repos"] == {"value": None, "reason": "not configured"}


def test_registry_starter_is_curated_and_not_an_exercise() -> None:
    starters = catalog.load_starters()
    assert [s["starter_id"] for s in starters] == ["review-panel"]
    reg = registry.load_registry(inventory_path=None)
    assert "review-panel" not in reg.exercises  # never a runnable exercise


# ---- HTTP probes ----------------------------------------------------------------------------

class _Fake:
    def __init__(self, routes: dict[str, tuple[int, dict[str, str], bytes]]) -> None:
        self.seen: list[dict[str, str]] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:
                fake.seen.append({"path": self.path, **dict(self.headers)})
                status, headers, body = routes.get(self.path, (404, {}, b"{}"))
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _json(payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
    return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()


def test_probe_upstreams_from_config(tmp_path: Path) -> None:
    token = tmp_path / "prj.token"
    token.write_text("tok-" + "p" * 30, encoding="utf-8")
    etoken = tmp_path / "evl.token"
    etoken.write_text("tok-" + "e" * 30, encoding="utf-8")
    prj = _Fake({"/v1/status": _json({"ready": True, "code": "ok",
                                      "starter_commit": STARTER_COMMIT,
                                      "forge": {"reachable": True, "starters_repo_count": 1}})})
    evl = _Fake({"/v1/status": _json({"ready": True, "code": "ready", "problems": []})})
    ide = _Fake({"/healthz": _json({"status": "alive"})})
    preview = _Fake({"/": (404, {"Content-Security-Policy": PREVIEW_CSP}, b"not found")})
    try:
        class Cfg:
            projects_url, projects_token_file = prj.url, token
            evaluator_url, evaluator_token_file = evl.url, etoken
            ide_probe_url, preview_probe_url = ide.url + "/healthz", preview.url + "/"

        ups = catalog.probe_upstreams(Cfg())
        assert all(ups[n]["ready"] for n in ("projects", "evaluator", "ide", "preview")), ups
        assert prj.seen[0]["X-Studio-Service-Token"] == "tok-" + "p" * 30
        assert evl.seen[0]["X-Studio-Service-Token"] == "tok-" + "e" * 30
        assert "X-Studio-Service-Token" not in ide.seen[0]  # no token leaves for web probes
        assert "X-Studio-Service-Token" not in preview.seen[0]
        ready = catalog.build_readiness(_reg(tmp_path), _db(tmp_path), RUNNER_OK, ups)
        assert ready["authoring"]["state"] == "ready"
    finally:
        for f in (prj, evl, ide, preview):
            f.stop()


def test_probe_rejects_stub_and_missing_token(tmp_path: Path) -> None:
    stub = _Fake({"/v1/status": (503, {"Content-Type": "application/json"},
                                 b'{"error": "stub_service"}'),
                  "/": (503, {}, b'{"error": "stub_service"}')})
    try:
        class Cfg:
            projects_url, projects_token_file = stub.url, tmp_path / "absent.token"
            evaluator_url, evaluator_token_file = stub.url, None
            ide_probe_url, preview_probe_url = stub.url + "/", stub.url + "/"

        ups = catalog.probe_upstreams(Cfg())
        for name in ("projects", "evaluator", "ide", "preview"):
            assert ups[name]["configured"] and not ups[name]["ready"], (name, ups[name])
        # a 4xx without the preview CSP is not the preview server
        assert not ups["preview"]["ready"]
    finally:
        stub.stop()


def test_probe_unreachable_and_unconfigured() -> None:
    class Cfg:
        projects_url = "http://127.0.0.1:9"
        projects_token_file = None
        evaluator_url = evaluator_token_file = None
        ide_probe_url = "http://127.0.0.1:9/healthz"
        preview_probe_url = None

    ups = catalog.probe_upstreams(Cfg())
    assert ups["projects"]["configured"] and not ups["projects"]["reachable"]
    assert not ups["evaluator"]["configured"]
    assert ups["ide"]["configured"] and not ups["ide"]["reachable"]
    assert not ups["preview"]["configured"]


@pytest.mark.parametrize("url", ["ftp://x/", "http://user@host/", "file:///etc/passwd", "http:///"])
def test_probe_refuses_odd_urls(url: str) -> None:
    class Cfg:
        projects_url = evaluator_url = None
        projects_token_file = evaluator_token_file = None
        ide_probe_url, preview_probe_url = url, None

    assert catalog.probe_upstreams(Cfg())["ide"]["configured"] is False
