"""Shared helpers and fixtures for the Studio control-plane tests.

Every test runs against temporary state: a copy of the Workshop 4 inputs PersonaDesk needs, a
fresh PersonaDesk state database, a fresh run ledger and fresh token files. Nothing here reads
or writes the developer's git-ignored ``workshops/040-personal-agent-multilora/config/operators.json``
or ``artifacts/``; the copy carries its own operator file for the fixed runner principal.

Run from the repository root with Workshop 4's environment (it provides ``hermes_plugin``):

    workshops/040-personal-agent-multilora/.venv/Scripts/python.exe -m pytest ux-workspace/studio/tests -q
"""

from __future__ import annotations

import http.client
import json
import shutil
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTROL_DIR = REPO_ROOT / "ux-workspace" / "studio" / "control"
WORKSHOP2 = REPO_ROOT / "workshops" / "040-personal-agent-multilora"
PORTAL_SIDECAR_DIR = REPO_ROOT / "workshops" / "080-persona-portal" / "sidecar"

for _path in (CONTROL_DIR, PORTAL_SIDECAR_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import control_sidecar
import registry
import runner_service

OPERATOR = "studio-runner"
PERSONA_CLIENT = "priya-raman-support"
WORKSHOP_INPUTS = (
    "config/persona_permissions.json",
    "fixtures/priya-raman-support",
    "policies",
    "profiles",
    "scripts/fake_hermes.py",
)
SERVICE_TOKEN = "svc-" + "a1" * 20
SIDECAR_TOKEN = "tok-" + "b2" * 20


def copy_workshop(dst: Path) -> Path:
    """Copy the Workshop 4 inputs a rehearsal run reads, plus a test-only operator file."""
    for rel in WORKSHOP_INPUTS:
        src = WORKSHOP2 / rel
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(src, target)
    (dst / "config" / "operators.json").write_text(
        json.dumps({"operators": {OPERATOR: [PERSONA_CLIENT]}}), encoding="utf-8")
    return dst


def write_inventory(path: Path, workshop_root: Path, release_id: str = "rel-test-0001") -> str:
    reg = registry.load_registry(inventory_path=None)
    revision = registry.compute_starter_revision(workshop_root, reg.exercises["priya-review"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": 1,
        "release_id": release_id,
        "exercises": {"priya-review": {"starter_revision": revision}},
    }), encoding="utf-8")
    return revision


@pytest.fixture
def studio_env(tmp_path: Path) -> dict[str, Path]:
    workshop = copy_workshop(tmp_path / "workshop")
    inventory = tmp_path / "release" / "inventory.json"
    revision = write_inventory(inventory, workshop)
    token_file = tmp_path / "control-secret" / "service-token"
    token_file.parent.mkdir()
    token_file.write_text(SERVICE_TOKEN, encoding="utf-8")
    return {
        "tmp": tmp_path,
        "workshop": workshop,
        "inventory": inventory,
        "revision": revision,  # type: ignore[dict-item]
        "personadesk_db": tmp_path / "personadesk-state" / "pd-priya.db",
        "ledger_db": tmp_path / "playground-state" / "ledger.sqlite3",
        "service_token_file": token_file,
        "exports_dir": tmp_path / "run-exports",
    }


def make_runner_config(env: dict[str, Any], **overrides: Any) -> runner_service.RunnerConfig:
    values: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": 0,
        "workshop_root": env["workshop"],
        "personadesk_db": env["personadesk_db"],
        "ledger_db": env["ledger_db"],
        "service_token_file": env["service_token_file"],
        "inventory_path": env["inventory"],
        "operator": OPERATOR,
        "exports_dir": env["exports_dir"],
    }
    values.update(overrides)
    return runner_service.RunnerConfig(**values)


class Running:
    """A started service bound to an ephemeral loopback port."""

    def __init__(self, server: Any, service: Any = None) -> None:
        self.server = server
        self.service = service
        self.port = server.server_address[1]
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def start_runner(env: dict[str, Any], **overrides: Any) -> Running:
    service = runner_service.RunnerService(make_runner_config(env, **overrides))
    service.startup()
    return Running(runner_service.make_server(service, "127.0.0.1", 0), service)


