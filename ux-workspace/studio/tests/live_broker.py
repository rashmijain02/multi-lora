"""The real Studio broker (``broker/broker_service.py``) against a fake upstream, for live tests.

Used by ``test_runner_live.py`` and ``test_proposals.py``: the runner and the projects service
talk to the broker's real admin API and their agents (``fake_hermes_live.py``,
``fake_opencode.py``) to its real model port, exactly as in the deployment. Only the upstream is
fake: ``FakeModel`` stands in for ``lab-vllm`` on loopback (a fixed key from a key file in the
test's temp directory). ``owner-litellm`` points at a closed loopback port with no key file and is
never the active upstream, so no test reaches the owner's proxy or the lab host.

``LiveBroker.admin_calls`` records every admin request (method, path, caller) so tests can
assert that a code path never contacted the broker. Every key here is fake and assembled at
runtime (see ``test_no_key_in_repo.py``).
"""

from __future__ import annotations

import http.client
import json
import sqlite3
import sys
import threading
from collections.abc import Callable
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

STUDIO = Path(__file__).resolve().parents[1]
for _p in (STUDIO / "broker", STUDIO / "control"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import broker_service as BS
import service_auth as SA

LAB_KEY = "lab" + "vllm" + "-live-5e6f7a8b9c0d"
SIU_ALIAS = "lab-siu"        # system_into_user configured (the broker moves system messages)
PLAIN_ALIAS = "lab-plain"    # system_into_user off
UPSTREAM = "lab-vllm"
HERMES_SCOPE = ["synthetic_fixture_priya-001", "synthetic_fixture_priya-003", "persona_policy",
                "persona_profile"]
OPENCODE_SCOPE = ["learner_copy_files", "brief_and_criteria", "learner_prompt"]
POLICY: dict[str, Any] = {
    "schema": 1,
    "active_upstream": UPSTREAM,
    "aliases": {
        SIU_ALIAS: {"upstream": UPSTREAM, "model": "org/model-siu", "system_into_user": True},
        PLAIN_ALIAS: {"upstream": UPSTREAM, "model": "org/model-plain",
                      "system_into_user": False},
    },
    "caps": {"requests": 200, "tokens": 1_000_000, "concurrent": 2,
             "max_tokens_per_request": 512, "authorization_ttl_minutes": 60,
             "use_token_ttl_minutes": 30},
}


class FakeModel:
    """The ``lab-vllm`` upstream: OpenAI-style JSON chat completions, recorded.

    ``status`` (200, or an error status the broker turns into 502 ``provider_error``),
    ``reply`` (assistant text; may carry fake-agent directives), ``hang_after`` (int: the call
    with that many earlier chat calls waits until ``release`` is set or the broker cuts it) and
    ``on_chat`` (callback run for every chat call, e.g. to inspect the agent's state).
    """

    def __init__(self) -> None:
        self.status = 200
        self.reply = "ok"
        self.hang_after: int | None = None
        self.on_chat: Callable[[dict[str, Any]], None] | None = None
        self.chats: list[dict[str, Any]] = []
        self.hanging = threading.Event()
        self.release = threading.Event()
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a: Any) -> None:
                pass

            def _json(self, status: int, payload: Any) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _any(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                key_ok = self.headers.get("Authorization") == f"Bearer {LAB_KEY}"
                if self.command == "GET" and self.path == "/health":
                    self._json(200, {"ok": True})
                elif self.command == "GET" and self.path == "/v1/models" and key_ok:
                    self._json(200, {"object": "list", "data": [
                        {"id": a["model"]} for a in POLICY["aliases"].values()]})
                elif self.command == "POST" and self.path == "/v1/chat/completions" and key_ok:
                    fake.chat(self, json.loads(body or b"{}"))
                else:
                    self._json(404, {"error": "not_found"})

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def chat(self, h: Any, body: dict[str, Any]) -> None:
        with self.lock:
            prior = len(self.chats)
            record = {"model": body.get("model"), "messages": body.get("messages")}
            self.chats.append(record)
        if self.on_chat is not None:
            self.on_chat(record)
        if self.hang_after is not None and prior >= self.hang_after:
            self.hanging.set()
            self.release.wait(30)
        if self.status != 200:
            h._json(self.status, {"error": {"message": "upstream failure"}})
            return
        h._json(200, {"id": "c1", "object": "chat.completion", "model": body.get("model"),
                      "choices": [{"index": 0, "finish_reason": "stop",
                                   "message": {"role": "assistant", "content": self.reply}}],
                      "usage": {"prompt_tokens": 11, "completion_tokens": 7,
                                "total_tokens": 18}})

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


class LiveBroker:
    """A started ``BrokerService`` (admin + model ports on loopback) in front of ``FakeModel``."""

    def __init__(self, tmp: Path) -> None:
        tmp.mkdir(parents=True, exist_ok=True)
        self.tmp = tmp
        self.model = FakeModel()
        key_file = tmp / "host-secret-location" / "lab.key"
        key_file.parent.mkdir()
        key_file.write_text(LAB_KEY + "\n", encoding="utf-8")
        policy_file = tmp / "secrets" / "broker.json"
        policy_file.parent.mkdir()
        policy_file.write_text(json.dumps(POLICY), encoding="utf-8")
        upstreams = {
            UPSTREAM: BS.Upstream(UPSTREAM, self.model.url, "/health", "key_file", key_file),
            # Never active here; a closed port and no key file, never the owner's proxy.
            "owner-litellm": BS.Upstream("owner-litellm", "http://127.0.0.1:9",
                                         "/health/liveliness", "env_file",
                                         tmp / "host-secret-location" / "absent.env"),
        }
        self.config = BS.BrokerConfig(
            state_db=tmp / "broker-state" / "broker.sqlite3", secret_dir=tmp / "broker-secret",
            policy_file=policy_file, upstreams=upstreams, automation=True,
            admin_host="127.0.0.1", admin_port=0, model_host="127.0.0.1", model_port=0,
            upstream_timeout=30.0)
        self.service = BS.BrokerService(self.config)
        self.service.startup()
        assert self.service.configured, self.service.problem
        self.admin_calls: list[tuple[str, str, str | None]] = []
        calls, service = self.admin_calls, self.service

        class RecordingAdmin(BS.AdminHandler):
            def _handle(self, method: str) -> None:
                caller = service.identify(self.headers.get(SA.SERVICE_TOKEN_HEADER, ""))
                calls.append((method, self.path, caller))
                super()._handle(method)

        RecordingAdmin.service = service
        self.admin_server = ThreadingHTTPServer(("127.0.0.1", 0), RecordingAdmin)
        self.model_server = ThreadingHTTPServer(
            ("127.0.0.1", 0), type("BoundModel", (BS.ModelHandler,), {"service": service}))
        for server in (self.admin_server, self.model_server):
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self._closed = False
        self._grants = 0

    # -- addresses and the callers' token files (what Compose mounts read-only) --
    @property
    def admin_url(self) -> str:
        return f"http://127.0.0.1:{self.admin_server.server_address[1]}"

    @property
    def model_url(self) -> str:
        return f"http://127.0.0.1:{self.model_server.server_address[1]}/v1"

    def token_file(self, caller: str) -> Path:
        return SA.token_file(self.config.secret_dir, caller)

    # -- control's view (the browser's grant/revoke through the sidecar) --
    def admin(self, method: str, path: str, body: Any = None, caller: str = "control",
              key: str | None = None) -> tuple[int, dict[str, Any]]:
        headers = {SA.SERVICE_TOKEN_HEADER: SA.read_token(self.token_file(caller)) or "",
                   "Content-Type": "application/json"}
        if key is not None:
            headers["Idempotency-Key"] = key
        conn = http.client.HTTPConnection("127.0.0.1", self.admin_server.server_address[1],
                                          timeout=15)
        try:
            conn.request(method, path, body=None if body is None else json.dumps(body).encode(),
                         headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
        finally:
            conn.close()

    def grant(self, agent: str = "hermes", alias: str = SIU_ALIAS,
              project_id: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"agent": agent, "model_alias": alias,
                                "data_scope_ack": HERMES_SCOPE if agent == "hermes"
                                else OPENCODE_SCOPE}
        if project_id is not None:
            body["project_id"] = project_id
        self._grants += 1
        key = f"grant-{self._grants:04d}-{agent}"
        status, auth = self.admin("POST", "/v1/live/authorizations", body, key=key)
        assert status == 201, auth
        return auth

    def revoke(self, authorization_id: str) -> dict[str, Any]:
        status, auth = self.admin("POST", f"/v1/live/authorizations/{authorization_id}/revoke")
        assert status == 200 and auth["state"] == "revoked", auth
        return auth

    def use(self, use_id: str) -> dict[str, Any]:
        status, view = self.admin("GET", f"/v1/live/uses/{use_id}")
        assert status == 200, view
        return view

    def use_rows(self) -> int:
        with closing(sqlite3.connect(self.config.state_db)) as conn:
            return conn.execute("SELECT COUNT(*) FROM use_tokens").fetchone()[0]

    def admin_paths(self, caller: str | None = None) -> list[tuple[str, str]]:
        return [(m, p) for m, p, c in self.admin_calls if caller is None or c == caller]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for server in (self.admin_server, self.model_server):
            server.shutdown()
            server.server_close()
        self.model.close()
