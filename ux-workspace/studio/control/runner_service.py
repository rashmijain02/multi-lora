"""Studio runner service: the only process that starts PersonaDesk work (contract §2–3).

Internal HTTP service on the runner container's internal network (default ``0.0.0.0:8780``
inside the container; tests bind ``127.0.0.1`` on an ephemeral port). Every route except
``/health`` needs ``X-Studio-Service-Token`` (constant-time compare against the token file the
runner generates once). Routes::

    GET  /v1/status          readiness of this runner (release, preconditions, busy)
    POST /v1/runs            start one curated run (Idempotency-Key, strict body)
    GET  /v1/runs?limit=N    recent runs, newest first, N <= 50
    GET  /v1/runs/<run_id>   one run, sealed fields only when awaiting_review

A run drives the real Workshop 2 CLI with a fixed argument array (cwd = Workshop 2 root)::

    personadesk --profile pd-priya --state-db <db> --hermes-bin scripts/fake_hermes.py \\
      run --fixture priya-001 --task draft_reply --source-key run:<run_id>:g<gen>:draft_reply \\
      [--no-execute]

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
    STUDIO_SERVICE_TOKEN_FILE   service token (<workshop>/artifacts/studio/service-token)
    STUDIO_RELEASE_INVENTORY    release inventory (ux-workspace/studio/release/inventory.json)
    STUDIO_HERMES_BIN           worker, relative to the workshop root (scripts/fake_hermes.py)
    STUDIO_PERSONADESK_BIN      PersonaDesk CLI (default: the ``personadesk`` script next to
                                this Python, else ``python -m hermes_plugin.commands``)
    STUDIO_OPERATOR             fixed operator principal listed in config/operators.json
                                (studio-runner)
    STUDIO_RUN_TIMEOUT_SECONDS  execution timeout; the process tree is killed after it (300)
    STUDIO_TEST_FAKE_HERMES_MODE  failure injection for tests only (error, nonzero, ...)

Run (from the repository root, in Workshop 2's environment):

    workshops/personal-agent-multilora/.venv/Scripts/python.exe ux-workspace/studio/control/runner_service.py
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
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
SERVICE_TOKEN_HEADER = "X-Studio-Service-Token"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")
RUN_PATH_RE = re.compile(r"^/v1/runs/([^/]+)$")
MAX_BODY_BYTES = 1024
REQUEST_FIELDS = ("exercise_id", "subject_revision", "mode")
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

        return cls(
            workshop_root=workshop,
            personadesk_db=path("STUDIO_PERSONADESK_DB", studio_state / "state" / "pd-priya.db"),
            ledger_db=path("STUDIO_LEDGER_DB", studio_state / "ledger.sqlite3"),
            service_token_file=path("STUDIO_SERVICE_TOKEN_FILE", studio_state / "service-token"),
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


def source_key(run_id: str, generation: int, task: str) -> str:
    return f"run:{run_id}:g{generation}:{task}"


def build_argv(config: RunnerConfig, *, profile: str, fixture_id: str, task: str, run_id: str,
               generation: int, no_execute: bool) -> list[str]:
    """The fixed argument array of contract §3. Every value comes from registry and ledger."""
    argv = [
        *personadesk_command(config),
        "--profile", profile,
        "--state-db", str(config.personadesk_db.resolve()),
        "--hermes-bin", config.hermes_bin,
        "run", "--fixture", fixture_id, "--task", task,
        "--source-key", source_key(run_id, generation, task),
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


def invoke(config: RunnerConfig, argv: list[str], timeout: float) -> tuple[int | None, str]:
    """Run ``argv`` in the workshop root; return (exit code or None on timeout, stdout)."""
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, cwd=config.workshop_root, env=child_env(config),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, **kwargs)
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

def timeline(run: dict[str, Any]) -> list[dict[str, Any]]:
    items = [{"status": "accepted", "label": "Fixture selected", "at": run["accepted_at"]}]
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


def public_run(run: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        key: run[key] for key in ("run_id", "status", "release_id", "exercise_id", "persona",
                                  "mode", "controller", "writer", "subject_revision",
                                  "generation", "attempts")
    }
    out["timestamps"] = {k: run[k] for k in ("accepted_at", "queued_at", "running_at",
                                             "finished_at")}
    out["timeline"] = timeline(run)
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
    if set(body) - set(REQUEST_FIELDS):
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
    return exercise


# ---- service ----------------------------------------------------------------------------------

@dataclass
class RunnerService:
    config: RunnerConfig
    ledger: L.Ledger | None = None
    _accept_lock: threading.Lock = field(default_factory=threading.Lock)
    _db_lock: threading.RLock = field(default_factory=threading.RLock)
    _slot: threading.Lock = field(default_factory=threading.Lock)
    _threads: list[threading.Thread] = field(default_factory=list)

    # -- lifecycle --
    def startup(self) -> None:
        _ = self.config.controller  # refuse an unsupported controller before anything else
        self._ensure_service_token()
        if self.ledger is None:
            self.ledger = L.Ledger.open(self.config.ledger_db)
        with closing(open_store(self.config.personadesk_db).conn):
            pass  # creates the PersonaDesk schema so the review side can open it read-only
        self.recover()

    def _ensure_service_token(self) -> None:
        path = self.config.service_token_file
        if path.is_file():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(secrets.token_urlsafe(32))

    def service_token_ok(self, supplied: str) -> bool:
        try:
            expected = self.config.service_token_file.read_text(encoding="utf-8").strip()
        except OSError:
            return False
        return bool(TOKEN_RE.match(expected)) and hmac.compare_digest(
            supplied.encode("utf-8"), expected.encode("utf-8"))

    def _clear_locks(self) -> None:
        locks = self.config.workshop_root / "artifacts" / "locks"
        for name in LOCK_FILES:
            (locks / name).unlink(missing_ok=True)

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

    def recover(self) -> list[dict[str, Any]]:
        """Contract §3 startup recovery. No worker can be alive: this runner launches them all."""
        self._clear_locks()
        with self._db_lock:
            swept = self.ledger.sweep_nonterminal()  # type: ignore[union-attr]
        for run in swept:
            reg = load_registry(self.config.registry_path, None)
            task = reg.exercises[run["exercise_id"]].task if run["exercise_id"] in \
                reg.exercises else "draft_reply"
            self._fail_native(run["job_id"],
                              key=source_key(run["run_id"], run["generation"], task))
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

    # -- runs --
    def get_run(self, run_id: str) -> dict[str, Any] | None:
        if not L.RUN_ID_RE.match(run_id):
            return None
        with self._db_lock:
            run = self.ledger.get_run(run_id)  # type: ignore[union-attr]
        return public_run(run) if run else None

    def list_runs(self, limit: int) -> list[dict[str, Any]]:
        with self._db_lock:
            return [public_run(r) for r in self.ledger.list_runs(limit)]  # type: ignore[union-attr]

    def accept(self, key: str, raw: bytes) -> tuple[int, dict[str, Any]]:
        """Dedupe, validate and start one run. Returns (HTTP status, payload).

        The Idempotency-Key check runs first (contract §1): a replay of an accepted request
        returns its stored response even if the revision changed or the runner is busy since.
        """
        assert self.ledger is not None
        try:
            body: object = json.loads(raw.decode("utf-8"))
            req_hash = L.request_hash(body)
        except (ValueError, UnicodeDecodeError):
            body, req_hash = None, hashlib.sha256(raw).hexdigest()
        with self._accept_lock:
            with self._db_lock:
                existing = self.ledger.get_by_key(key)
                stored = self.ledger.stored_response(existing["run_id"]) if existing else None
            if existing is not None:
                if existing["request_hash"] != req_hash or stored is None:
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
            if not self.try_claim_slot():
                raise Reject(409, "runner_busy")
            started = False  # once True, the worker thread owns (and releases) the slot
            run: dict[str, Any] | None = None
            try:
                with self._db_lock:
                    if self.ledger.nonterminal():
                        raise Reject(409, "runner_busy")
                    generation = self.ledger.generation(exercise.exercise_id)
                    run = self.ledger.create_run(
                        idempotency_key=key, request_hash=req_hash,
                        exercise_id=exercise.exercise_id,
                        subject_revision=body["subject_revision"], generation=generation,
                        release_id=reg.release_id, persona=exercise.profile, mode="rehearsal",
                        controller=self.config.controller, writer=self.config.writer)
                status, payload, job_id = self._prepare_job(run, exercise)
                with self._db_lock:
                    self.ledger.store_response(run["run_id"], status, payload)
                if job_id is None:
                    return status, payload
                thread = threading.Thread(target=self._execute, args=(run, exercise),
                                          name=f"studio-{run['run_id']}", daemon=True)
                self._threads.append(thread)
                thread.start()
                started = True
                return status, payload
            except Exception:
                if run is not None:
                    self._fail_nonterminal(run["run_id"], "runner_error")
                raise
            finally:
                if not started:
                    self.release_slot()

    def _fail_nonterminal(self, run_id: str, code: str) -> None:
        with self._db_lock:
            current = self.ledger.get_run(run_id)  # type: ignore[union-attr]
            if current and current["status"] in L.NONTERMINAL:
                self._fail_native(current["job_id"], error=code)
                self.ledger.fail(run_id, code)  # type: ignore[union-attr]

    def _prepare_job(self, run: dict[str, Any], ex: Exercise
                     ) -> tuple[int, dict[str, Any], str | None]:
        """``--no-execute``: create the native queued job and persist its id (run -> queued)."""
        run_id, gen = run["run_id"], run["generation"]
        key = source_key(run_id, gen, ex.task)
        argv = build_argv(self.config, profile=ex.profile, fixture_id=ex.fixture_id, task=ex.task,
                          run_id=run_id, generation=gen, no_execute=True)
        rc, out = invoke(self.config, argv, self.config.setup_timeout_seconds)
        result = _parse_terminal(out) if rc == 0 else None
        job = (result or {}).get("job") or {}
        if not (result and result.get("ok") is True and result.get("created") is True
                and job.get("status") == "queued" and job.get("source_key") == key
                and job.get("client_id") == ex.persona_id and job.get("fixture_id") == ex.fixture_id
                and L.JOB_ID_RE.match(str(job.get("job_id", "")))):
            self._fail_native(None, key=key, error="setup_failed")
            with self._db_lock:
                self.ledger.fail(run_id, "setup_failed")  # type: ignore[union-attr]
            _log(f"{run_id}: setup_failed")
            return 502, {"error": "setup_failed", "run_id": run_id, "status": "failed"}, None
        with self._db_lock:
            self.ledger.mark_queued(run_id, job["job_id"])  # type: ignore[union-attr]
        payload = {
            "run_id": run_id, "status": "queued", "status_url": f"runs/{run_id}",
            "release_id": run["release_id"], "exercise_id": ex.exercise_id,
            "persona": ex.profile, "mode": run["mode"], "controller": run["controller"],
            "writer": run["writer"],
            "subject": {"workshop_id": ex.workshop_id, "fixture_id": ex.fixture_id,
                        "task": ex.task, "revision": run["subject_revision"]},
        }
        return 202, payload, job["job_id"]

    def _execute(self, run: dict[str, Any], ex: Exercise) -> None:
        run_id = run["run_id"]
        led = self.ledger
        assert led is not None
        try:
            with self._db_lock:
                job_id = led.mark_running(run_id)["job_id"]
            argv = build_argv(self.config, profile=ex.profile, fixture_id=ex.fixture_id,
                              task=ex.task, run_id=run_id, generation=run["generation"],
                              no_execute=False)
            rc, out = invoke(self.config, argv, self.config.run_timeout_seconds)
            if rc is None:
                self._clear_locks()  # the killed tree cannot release them
                outcome: str | dict[str, Any] = "worker_timeout"
            else:
                outcome = self._verify(job_id, ex, rc, out)
            with self._db_lock:
                if isinstance(outcome, dict):
                    led.seal(run_id, **outcome)
                    _log(f"{run_id}: awaiting_review")
                else:
                    self._fail_native(job_id, error=outcome)
                    led.fail(run_id, outcome)
                    _log(f"{run_id}: failed ({outcome})")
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
        if draft is None:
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
        if not self.service.service_token_ok(self.headers.get(SERVICE_TOKEN_HEADER, "")):
            self._send(401, {"error": "invalid_service_token"})
            return
        if url.path == "/v1/status":
            allowed, handler = ("GET",), lambda: self._send(200, self.service.status())
        elif url.path == "/v1/runs":
            allowed = ("GET", "POST")
            handler = (lambda: self._list(url.query)) if method == "GET" else self._post
        elif RUN_PATH_RE.match(url.path):
            allowed, handler = ("GET",), lambda: self._one(RUN_PATH_RE.match(url.path).group(1))
        else:
            self._send(404, {"error": "unknown_route"})
            return
        if method not in allowed:
            self._send(405, {"error": "method_not_allowed"}, {"Allow": ", ".join(allowed)})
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

    def _post(self) -> None:
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise Reject(415, "unsupported_media_type")
        key = self.headers.get("Idempotency-Key", "")
        if not L.IDEMPOTENCY_KEY_RE.match(key) or not key.isascii():
            raise Reject(400, "invalid_idempotency_key")
        status, payload = self.service.accept(key, read_body(self))
        self._send(status, payload)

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
