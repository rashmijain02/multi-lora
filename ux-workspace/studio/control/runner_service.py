"""Studio runner service: the only process that starts PersonaDesk work (contract §2–3).

Internal HTTP service on the runner container's internal network (default ``0.0.0.0:8780``
inside the container; tests bind ``127.0.0.1`` on an ephemeral port). Every route except
``/health`` needs ``X-Studio-Service-Token``. The runner keeps one inbound token per caller
(contracts §9, ``service_auth``), generated once, and allows each caller only its scope (403
otherwise). Routes (caller scope in brackets)::

    GET  /v1/status                      readiness (release, preconditions, busy)   [control]
    POST /v1/runs                        start one curated run; optional project    [control]
                                         association (Idempotency-Key, strict body)
    GET  /v1/runs?limit=N                recent runs, newest first, N <= 50          [control]
    GET  /v1/runs/<run_id>               one run, sealed fields only when awaiting_review
                                                                [control, evaluator, connector]
    POST /v1/runs/<run_id>/stop          learner stop -> interrupted                [control]
    POST /v1/runs/<run_id>/retry         failed/interrupted -> new attempt          [control]
    POST /v1/exercises/<id>/reset        confirmed fixture-generation reset         [control]
    POST /v1/runs/<run_id>/export        immutable sealed-run export (run-exports)  [evaluator]

A run drives the real Workshop 4 CLI with a fixed argument array (cwd = Workshop 4 root)::

    personadesk --profile pd-priya --state-db <db> --hermes-bin scripts/fake_hermes.py \\
      run --fixture priya-001 --task draft_reply --source-key run:<run_id>:g<gen>:draft_reply \\
      [--no-execute]

Attempt n >= 2 (a retry) uses ``--source-key run:<run_id>:g<gen>:a<n>:draft_reply`` so it always
creates a new native job; earlier attempts keep their own rows and jobs (ledger ``attempts``).
First ``--no-execute`` (job_id persisted, run ``queued``) inside the request, then the execution
in a background thread (``running``). The run is sealed ``awaiting_review`` only when the CLI
exits 0, its terminal JSON is ok, the native job is ``awaiting_review`` and the stored draft's
``artifact_hash`` recomputes with Workshop 4's own ``draft_hash``. Anything else is ``failed``
with a sanitized code. Startup recovery never calls PersonaDesk ``reconcile``: it removes the
stale lock, marks nonterminal runs ``interrupted`` and fails their native jobs via
``Store.transition``.

Live runs (slice C, contracts §18): ``{"mode": "live", "authorization_id": "lau-…"}`` for an
exercise whose registry ``modes`` include ``live`` (``priya-review``, ``priya-safety-live``).
The runner asks the broker admin API (``BrokerClient``, the only broker code here) for the
active ``hermes`` authorization; anything else is 409 ``live_not_authorized``, an unreachable
broker 503 ``broker_unavailable``. The run records ``mode: live``, ``controller: hermes``, the
authorized ``model_alias`` and ``writer: template`` (pinned; the stored draft's writer must agree,
else ``writer_mismatch``). Each attempt gets its own broker token bound to the run and its own
Hermes home ``<hermes home root>/<run_id>``, configured by Workshop 4's ``setup_hermes.py
--provider custom --base-url <broker model url> --model <alias> --writer template --apply`` plus
``hermes -p pd-priya config set model.api_key <token>``; the worker is the installed ``hermes``
(``--hermes-bin``) with ``HERMES_HOME`` set to that directory. While it runs, a watcher polls the
authorization and kills the worker tree when it is no longer active. Afterwards the use (the
run id) is ended at the broker, the broker's use record for the attempt (call count,
``system_into_user`` applied/configured, upstream id) is recorded and the
Hermes home is deleted (also at startup recovery). A provider error, revocation, unavailable
broker, failed setup or zero model calls is ``failed`` with a sanitized code; a live run never
falls back to the fake worker and is never sealed without the broker's usage report.

Configuration (environment; defaults resolve from this file, never from the browser)::

    STUDIO_RUNNER_HOST / STUDIO_RUNNER_PORT  bind address (0.0.0.0 / 8780)
    STUDIO_WORKSHOP_ROOT        packaged Workshop 4 root (workshops/040-personal-agent-multilora)
    STUDIO_PERSONADESK_DB       PersonaDesk state (<workshop>/artifacts/studio/state/pd-priya.db)
    STUDIO_LEDGER_DB            run ledger (<workshop>/artifacts/studio/ledger.sqlite3)
    STUDIO_RUNNER_SECRET_DIR    this runner's own secret volume (runner-secret); inbound tokens
                                at <dir>/<caller>/inbound-token-<caller>
    STUDIO_SERVICE_TOKEN_FILE   the control caller's token (default <secret dir>/control/
                                inbound-token-control, else <workshop>/artifacts/studio/service-token)
    STUDIO_LEGACY_SERVICE_TOKEN_FILE  slice-A control-secret token, copied once if the control
                                token does not exist yet (migration)
    STUDIO_RUN_EXPORTS_DIR      sealed-run exports (<ledger dir>/run-exports)
    STUDIO_RELEASE_INVENTORY    release inventory (ux-workspace/studio/release/inventory.json)
    STUDIO_HERMES_BIN           worker, relative to the workshop root (scripts/fake_hermes.py)
    STUDIO_PERSONADESK_BIN      PersonaDesk CLI (default: the ``personadesk`` script next to
                                this Python, else ``python -m hermes_plugin.commands``)
    STUDIO_OPERATOR             fixed operator principal listed in config/operators.json
                                (studio-runner)
    STUDIO_RUN_TIMEOUT_SECONDS  execution timeout; the process tree is killed after it (300)
    STUDIO_TEST_FAKE_HERMES_MODE  failure injection for tests only (error, nonzero, ...)
    STUDIO_BROKER_URL           broker admin API (http://broker:8783); unset = live disabled
    STUDIO_BROKER_TOKEN_FILE    this runner's token for the broker
                                (broker-secret/runner/inbound-token-runner, mounted read-only)
    STUDIO_BROKER_MODEL_URL     broker model API Hermes is pointed at (http://broker:4100/v1)
    STUDIO_LIVE_HERMES_BIN      installed Hermes for live runs (hermes, resolved on PATH)
    STUDIO_HERMES_HOME_ROOT     per-run Hermes homes (<ledger dir>/hermes-home)
    STUDIO_LIVE_POLL_SECONDS    authorization watcher interval during a live run (2)

The runner reads no other service's token; it holds only the broker's (slice C).

Run (from the repository root, in Workshop 4's environment):

    workshops/040-personal-agent-multilora/.venv/Scripts/python.exe ux-workspace/studio/control/runner_service.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from contextlib import closing
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger as L
import run_export
import service_auth as SA
from hermes_plugin.store import InvalidTransition as NativeInvalidTransition
from hermes_plugin.store import Store, draft_hash, open_store
from registry import (
    DEFAULT_INVENTORY_PATH,
    REGISTRY_PATH,
    Exercise,
    Registry,
    compute_starter_revision,
    default_inventory_path,
    load_registry,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_WORKSHOP_ROOT = REPO_ROOT / "workshops" / "040-personal-agent-multilora"
SERVICE_TOKEN_HEADER = SA.SERVICE_TOKEN_HEADER
PROJECT_HEAD_HEADER = "X-Studio-Project-Head"  # set only by the control sidecar (contracts §13)
TOKEN_RE = SA.TOKEN_RE
RUN_PATH_RE = re.compile(r"^/v1/runs/([^/]+)$")
RUN_ACTION_RE = re.compile(r"^/v1/runs/([^/]+)/(stop|retry|export)$")
RESET_PATH_RE = re.compile(r"^/v1/exercises/([^/]+)/reset$")
MAX_BODY_BYTES = 1024
REQUEST_FIELDS = ("exercise_id", "subject_revision", "mode")
PROJECT_FIELDS = ("project_id", "project_revision")
LIVE_FIELDS = ("authorization_id",)
RUN_MODES = ("rehearsal", "live")
LIVE_AGENT = "hermes"
BROKER_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{16,512}$")
AUTHORIZATION_ID_RE = L.AUTHORIZATION_ID_RE
MAX_BROKER_RESPONSE = 1024 * 1024  # a use view lists up to 200 call records
DEFAULT_BROKER_MODEL_URL = "http://broker:4100/v1"
SYSTEM_INTO_USER_NOTE = run_export.SYSTEM_INTO_USER_NOTE
FAKE_FAILURE_MODES = ("error", "nonzero", "no_result", "no_draft", "malformed", "sleep")
LOCK_FILES = ("personadesk-gpu.lock", "active-job.json")  # Workshop 4 tasks.LOCK_NAME/BINDING
ENV_PASSTHROUGH = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP",
                   "TMP", "TMPDIR", "LANG", "LC_ALL", "TZ")


@dataclass(frozen=True)
class RunnerConfig:
    workshop_root: Path
    personadesk_db: Path
    ledger_db: Path
    service_token_file: Path
    inventory_path: Path = DEFAULT_INVENTORY_PATH
    host: str = "0.0.0.0"
    port: int = 8780
    hermes_bin: str = "scripts/fake_hermes.py"
    personadesk_bin: str | None = None
    operator: str = "studio-runner"
    writer: str = "template"
    run_timeout_seconds: float = 300.0
    setup_timeout_seconds: float = 8.0
    fake_hermes_mode: str | None = None
    registry_path: Path = REGISTRY_PATH
    exports_dir: Path | None = None
    secret_dir: Path | None = None
    legacy_token_file: Path | None = None
    broker_url: str | None = None
    broker_token_file: Path | None = None
    broker_model_url: str = DEFAULT_BROKER_MODEL_URL
    live_hermes_bin: str = "hermes"
    hermes_home_root: Path | None = None
    live_poll_seconds: float = 2.0
    live_setup_timeout_seconds: float = 120.0
    broker_timeout_seconds: float = 10.0

    @property
    def token_files(self) -> dict[str, Path]:
        """Inbound token file per caller; the control token keeps its configured path."""
        files = SA.token_files("runner", self.secret_dir or self.service_token_file.parent)
        files["control"] = self.service_token_file
        return files

    @property
    def exports_root(self) -> Path:
        return self.exports_dir or self.ledger_db.parent / "run-exports"

    @property
    def hermes_homes(self) -> Path:
        return self.hermes_home_root or self.ledger_db.parent / "hermes-home"

    def __post_init__(self) -> None:
        if self.fake_hermes_mode is not None and self.fake_hermes_mode not in FAKE_FAILURE_MODES:
            raise ValueError("fake_hermes_mode must be a failure mode")
        if not re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", self.operator):
            raise ValueError("operator must be a simple account name")
        parts = self.hermes_bin.split("/")
        if self.hermes_bin.startswith("/") or "\\" in self.hermes_bin or ".." in parts:
            raise ValueError("hermes_bin must be relative to the workshop root")
        if self.broker_url is not None:
            url = urlsplit(self.broker_url)
            if url.scheme != "http" or not url.hostname or url.username or url.password \
                    or url.path not in ("", "/") or url.query or url.fragment:
                raise ValueError("broker_url must be a plain http://host:port URL")
        if not _valid_model_url(self.broker_model_url):
            raise ValueError("broker_model_url must be a plain http(s) URL")
        if Path(self.live_hermes_bin).name == "fake_hermes.py":
            raise ValueError("live runs never use the fake worker")

    @property
    def controller(self) -> str:
        # Slice A runs only the deterministic controller; anything else is refused at startup.
        if Path(self.hermes_bin).name == "fake_hermes.py":
            return "fake-hermes"
        raise ValueError("slice A supports only scripts/fake_hermes.py")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> RunnerConfig:
        env = dict(os.environ) if env is None else env
        workshop = Path(env.get("STUDIO_WORKSHOP_ROOT") or DEFAULT_WORKSHOP_ROOT).expanduser()
        studio_state = workshop / "artifacts" / "studio"

        def path(name: str, default: Path) -> Path:
            return Path(env[name]).expanduser() if env.get(name) else default

        secret_dir = path("STUDIO_RUNNER_SECRET_DIR", Path()) \
            if env.get("STUDIO_RUNNER_SECRET_DIR") else None
        control_default = SA.token_file(secret_dir, "control") if secret_dir \
            else studio_state / "service-token"
        ledger_db = path("STUDIO_LEDGER_DB", studio_state / "ledger.sqlite3")
        return cls(
            workshop_root=workshop,
            personadesk_db=path("STUDIO_PERSONADESK_DB", studio_state / "state" / "pd-priya.db"),
            ledger_db=ledger_db,
            service_token_file=path("STUDIO_SERVICE_TOKEN_FILE", control_default),
            secret_dir=secret_dir,
            legacy_token_file=path("STUDIO_LEGACY_SERVICE_TOKEN_FILE", Path()) \
            if env.get("STUDIO_LEGACY_SERVICE_TOKEN_FILE") else None,
            exports_dir=path("STUDIO_RUN_EXPORTS_DIR", ledger_db.parent / "run-exports"),
            inventory_path=default_inventory_path(env),
            host=env.get("STUDIO_RUNNER_HOST", "0.0.0.0"),
            port=int(env.get("STUDIO_RUNNER_PORT", "8780")),
            hermes_bin=env.get("STUDIO_HERMES_BIN", "scripts/fake_hermes.py"),
            personadesk_bin=env.get("STUDIO_PERSONADESK_BIN") or None,
            operator=env.get("STUDIO_OPERATOR", "studio-runner"),
            run_timeout_seconds=float(env.get("STUDIO_RUN_TIMEOUT_SECONDS", "300")),
            fake_hermes_mode=env.get("STUDIO_TEST_FAKE_HERMES_MODE") or None,
            broker_url=env.get("STUDIO_BROKER_URL") or None,
            broker_token_file=path("STUDIO_BROKER_TOKEN_FILE", Path())
            if env.get("STUDIO_BROKER_TOKEN_FILE") else None,
            broker_model_url=env.get("STUDIO_BROKER_MODEL_URL") or DEFAULT_BROKER_MODEL_URL,
            live_hermes_bin=env.get("STUDIO_LIVE_HERMES_BIN") or "hermes",
            hermes_home_root=path("STUDIO_HERMES_HOME_ROOT", ledger_db.parent / "hermes-home"),
            live_poll_seconds=float(env.get("STUDIO_LIVE_POLL_SECONDS", "2")),
        )


# ---- subprocess boundary ----------------------------------------------------------------------

def personadesk_command(config: RunnerConfig) -> list[str]:
    if config.personadesk_bin:
        return [config.personadesk_bin]
    scripts = Path(sys.executable).parent
    found = shutil.which("personadesk", path=str(scripts))
    if found:
        return [found]
    return [sys.executable, "-m", "hermes_plugin.commands"]


def source_key(run_id: str, generation: int, task: str, attempt: int = 1) -> str:
    return L.source_key(run_id, generation, task, attempt)


def build_argv(config: RunnerConfig, *, profile: str, fixture_id: str, task: str, run_id: str,
               generation: int, no_execute: bool, attempt: int = 1,
               hermes_bin: str | None = None) -> list[str]:
    """The fixed argument array of contract §3. Every value comes from registry and ledger.

    ``hermes_bin`` is the resolved installed Hermes for a live run (contracts §18); rehearsal
    always uses the configured fake worker.
    """
    argv = [
        *personadesk_command(config),
        "--profile", profile,
        "--state-db", str(config.personadesk_db.resolve()),
        "--hermes-bin", hermes_bin or config.hermes_bin,
        "run", "--fixture", fixture_id, "--task", task,
        "--source-key", source_key(run_id, generation, task, attempt),
    ]
    if no_execute:
        argv.append("--no-execute")
    return argv


def child_env(config: RunnerConfig, live: dict[str, str] | None = None) -> dict[str, str]:
    """A minimal environment: no inherited proxies, keys or PersonaDesk overrides.

    ``live`` adds the per-run Hermes home (``HERMES_HOME``/``HOME``) and drops test failure
    injection; the broker token is never in the environment, only in that home's config.
    """
    env = {k: v for k in ENV_PASSTHROUGH if (v := os.environ.get(k)) is not None}
    env.update({
        "PERSONADESK_ROOT": str(config.workshop_root.resolve()),
        "PERSONADESK_WRITER_BACKEND": config.writer,
        # getpass.getuser() reads these first: the fixed operator in config/operators.json.
        "LOGNAME": config.operator, "USER": config.operator, "LNAME": config.operator,
        "USERNAME": config.operator,
        "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
    })
    if live is not None:
        env.update({k: v for k, v in live.items() if k in ("HERMES_HOME", "HOME")})
    elif config.fake_hermes_mode:
        env["FAKE_HERMES_MODE"] = config.fake_hermes_mode
    return env


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.kill()


def invoke(config: RunnerConfig, argv: list[str], timeout: float,
           on_start: Any = None, live: dict[str, str] | None = None) -> tuple[int | None, str]:
    """Run ``argv`` in the workshop root; return (exit code or None on timeout, stdout).

    ``on_start(proc)`` is called right after the process starts (used by learner stop and the
    live authorization watcher). ``live``: see ``child_env``.
    """
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, cwd=config.workshop_root, env=child_env(config, live),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, **kwargs)
    if on_start is not None:
        on_start(proc)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        proc.communicate()
        return None, ""
    return proc.returncode, out.decode("utf-8", "replace")


# ---- broker admin client (contracts §9, §16) ---------------------------------------------------

class BrokerError(Exception):
    """Base class; never carries a token, URL or response body."""


class BrokerUnavailable(BrokerError):
    """No usable answer (not configured, connection error, timeout, 5xx, malformed JSON)."""


class BrokerRefused(BrokerError):
    """The broker answered with a 4xx refusal (``status``, sanitized ``error``)."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(f"{status} {error}")
        self.status, self.error = status, error