@pytest.fixture
def runner(studio_env: dict[str, Any]) -> Iterator[Running]:
    running = start_runner(studio_env)
    yield running
    running.service.wait_idle(60)
    running.stop()


class FakeUpstream:
    """A loopback JSON service that records every request (stands in for projects/evaluator).

    ``responses`` maps ``(method, path)`` (path without query) to ``(status, payload)`` or
    ``(status, payload, content_type)``; anything
    else answers 200 ``{"ok": true, "path": <path>}``. ``big`` pads the payload to that many
    bytes, to test the sidecar's response caps.
    """

    def __init__(self) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.calls: list[dict[str, Any]] = []
        self.responses: dict[tuple[str, str], tuple[int, Any]] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                pass

            def _any(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                path = self.path.split("?", 1)[0]
                outer.calls.append({"method": self.command, "path": self.path,
                                    "headers": dict(self.headers.items()), "body": body})
                status, payload, *ctype = outer.responses.get(
                    (self.command, path), (200, {"ok": True, "path": self.path}))
                raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype[0] if ctype else "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def request(port: int, method: str, path: str, *, headers: dict[str, str] | None = None,
            body: bytes | str | dict | None = None) -> tuple[int, dict[str, Any], dict[str, str]]:
    if isinstance(body, dict):
        body = json.dumps(body)
    if isinstance(body, str):
        body = body.encode("utf-8")
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=30)) as conn:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {"_raw": raw.decode("utf-8", "replace")}
        return resp.status, payload, dict(resp.getheaders())


def svc_headers(key: str | None = None, token: str = SERVICE_TOKEN) -> dict[str, str]:
    headers = {"X-Studio-Service-Token": token}
    if key is not None:
        headers["Content-Type"] = "application/json"
        headers["Idempotency-Key"] = key
    return headers


def caller_token(env: dict[str, Any], caller: str) -> str:
    """The runner's generated inbound token for ``caller`` (contract §9, H3)."""
    if caller == "control":
        return env["service_token_file"].read_text(encoding="utf-8").strip()
    path = env["service_token_file"].parent / caller / f"inbound-token-{caller}"
    return path.read_text(encoding="utf-8").strip()


def run_body(revision: str, **changes: Any) -> dict[str, Any]:
    body = {"exercise_id": "priya-review", "subject_revision": revision, "mode": "rehearsal"}
    body.update(changes)
    return body


def wait_terminal(port: int, run_id: str, timeout: float = 60.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, payload, _ = request(port, "GET", f"/v1/runs/{run_id}", headers=svc_headers())
        assert status == 200, payload
        if payload["status"] in ("awaiting_review", "failed", "interrupted"):
            return payload
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish in {timeout}s")


def db_rows(path: Path, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]
        except sqlite3.OperationalError:
            return []


def counts(env: dict[str, Any]) -> tuple[int, int, int]:
    """(native jobs, native drafts, ledger runs)."""
    jobs = len(db_rows(env["personadesk_db"], "SELECT job_id FROM jobs"))
    drafts = len(db_rows(env["personadesk_db"], "SELECT draft_id FROM drafts"))
    runs = len(db_rows(env["ledger_db"], "SELECT run_id FROM runs"))
    return jobs, drafts, runs


def workbench_drafts(env: dict[str, Any], job_id: str | None = None) -> list[dict[str, Any]]:
    """What the read-only 080-persona-portal Workbench sidecar would list for Priya."""
    import personadesk_sidecar as wb

    config = wb.SidecarConfig(persona=PERSONA_CLIENT, state_db=env["personadesk_db"],
                              token_file=env["tmp"] / "unused.token")
    drafts = wb.PersonaData(config).drafts()
    return [d for d in drafts if job_id is None or d["job_id"] == job_id]


__all__ = [
    "OPERATOR",
    "PERSONA_CLIENT",
    "REPO_ROOT",
    "SERVICE_TOKEN",
    "SIDECAR_TOKEN",
    "FakeUpstream",
    "Running",
    "caller_token",
    "control_sidecar",
    "copy_workshop",
    "counts",
    "db_rows",
    "make_runner_config",
    "request",
    "run_body",
    "start_runner",
    "svc_headers",
    "wait_terminal",
    "workbench_drafts",
    "write_inventory",
]
