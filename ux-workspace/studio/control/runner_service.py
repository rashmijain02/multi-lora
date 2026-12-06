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

A run drives the real Workshop 2 CLI with a fixed argument array (cwd = Workshop 2 root)::

    personadesk --profile pd-priya --state-db <db> --hermes-bin scripts/fake_hermes.py \\
      run --fixture priya-001 --task draft_reply --source-key run:<run_id>:g<gen>:draft_reply \\
      [--no-execute]

Attempt n >= 2 (a retry) uses ``--source-key run:<run_id>:g<gen>:a<n>:draft_reply`` so it always
creates a new native job; earlier attempts keep their own rows and jobs (ledger ``attempts``).
First ``--no-execute`` (job_id persisted, run ``queued``) inside the request, then the execution
in a background thread (``running``). The run is sealed ``awaiting_review`` only when the CLI
exits 0, its terminal JSON is ok, the native job is ``awaiting_review`` and the stored draft's
``artifact_hash`` recomputes with Workshop 2's own ``draft_hash``. Anything else is ``failed``
with a sanitized code. Startup recovery never calls PersonaDesk ``reconcile``: it removes the
stale lock, marks nonterminal runs ``interrupted`` and fails their native jobs via
``Store.transition``.

Configuration (environment; defaults resolve from this file, never from the browser)::

    STUDIO_RUNNER_HOST / STUDIO_RUNNER_PORT  bind address (0.0.0.0 / 8780)
    STUDIO_WORKSHOP_ROOT        packaged Workshop 2 root (workshops/personal-agent-multilora)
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

The runner reads no other service's token (it holds only the broker's, from slice C).

Run (from the repository root, in Workshop 2's environment):

    workshops/personal-agent-multilora/.venv/Scripts/python.exe ux-workspace/studio/control/runner_service.py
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
DEFAULT_WORKSHOP_ROOT = REPO_ROOT / "workshops" / "personal-agent-multilora"
SERVICE_TOKEN_HEADER = SA.SERVICE_TOKEN_HEADER
PROJECT_HEAD_HEADER = "X-Studio-Project-Head"  # set only by the control sidecar (contracts §13)
TOKEN_RE = SA.TOKEN_RE
RUN_PATH_RE = re.compile(r"^/v1/runs/([^/]+)$")
RUN_ACTION_RE = re.compile(r"^/v1/runs/([^/]+)/(stop|retry|export)$")
RESET_PATH_RE = re.compile(r"^/v1/exercises/([^/]+)/reset$")
MAX_BODY_BYTES = 1024
REQUEST_FIELDS = ("exercise_id", "subject_revision", "mode")
PROJECT_FIELDS = ("project_id", "project_revision")
FAKE_FAILURE_MODES = ("error", "nonzero", "no_result", "no_draft", "malformed", "sleep")
LOCK_FILES = ("personadesk-gpu.lock", "active-job.json")  # Workshop 2 tasks.LOCK_NAME/BINDING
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

    @property
    def token_files(self) -> dict[str, Path]:
        """Inbound token file per caller; the control token keeps its configured path."""
        files = SA.token_files("runner", self.secret_dir or self.service_token_file.parent)
        files["control"] = self.service_token_file
        return files

    @property
    def exports_root(self) -> Path:
        return self.exports_dir or self.ledger_db.parent / "run-exports"

    def __post_init__(self) -> None:
        if self.fake_hermes_mode is not None and self.fake_hermes_mode not in FAKE_FAILURE_MODES:
            raise ValueError("fake_hermes_mode must be a failure mode")
        if not re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", self.operator):
            raise ValueError("operator must be a simple account name")
        parts = self.hermes_bin.split("/")
        if self.hermes_bin.startswith("/") or "\\" in self.hermes_bin or ".." in parts:
            raise ValueError("hermes_bin must be relative to the workshop root")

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
               generation: int, no_execute: bool, attempt: int = 1) -> list[str]:
    """The fixed argument array of contract §3. Every value comes from registry and ledger."""
    argv = [
        *personadesk_command(config),
        "--profile", profile,
        "--state-db", str(config.personadesk_db.resolve()),
        "--hermes-bin", config.hermes_bin,
        "run", "--fixture", fixture_id, "--task", task,
        "--source-key", source_key(run_id, generation, task, attempt),
    ]
    if no_execute:
        argv.append("--no-execute")
    return argv