class BrokerClient:
    """The runner's only view of the broker admin API (``broker:8783``, contracts §16).

    The routes the runner may call (caller ``runner``, agent ``hermes``, uses ``run-*``)::

        GET  /v1/live/agents/hermes                   -> {agent, active: Auth | null}
        GET  /v1/live/authorizations/<lau>            -> Auth {authorization_id, agent, state,
                                                          model_alias, upstream, ...}
        POST /v1/live/authorizations/<lau>/tokens {use_id: <run_id>}
                                                      -> 201 {token, token_type, use_id,
                                                          expires_at, model_alias, ...}
                                                         (re-issuing revokes the previous token)
        GET  /v1/live/uses/<run_id>                   -> {upstream, system_into_user: {configured,
                                                          applied_calls, calls}, items: [Call]}
        POST /v1/live/uses/<run_id>/end               ends the run's tokens, cuts in-flight calls

    The model API is ``model_url`` (``http://broker:4100/v1``) with ``Bearer <token>``. Every
    admin call carries ``X-Studio-Service-Token`` with the runner's token for the broker
    (``broker-secret/runner/inbound-token-runner``), never uses a proxy and is bounded by
    ``timeout``. Errors are ``BrokerUnavailable`` or ``BrokerRefused``; nothing falls back.
    """

    def __init__(self, url: str | None, token_file: Path | None, timeout: float = 10.0,
                 model_url: str = DEFAULT_BROKER_MODEL_URL) -> None:
        self.url, self.token_file, self.timeout = url, token_file, timeout
        self.model_url = model_url

    @property
    def configured(self) -> bool:
        return bool(self.url) and SA.read_token(self.token_file) is not None

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None
              ) -> dict[str, Any]:
        import http.client

        token = SA.read_token(self.token_file)
        if not self.url or token is None:
            raise BrokerUnavailable("not configured")
        url = urlsplit(self.url)
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {SERVICE_TOKEN_HEADER: token, "Accept": "application/json"}
        if raw is not None:
            headers["Content-Type"] = "application/json"
        conn = http.client.HTTPConnection(url.hostname or "", url.port or 80,
                                          timeout=self.timeout)
        try:
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            data = resp.read(MAX_BROKER_RESPONSE + 1)
            status = resp.status
        except (OSError, http.client.HTTPException):
            raise BrokerUnavailable("unreachable") from None
        finally:
            conn.close()
        if len(data) > MAX_BROKER_RESPONSE:
            raise BrokerUnavailable("response too large")
        try:
            payload = json.loads(data.decode("utf-8")) if data else {}
        except (ValueError, UnicodeDecodeError):
            payload = None
        if status >= 500 or not isinstance(payload, dict):
            raise BrokerUnavailable(f"status {status}")
        if status >= 400:
            error = str(payload.get("error") or "refused")
            raise BrokerRefused(status, error if L.SLUG_RE.match(error.replace("_", "-"))
                                else "refused")
        return payload

    def active(self, agent: str = LIVE_AGENT) -> dict[str, Any] | None:
        """The agent's active authorization, or None."""
        payload = self._call("GET", f"/v1/live/agents/{agent}")
        if payload.get("agent") != agent:
            raise BrokerUnavailable("malformed agent view")
        active = payload.get("active")
        if active is not None and not isinstance(active, dict):
            raise BrokerUnavailable("malformed agent view")
        return active

    def authorization(self, authorization_id: str) -> dict[str, Any]:
        if not AUTHORIZATION_ID_RE.match(authorization_id):
            raise BrokerRefused(400, "invalid_authorization")
        return self._call("GET", f"/v1/live/authorizations/{authorization_id}")

    def issue_token(self, authorization_id: str, run_id: str) -> dict[str, Any]:
        if not AUTHORIZATION_ID_RE.match(authorization_id) or not L.RUN_ID_RE.match(run_id):
            raise BrokerRefused(400, "invalid_use")
        return self._call("POST", f"/v1/live/authorizations/{authorization_id}/tokens",
                          {"use_id": run_id})

    def use(self, run_id: str) -> dict[str, Any] | None:
        """The broker's evidence for this run (all attempts), or None before any token."""
        if not L.RUN_ID_RE.match(run_id):
            raise BrokerRefused(400, "invalid_use")
        try:
            return self._call("GET", f"/v1/live/uses/{run_id}")
        except BrokerRefused as exc:
            if exc.status == 404:
                return None
            raise

    def end_use(self, run_id: str) -> None:
        if L.RUN_ID_RE.match(run_id):
            self._call("POST", f"/v1/live/uses/{run_id}/end", {})


