"""Model broker against fake upstreams (contracts §9, §16; research R18; T-C03).

The broker is the only path from agents to a model. Upstreams are fixed in code and selected by
the owner's ``broker.json`` (never by the browser): ``owner-litellm`` (owner's manual testing
only; master key from the owner's env file) and ``lab-vllm`` (LAN vLLM; key from a key file).
Here both are replaced by local fakes that record every request; no test reaches either real
address.

Asserted: fixed upstream paths only (admin routes unreachable), alias allowlist and model
mapping, the agent's credentials never forwarded, LiteLLM-honoured body fields stripped,
``system_into_user`` applied and disclosed per call, the upstream id recorded per call, no /
expired / revoked token -> 403 with zero upstream calls, revoke cuts an in-flight stream, caps ->
429, per-use tokens end with their run/proposal, logs and ledger hold metadata only, keys never
echoed, and the admin port accepts only control/projects/runner within their scopes.

Every key below is fake and assembled at runtime (see ``test_no_key_in_repo.py``).
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
STUDIO = REPO / "ux-workspace" / "studio"
for _p in (STUDIO / "broker", STUDIO / "control"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import broker_service as BS
import service_auth as SA

HEADER = SA.SERVICE_TOKEN_HEADER
KEY_VAR = "LITELLM_MASTER" + "_KEY"
OWNER_KEY = "s" + "k-" + "fakeowner" + "9f8e7d6c5b4a"
LAB_KEY = "lab" + "vllm" + "-0a1b2c3d4e5f6a7b"
RUN = "run-0123456789ab"
RUN2 = "run-0123456789ac"
PRP = "prp-0123456789ab"
LAU = "lau-0123456789ab"
HERMES_SCOPE = ["synthetic_fixture_priya-001", "synthetic_fixture_priya-003", "persona_policy",
                "persona_profile"]
OPENCODE_SCOPE = ["learner_copy_files", "brief_and_criteria", "learner_prompt"]
PROMPT = "PROMPT-SECRET-TEXT do not log me"

POLICY: dict[str, Any] = {
    "schema": 1,
    "active_upstream": "lab-vllm",
    "aliases": {
        "lab-a": {"upstream": "lab-vllm", "model": "org/model-a", "system_into_user": False},
        "lab-b": {"upstream": "lab-vllm", "model": "org/model-b", "system_into_user": True},
        "owner-a": {"upstream": "owner-litellm", "model": "claude-sonnet-5.5",
                    "system_into_user": True},
    },
    "caps": {"requests": 5, "tokens": 10_000, "concurrent": 1, "max_tokens_per_request": 512,
             "authorization_ttl_minutes": 60, "use_token_ttl_minutes": 30},
}


# ---- fake upstream ---------------------------------------------------------------------------

class FakeUpstream:
    """Records every request; answers like vLLM/LiteLLM for the allowlisted paths."""

    def __init__(self, key: str, health_path: str, models: list[str]) -> None:
        self.key, self.health_path, self.models = key, health_path, models
        self.requests: list[dict[str, Any]] = []
        self.mode = "ok"
        self.release = threading.Event()
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *_a: Any) -> None:
                pass

            def _record(self) -> bytes:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                with fake.lock:
                    fake.requests.append({"method": self.command, "path": self.path,
                                          "headers": dict(self.headers.items()), "body": body})
                return body

            def _json(self, status: int, payload: Any, extra: dict[str, str] | None = None):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("x-litellm-key-alias", "owner-master")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _any(self) -> None:
                body = self._record()
                auth = self.headers.get("Authorization", "")
                if self.command == "GET" and self.path == fake.health_path:
                    self._json(200, "I'm alive!")
                elif self.command == "GET" and self.path == "/v1/models":
                    if auth != f"Bearer {fake.key}":
                        self._json(401, {"error": "unauthorized"})
                    else:
                        self._json(200, {"object": "list",
                                         "data": [{"id": m} for m in fake.models]})
                elif self.command == "POST" and self.path == "/v1/chat/completions":
                    fake.chat(self, json.loads(body or b"{}"), auth)
                else:
                    self._json(200, {"reached": self.path})  # a leak would "succeed"

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def chat_calls(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["path"] == "/v1/chat/completions"]

    def chat(self, h: BaseHTTPRequestHandler, body: dict[str, Any], auth: str) -> None:
        mode = self.mode
        usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        if mode == "error500":
            h._json(500, {"error": {"message": f"upstream detail {auth}"}})
            return
        if mode in ("ok", "echo_auth", "no_usage"):
            content = f"echo {auth}" if mode == "echo_auth" else "hello"
            payload: dict[str, Any] = {
                "id": "c1", "object": "chat.completion", "model": body.get("model"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                             "finish_reason": "stop"}]}
            if mode != "no_usage":
                payload["usage"] = usage
            h._json(200, payload)
            return
        # streaming modes
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("x-litellm-key-alias", "owner-master")
        h.end_headers()

        def event(obj: Any) -> None:
            h.wfile.write(b"data: " + (obj if isinstance(obj, bytes) else
                                       json.dumps(obj).encode()) + b"\n\n")
            h.wfile.flush()

        try:
            if mode == "hang":
                event({"choices": [{"delta": {"content": "FIRST" + "." * 200}}]})
                self.release.wait(10)
                event({"choices": [{"delta": {"content": "AFTER-RELEASE"}}]})
            else:
                # The echo stays inside one event: byte-level redaction cannot see a key that
                # the upstream splits across two JSON deltas (reported limitation).
                text = f"echo {auth}" if mode == "stream_echo_auth" else "hello"
                event({"choices": [{"delta": {"content": text}}]})
                event({"choices": [{"delta": {"content": " done"}}]})
                event({"choices": [], "usage": usage})
            event(b"[DONE]")
        except OSError:
            pass

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


# ---- broker under test -----------------------------------------------------------------------

class Clock:
    def __init__(self) -> None:
        self.offset = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset


class Broker:
    def __init__(self, tmp: Path, *, policy: dict[str, Any] | None = None,
                 lab_key: bool = True, owner_key: bool = True, automation: bool = False,
                 lab_url: str | None = None) -> None:
        self.tmp = tmp
        self.lab = FakeUpstream(LAB_KEY, "/health", ["org/model-a", "org/model-b"])
        self.owner = FakeUpstream(OWNER_KEY, "/health/liveliness", ["claude-sonnet-5.5"])
        secrets_dir = tmp / "host-secret-location"
        secrets_dir.mkdir()
        self.lab_key_file = secrets_dir / "lab.key"
        self.owner_env_file = secrets_dir / "owner.env"
        if lab_key:
            self.lab_key_file.write_text(LAB_KEY + "\n", encoding="utf-8")
        if owner_key:
            self.owner_env_file.write_text(f"OTHER=1\n{KEY_VAR}={OWNER_KEY}\n", encoding="utf-8")
        self.policy_file = tmp / "secrets" / "broker.json"
        self.policy_file.parent.mkdir()
        self.policy_file.write_text(json.dumps(policy or POLICY), encoding="utf-8")
        upstreams = {
            "lab-vllm": BS.Upstream("lab-vllm", lab_url or self.lab.url, "/health", "key_file",
                                    self.lab_key_file),
            "owner-litellm": BS.Upstream("owner-litellm", self.owner.url, "/health/liveliness",
                                         "env_file", self.owner_env_file),
        }
        self.clock = Clock()
        self.config = BS.BrokerConfig(
            state_db=tmp / "broker-state" / "broker.sqlite3", secret_dir=tmp / "broker-secret",
            policy_file=self.policy_file, upstreams=upstreams, automation=automation,
            admin_host="127.0.0.1", admin_port=0, model_host="127.0.0.1", model_port=0,
            upstream_timeout=10.0)
        self.service = BS.BrokerService(self.config, now=self.clock)
        self.service.startup()
        self.admin_server, self.model_server = BS.make_servers(self.service)
        for server in (self.admin_server, self.model_server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.tokens = {c: SA.read_token(p)
                       for c, p in SA.token_files("broker", self.config.secret_dir).items()}

    @property
    def admin_port(self) -> int:
        return self.admin_server.server_address[1]

    @property
    def model_port(self) -> int:
        return self.model_server.server_address[1]

    def close(self) -> None:
        for server in (self.admin_server, self.model_server):
            server.shutdown()
            server.server_close()
        self.lab.close()
        self.owner.close()

    # admin port
    def admin(self, method: str, path: str, caller: str | None = "control", body: Any = None,
              key: str | None = None, token: str | None = None) -> tuple[int, dict[str, Any]]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if caller is not None:
            headers[HEADER] = self.tokens[caller]
        if token is not None:
            headers[HEADER] = token
        if key is not None:
            headers["Idempotency-Key"] = key
        status, _, raw = _http(self.admin_port, method, path, headers, body)
        return status, (json.loads(raw) if raw else {})

    def grant(self, agent: str = "hermes", alias: str = "lab-a",
              key: str = "grant-key-0001") -> dict[str, Any]:
        scope = HERMES_SCOPE if agent == "hermes" else OPENCODE_SCOPE
        status, body = self.admin("POST", "/v1/live/authorizations",
                                  body={"agent": agent, "model_alias": alias,
                                        "data_scope_ack": scope}, key=key)
        assert status == 201, body
        return body

    def issue(self, authorization_id: str, use_id: str = RUN,
              caller: str | None = None) -> str:
        caller = caller or ("runner" if use_id.startswith("run-") else "projects")
        status, body = self.admin("POST", f"/v1/live/authorizations/{authorization_id}/tokens",
                                  caller=caller, body={"use_id": use_id})
        assert status == 201, body
        return body["token"]

    def live_token(self, agent: str = "hermes", alias: str = "lab-a", use_id: str = RUN) -> str:
        return self.issue(self.grant(agent, alias)["authorization_id"], use_id)

    # model port
    def chat(self, token: str | None, body: Any, path: str = "/v1/chat/completions",
             method: str = "POST", headers: dict[str, str] | None = None,
             ) -> tuple[int, dict[str, str], bytes]:
        h = {"Content-Type": "application/json", **(headers or {})}
        if token is not None:
            h["Authorization"] = f"Bearer {token}"
        return _http(self.model_port, method, path, h, body)

    def upstream_requests(self) -> int:
        return len(self.lab.requests) + len(self.owner.requests)


def _http(port: int, method: str, path: str, headers: dict[str, str], body: Any,
          ) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        data = body if isinstance(body, bytes) else (
            None if body is None else json.dumps(body).encode())
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def chat_body(alias: str = "lab-a", **extra: Any) -> dict[str, Any]:
    return {"model": alias, "messages": [{"role": "system", "content": "SYS"},
                                         {"role": "user", "content": PROMPT}], **extra}


@pytest.fixture
def broker(tmp_path: Path) -> Iterator[Broker]:
    b = Broker(tmp_path)
    yield b
    b.close()


def make(tmp_path: Path, **kw: Any) -> Broker:
    return Broker(tmp_path, **kw)


def _caps(**caps: int) -> dict[str, Any]:
    policy = json.loads(json.dumps(POLICY))
    policy["caps"].update(caps)
    return policy


# ---- admin port: tokens and scopes -----------------------------------------------------------

ADMIN_SAMPLES = [
    ("GET", "/v1/status"),
    ("GET", "/v1/live/status"),
    ("POST", "/v1/live/authorizations"),
    ("GET", f"/v1/live/authorizations/{LAU}"),
    ("POST", f"/v1/live/authorizations/{LAU}/revoke"),
    ("POST", f"/v1/live/authorizations/{LAU}/tokens"),
    ("GET", "/v1/live/agents/hermes"),
    ("GET", "/v1/live/agents/opencode"),
    ("GET", f"/v1/live/uses/{RUN}"),
    ("GET", f"/v1/live/uses/{PRP}"),
    ("POST", f"/v1/live/uses/{RUN}/end"),
    ("POST", f"/v1/live/uses/{PRP}/end"),
    ("POST", "/v1/chat/completions"),
    ("GET", "/v1/models"),
]
EXPECTED_SCOPE = {
    "control": {0, 1, 2, 3, 4, 6, 7, 8, 9},
    "projects": {3, 5, 7, 9, 11},
    "runner": {3, 5, 6, 8, 10},
}


def test_broker_scope_table_in_service_auth() -> None:
    assert set(SA.SCOPES["broker"]) == {"control", "projects", "runner"}
    for caller, allowed in EXPECTED_SCOPE.items():
        for i, (method, path) in enumerate(ADMIN_SAMPLES):
            assert SA.in_scope("broker", caller, method, path) is (i in allowed), \
                (caller, method, path)
    assert "broker" in SA.CALLER_MOUNTS["runner"] and SA.CALLER_MOUNTS["runner"] == ("broker",)


def test_admin_requires_a_known_service_token(broker: Broker) -> None:
    assert broker.admin("GET", "/v1/live/status", caller=None)[0] == 401
    assert broker.admin("GET", "/v1/live/status", caller=None, token="x" * 40)[0] == 401
    assert broker.admin("GET", "/health", caller=None)[0] == 200
    files = SA.token_files("broker", broker.config.secret_dir)
    assert set(files) == {"control", "projects", "runner"} and all(broker.tokens.values())


@pytest.mark.parametrize("caller", ["control", "projects", "runner"])
def test_admin_enforces_each_callers_scope(broker: Broker, caller: str) -> None:
    for i, (method, path) in enumerate(ADMIN_SAMPLES):
        status, _ = broker.admin(method, path, caller=caller, body={})
        if i in EXPECTED_SCOPE[caller]:
            assert status not in (401, 403), (caller, method, path, status)
        else:
            assert status in (403, 404), (caller, method, path, status)
    assert broker.lab.chat_calls() == [] and broker.owner.requests == []


def test_model_port_does_not_serve_admin_routes(broker: Broker) -> None:
    token = broker.live_token()
    for method, path in (("GET", "/v1/live/status"), ("POST", "/v1/live/authorizations"),
                         ("GET", "/v1/status")):
        status, _, _ = broker.chat(token, {}, path=path, method=method)
        assert status in (404, 405)


# ---- status ----------------------------------------------------------------------------------

def test_status_reports_active_upstream_without_secrets(broker: Broker) -> None:
    status, body = broker.admin("GET", "/v1/live/status")
    assert status == 200
    assert body["upstream"] == "lab-vllm" and body["key_configured"] is True
    assert body["reachable"] is True and body["aliases"] == ["lab-a", "lab-b"]
    assert body["extra_aliases_warning"] is False and body["missing_aliases"] == []
    assert body["system_into_user"] == {"lab-a": False, "lab-b": True}
    assert body["authorizations"] == []
    text = json.dumps(body)
    for secret in (LAB_KEY, OWNER_KEY, broker.lab.url, broker.owner.url, "127.0.0.1",
                   str(broker.tmp), "host-secret-location", "owner-a"):
        assert secret not in text, secret
    models = [r for r in broker.lab.requests if r["path"] == "/v1/models"]
    assert models and models[0]["headers"]["Authorization"] == f"Bearer {LAB_KEY}"
    assert any(r["path"] == "/health" for r in broker.lab.requests)
    assert broker.owner.requests == []  # inactive upstream never contacted
    ok, ready = broker.admin("GET", "/v1/status")
    assert ok == 200 and ready["ready"] is True and ready["service"] == "broker"


def test_status_warns_on_extra_and_flags_missing_models(tmp_path: Path) -> None:
    b = make(tmp_path)
    try:
        b.lab.models = ["org/model-a", "org/model-b", "org/extra"]
        b.service.invalidate_status()
        body = b.admin("GET", "/v1/live/status")[1]
        assert body["extra_aliases_warning"] is True and "org/extra" not in json.dumps(body)
        b.lab.models = ["org/model-a"]
        b.service.invalidate_status()
        body = b.admin("GET", "/v1/live/status")[1]
        assert body["missing_aliases"] == ["lab-b"]
        ready = b.admin("GET", "/v1/status")[1]
        assert ready["ready"] is False and ready["code"] == "alias_missing"
    finally:
        b.close()


def test_without_key_live_is_not_configured(tmp_path: Path) -> None:
    b = make(tmp_path, lab_key=False)
    try:
        body = b.admin("GET", "/v1/live/status")[1]
        assert body["key_configured"] is False
        status, grant = b.admin("POST", "/v1/live/authorizations", key="grant-key-0001",
                                body={"agent": "hermes", "model_alias": "lab-a",
                                      "data_scope_ack": HERMES_SCOPE})
        assert (status, grant["error"]) == (503, "live_not_configured")
        assert b.admin("GET", "/v1/status")[1]["code"] == "live_not_configured"
        assert b.lab.chat_calls() == [] and b.owner.requests == []
    finally:
        b.close()


def test_without_policy_live_is_not_configured(tmp_path: Path) -> None:
    b = make(tmp_path)
    try:
        b.policy_file.unlink()
        b.service.startup()
        assert b.admin("GET", "/v1/status")[1]["code"] == "live_not_configured"
        status, _ = b.admin("POST", "/v1/live/authorizations", key="grant-key-0002",
                            body={"agent": "hermes", "model_alias": "lab-a",
                                  "data_scope_ack": HERMES_SCOPE})
        assert status == 503
    finally:
        b.close()


# ---- automation can never use owner-litellm --------------------------------------------------

def test_automation_mode_refuses_owner_litellm(tmp_path: Path) -> None:
    policy = json.loads(json.dumps(POLICY))
    policy["active_upstream"] = "owner-litellm"
    b = make(tmp_path, policy=policy, automation=True)
    try:
        ready = b.admin("GET", "/v1/status")[1]
        assert ready["ready"] is False and ready["code"] == "owner_upstream_not_for_automation"
        status, body = b.admin("POST", "/v1/live/authorizations", key="grant-key-0003",
                               body={"agent": "hermes", "model_alias": "owner-a",
                                     "data_scope_ack": HERMES_SCOPE})
        assert (status, body["error"]) == (503, "owner_upstream_not_for_automation")
        assert b.owner.requests == []  # not even a health probe
    finally:
        b.close()


def test_owner_litellm_manual_mode_uses_env_file_key_and_records_upstream(
        tmp_path: Path) -> None:
    policy = json.loads(json.dumps(POLICY))
    policy["active_upstream"] = "owner-litellm"
    b = make(tmp_path, policy=policy)
    try:
        token = b.live_token(alias="owner-a")
        status, _, raw = b.chat(token, chat_body("owner-a"))
        assert status == 200, raw
        call = b.owner.chat_calls()[0]
        assert call["headers"]["Authorization"] == f"Bearer {OWNER_KEY}"
        sent = json.loads(call["body"])
        assert sent["model"] == "claude-sonnet-5.5"
        assert [m["role"] for m in sent["messages"]] == ["user"]  # system_into_user default
        assert b.lab.requests == []
        uses = b.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]
        assert uses["upstream"] == "owner-litellm"
        assert [c["upstream"] for c in uses["items"]] == ["owner-litellm"]
    finally:
        b.close()


# ---- grants ----------------------------------------------------------------------------------

def test_grant_validation_and_idempotency(broker: Broker) -> None:
    def post(body: Any, key: str | None = "grant-key-0100") -> tuple[int, dict[str, Any]]:
        return broker.admin("POST", "/v1/live/authorizations", body=body, key=key)

    good = {"agent": "hermes", "model_alias": "lab-a", "data_scope_ack": HERMES_SCOPE}
    assert post(good, key=None) == (400, {"error": "idempotency_key_required"})
    assert post({**good, "model_alias": "owner-a"}, key="k-owner-0001")[1]["error"] == \
        "alias_not_allowed"
    assert post({**good, "model_alias": "org/model-a"}, key="k-raw-00001")[1]["error"] == \
        "alias_not_allowed"
    assert post({**good, "upstream": "owner-litellm"}, key="k-extra-0001") == \
        (400, {"error": "unknown_field"})
    assert post({**good, "data_scope_ack": OPENCODE_SCOPE}, key="k-scope-0001")[1]["error"] == \
        "data_scope_mismatch"
    status, first = post(good)
    assert status == 201
    assert first["agent"] == "hermes" and first["model_alias"] == "lab-a"
    assert first["upstream"] == "lab-vllm" and first["system_into_user"] is False
    assert first["caps"] == {"requests": 5, "tokens": 10_000, "concurrent": 1}
    assert post(good) == (201, first)
    assert post({**good, "model_alias": "lab-b"}) == (409, {"error": "idempotency_conflict"})
    status, again = post(good, key="grant-key-0101")
    assert (status, again["error"]) == (409, "already_authorized")
    view = broker.admin("GET", "/v1/live/agents/hermes")[1]
    assert view["active"]["authorization_id"] == first["authorization_id"]
    live = broker.admin("GET", "/v1/live/status")[1]
    assert [a["authorization_id"] for a in live["authorizations"]] == \
        [first["authorization_id"]]
    assert live["authorizations"][0]["used"] == {"requests": 0, "tokens": 0}
    assert broker.lab.chat_calls() == []


def test_token_issue_is_bound_to_caller_agent_and_use(broker: Broker) -> None:
    hermes = broker.grant("hermes")["authorization_id"]
    opencode = broker.grant("opencode", key="grant-key-0200")["authorization_id"]
    path = "/v1/live/authorizations/{}/tokens"
    status, body = broker.admin("POST", path.format(hermes), caller="projects",
                                body={"use_id": PRP})
    assert (status, body["error"]) == (403, "wrong_agent")
    status, body = broker.admin("POST", path.format(opencode), caller="runner",
                                body={"use_id": RUN})
    assert (status, body["error"]) == (403, "wrong_agent")
    status, _ = broker.admin("POST", path.format(hermes), caller="runner",
                             body={"use_id": PRP})
    assert status == 400
    assert broker.admin("POST", path.format(hermes), caller="control",
                        body={"use_id": RUN})[0] == 403
    status, body = broker.admin("POST", path.format(hermes), caller="runner",
                                body={"use_id": RUN, "extra": 1})
    assert (status, body["error"]) == (400, "unknown_field")
    status, body = broker.admin("POST", path.format(hermes), caller="runner",
                                body={"use_id": RUN})
    assert status == 201 and body["use_kind"] == "run" and body["use_id"] == RUN
    assert body["authorization_id"] == hermes and len(body["token"]) >= 32
    assert broker.admin("GET", "/v1/live/agents/opencode", caller="runner")[0] == 403
    assert broker.admin("GET", "/v1/live/agents/hermes", caller="projects")[0] == 403


# ---- model port ------------------------------------------------------------------------------

@pytest.mark.parametrize("token", [None, "", "garbage-token-value-000000"])
def test_no_valid_token_no_upstream_call(broker: Broker, token) -> None:
    broker.grant()
    status, _, raw = broker.chat(token, chat_body())
    assert status == 403 and json.loads(raw)["error"] == "not_authorized"
    assert broker.lab.chat_calls() == [] and broker.owner.requests == []


def test_chat_forwards_with_upstream_key_only(broker: Broker) -> None:
    token = broker.live_token()
    body = chat_body("lab-a", api_base="http://evil.example", base_url="http://evil.example",
                     api_key="agent-supplied", extra_headers={"X-Evil": "1"},
                     user_config={"model_list": []}, metadata={"tags": ["x"]},
                     mock_response="fake", custom_llm_provider="openai", max_tokens=4096,
                     temperature=0.2)
    status, headers, raw = broker.chat(token, body, headers={
        "X-Forwarded-For": "1.2.3.4", "api-key": "agent-api-key", "X-Evil": "1"})
    assert status == 200, raw
    reply = json.loads(raw)
    assert reply["choices"][0]["message"]["content"] == "hello"
    assert not any(k.startswith("x-litellm") for k in headers)
    calls = broker.lab.chat_calls()
    assert len(calls) == 1
    call = calls[0]
    assert call["path"] == "/v1/chat/completions"
    sent_headers = {k.lower(): v for k, v in call["headers"].items()}
    assert sent_headers["authorization"] == f"Bearer {LAB_KEY}"
    for h in ("x-forwarded-for", "api-key", "x-evil", "x-studio-service-token"):
        assert h not in sent_headers
    assert token not in json.dumps(call["headers"]) and token.encode() not in call["body"]
    sent = json.loads(call["body"])
    assert sent["model"] == "org/model-a"
    for field in ("api_base", "base_url", "api_key", "extra_headers", "user_config",
                  "metadata", "mock_response", "custom_llm_provider"):
        assert field not in sent, field
    assert sent["max_tokens"] == 512 and sent["temperature"] == 0.2
    assert [m["role"] for m in sent["messages"]] == ["system", "user"]  # lab-a: off
    assert broker.owner.requests == []
    item = broker.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]["items"][0]
    assert item["upstream"] == "lab-vllm" and item["status"] == 200
    assert item["system_into_user"] is False
    assert {"api_base", "base_url", "api_key", "extra_headers"} <= set(item["stripped_fields"])
    assert (item["prompt_tokens"], item["completion_tokens"]) == (11, 7)


def test_system_into_user_is_applied_and_disclosed(broker: Broker) -> None:
    token = broker.live_token(alias="lab-b")
    msgs = [{"role": "system", "content": "RULE ONE"},
            {"role": "system", "content": [{"type": "text", "text": "RULE TWO"}]},
            {"role": "assistant", "content": "earlier"},
            {"role": "user", "content": [{"type": "text", "text": "question"}]},
            {"role": "user", "content": "later"}]
    status, _, raw = broker.chat(token, {"model": "lab-b", "messages": msgs})
    assert status == 200, raw
    sent = json.loads(broker.lab.chat_calls()[0]["body"])["messages"]
    assert [m["role"] for m in sent] == ["assistant", "user", "user"]
    first_user = sent[1]["content"]
    assert isinstance(first_user, list)
    assert first_user[0] == {"type": "text", "text": "RULE ONE\n\nRULE TWO"}
    assert first_user[1] == {"type": "text", "text": "question"}
    assert sent[2]["content"] == "later"
    uses = broker.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]
    assert uses["system_into_user"] == {"configured": True, "applied_calls": 1, "calls": 1}
    assert uses["items"][0]["system_into_user"] is True
    assert uses["model_alias"] == "lab-b" and uses["upstream"] == "lab-vllm"
    # No system message -> not applied, even when configured.
    broker.chat(token, {"model": "lab-b", "messages": [{"role": "user", "content": "hi"}]})
    uses = broker.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]
    assert uses["system_into_user"] == {"configured": True, "applied_calls": 1, "calls": 2}
    auth = broker.admin("GET", f"/v1/live/authorizations/{uses['authorization_id']}")[1]
    assert auth["system_into_user"] is True


def test_system_into_user_string_content() -> None:
    msgs, applied = BS.system_into_user([{"role": "system", "content": "S"},
                                         {"role": "user", "content": "U"}])
    assert applied and msgs == [{"role": "user", "content": "S\n\nU"}]
    msgs, applied = BS.system_into_user([{"role": "system", "content": "S"}])
    assert applied and msgs == [{"role": "user", "content": "S"}]
    msgs, applied = BS.system_into_user([{"role": "user", "content": "U"}])
    assert not applied and msgs == [{"role": "user", "content": "U"}]


@pytest.mark.parametrize("model", ["lab-b", "org/model-a", "owner-a", "", None, 5])
def test_model_must_be_the_authorized_alias(broker: Broker, model) -> None:
    token = broker.live_token(alias="lab-a")
    status, _, raw = broker.chat(token, {**chat_body(), "model": model})
    assert status in (400, 403), raw
    assert broker.lab.chat_calls() == [] and broker.owner.requests == []


@pytest.mark.parametrize("method,path", [
    ("POST", "/key/generate"), ("GET", "/key/info"), ("POST", "/user/new"),
    ("POST", "/team/new"), ("POST", "/model/new"), ("POST", "/config/update"),
    ("GET", "/ui"), ("GET", "/spend/logs"), ("POST", "/v1/messages"),
    ("POST", "/v1/completions"), ("POST", "/v1/embeddings"), ("GET", "/health"),
    ("GET", "/health/liveliness"), ("GET", "/metrics"), ("POST", "/v1/models"),
    ("GET", "/v1/chat/completions"), ("PUT", "/v1/chat/completions"),
    ("DELETE", "/v1/chat/completions"), ("POST", "/v1/chat/completions/../../key/generate"),
    ("POST", "/v1//chat/completions"), ("POST", "/v1/chat/completions/"),
    ("POST", "/V1/chat/completions"),
])
def test_only_fixed_paths_reach_the_upstream(broker: Broker, method: str, path: str) -> None:
    token = broker.live_token()
    status, _, _ = broker.chat(token, chat_body(), path=path, method=method)
    assert status in (404, 405)
    assert broker.lab.chat_calls() == []
    assert [r for r in broker.lab.requests if r["path"] not in ("/health", "/v1/models")] == []
    assert broker.owner.requests == []


def test_query_string_is_never_forwarded(broker: Broker) -> None:
    token = broker.live_token()
    status, _, _ = broker.chat(token, chat_body(), path="/v1/chat/completions?api_base=http://x")
    assert status == 200
    assert broker.lab.chat_calls()[0]["path"] == "/v1/chat/completions"


def test_upstream_client_refuses_everything_but_the_fixed_table(broker: Broker) -> None:
    for upstream, method, path in (("lab-vllm", "GET", "/key/generate"),
                                   ("lab-vllm", "POST", "/v1/models"),
                                   ("lab-vllm", "GET", "/health/liveliness"),
                                   ("owner-litellm", "GET", "/health"),
                                   ("owner-litellm", "POST", "/v1/messages"),
                                   ("elsewhere", "GET", "/v1/models")):
        with pytest.raises(BS.UpstreamRefused):
            broker.service.upstream_request(upstream, method, path)
    before = broker.upstream_requests()
    assert broker.upstream_requests() == before
    assert BS.UPSTREAMS["owner-litellm"].base_url == "http://host.docker.internal:4000"
    assert BS.UPSTREAMS["lab-vllm"].base_url == "http://10.0.0.25:8000"
    assert BS.UPSTREAMS["owner-litellm"].key_path == Path("/run/studio/litellm/owner.env")
    assert BS.UPSTREAMS["lab-vllm"].key_path == Path("/run/studio/vllm/key")


def test_models_route_lists_only_the_authorized_alias(broker: Broker) -> None:
    token = broker.live_token(alias="lab-b")
    before = len(broker.lab.requests)
    status, _, raw = broker.chat(token, None, path="/v1/models", method="GET")
    assert status == 200
    assert [m["id"] for m in json.loads(raw)["data"]] == ["lab-b"]
    assert len(broker.lab.requests) == before
    assert broker.chat(None, None, path="/v1/models", method="GET")[0] == 403


def test_body_limits(broker: Broker) -> None:
    token = broker.live_token()
    big = chat_body(padding="x" * (1024 * 1024 + 1))
    assert broker.chat(token, big)[0] == 413
    assert broker.chat(token, b"{not json")[0] == 400
    assert broker.chat(token, [1, 2])[0] == 400
    assert broker.chat(token, {"model": "lab-a", "messages": "nope"})[0] == 400
    assert broker.lab.chat_calls() == []


# ---- caps ------------------------------------------------------------------------------------

def test_request_cap_returns_429(tmp_path: Path) -> None:
    b = make(tmp_path, policy=_caps(requests=2))
    try:
        token = b.live_token()
        assert b.chat(token, chat_body())[0] == 200
        assert b.chat(token, chat_body())[0] == 200
        status, _, raw = b.chat(token, chat_body())
        assert status == 429 and json.loads(raw)["error"] == "cap_exceeded"
        assert len(b.lab.chat_calls()) == 2
        state = b.admin("GET", "/v1/live/agents/hermes")[1]
        assert state["active"] is None
    finally:
        b.close()


def test_token_cap_returns_429(tmp_path: Path) -> None:
    b = make(tmp_path, policy=_caps(tokens=20))
    try:
        token = b.live_token()
        assert b.chat(token, chat_body())[0] == 200   # 18 tokens
        assert b.chat(token, chat_body())[0] == 200   # 36 >= 20 -> exhausted afterwards
        assert b.chat(token, chat_body())[0] == 429
        assert len(b.lab.chat_calls()) == 2
    finally:
        b.close()


def test_concurrency_cap_returns_429(broker: Broker) -> None:
    token = broker.live_token()
    broker.lab.mode = "hang"
    conn = http.client.HTTPConnection("127.0.0.1", broker.model_port, timeout=15)
    conn.request("POST", "/v1/chat/completions",
                 body=json.dumps(chat_body(stream=True)).encode(),
                 headers={"Authorization": f"Bearer {token}",
                          "Content-Type": "application/json"})
    resp = conn.getresponse()
    assert resp.status == 200
    assert b"FIRST" in resp.read1(65536)
    status, _, raw = broker.chat(token, chat_body())
    assert status == 429 and json.loads(raw)["error"] == "concurrency_cap"
    broker.lab.release.set()
    rest = resp.read()
    conn.close()
    assert b"AFTER-RELEASE" in rest
    broker.lab.mode = "ok"
    assert broker.chat(token, chat_body())[0] == 200


# ---- revocation and use end ------------------------------------------------------------------

def _open_stream(broker: Broker, token: str) -> tuple[http.client.HTTPConnection, Any]:
    broker.lab.mode = "hang"
    conn = http.client.HTTPConnection("127.0.0.1", broker.model_port, timeout=10)
    conn.request("POST", "/v1/chat/completions",
                 body=json.dumps(chat_body(stream=True)).encode(),
                 headers={"Authorization": f"Bearer {token}",
                          "Content-Type": "application/json"})
    resp = conn.getresponse()
    assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/event-stream")
    assert b"FIRST" in resp.read1(65536)
    return conn, resp


def _drain(resp: Any) -> tuple[bytes, float]:
    started = time.monotonic()
    try:
        rest = resp.read()
    except (http.client.IncompleteRead, OSError) as exc:
        rest = getattr(exc, "partial", b"") or b""
    return rest, time.monotonic() - started


def test_revoke_cuts_an_in_flight_stream_immediately(broker: Broker) -> None:
    auth = broker.grant()
    token = broker.issue(auth["authorization_id"])
    conn, resp = _open_stream(broker, token)
    status, body = broker.admin("POST", f"/v1/live/authorizations/{auth['authorization_id']}"
                                        "/revoke", body={})
    assert status == 200 and body["state"] == "revoked"
    rest, elapsed = _drain(resp)
    conn.close()
    assert elapsed < 3 and b"AFTER-RELEASE" not in rest
    broker.lab.release.set()
    broker.lab.mode = "ok"
    status, _, raw = broker.chat(token, chat_body())
    assert status == 403 and json.loads(raw)["error"] == "not_authorized"
    assert len(broker.lab.chat_calls()) == 1
    deadline = time.monotonic() + 3
    items: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        items = broker.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]["items"]
        if items:
            break
        time.sleep(0.05)
    assert items and items[0]["error_code"] == "authorization_revoked"


def test_end_use_cuts_and_invalidates_that_use_only(broker: Broker) -> None:
    aid = broker.grant()["authorization_id"]
    t1 = broker.issue(aid, RUN)
    t2 = broker.issue(aid, RUN2)
    status, body = broker.admin("POST", f"/v1/live/uses/{RUN}/end", caller="runner", body={})
    assert status == 200 and body["ended_tokens"] == 1
    assert broker.chat(t1, chat_body())[0] == 403
    assert broker.chat(t2, chat_body())[0] == 200


def test_end_use_cuts_an_in_flight_stream(broker: Broker) -> None:
    token = broker.live_token()
    conn, resp = _open_stream(broker, token)
    assert broker.admin("POST", f"/v1/live/uses/{RUN}/end", caller="runner", body={})[0] == 200
    rest, elapsed = _drain(resp)
    conn.close()
    broker.lab.release.set()
    assert elapsed < 3 and b"AFTER-RELEASE" not in rest


def test_expired_authorization_is_refused(broker: Broker) -> None:
    token = broker.live_token()
    broker.clock.offset = timedelta(minutes=61)
    status, _, raw = broker.chat(token, chat_body())
    assert status == 403 and json.loads(raw)["error"] == "not_authorized"
    assert broker.lab.chat_calls() == []


def test_use_token_expires_before_the_authorization(broker: Broker) -> None:
    token = broker.live_token()
    broker.clock.offset = timedelta(minutes=31)
    assert broker.chat(token, chat_body())[0] == 403
    assert broker.admin("GET", "/v1/live/agents/hermes")[1]["active"] is not None


# ---- streaming, usage, errors ----------------------------------------------------------------

def test_stream_requests_usage_and_records_it(broker: Broker) -> None:
    token = broker.live_token()
    broker.lab.mode = "stream"
    status, headers, raw = broker.chat(token, chat_body(stream=True))
    assert status == 200 and headers["content-type"].startswith("text/event-stream")
    assert b"he" in raw and b"[DONE]" in raw
    sent = json.loads(broker.lab.chat_calls()[0]["body"])
    assert sent["stream"] is True and sent["stream_options"] == {"include_usage": True}
    item = broker.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]["items"][0]
    assert item["stream"] is True and item["usage_source"] == "upstream"
    assert (item["prompt_tokens"], item["completion_tokens"]) == (11, 7)


def test_missing_usage_is_estimated(broker: Broker) -> None:
    token = broker.live_token()
    broker.lab.mode = "no_usage"
    assert broker.chat(token, chat_body())[0] == 200
    item = broker.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]["items"][0]
    assert item["usage_source"] == "estimated" and item["prompt_tokens"] > 0


@pytest.mark.parametrize("mode", ["echo_auth", "stream_echo_auth", "error500"])
def test_upstream_key_is_never_echoed(broker: Broker, mode: str) -> None:
    token = broker.live_token()
    broker.lab.mode = mode
    stream = mode.startswith("stream")
    status, headers, raw = broker.chat(token, chat_body(stream=stream))
    assert LAB_KEY.encode() not in raw
    assert all(LAB_KEY not in v for v in headers.values())
    if mode == "error500":
        assert status == 502 and json.loads(raw) == {"error": "provider_error",
                                                     "upstream_status": 500}
    else:
        assert status == 200 and b"[redacted]" in raw


def test_upstream_unreachable_is_a_provider_error(tmp_path: Path) -> None:
    b = make(tmp_path, lab_url="http://127.0.0.1:9")
    try:
        token = b.live_token()
        status, _, raw = b.chat(token, chat_body())
        assert status == 502 and json.loads(raw)["error"] == "provider_error"
        item = b.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]["items"][0]
        assert item["status"] == 502 and item["error_code"] == "upstream_unreachable"
        assert b.admin("GET", "/v1/live/status")[1]["reachable"] is False
    finally:
        b.close()


# ---- metadata only ---------------------------------------------------------------------------

def test_logs_and_ledger_hold_metadata_only(broker: Broker, capsys) -> None:
    token = broker.live_token(alias="lab-b")
    broker.lab.mode = "echo_auth"
    assert broker.chat(token, chat_body("lab-b"))[0] == 200
    broker.lab.mode = "stream"
    assert broker.chat(token, chat_body("lab-b", stream=True))[0] == 200
    err = capsys.readouterr().err
    assert "lau-" in err and "lab-b" in err and "lab-vllm" in err
    for secret in (PROMPT, "SYS", LAB_KEY, OWNER_KEY, token, "hello", broker.lab.url,
                   str(broker.tmp)):
        assert secret not in err, secret
    raw = b"".join(p.read_bytes() for p in broker.config.state_db.parent.iterdir()
                   if p.is_file())
    for secret in (PROMPT, LAB_KEY, OWNER_KEY, token, "echo"):
        assert secret.encode() not in raw, secret
    uses = broker.admin("GET", f"/v1/live/uses/{RUN}", caller="runner")[1]
    text = json.dumps(uses)
    assert PROMPT not in text and "hello" not in text and token not in text


def test_admin_responses_never_contain_secrets(broker: Broker) -> None:
    aid = broker.grant()["authorization_id"]
    token = broker.issue(aid)
    broker.chat(token, chat_body())
    for method, path, caller in (("GET", "/v1/status", "control"),
                                 ("GET", "/v1/live/status", "control"),
                                 ("GET", f"/v1/live/authorizations/{aid}", "control"),
                                 ("GET", "/v1/live/agents/hermes", "runner"),
                                 ("GET", f"/v1/live/uses/{RUN}", "runner")):
        text = json.dumps(broker.admin(method, path, caller=caller)[1])
        for secret in (LAB_KEY, OWNER_KEY, token, broker.lab.url, str(broker.tmp), PROMPT):
            assert secret not in text, (path, secret)


def test_key_holder_never_reveals_itself_in_repr() -> None:
    secret = BS.Secret(LAB_KEY)
    assert LAB_KEY not in repr(secret) and LAB_KEY not in str(secret)
    assert secret.value == LAB_KEY