def child_env(config: RunnerConfig) -> dict[str, str]:
    """A minimal environment: no inherited proxies, keys or PersonaDesk overrides."""
    env = {k: v for k in ENV_PASSTHROUGH if (v := os.environ.get(k)) is not None}
    env.update({
        "PERSONADESK_ROOT": str(config.workshop_root.resolve()),
        "PERSONADESK_WRITER_BACKEND": config.writer,
        # getpass.getuser() reads these first: the fixed operator in config/operators.json.
        "LOGNAME": config.operator, "USER": config.operator, "LNAME": config.operator,
        "USERNAME": config.operator,
        "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
    })
    if config.fake_hermes_mode:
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
           on_start: Any = None) -> tuple[int | None, str]:
    """Run ``argv`` in the workshop root; return (exit code or None on timeout, stdout).

    ``on_start(proc)`` is called right after the process starts (used by learner stop).
    """
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, cwd=config.workshop_root, env=child_env(config),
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
    return out


class Reject(Exception):
    def __init__(self, status: int, error: str, **extra: Any) -> None:
        super().__init__(error)
        self.status, self.payload = status, {"error": error, **extra}


def validate_request(body: object, reg: Registry) -> Exercise:
    if not isinstance(body, dict):
        raise Reject(400, "invalid_body")
    if set(body) - set(REQUEST_FIELDS) - set(PROJECT_FIELDS):
        raise Reject(400, "unknown_field")
    if set(REQUEST_FIELDS) - set(body):
        raise Reject(400, "missing_field")
    if not all(isinstance(body[k], str) for k in REQUEST_FIELDS):
        raise Reject(400, "invalid_field")
    exercise = reg.exercises.get(body["exercise_id"])
    if exercise is None or not exercise.runnable or exercise.kind != "live-demo":
        raise Reject(400, "unknown_exercise")
    if body["mode"] != "rehearsal":
        raise Reject(400, "unsupported_mode")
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

    def recover(self) -> list[dict[str, Any]]:
        """Contract §3 startup recovery. No worker can be alive: this runner launches them all."""
        self._clear_locks()
        with self._db_lock:
            swept = self.led.sweep_nonterminal()
        for run in swept:
            with self._db_lock:
                key = self._attempt_key(run["run_id"])
            self._fail_native(run["job_id"], key=key)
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

    def status(self) -> dict[str, Any]:
        reg = self._registry()
        runnable = next((e for e in reg.exercises.values() if e.runnable), None)
        code = self.precondition(reg, runnable)
        return {"ok": True, "ready": code == "ok", "code": code, "busy": self.busy(),
                "release_id": reg.release_id}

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
            if body["subject_revision"] != exercise.starter_revision:
                raise Reject(409, "stale_revision")
            check_project_head(body, project_head)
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
                        release_id=reg.release_id, persona=exercise.profile, mode="rehearsal",
                        controller=self.config.controller, writer=self.config.writer,
                        project_id=body.get("project_id"),
                        project_revision=body.get("project_revision"), task=exercise.task)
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
        argv = build_argv(self.config, profile=ex.profile, fixture_id=ex.fixture_id, task=ex.task,
                          run_id=run_id, generation=gen, no_execute=True, attempt=attempt)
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
        try:
            with self._db_lock:
                current = led.get_run(run_id)
                if current is None or current["status"] != "queued" \
                        or current["attempts"] != attempt:
                    return  # stopped before it started
                job_id = led.mark_running(run_id)["job_id"]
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
                if rc is None:
                    self._clear_locks()  # the killed tree cannot release them
                    outcome: str | dict[str, Any] = "worker_timeout"
                else:
                    outcome = self._verify(job_id, ex, rc, out)
                if isinstance(outcome, dict):
                    led.seal(run_id, **outcome)
                    _log(f"{run_id}: awaiting_review (attempt {attempt})")
                else:
                    self._fail_native(job_id, error=outcome)
                    led.fail(run_id, outcome)
                    _log(f"{run_id}: failed ({outcome}, attempt {attempt})")
        except Exception as exc:  # noqa: BLE001 - never leave a run nonterminal while alive
            _log(f"{run_id}: runner_error ({type(exc).__name__})")
            try:
                with self._db_lock:
                    self._fail_nonterminal(run_id, "runner_error")
            except Exception as inner:  # noqa: BLE001
                _log(f"{run_id}: could not record failure ({type(inner).__name__})")
        finally:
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