def use_evidence(use: dict[str, Any] | None, baseline: int = 0) -> dict[str, Any]:
    """Ledger usage fields from ``GET /v1/live/uses/<run_id>`` for one attempt.

    ``baseline`` is the number of calls the use already had before this attempt (a retry reuses
    the run id). ``model_requests`` counts this attempt's call records; ``system_into_user`` is
    true only when the broker applied it to at least one of them; ``configured`` is the alias
    setting; ``upstream`` is the broker upstream id. Malformed -> ``BrokerUnavailable``.
    """
    if use is None:
        return {"model_requests": 0, "system_into_user": False,
                "system_into_user_configured": None, "upstream": None}
    items, siu, upstream = use.get("items"), use.get("system_into_user"), use.get("upstream")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items) \
            or not isinstance(siu, dict) or not isinstance(siu.get("configured"), bool) \
            or not _count(siu.get("calls")) or not _count(siu.get("applied_calls")) \
            or not isinstance(upstream, str) or not L.UPSTREAM_RE.match(upstream) \
            or not 0 <= baseline <= siu["calls"]:
        raise BrokerUnavailable("malformed use")
    if baseline == 0:
        applied = siu["applied_calls"] > 0
    else:  # a retry reuses the run id: only this attempt's call records count
        applied = any(i.get("system_into_user") is True for i in items[baseline:])
    return {"model_requests": siu["calls"] - baseline, "system_into_user": applied,
            "system_into_user_configured": siu["configured"], "upstream": upstream}


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


# ---- per-run Hermes home (contracts §18, H6) --------------------------------------------------

class HermesSetupError(Exception):
    """The per-run Hermes configuration failed (sanitized; no output is kept)."""


def resolve_live_hermes(config: RunnerConfig) -> str | None:
    """Absolute path of the installed Hermes, or None (never the fake worker)."""
    found = shutil.which(config.live_hermes_bin)
    if not found or Path(found).name in ("fake_hermes.py",):
        return None
    return str(Path(found).resolve())


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def remove_tree(path: Path) -> None:
    """Delete ``path`` without following links (the plugin link points into Workshop 4)."""
    if not (path.exists() or _is_link(path)):
        return
    if _is_link(path):
        _unlink(path)
        return
    for dirpath, dirnames, _files in os.walk(path, topdown=True, followlinks=False):
        keep = []
        for name in dirnames:
            child = Path(dirpath) / name
            if _is_link(child):
                _unlink(child)
            else:
                keep.append(name)
        dirnames[:] = keep

    def onexc(func: Any, target: str, _exc: BaseException) -> None:
        os.chmod(target, 0o700)
        func(target)

    shutil.rmtree(path, onexc=onexc)


def _unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)  # a Windows junction or directory symlink


def setup_hermes_home(config: RunnerConfig, home: Path, *, hermes_bin: str, profile: str,
                      model_url: str, alias: str, token: str) -> None:
    """Configure ``profile`` in a fresh Hermes home for one live attempt (contracts §18).

    Workshop 4's own ``setup_hermes.py`` creates the persona profiles, links the PersonaDesk
    plugin, pins the template writer and points the model at the broker; then Hermes's own
    ``config set`` writes the per-run broker token as ``model.api_key`` into that profile's
    config. Output is discarded (it may name paths); only success or failure is kept.
    """
    remove_tree(home)
    home.mkdir(parents=True, mode=0o700)
    if os.name != "nt":
        os.chmod(home, 0o700)
    env = {"HERMES_HOME": str(home), "HOME": str(home)}
    setup = config.workshop_root / "scripts" / "setup_hermes.py"
    steps = (
        [sys.executable, "-I", str(setup), "--hermes-bin", hermes_bin, "--provider", "custom",
         "--base-url", model_url, "--model", alias, "--writer", "template", "--apply"],
        [hermes_bin, "-p", profile, "config", "set", "model.api_key", token],
    )
    for argv in steps:
        try:
            done = subprocess.run(argv, cwd=config.workshop_root, env=child_env(config, env),
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, check=False,
                                  timeout=config.live_setup_timeout_seconds)
        except (OSError, subprocess.TimeoutExpired):
            raise HermesSetupError("setup did not run") from None
        if done.returncode != 0:
            raise HermesSetupError(f"setup step exited {done.returncode}")


def _valid_model_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    url = urlsplit(value)
    return url.scheme in ("http", "https") and bool(url.hostname) and not url.username \
        and not url.password and not url.query and not url.fragment


def _parse_terminal(stdout: str) -> dict[str, Any] | None:
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---- views ------------------------------------------------------------------------------------

def _terminal_item(status: str, error_code: str | None, at: str | None) -> dict[str, Any]:
    if status == "awaiting_review":
        return {"status": status, "label": "Awaiting review", "at": at}
    if status == "failed":
        return {"status": status, "at": at,
                "label": f"Run failed — {L.ERROR_CODES[error_code or 'runner_error']}"}
    return {"status": "interrupted", "label": "Interrupted — run again", "at": at}


