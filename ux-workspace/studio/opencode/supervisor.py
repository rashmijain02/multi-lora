"""OpenCode supervisor: one ``opencode serve`` process per proposal (contracts §17; research R19, H6).

Runs in the ``opencode`` container (networks ``agent-net`` + ``model-net``; no egress route).
Only the projects service calls it, with ``X-Studio-Service-Token`` (this callee's inbound token
for the caller ``projects``, ``opencode-secret/projects/inbound-token-projects``; see
``control/service_auth.py``). Routes::

    GET  /health
    GET  /v1/status                      {service, ready, code, version, expected_version, active}
    POST /v1/proposals/<id>/start        {broker_token, model_alias, model_url, prompt}
                                         -> 201 {proposal_id, session_id, version, pid, state}
    GET  /v1/proposals/<id>              {state: running|succeeded|failed|interrupted|exited|
                                          stopped|lifetime_exceeded, tokens?}
    POST /v1/proposals/<id>/stop         -> 200 {stopped: bool, state}

Per proposal the supervisor:

* requires the workspace ``agent-workspace/<proposal_id>/`` (created by the projects service
  from the base revision) and uses it as the process cwd and the session location;
* writes a private config (``opencode/opencode.json`` + the authorized alias) and a private HOME
  under ``state_root/<proposal_id>/`` -- never inside the workspace -- and deletes both on stop;
* starts ``opencode serve --hostname 127.0.0.1 --port <free port>`` with a minimal environment:
  the proposal's broker token (``STUDIO_BROKER_TOKEN``, the provider's only key), a random
  server password, update/model-fetch/free-model/project-config switches off;
* accepts only ``model_url`` equal to the fixed broker model URL (the broker is the only
  provider), opens one session at the workspace and sends the prompt;
* stops the process on ``stop`` (keep/discard/revoke/completion, decided by the projects
  service) or when ``max_lifetime`` passes.

The prompt, the broker token and OpenCode's own logs are never written to this service's log.

Configuration (environment; container defaults)::

    STUDIO_OPENCODE_HOST / STUDIO_OPENCODE_PORT   0.0.0.0 / 8786
    STUDIO_AGENT_WORKSPACE        /var/lib/studio/agent-workspace
    STUDIO_OPENCODE_STATE         /run/opencode-state             (tmpfs)
    STUDIO_OPENCODE_SECRET_DIR    /run/studio/opencode-secret     (own inbound tokens)
    STUDIO_OPENCODE_BIN           /opt/opencode/bin/opencode
    STUDIO_OPENCODE_CONFIG        ux-workspace/studio/opencode/opencode.json (from this file)
    STUDIO_BROKER_MODEL_URL       http://broker:4100/v1
    STUDIO_OPENCODE_VERSION       2.3.2  (expected; status is not ready on a mismatch)
    STUDIO_OPENCODE_MAX_PROCS     4
    STUDIO_OPENCODE_MAX_LIFETIME  900 (seconds)

Run (from the repository root): ``python ux-workspace/studio/opencode/supervisor.py``. Stdlib only.
"""

from __future__ import annotations

import base64
import copy
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_HERE = Path(__file__).resolve().parent
_CONTROL = _HERE.parent / "control"
if str(_CONTROL) not in sys.path:
    sys.path.insert(0, str(_CONTROL))

import service_auth as SA