def timeline(run: dict[str, Any], attempts: list[dict[str, Any]] | None = None
             ) -> list[dict[str, Any]]:
    items = [{"status": "accepted", "label": "Fixture selected", "at": run["accepted_at"]}]
    for att in attempts or []:  # earlier attempts stay visible after a retry
        if att["attempt"] >= run["attempts"]:
            continue
        if att["attempt"] > 1:
            items.append({"status": "accepted", "label": f"Retry — attempt {att['attempt']}",
                          "at": att["accepted_at"], "attempt": att["attempt"]})
        if att["running_at"]:
            items.append({"status": "running", "label": "Job running", "at": att["running_at"],
                          "attempt": att["attempt"]})
        if att["status"] in L.TERMINAL:
            items.append({**_terminal_item(att["status"], att["error_code"],
                                           att["finished_at"]), "attempt": att["attempt"]})
    if run["attempts"] > 1:
        current = next((a for a in attempts or [] if a["attempt"] == run["attempts"]), None)
        items.append({"status": "accepted", "label": f"Retry — attempt {run['attempts']}",
                      "at": current["accepted_at"] if current else None,
                      "attempt": run["attempts"]})
    if run["running_at"]:
        items.append({"status": "running", "label": "Job running", "at": run["running_at"]})
    if run["status"] == "awaiting_review":
        items.append({"status": "awaiting_review", "label": "Awaiting review",
                      "at": run["finished_at"]})
    elif run["status"] == "failed":
        items.append({"status": "failed", "at": run["finished_at"],
                      "label": f"Run failed — {L.ERROR_CODES[run['error_code']]}"})
    elif run["status"] == "interrupted":
        items.append({"status": "interrupted", "label": "Interrupted — run again",
                      "at": run["finished_at"]})
    return items


def public_run(run: dict[str, Any], attempts: list[dict[str, Any]] | None = None
               ) -> dict[str, Any]:
    out: dict[str, Any] = {
        key: run[key] for key in ("run_id", "status", "release_id", "exercise_id", "persona",
                                  "mode", "controller", "writer", "subject_revision",
                                  "generation", "attempts")
    }
    out["timestamps"] = {k: run[k] for k in ("accepted_at", "queued_at", "running_at",
                                             "finished_at")}
    out["timeline"] = timeline(run, attempts)
    if attempts is not None:
        history = []
        for att in attempts:
            item: dict[str, Any] = {
                "attempt": att["attempt"], "status": att["status"], "job_id": att["job_id"],
                "timestamps": {k: att[k] for k in ("accepted_at", "queued_at", "running_at",
                                                   "finished_at")}}
            if att["error_code"]:
                item["error_code"] = att["error_code"]
                item["reason"] = L.ERROR_CODES[att["error_code"]]
            history.append(item)
        out["attempt_history"] = history
    if run.get("project_id"):
        # Context only (H7): never evidence about the revision.
        out["project"] = {"project_id": run["project_id"],
                          "project_revision": run["project_revision"],
                          "association": "context_only"}
    if run["job_id"]:
        # Opaque native reference, shown in every state once bound (last known job id).
        out["job_id"] = run["job_id"]
    if run["status"] in ("failed", "interrupted"):
        out["error_code"] = run["error_code"]
        out["reason"] = L.ERROR_CODES[run["error_code"]]
    if run["status"] == "awaiting_review":
        out.update({k: run[k] for k in ("draft_id", "draft_revision", "artifact_hash",
                                        "fixture_hash")})
        out["policy_refs"] = json.loads(run["policy_refs"])
    if run["mode"] == "live":
        out["live"] = live_view(run)
    return out


def controller_label(run: dict[str, Any]) -> str:
    """What the UI shows for a live run (contracts §18): the model drives, the template writes."""
    return f"controller: {run['controller']} ({run['model_alias']}), writer: {run['writer']}"


def live_view(run: dict[str, Any]) -> dict[str, Any]:
    moved = run.get("system_into_user")
    configured = run.get("system_into_user_configured")
    view: dict[str, Any] = {
        "model_alias": run["model_alias"], "authorization_id": run["authorization_id"],
        "controller_label": controller_label(run),
        "upstream": run.get("upstream"),
        "model_requests": run.get("model_requests"),
        "system_into_user": None if moved is None else bool(moved),
        "system_into_user_configured": None if configured is None else bool(configured),
    }
    if moved:  # only when the broker applied it to at least one call of this attempt
        view["disclosure"] = SYSTEM_INTO_USER_NOTE
    return view


class Reject(Exception):
    def __init__(self, status: int, error: str, **extra: Any) -> None:
        super().__init__(error)
        self.status, self.payload = status, {"error": error, **extra}


def validate_request(body: object, reg: Registry) -> Exercise:
    if not isinstance(body, dict):
        raise Reject(400, "invalid_body")
    if set(body) - set(REQUEST_FIELDS) - set(PROJECT_FIELDS) - set(LIVE_FIELDS):
        raise Reject(400, "unknown_field")
    if set(REQUEST_FIELDS) - set(body):
        raise Reject(400, "missing_field")
    if not all(isinstance(body[k], str) for k in REQUEST_FIELDS):
        raise Reject(400, "invalid_field")
    exercise = reg.exercises.get(body["exercise_id"])
    if exercise is None or not exercise.runnable or exercise.kind != "live-demo":
        raise Reject(400, "unknown_exercise")
    if body["mode"] not in RUN_MODES or body["mode"] not in exercise.modes:
        raise Reject(400, "unsupported_mode")
    if body["mode"] == "live":
        if "authorization_id" not in body:
            raise Reject(400, "missing_field")
        if not (isinstance(body["authorization_id"], str)
                and L.AUTHORIZATION_ID_RE.match(body["authorization_id"])):
            raise Reject(400, "invalid_field")
    elif "authorization_id" in body:
        raise Reject(400, "unknown_field")
    if any(k in body for k in PROJECT_FIELDS):
        pid, prev = body.get("project_id"), body.get("project_revision")
        if not (isinstance(pid, str) and L.PROJECT_ID_RE.match(pid)
                and isinstance(prev, str) and L.COMMIT_SHA_RE.match(prev)):
            raise Reject(400, "invalid_project_binding")
    return exercise


def check_project_head(body: dict[str, Any], head: str | None) -> None:
    """Association check (contracts §13): the revision must be the copy's head.

    The head comes from the control sidecar (``X-Studio-Project-Head``), which asked the
    projects service; the runner holds no projects token. ``unknown`` = no such project.
    """
    if "project_id" not in body:
        return
    if head is None or (head != "unknown" and not L.COMMIT_SHA_RE.match(head)):
        raise Reject(503, "projects_unavailable", reason="project_head_unknown")
    if head == "unknown":
        raise Reject(409, "unknown_project")
    if head != body["project_revision"]:
        raise Reject(409, "stale_revision", head_revision=head)


def _write_body(raw: bytes) -> tuple[object, bool]:
    """(parsed JSON or None, parse ok)."""
    try:
        return json.loads(raw.decode("utf-8")), True
    except (ValueError, UnicodeDecodeError):
        return None, False


def _require_empty_object(body: object, ok: bool) -> None:
    if not ok:
        raise Reject(400, "invalid_json")
    if not isinstance(body, dict):
        raise Reject(400, "invalid_body")
    if body:
        raise Reject(400, "unknown_field")


# ---- service ----------------------------------------------------------------------------------

@dataclass
class RunnerService:
    config: RunnerConfig
    ledger: L.Ledger | None = None
    _accept_lock: threading.Lock = field(default_factory=threading.Lock)
    _db_lock: threading.RLock = field(default_factory=threading.RLock)
    _slot: threading.Lock = field(default_factory=threading.Lock)
    _threads: list[threading.Thread] = field(default_factory=list)
    _proc_lock: threading.Lock = field(default_factory=threading.Lock)
    _procs: dict[str, subprocess.Popen] = field(default_factory=dict)
    _stopping: set[tuple[str, int]] = field(default_factory=set)

    # -- lifecycle --
    def startup(self) -> None:
        _ = self.config.controller  # refuse an unsupported controller before anything else
        self._ensure_service_token()
        if self.ledger is None:
            self.ledger = L.Ledger.open(self.config.ledger_db)
        with closing(open_store(self.config.personadesk_db).conn):
            pass  # creates the PersonaDesk schema so the review side can open it read-only
        self.recover()

    @property
    def led(self) -> L.Ledger:
        assert self.ledger is not None, "startup() opens the ledger"
        return self.ledger

    @property
    def tokens(self) -> SA.InboundTokens:
        return SA.InboundTokens("runner", self.config.token_files)

    def _ensure_service_token(self) -> None:
        """Generate each caller's inbound token once (contracts §9); migrate slice A's token."""
        legacy = SA.read_token(self.config.legacy_token_file)
        if legacy and not self.config.service_token_file.exists():
            SA.write_token_once(self.config.service_token_file, legacy)
        self.tokens.ensure()

    def caller_for(self, supplied: str) -> str | None:
        return self.tokens.identify(supplied)

    def service_token_ok(self, supplied: str) -> bool:
        """Slice-A check: the control caller's token."""
        return self.caller_for(supplied) == "control"

    def _clear_locks(self) -> None:
        locks = self.config.workshop_root / "artifacts" / "locks"
        for name in LOCK_FILES:
            (locks / name).unlink(missing_ok=True)

    def _native_status(self, job_id: str | None) -> str | None:
        if job_id is None:
            return None
        with closing(open_store(self.config.personadesk_db).conn) as conn:
            try:
                return Store(conn).get_job(job_id)["status"]
            except KeyError:
                return None

    def _fail_native(self, job_id: str | None, *, key: str | None = None,
                     error: str = "interrupted_by_restart") -> None:
        """Move a native job that can no longer finish out of queued/running (never reconcile)."""
        with closing(open_store(self.config.personadesk_db).conn) as conn:
            store = Store(conn)
            if job_id is None and key is not None:
                row = conn.execute("SELECT job_id FROM jobs WHERE source_key = ?",
                                   (key,)).fetchone()
                job_id = row[0] if row else None
            if job_id is None:
                return
            try:
                job = store.get_job(job_id)
            except KeyError:
                return
            try:
                if job["status"] == "running":
                    store.transition(job_id, "failed", error=error)
                elif job["status"] == "queued":
                    # PersonaDesk allows queued -> cancelled, not queued -> failed.
                    store.transition(job_id, "cancelled", error=error)
            except NativeInvalidTransition:
                pass

    def _attempt_key(self, run_id: str) -> str | None:
        current = self.led.current_attempt(run_id)
        return current["source_key"] if current else None

    def _sweep_hermes_homes(self) -> None:
        """Delete leftover per-run Hermes homes (they hold broker tokens) after a crash."""
        root = self.config.hermes_homes
        if not root.is_dir():
            return
        for child in root.iterdir():
            if L.RUN_ID_RE.match(child.name):
                remove_tree(child)
                _log(f"{child.name}: removed a leftover Hermes home")

    def recover(self) -> list[dict[str, Any]]:
        """Contract §3 startup recovery. No worker can be alive: this runner launches them all."""
        self._clear_locks()
        self._sweep_hermes_homes()
        with self._db_lock:
            swept = self.led.sweep_nonterminal()
        for run in swept:
            with self._db_lock:
                key = self._attempt_key(run["run_id"])
            self._fail_native(run["job_id"], key=key)
            if run.get("mode") == "live" and self.broker.configured:
                try:  # its token was in the swept Hermes home; end the use at the broker too
                    self.broker.end_use(run["run_id"])
                except BrokerError:
                    _log(f"{run['run_id']}: use end not confirmed (its token expires on its own)")
            _log(f"recovered {run['run_id']}: interrupted")
        return swept

    # -- slot --
    def try_claim_slot(self) -> bool:
        return self._slot.acquire(blocking=False)

    def release_slot(self) -> None:
        self._slot.release()

    def busy(self) -> bool:
        return self._slot.locked()

    def wait_idle(self, timeout: float) -> None:
        for thread in list(self._threads):
            thread.join(timeout)

    # -- readiness --
    def precondition(self, reg: Registry, exercise: Exercise | None) -> str:
        if reg.inventory_error:
            return reg.inventory_error
        if exercise is None or not exercise.starter_revision:
            return "starter_revision_missing"
        try:
            if compute_starter_revision(self.config.workshop_root, exercise) \
                    != exercise.starter_revision:
                return "starter_changed"
        except (OSError, ValueError):
            return "starter_changed"
        cmd = personadesk_command(self.config)[0]
        if not (Path(cmd).is_file() or shutil.which(cmd)):
            return "personadesk_unavailable"
        if not (self.config.workshop_root / self.config.hermes_bin).is_file():
            return "personadesk_unavailable"
        return "ok"

    def live_precondition(self) -> str:
        """Live readiness without contacting the broker (the broker reports authorization)."""
        if not self.broker.configured:
            return "live_not_configured"
        if resolve_live_hermes(self.config) is None \
                or not (self.config.workshop_root / "scripts" / "setup_hermes.py").is_file():
            return "hermes_unavailable"
        homes = self.config.hermes_homes
        try:
            homes.mkdir(parents=True, exist_ok=True)
        except OSError:
            return "hermes_home_unavailable"
        if not os.access(homes, os.W_OK):
            return "hermes_home_unavailable"
        return "ok"

    def status(self) -> dict[str, Any]:
        reg = self._registry()
        runnable = next((e for e in reg.exercises.values() if e.runnable), None)
        code = self.precondition(reg, runnable)
        live = self.live_precondition()
        return {"ok": True, "ready": code == "ok", "code": code, "busy": self.busy(),
                "release_id": reg.release_id, "live": {"ready": live == "ok", "code": live}}

    @property
    def broker(self) -> BrokerClient:
        return BrokerClient(self.config.broker_url, self.config.broker_token_file,
                            self.config.broker_timeout_seconds, self.config.broker_model_url)

    def live_authorization(self, authorization_id: str) -> dict[str, str]:
        """The active hermes authorization, which must be ``authorization_id`` (contracts §18).

        409 ``live_not_authorized`` when it is not active or is another authorization; 503
        ``live_not_configured``/``broker_unavailable`` when the broker cannot answer.
        """
        broker = self.broker
        if not broker.configured:
            raise Reject(503, "live_not_configured", reason="live_not_ready")
        try:
            auth = broker.active(LIVE_AGENT)
        except BrokerRefused:
            raise Reject(503, "broker_unavailable", reason="live_not_ready") from None
        except BrokerUnavailable:
            raise Reject(503, "broker_unavailable", reason="live_not_ready") from None
        if auth is None or auth.get("state") != "active" \
                or auth.get("authorization_id") != authorization_id \
                or auth.get("agent") != LIVE_AGENT:
            raise Reject(409, "live_not_authorized")
        alias = auth.get("model_alias")
        if not (isinstance(alias, str) and L.MODEL_ALIAS_RE.match(alias)):
            raise Reject(503, "broker_unavailable", reason="live_not_ready")
        return {"authorization_id": authorization_id, "model_alias": alias}

    def _registry(self) -> Registry:
        return load_registry(self.config.registry_path, self.config.inventory_path)

    def _run_or_404(self, run_id: str) -> dict[str, Any]:
        with self._db_lock:
            run = self.led.get_run(run_id) if L.RUN_ID_RE.match(run_id) else None
        if run is None:
            raise Reject(404, "unknown_run")
        return run

    # -- reads --
    def get_run(self, run_id: str) -> dict[str, Any] | None:
        if not L.RUN_ID_RE.match(run_id):
            return None
        with self._db_lock:
            run = self.led.get_run(run_id)
            attempts = self.led.attempts(run_id) if run else None
        return public_run(run, attempts) if run else None

    def list_runs(self, limit: int) -> list[dict[str, Any]]:
        with self._db_lock:
            led = self.led
            return [public_run(r, led.attempts(r["run_id"])) for r in led.list_runs(limit)]

    # -- idempotency (contract §1: the key check runs first, for every write) --
    def _replay(self, key: str, op: str, req_hash: str) -> tuple[int, dict[str, Any]] | None:
        with self._db_lock:
            found = self.led.find_key(key)
        if found is None:
            return None
        kind, row = found
        if kind != "write" or row["op"] != op or row["request_hash"] != req_hash:
            raise Reject(409, "idempotency_conflict")
        return int(row["response_status"]), json.loads(row["response_body"])

    def _store_write(self, key: str, op: str, req_hash: str, status: int,
                     payload: dict[str, Any]) -> None:
        with self._db_lock:
            self.led.store_write(key, op, req_hash, status, payload)

    @staticmethod
    def _write_hash(op: str, target: str, raw: bytes) -> tuple[object, bool, str]:
        body, ok = _write_body(raw)
        if ok:
            return body, ok, L.request_hash({"op": op, "target": target, "body": body})
        digest = hashlib.sha256(op.encode() + b"\0" + target.encode() + b"\0" + raw)
        return None, ok, digest.hexdigest()

    # -- start --
    def accept(self, key: str, raw: bytes, project_head: str | None = None
               ) -> tuple[int, dict[str, Any]]:
        """Dedupe, validate and start one run. Returns (HTTP status, payload).

        The Idempotency-Key check runs first (contract §1): a replay of an accepted request
        returns its stored response even if the revision or project head changed or the runner
        is busy since.
        """
        led = self.led
        try:
            body: object = json.loads(raw.decode("utf-8"))
            req_hash = L.request_hash(body)
        except (ValueError, UnicodeDecodeError):
            body, req_hash = None, hashlib.sha256(raw).hexdigest()
        with self._accept_lock:
            with self._db_lock:
                found = led.find_key(key)
                existing = found[1] if found and found[0] == "run" else None
                stored = led.stored_response(existing["run_id"]) if existing else None
            if found is not None:
                if existing is None or existing["request_hash"] != req_hash or stored is None:
                    raise Reject(409, "idempotency_conflict")
                return stored
            if body is None:
                raise Reject(400, "invalid_json")
            reg = self._registry()
            exercise = validate_request(body, reg)
            assert isinstance(body, dict)
            code = self.precondition(reg, exercise)
            if code != "ok":
                raise Reject(503, code, reason="runner_not_ready")
            live = body["mode"] == "live"
            if live:
                code = self.live_precondition()
                if code != "ok":
                    raise Reject(503, code, reason="live_not_ready")
            if body["subject_revision"] != exercise.starter_revision:
                raise Reject(409, "stale_revision")
            check_project_head(body, project_head)
            auth = self.live_authorization(body["authorization_id"]) if live else None
            if not self.try_claim_slot():
                raise Reject(409, "runner_busy")
            started = False  # once True, the worker thread owns (and releases) the slot
            run: dict[str, Any] | None = None
            try:
                with self._db_lock:
                    if led.nonterminal():
                        raise Reject(409, "runner_busy")
                    generation = led.generation(exercise.exercise_id)
                    run = led.create_run(
                        idempotency_key=key, request_hash=req_hash,
                        exercise_id=exercise.exercise_id,
                        subject_revision=body["subject_revision"], generation=generation,
                        release_id=reg.release_id, persona=exercise.profile,
                        mode=body["mode"],
                        controller=L.LIVE_CONTROLLER if live else self.config.controller,
                        writer=L.LIVE_WRITER if live else self.config.writer,
                        project_id=body.get("project_id"),
                        project_revision=body.get("project_revision"), task=exercise.task,
                        model_alias=auth["model_alias"] if auth else None,
                        authorization_id=auth["authorization_id"] if auth else None)
                job_id = self._prepare_job(run, exercise)
                if job_id is None:
                    status, payload = 502, {"error": "setup_failed", "run_id": run["run_id"],
                                            "status": "failed"}
                else:
                    status, payload = 202, self._accepted_payload(run, exercise)
                with self._db_lock:
                    led.store_response(run["run_id"], status, payload)
                if job_id is None:
                    return status, payload
                self._start_thread(run, exercise)
                started = True
                return status, payload
            except Exception:
                if run is not None:
                    self._fail_nonterminal(run["run_id"], "runner_error")
                raise
            finally:
                if not started:
                    self.release_slot()

    @staticmethod
    def _accepted_payload(run: dict[str, Any], ex: Exercise) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "run_id": run["run_id"], "status": "queued", "status_url": f"runs/{run['run_id']}",
            "release_id": run["release_id"], "exercise_id": ex.exercise_id,
            "persona": ex.profile, "mode": run["mode"], "controller": run["controller"],
            "writer": run["writer"],
            "subject": {"workshop_id": ex.workshop_id, "fixture_id": ex.fixture_id,
                        "task": ex.task, "revision": run["subject_revision"]},
        }
        if run.get("project_id"):
            payload["project"] = {"project_id": run["project_id"],
                                  "project_revision": run["project_revision"],
                                  "association": "context_only"}
        if run["mode"] == "live":
            payload["live"] = {"model_alias": run["model_alias"],
                               "authorization_id": run["authorization_id"],
                               "controller_label": controller_label(run)}
        return payload

    def _start_thread(self, run: dict[str, Any], ex: Exercise) -> None:
        thread = threading.Thread(target=self._execute, args=(run, ex),
                                  name=f"studio-{run['run_id']}-a{run['attempts']}", daemon=True)
        self._threads.append(thread)
        thread.start()

    def _fail_nonterminal(self, run_id: str, code: str) -> None:
        with self._db_lock:
            current = self.led.get_run(run_id)
            if current and current["status"] in L.NONTERMINAL:
                self._fail_native(current["job_id"], key=self._attempt_key(run_id), error=code)
                self.led.fail(run_id, code)

    def _prepare_job(self, run: dict[str, Any], ex: Exercise) -> str | None:
        """``--no-execute``: create the native queued job and persist its id (run -> queued).

        Returns the job id, or ``None`` after recording ``setup_failed``. ``created`` must be
        true, so an attempt can never adopt an existing job (or another run's draft).
        """
        run_id, gen, attempt = run["run_id"], run["generation"], run["attempts"]
        key = source_key(run_id, gen, ex.task, attempt)
        hermes = None
        if run["mode"] == "live":
            hermes = resolve_live_hermes(self.config)
            if hermes is None:
                with self._db_lock:
                    self.led.fail(run_id, "hermes_setup_failed")
                return None
        argv = build_argv(self.config, profile=ex.profile, fixture_id=ex.fixture_id, task=ex.task,
                          run_id=run_id, generation=gen, no_execute=True, attempt=attempt,
                          hermes_bin=hermes)
        rc, out = invoke(self.config, argv, self.config.setup_timeout_seconds)
        result = _parse_terminal(out) if rc == 0 else None
        job = (result or {}).get("job") or {}
        if not (result and result.get("ok") is True and result.get("created") is True
                and job.get("status") == "queued" and job.get("source_key") == key
                and job.get("client_id") == ex.persona_id and job.get("fixture_id") == ex.fixture_id
                and L.JOB_ID_RE.match(str(job.get("job_id", "")))):
            self._fail_native(None, key=key, error="setup_failed")
            with self._db_lock:
                self.led.fail(run_id, "setup_failed")
            _log(f"{run_id}: setup_failed (attempt {attempt})")
            return None
        with self._db_lock:
            self.led.mark_queued(run_id, job["job_id"])
        return job["job_id"]

    # -- stop / retry / reset (contracts §13) --
    def stop(self, key: str, run_id: str, raw: bytes) -> tuple[int, dict[str, Any]]:
        body, ok, req_hash = self._write_hash("stop", run_id, raw)
        with self._accept_lock:
            replay = self._replay(key, "stop", req_hash)
            if replay is not None:
                return replay
            _require_empty_object(body, ok)
            run = self._run_or_404(run_id)
            with self._db_lock:
                run = self.led.get_run(run_id) or run
                if run["status"] not in L.NONTERMINAL:
                    raise Reject(409, "not_running")
                attempt = run["attempts"]
                with self._proc_lock:
                    self._stopping.add((run_id, attempt))
                    proc = self._procs.get(run_id)
                if proc is not None:
                    _kill_tree(proc)
                    try:
                        proc.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        pass
                run = self.led.get_run(run_id) or run
                if self._native_status(run["job_id"]) == "awaiting_review":
                    # The worker finished before the stop reached it: let it seal honestly.
                    with self._proc_lock:
                        self._stopping.discard((run_id, attempt))
                    raise Reject(409, "not_running")
                self.led.interrupt(run_id, "stopped_by_learner")
                self._fail_native(run["job_id"], key=self._attempt_key(run_id),
                                  error="stopped_by_learner")
                self._clear_locks()  # the killed tree cannot release them
            _log(f"{run_id}: stopped by learner (attempt {attempt})")
            payload = {"run_id": run_id, "status": "interrupted",
                       "error_code": "stopped_by_learner", "attempt": attempt}
            self._store_write(key, "stop", req_hash, 200, payload)
            return 200, payload

    def retry(self, key: str, run_id: str, raw: bytes) -> tuple[int, dict[str, Any]]:
        body, ok, req_hash = self._write_hash("retry", run_id, raw)
        with self._accept_lock:
            replay = self._replay(key, "retry", req_hash)
            if replay is not None:
                return replay
            _require_empty_object(body, ok)
            run = self._run_or_404(run_id)
            if run["status"] not in ("failed", "interrupted"):
                raise Reject(409, "not_retryable")
            reg = self._registry()
            exercise = reg.exercises.get(run["exercise_id"])
            if exercise is None or not exercise.runnable:
                raise Reject(409, "not_retryable")
            code = self.precondition(reg, exercise)
            if code != "ok":
                raise Reject(503, code, reason="runner_not_ready")
            if run["subject_revision"] != exercise.starter_revision:
                raise Reject(409, "stale_revision")
            with self._db_lock:
                if run["generation"] != self.led.generation(exercise.exercise_id):
                    raise Reject(409, "stale_generation")
            if run["mode"] == "live":
                # A live retry needs the same authorization, still active, with the same alias.
                code = self.live_precondition()
                if code != "ok":
                    raise Reject(503, code, reason="live_not_ready")
                auth = self.live_authorization(run["authorization_id"])
                if auth["model_alias"] != run["model_alias"]:
                    raise Reject(409, "live_not_authorized")
            if not self.try_claim_slot():
                raise Reject(409, "runner_busy")
            started = retried = False
            try:
                with self._db_lock:
                    if self.led.nonterminal():
                        raise Reject(409, "runner_busy")
                    run = self.led.begin_retry(run_id, exercise.task)
                    retried = True
                job_id = self._prepare_job(run, exercise)
                attempt = run["attempts"]
                if job_id is None:
                    status, payload = 502, {"error": "setup_failed", "run_id": run_id,
                                            "status": "failed", "attempt": attempt}
                else:
                    status, payload = 202, {"run_id": run_id, "attempt": attempt,
                                            "status": "queued", "status_url": f"runs/{run_id}"}
                self._store_write(key, "retry", req_hash, status, payload)
                if job_id is not None:
                    self._start_thread(run, exercise)
                    started = True
                _log(f"{run_id}: retry as attempt {attempt}")
                return status, payload
            except Exception:
                if retried:
                    self._fail_nonterminal(run_id, "runner_error")
                raise
            finally:
                if not started:
                    self.release_slot()

    def reset(self, key: str, exercise_id: str, raw: bytes) -> tuple[int, dict[str, Any]]:
        body, ok, req_hash = self._write_hash("reset", exercise_id, raw)
        with self._accept_lock:
            replay = self._replay(key, "reset", req_hash)
            if replay is not None:
                return replay
            if not ok:
                raise Reject(400, "invalid_json")
            if not isinstance(body, dict):
                raise Reject(400, "invalid_body")
            exercise = self._registry().exercises.get(exercise_id)
            if exercise is None or not exercise.runnable:
                raise Reject(404, "unknown_exercise")
            if set(body) - {"confirm"}:
                raise Reject(400, "unknown_field")
            if body.get("confirm") != f"reset {exercise_id}":
                raise Reject(400, "confirmation_required")
            if not self.try_claim_slot():
                raise Reject(409, "runner_busy")
            try:
                with self._db_lock:
                    if self.led.nonterminal():
                        raise Reject(409, "runner_busy")
                    generation = self.led.reset_generation(exercise_id)
            finally:
                self.release_slot()
            payload = {"exercise_id": exercise_id, "generation": generation}
            self._store_write(key, "reset", req_hash, 200, payload)
            _log(f"{exercise_id}: fixture generation -> {generation}")
            return 200, payload

    # -- export (contracts §12) --
    def export(self, run_id: str, raw: bytes) -> tuple[int, dict[str, Any]]:
        if raw.strip():
            _require_empty_object(*_write_body(raw))
        run = self._run_or_404(run_id)
        if run["status"] != "awaiting_review":
            raise Reject(409, "run_not_sealed")
        exercise = load_registry(self.config.registry_path, None).exercises.get(
            run["exercise_id"])
        if exercise is None:
            raise Reject(409, "run_not_sealed")
        try:
            document = run_export.build_export(
                run, self.config.personadesk_db, fixture_id=exercise.fixture_id,
                task=exercise.task, client_id=exercise.persona_id)
            rel, digest = run_export.write_export(self.config.exports_root, document)
        except run_export.ExportError as exc:
            _log(f"{run_id}: export refused ({exc.code})")
            raise Reject(exc.status, exc.code) from None
        with self._db_lock:
            self.led.record_export(run_id, document["artifact_hash"], rel)
        return 200, {"run_id": run_id, "attempt": document["attempt"],
                     "job_id": document["job_id"], "artifact_hash": document["artifact_hash"],
                     "export_path": rel, "export_sha256": digest,
                     "tool_calls_recorded": document["tool_calls"] is not None}

    # -- execution --
    def _register(self, run_id: str, attempt: int, proc: subprocess.Popen) -> None:
        with self._proc_lock:
            self._procs[run_id] = proc
            stopped = (run_id, attempt) in self._stopping
        if stopped:  # a stop arrived between ``running`` and the process start
            _kill_tree(proc)

    def _execute(self, run: dict[str, Any], ex: Exercise) -> None:
        run_id, attempt = run["run_id"], run["attempts"]
        led = self.led
        live: LiveAttempt | None = None
        try:
            with self._db_lock:
                current = led.get_run(run_id)
                if current is None or current["status"] != "queued" \
                        or current["attempts"] != attempt:
                    return  # stopped before it started
                job_id = led.mark_running(run_id)["job_id"]
            if run["mode"] == "live":
                live = LiveAttempt(self, run)
                rc, out = live.execute(ex)
            else:
                argv = build_argv(self.config, profile=ex.profile, fixture_id=ex.fixture_id,
                                  task=ex.task, run_id=run_id, generation=run["generation"],
                                  no_execute=False, attempt=attempt)
                rc, out = invoke(self.config, argv, self.config.run_timeout_seconds,
                                 on_start=lambda proc: self._register(run_id, attempt, proc))
            with self._db_lock:
                with self._proc_lock:
                    self._procs.pop(run_id, None)
                    stopped = (run_id, attempt) in self._stopping
                    self._stopping.discard((run_id, attempt))
                current = led.get_run(run_id)
                if stopped or current is None or current["status"] != "running" \
                        or current["attempts"] != attempt:
                    return  # the stop already recorded the outcome
                outcome: str | dict[str, Any]
                if live is not None and live.failure:
                    outcome = live.failure
                elif rc is None:
                    outcome = "worker_timeout"
                else:
                    outcome = self._verify(job_id, ex, rc, out)
                if live is not None:
                    outcome = live.judge(outcome)
                if outcome in ("worker_timeout", "authorization_revoked"):
                    self._clear_locks()  # a killed tree cannot release them
                usage = live.usage if live is not None else None
                if isinstance(outcome, dict):
                    led.seal(run_id, **outcome, usage=usage)
                    _log(f"{run_id}: awaiting_review (attempt {attempt})")
                else:
                    self._fail_native(job_id, error=outcome)
                    led.fail(run_id, outcome, usage=usage)
                    _log(f"{run_id}: failed ({outcome}, attempt {attempt})")
        except Exception as exc:  # noqa: BLE001 - never leave a run nonterminal while alive
            _log(f"{run_id}: runner_error ({type(exc).__name__})")
            try:
                with self._db_lock:
                    self._fail_nonterminal(run_id, "runner_error")
            except Exception as inner:  # noqa: BLE001
                _log(f"{run_id}: could not record failure ({type(inner).__name__})")
        finally:
            if live is not None:
                live.finish()  # idempotent: the token and the Hermes home never outlive the run
            self.release_slot()

    def _verify(self, job_id: str, ex: Exercise, rc: int, stdout: str) -> str | dict[str, Any]:
        """T-A13 sealing rules. Returns the seal fields, or a sanitized error code."""
        if rc != 0:
            return "worker_failed"
        result = _parse_terminal(stdout)
        if not result or result.get("ok") is not True or not isinstance(result.get("job"), dict):
            return "terminal_result_invalid"
        if result["job"].get("job_id") != job_id:
            return "terminal_result_invalid"
        if result["job"].get("status") != "awaiting_review":
            return "job_not_awaiting_review"
        with closing(open_store(self.config.personadesk_db).conn) as conn:
            store = Store(conn)
            job = store.get_job(job_id)
            if job["status"] != "awaiting_review" or job["client_id"] != ex.persona_id:
                return "job_not_awaiting_review"
            draft = store.latest_draft(job_id)
        if draft is None or draft["job_id"] != job_id:
            return "draft_missing"
        recomputed = draft_hash(job_id, draft["revision"], draft["client_id"], draft["body"],
                                draft["evidence"])
        terminal_hash = ((result.get("draft") or {}).get("artifact_hash"))
        if not (recomputed == draft["artifact_hash"] == terminal_hash):
            return "artifact_hash_mismatch"
        if (draft.get("writer") or {}).get("backend") != self.config.writer:
            return "writer_mismatch"
        fixtures = [e for e in draft["evidence"] if e.get("kind") == "fixture"
                    and e.get("fixture_id") == ex.fixture_id]
        policies = [{"id": e.get("source_id"), "version": e.get("policy_version"),
                     "hash": e.get("content_hash")}
                    for e in draft["evidence"] if e.get("kind") == "policy"]
        if len(fixtures) != 1 or not policies:
            return "draft_missing"
        return {"draft_id": draft["draft_id"], "draft_revision": draft["revision"],
                "artifact_hash": recomputed, "fixture_hash": fixtures[0]["content_hash"],
                "policy_refs": policies}