CALLEE = "opencode"
PROVIDER_ID = "studio-broker"
PROPOSAL_RE = re.compile(r"^prp-[0-9a-f]{12}$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
BROKER_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{16,512}$")
VERSION_RE = re.compile(r"(\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?)")
MAX_PROMPT_CHARS = 16_000      # learner prompt (<= 4 000) plus the projects service's framing
MAX_BODY_BYTES = 64 * 1024
DEFAULT_TEMPLATE = _HERE / "opencode.json"
TERMINAL = ("succeeded", "failed", "interrupted", "exited", "stopped", "lifetime_exceeded")
_ROUTES = (
    ("GET", re.compile(r"/v1/status"), "status"),
    ("GET", re.compile(r"/v1/proposals/([^/]+)"), "get"),
    ("POST", re.compile(r"/v1/proposals/([^/]+)/start"), "start"),
    ("POST", re.compile(r"/v1/proposals/([^/]+)/stop"), "stop"),
)
_ENV_PASSTHROUGH = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT")


class Refuse(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status, self.error = status, error


def _log(message: str) -> None:
    if os.environ.get("STUDIO_OPENCODE_QUIET") != "1":
        print(f"[studio-opencode] {message}", file=sys.stderr, flush=True)


def render_config(template: dict[str, Any], *, alias: str, model_url: str) -> dict[str, Any]:
    """The per-proposal OpenCode config: the template with the authorized alias as the only
    model of the only provider. The token is not part of it (it travels in the env)."""
    if not ALIAS_RE.match(alias) or "#" in alias:
        raise ValueError("invalid model alias")
    config = copy.deepcopy(template)
    providers = config.get("providers") or {}
    if list(providers) != [PROVIDER_ID]:
        raise ValueError("the template must define exactly the broker provider")
    provider = providers[PROVIDER_ID]
    provider["settings"] = {**provider.get("settings", {}), "baseURL": model_url}
    provider["models"] = {alias: {"name": alias}}
    config["model"] = f"{PROVIDER_ID}/{alias}"
    config["update"] = "disable"
    return config


@dataclass(frozen=True)
class SupervisorConfig:
    workspace_root: Path
    state_root: Path
    secret_dir: Path
    template: Path = DEFAULT_TEMPLATE
    command: tuple[str, ...] = ("/opt/opencode/bin/opencode",)
    broker_model_url: str = "http://broker:4100/v1"
    expected_version: str = "2.3.2"
    host: str = "0.0.0.0"
    port: int = 8786
    max_procs: int = 4
    max_lifetime: float = 900.0
    ready_timeout: float = 30.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> SupervisorConfig:
        env = dict(os.environ) if env is None else env
        return cls(
            workspace_root=Path(env.get("STUDIO_AGENT_WORKSPACE",
                                        "/var/lib/studio/agent-workspace")),
            state_root=Path(env.get("STUDIO_OPENCODE_STATE", "/run/opencode-state")),
            secret_dir=Path(env.get("STUDIO_OPENCODE_SECRET_DIR", "/run/studio/opencode-secret")),
            template=Path(env.get("STUDIO_OPENCODE_CONFIG") or DEFAULT_TEMPLATE),
            command=(env.get("STUDIO_OPENCODE_BIN", "/opt/opencode/bin/opencode"),),
            broker_model_url=env.get("STUDIO_BROKER_MODEL_URL", "http://broker:4100/v1"),
            expected_version=env.get("STUDIO_OPENCODE_VERSION", "2.3.2"),
            host=env.get("STUDIO_OPENCODE_HOST", "0.0.0.0"),
            port=int(env.get("STUDIO_OPENCODE_PORT", "8786")),
            max_procs=int(env.get("STUDIO_OPENCODE_MAX_PROCS", "4")),
            max_lifetime=float(env.get("STUDIO_OPENCODE_MAX_LIFETIME", "900")),
        )


@dataclass
class Proc:
    proposal_id: str
    popen: subprocess.Popen[bytes]
    port: int
    password: str
    home: Path
    started: float
    session_id: str | None = None
    state: str = "starting"
    tokens: dict[str, Any] = field(default_factory=dict)


class OpenCodeClient:
    """Loopback client of one ``opencode serve`` process (2.3.2 routes, HTTP Basic auth)."""

    def __init__(self, port: int, password: str, timeout: float = 10.0) -> None:
        self.port, self.timeout = port, timeout
        self.auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        raw = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": self.auth}
        if raw is not None:
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            data = resp.read(4 * 1024 * 1024)
        finally:
            conn.close()
        try:
            return resp.status, json.loads(data) if data else None
        except ValueError:
            return resp.status, None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _rmtree(path: Path) -> None:
    def onexc(func: Any, target: str, _exc: BaseException) -> None:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        func(target)

    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path, onexc=onexc)


class Supervisor:
    def __init__(self, config: SupervisorConfig) -> None:
        self.config = config
        self.version: str | None = None
        self.template: dict[str, Any] = {}
        self._procs: dict[str, Proc] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._reaper: threading.Thread | None = None

    # -- lifecycle --
    def startup(self) -> None:
        self.config.state_root.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(self.config.state_root, 0o700)
        for stale in self.config.state_root.iterdir():  # homes of a previous container run
            if PROPOSAL_RE.match(stale.name):
                _rmtree(stale)
        self.template = json.loads(self.config.template.read_text(encoding="utf-8"))
        render_config(self.template, alias="probe", model_url=self.config.broker_model_url)
        self.version = self._probe_version()
        self._reaper = threading.Thread(target=self._reap, daemon=True)
        self._reaper.start()

    def shutdown(self) -> None:
        self._stop.set()
        for proposal_id in list(self._procs):
            self.stop(proposal_id)

    def _probe_version(self) -> str | None:
        home = self.config.state_root / ".version-probe"
        (home / "tmp").mkdir(parents=True, exist_ok=True)
        try:
            out = subprocess.run([*self.config.command, "--version"], capture_output=True,
                                 timeout=30, env=self._base_env(home), check=False,
                                 cwd=str(home), stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        finally:
            _rmtree(home)
        match = VERSION_RE.search(out.stdout.decode("utf-8", "replace"))
        return match.group(1) if match else None

    def status(self) -> dict[str, Any]:
        code = "ok"
        if self.version is None:
            code = "opencode_missing"
        elif self.version != self.config.expected_version:
            code = "opencode_version_mismatch"
        return {"service": "opencode", "ready": code == "ok", "code": code,
                "version": self.version, "expected_version": self.config.expected_version,
                "active": len(self.active())}

    def active(self) -> list[str]:
        with self._lock:
            return sorted(p for p, proc in self._procs.items() if proc.state not in TERMINAL)

    # -- start --
    def _workspace(self, proposal_id: str) -> Path:
        root = self.config.workspace_root
        workspace = root / proposal_id
        if not workspace.is_dir() or workspace.is_symlink() \
                or workspace.resolve().parent != root.resolve():
            raise Refuse(404, "workspace_missing")
        return workspace.resolve()

    def _base_env(self, home: Path) -> dict[str, str]:
        env = {k: v for k in _ENV_PASSTHROUGH if (v := os.environ.get(k)) is not None}
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        env.update({
            "HOME": str(home), "USERPROFILE": str(home), "TMPDIR": str(home / "tmp"),
            "TEMP": str(home / "tmp"), "TMP": str(home / "tmp"),
            "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_CACHE_HOME": str(home / ".cache"), "XDG_STATE_HOME": str(home / ".local/state"),
            "LANG": "C.UTF-8",
            "OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_FREE_MODELS": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        })
        return env

    def start(self, proposal_id: str, body: Any) -> dict[str, Any]:
        req = _strict(body, {"broker_token", "model_alias", "model_url", "prompt"})
        token, alias, url, prompt = (req["broker_token"], req["model_alias"], req["model_url"],
                                     req["prompt"])
        if not isinstance(token, str) or not BROKER_TOKEN_RE.match(token):
            raise Refuse(400, "invalid_broker_token")
        if not isinstance(alias, str) or not ALIAS_RE.match(alias) or "#" in alias:
            raise Refuse(400, "invalid_model_alias")
        if url != self.config.broker_model_url:
            raise Refuse(400, "model_url_not_allowed")
        if not isinstance(prompt, str) or not 1 <= len(prompt) <= MAX_PROMPT_CHARS:
            raise Refuse(400, "invalid_prompt")
        if self.version is None:
            raise Refuse(503, "opencode_missing")
        workspace = self._workspace(proposal_id)
        with self._lock:
            existing = self._procs.get(proposal_id)
            if existing is not None and existing.state not in TERMINAL:
                raise Refuse(409, "already_running")
            if len(self.active()) >= self.config.max_procs:
                raise Refuse(503, "too_many_proposals")
            home = self.config.state_root / proposal_id
            _rmtree(home)
            for sub in ("tmp", ".config", ".local/share", ".local/state", ".cache"):
                (home / sub).mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(home, 0o700)
            config_path = home / "opencode.json"
            config_path.write_text(json.dumps(render_config(self.template, alias=alias,
                                                            model_url=url), indent=2),
                                   encoding="utf-8")
            password = secrets.token_urlsafe(24)
            env = self._base_env(home)
            env.update({"OPENCODE_CONFIG": str(config_path),
                        "OPENCODE_SERVER_PASSWORD": password, "STUDIO_BROKER_TOKEN": token})
            port = _free_port()
            argv = [*self.config.command, "serve", "--hostname", "127.0.0.1", "--port", str(port)]
            kwargs: dict[str, Any] = {}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            try:
                popen = subprocess.Popen(argv, cwd=str(workspace), env=env,
                                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, **kwargs)
            except OSError:
                _rmtree(home)
                raise Refuse(503, "opencode_start_failed") from None
            proc = Proc(proposal_id, popen, port, password, home, time.monotonic())
            self._procs[proposal_id] = proc
        try:
            self._open_session(proc, workspace, alias, prompt)
        except Refuse:
            self.stop(proposal_id, final="exited")
            raise
        _log(f"{proposal_id}: serve pid {popen.pid} started (session open)")
        return {"proposal_id": proposal_id, "session_id": proc.session_id,
                "version": self.version, "pid": popen.pid, "state": proc.state}

    def _open_session(self, proc: Proc, workspace: Path, alias: str, prompt: str) -> None:
        client = OpenCodeClient(proc.port, proc.password)
        deadline = time.monotonic() + self.config.ready_timeout
        while True:
            if proc.popen.poll() is not None:
                raise Refuse(502, "opencode_exited")
            try:
                status, info = client.call("GET", "/api/info")
                if status == 200:
                    break
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise Refuse(504, "opencode_not_ready")
            time.sleep(0.1)
        if not isinstance(info, dict) or info.get("version") != self.version:
            raise Refuse(502, "opencode_version_mismatch")
        try:
            status, created = client.call("POST", "/api/session", {
                "location": {"directory": str(workspace)},
                "model": {"id": alias, "providerID": PROVIDER_ID},
                "title": f"Studio proposal {proc.proposal_id}"})
            session_id = (created or {}).get("data", {}).get("id") if status == 200 else None
            if not isinstance(session_id, str) or not re.match(r"^ses_[A-Za-z0-9]+$", session_id):
                raise Refuse(502, "opencode_session_failed")
            proc.session_id = session_id
            status, _ = client.call("POST", f"/api/session/{session_id}/prompt",
                                    {"text": prompt})
            if status != 200:
                raise Refuse(502, "opencode_prompt_failed")
        except OSError:
            raise Refuse(502, "opencode_session_failed") from None
        proc.state = "running"

    # -- status / stop --
    def get(self, proposal_id: str) -> dict[str, Any]:
        with self._lock:
            proc = self._procs.get(proposal_id)
        if proc is None:
            raise Refuse(404, "unknown_proposal")
        if proc.state == "running":
            self._refresh(proc)
        return {"proposal_id": proposal_id, "state": proc.state, "tokens": proc.tokens}

    def _refresh(self, proc: Proc) -> None:
        if proc.popen.poll() is not None:
            proc.state = "exited"
            return
        try:
            status, payload = OpenCodeClient(proc.port, proc.password).call(
                "GET", f"/api/session/{proc.session_id}")
        except OSError:
            return
        data = (payload or {}).get("data") if status == 200 else None
        if not isinstance(data, dict):
            return
        tokens = data.get("tokens") or {}
        proc.tokens = {k: tokens[k] for k in ("input", "output") if isinstance(tokens.get(k), int)}
        times = data.get("time") or {}
        outcome = data.get("outcome")
        busy, idle = times.get("busy"), times.get("idle")
        finished = busy is not None and idle is not None and idle >= busy
        if outcome in ("succeeded", "failed", "interrupted") and finished:
            proc.state = outcome

    def stop(self, proposal_id: str, *, final: str = "stopped") -> dict[str, Any]:
        with self._lock:
            proc = self._procs.get(proposal_id)
        if proc is None:
            return {"proposal_id": proposal_id, "stopped": False, "state": "unknown"}
        was_alive = proc.popen.poll() is None
        if was_alive and proc.session_id:
            try:
                OpenCodeClient(proc.port, proc.password, timeout=2).call(
                    "POST", f"/api/session/{proc.session_id}/interrupt")
            except OSError:
                pass
        _terminate(proc.popen)
        _rmtree(proc.home)
        proc.state = final if proc.state not in ("stopped", "lifetime_exceeded") else proc.state
        _log(f"{proposal_id}: serve stopped ({proc.state})")
        return {"proposal_id": proposal_id, "stopped": True, "state": proc.state}

    def _reap(self) -> None:
        while not self._stop.wait(1.0):
            with self._lock:
                expired = [p for p, proc in self._procs.items()
                           if proc.state not in TERMINAL
                           and time.monotonic() - proc.started > self.config.max_lifetime]
            for proposal_id in expired:
                self.stop(proposal_id, final="lifetime_exceeded")


def _terminate(popen: subprocess.Popen[bytes]) -> None:
    if popen.poll() is not None:
        return
    try:
        if os.name == "nt":
            popen.terminate()
        else:
            os.killpg(popen.pid, signal.SIGTERM)
        popen.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        try:
            if os.name == "nt":
                popen.kill()
            else:
                os.killpg(popen.pid, signal.SIGKILL)
            popen.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _strict(body: Any, required: set[str]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise Refuse(400, "invalid_json")
    if set(body) - required:
        raise Refuse(400, "unknown_field")
    if required - set(body):
        raise Refuse(400, "missing_field")
    return body


class SupervisorHandler(BaseHTTPRequestHandler):
    server_version = "StudioOpenCode/1"
    supervisor: Supervisor
    tokens: SA.InboundTokens

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("STUDIO_OPENCODE_VERBOSE"):
            super().log_message(fmt, *args)

    def _send(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _route(self, method: str) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            self._send(200 if method == "GET" else 405, {"ok": method == "GET"})
            return
        caller = self.tokens.identify(self.headers.get(SA.SERVICE_TOKEN_HEADER, ""))
        if caller is None:
            self._send(401, {"error": "invalid_service_token"})
            return
        chosen = next(((name, m.groups()) for verb, rx, name in _ROUTES
                       if verb == method and (m := rx.fullmatch(path))), None)
        if chosen is None:
            self._send(404, {"error": "unknown_route"})
            return
        name, args = chosen
        if args and not PROPOSAL_RE.match(args[0]):
            self._send(404, {"error": "unknown_proposal"})
            return
        if not self.tokens.allowed(caller, method, path):
            self._send(403, {"error": "out_of_scope"})
            return
        try:
            if name == "status":
                self._send(200, self.supervisor.status())
            elif name == "get":
                self._send(200, self.supervisor.get(args[0]))
            else:
                body = self._body()
                if name == "start":
                    self._send(201, self.supervisor.start(args[0], body))
                else:
                    self._send(200, self.supervisor.stop(args[0]))
        except Refuse as exc:
            self._send(exc.status, {"error": exc.error})
        except Exception as exc:  # noqa: BLE001
            _log(f"request error ({type(exc).__name__})")
            self._send(500, {"error": "supervisor_error"})

    def _body(self) -> Any:
        raw = self.headers.get("Content-Length")
        if raw is None or not raw.isdigit() or int(raw) > MAX_BODY_BYTES:
            raise Refuse(413 if raw and raw.isdigit() else 411, "invalid_length")
        try:
            return json.loads(self.rfile.read(int(raw)) or b"{}")
        except ValueError:
            raise Refuse(400, "invalid_json") from None

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    def do_DELETE(self) -> None:
        self._route("DELETE")


def make_server(supervisor: Supervisor, tokens: SA.InboundTokens, host: str,
                port: int) -> ThreadingHTTPServer:
    handler = type("BoundSupervisorHandler", (SupervisorHandler,),
                   {"supervisor": supervisor, "tokens": tokens})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main() -> int:
    os.umask(0o002)  # files the agent creates stay group-writable for the projects service
    config = SupervisorConfig.from_env()
    tokens = SA.InboundTokens(CALLEE, SA.token_files(CALLEE, config.secret_dir))
    tokens.ensure()
    supervisor = Supervisor(config)
    supervisor.startup()
    server = make_server(supervisor, tokens, config.host, config.port)
    _log(f"listening on {config.host}:{server.server_address[1]} (opencode {supervisor.version})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        supervisor.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