class LiveAttempt:
    """One live attempt (contracts §18): broker token, per-run Hermes home, watcher, cleanup.

    ``failure`` is a sanitized code set before or instead of a worker result; ``usage`` is what
    the broker's use record (``GET /v1/live/uses/<run_id>``) shows for this attempt
    (``model_requests``, ``system_into_user``, ``system_into_user_configured``, ``upstream``) or
    None. The token is held only in memory and in the per-run Hermes home's profile config;
    ``finish`` ends the use at the broker (its tokens stop working, in-flight calls are cut) and
    deletes that home.
    """

    def __init__(self, service: RunnerService, run: dict[str, Any]) -> None:
        self.service, self.run = service, run
        self.run_id, self.attempt = run["run_id"], run["attempts"]
        self.home = service.config.hermes_homes / self.run_id
        self.failure: str | None = None
        self.revoked = False
        self.usage: dict[str, Any] | None = None
        self._issued = False
        self._baseline = 0
        self._stop = threading.Event()
        self._watcher: threading.Thread | None = None
        self._finished = False

    def execute(self, ex: Exercise) -> tuple[int | None, str]:
        cfg, broker = self.service.config, self.service.broker
        try:
            if self.attempt > 1:  # the use is the run; count only this attempt's calls
                self._baseline = use_evidence(broker.use(self.run_id))["model_requests"]
            self._issued = True  # from here on the use is ended at the broker, whatever happens
            grant = broker.issue_token(self.run["authorization_id"], self.run_id)
        except BrokerRefused:
            self.failure = "authorization_revoked"
            return None, ""
        except BrokerUnavailable:
            self.failure = "broker_unavailable"
            return None, ""
        token, model_url = grant.get("token"), broker.model_url
        if grant.get("model_alias") != self.run["model_alias"] \
                or grant.get("use_id") != self.run_id \
                or grant.get("authorization_id") != self.run["authorization_id"]:
            self.failure = "authorization_revoked"  # the authorization changed since acceptance
            return None, ""
        if not (isinstance(token, str) and BROKER_TOKEN_RE.match(token)
                and _valid_model_url(model_url)):
            self.failure = "broker_unavailable"
            return None, ""
        hermes = resolve_live_hermes(cfg)
        if hermes is None:
            self.failure = "hermes_setup_failed"
            return None, ""
        try:
            setup_hermes_home(cfg, self.home, hermes_bin=hermes, profile=ex.profile,
                              model_url=str(model_url), alias=self.run["model_alias"],
                              token=token)
        except (HermesSetupError, OSError):
            self.failure = "hermes_setup_failed"
            return None, ""
        del token
        self._watcher = threading.Thread(target=self._watch, daemon=True,
                                         name=f"studio-{self.run_id}-watch")
        self._watcher.start()
        argv = build_argv(cfg, profile=ex.profile, fixture_id=ex.fixture_id, task=ex.task,
                          run_id=self.run_id, generation=self.run["generation"],
                          no_execute=False, attempt=self.attempt, hermes_bin=hermes)
        live_env = {"HERMES_HOME": str(self.home), "HOME": str(self.home)}
        rc, out = invoke(cfg, argv, cfg.run_timeout_seconds, live=live_env,
                         on_start=lambda proc: self.service._register(self.run_id,
                                                                      self.attempt, proc))
        self.finish()
        return rc, out

    def _active(self) -> bool:
        """True iff this run's authorization is still active (``BrokerUnavailable`` passes)."""
        try:
            auth = self.service.broker.authorization(self.run["authorization_id"])
        except BrokerRefused:
            return False
        return auth.get("state") == "active" \
            and auth.get("authorization_id") == self.run["authorization_id"]

    def _watch(self) -> None:
        """Kill the worker tree as soon as the run's authorization is no longer active."""
        while not self._stop.wait(self.service.config.live_poll_seconds):
            try:
                if self._active():
                    continue
            except BrokerUnavailable:
                continue  # the worker's own model calls fail if the broker is really gone
            self.revoked = True
            with self.service._proc_lock:
                proc = self.service._procs.get(self.run_id)
            if proc is not None:
                _kill_tree(proc)
            _log(f"{self.run_id}: authorization no longer active; worker stopped")
            return

    def finish(self) -> None:
        """Stop the watcher, end the use, read its evidence, delete the Hermes home. Idempotent."""
        if self._finished:
            return
        self._finished = True
        self._stop.set()
        if self._watcher is not None and self._watcher is not threading.current_thread():
            self._watcher.join(timeout=30)
        broker = self.service.broker
        if self._issued:
            try:
                broker.end_use(self.run_id)
            except BrokerError:
                _log(f"{self.run_id}: use end not confirmed (its token expires on its own)")
            try:
                self.usage = use_evidence(broker.use(self.run_id), self._baseline)
            except BrokerError:
                self.usage = None
        try:
            remove_tree(self.home)
        except OSError as exc:
            _log(f"{self.run_id}: could not remove the Hermes home ({type(exc).__name__})")

    def judge(self, outcome: str | dict[str, Any]) -> str | dict[str, Any]:
        """Live classification of an attempt's outcome. Never a pass without broker evidence."""
        if self.revoked:
            return "authorization_revoked"
        if isinstance(outcome, str):
            if outcome in ("worker_failed", "terminal_result_invalid", "worker_timeout"):
                try:
                    active = self._active()
                except BrokerUnavailable:
                    return "broker_unavailable"
                if not active:
                    return "authorization_revoked"
                if outcome != "worker_timeout":
                    return "provider_error"
            return outcome
        if self.usage is None:
            return "broker_unavailable"
        if self.usage["model_requests"] < 1:
            return "no_model_calls"
        return outcome


def _log(message: str) -> None:
    if os.environ.get("STUDIO_RUNNER_QUIET") != "1":
        print(f"[studio-runner] {message}", file=sys.stderr, flush=True)


# ---- HTTP -------------------------------------------------------------------------------------

class RunnerHandler(BaseHTTPRequestHandler):
    server_version = "StudioRunner/1"
    service: RunnerService  # set by make_server

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("STUDIO_RUNNER_VERBOSE"):
            super().log_message(fmt, *args)

    def _send(self, status: int, payload: dict[str, Any],
              extra: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _route(self, method: str) -> None:
        url = urlsplit(self.path)
        if url.path == "/health":
            if method != "GET":
                self._send(405, {"error": "method_not_allowed"}, {"Allow": "GET"})
                return
            self._send(200, {"ok": True})
            return
        caller = self.service.caller_for(self.headers.get(SERVICE_TOKEN_HEADER, ""))
        if caller is None:
            self._send(401, {"error": "invalid_service_token"})
            return
        run_m, action_m, reset_m = (RUN_PATH_RE.match(url.path), RUN_ACTION_RE.match(url.path),
                                    RESET_PATH_RE.match(url.path))
        handler: Any
        if url.path == "/v1/status":
            allowed, handler = ("GET",), lambda: self._send(200, self.service.status())
        elif url.path == "/v1/runs":
            allowed = ("GET", "POST")
            handler = (lambda: self._list(url.query)) if method == "GET" else self._post
        elif run_m:
            allowed, handler = ("GET",), lambda: self._one(run_m.group(1))
        elif action_m:
            allowed, handler = ("POST",), lambda: self._action(*action_m.groups())
        elif reset_m:
            allowed, handler = ("POST",), lambda: self._write(
                lambda key, raw: self.service.reset(key, reset_m.group(1), raw))
        else:
            self._send(404, {"error": "unknown_route"})
            return
        target = run_m or action_m or reset_m
        if target is not None:
            ident = target.group(1)
            if not (L.SLUG_RE.match(ident) if reset_m else L.RUN_ID_RE.match(ident)):
                self._send(404, {"error": "unknown_exercise" if reset_m else "unknown_run"})
                return
        if method not in allowed:
            self._send(405, {"error": "method_not_allowed"}, {"Allow": ", ".join(allowed)})
            return
        if not SA.in_scope("runner", caller, method, url.path):
            self._send(403, {"error": "out_of_scope"})
            return
        try:
            handler()
        except Reject as rej:
            self._send(rej.status, rej.payload)
        except Exception as exc:  # noqa: BLE001
            _log(f"request error ({type(exc).__name__})")
            self._send(500, {"error": "runner_error"})

    def _one(self, run_id: str) -> None:
        run = self.service.get_run(run_id)
        if run is None:
            self._send(404, {"error": "unknown_run"})
        else:
            self._send(200, run)

    def _list(self, query: str) -> None:
        self._send(200, {"runs": self.service.list_runs(parse_limit(query))})

    def _json_write_headers(self) -> str:
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise Reject(415, "unsupported_media_type")
        key = self.headers.get("Idempotency-Key", "")
        if not L.IDEMPOTENCY_KEY_RE.match(key) or not key.isascii():
            raise Reject(400, "invalid_idempotency_key")
        return key

    def _post(self) -> None:
        key = self._json_write_headers()
        head = self.headers.get(PROJECT_HEAD_HEADER)
        status, payload = self.service.accept(key, read_body(self), project_head=head)
        self._send(status, payload)

    def _write(self, call: Any) -> None:
        key = self._json_write_headers()
        status, payload = call(key, read_body(self))
        self._send(status, payload)

    def _action(self, run_id: str, action: str) -> None:
        if action == "export":
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if ctype not in ("", "application/json"):
                raise Reject(415, "unsupported_media_type")
            status, payload = self.service.export(run_id, read_body(self))
            self._send(status, payload)
        elif action == "stop":
            self._write(lambda key, raw: self.service.stop(key, run_id, raw))
        else:
            self._write(lambda key, raw: self.service.retry(key, run_id, raw))

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    def do_PATCH(self) -> None:
        self._route("PATCH")

    def do_DELETE(self) -> None:
        self._route("DELETE")


def parse_limit(query: str, default: int = 20) -> int:
    try:
        params = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query))
    except ValueError:
        raise Reject(400, "invalid_query") from None
    if set(params) - {"limit"} or any(len(v) != 1 for v in params.values()):
        raise Reject(400, "invalid_query")
    if "limit" not in params:
        return default
    raw = params["limit"][0]
    if not raw.isdigit() or not 1 <= int(raw) <= L.MAX_LIST:
        raise Reject(400, "invalid_limit")
    return int(raw)


def read_body(handler: BaseHTTPRequestHandler, limit: int = MAX_BODY_BYTES) -> bytes:
    if handler.headers.get("Transfer-Encoding"):
        handler.close_connection = True
        raise Reject(411, "length_required")
    raw = handler.headers.get("Content-Length")
    if raw is None or not raw.isdigit():
        handler.close_connection = True
        raise Reject(411, "length_required")
    length = int(raw)
    if length > limit:
        handler.close_connection = True
        raise Reject(413, "body_too_large")
    return handler.rfile.read(length)


def make_server(service: RunnerService, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundRunnerHandler", (RunnerHandler,), {"service": service})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main() -> int:
    config = RunnerConfig.from_env()
    service = RunnerService(config)
    service.startup()
    server = make_server(service, config.host, config.port)
    _log(f"listening on {config.host}:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
