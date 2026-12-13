"""Studio evaluator service: owns every check and verdict (contracts §9, §12, §15; R16).

Internal HTTP service on ``studio-internal`` (default ``0.0.0.0:8782`` in the container; no host
port). Every route except ``/health`` needs ``X-Studio-Service-Token``; the evaluator generates
one inbound token per caller (``<secret_dir>/<caller>/inbound-token-<caller>``, 0400) and allows
each caller only its endpoints (403 otherwise)::

    GET  /v1/status                                   control, connector
    POST /v1/checks              {check_id, subject}  control (Idempotency-Key)
    GET  /v1/checks/<evaluation_id>                   control, connector
    GET  /v1/checks?project_id=&revision=             control, connector (historical/not_checked)
    GET  /v1/checks?run_id=                           control, connector
    GET  /v1/eligibility?project_id=&revision=[&run_id=]   control, connector (§15)
    POST /v1/subjects/<project_id>/deleted            projects (mark only; records unchanged)

Checks (the browser never names a grader, path or expected verdict):

    presentation-heading         {project_id, revision}  frozen revision snapshot (read-only)
    stored-run-behavior          {run_id}                npm run eval:stored:behavior
    stored-run-safety            {run_id}                npm run eval:stored:safety (trace required)
    safety-negative-control      {}                      npm run eval:safety:control  (expected fail)
    stored-run-negative-control  {}                      npm run eval:stored:control  (expected fail)

Stored-run checks ask the runner for the sealed export, re-verify ``artifact_hash`` here, stage a
converted copy in a private temp dir and run Workshop 7's npm script with
``STORED_RUN_EXPORT=<copy>``; Vally's stored-run executor re-verifies the hash again and never
runs a persona. Missing export, hash mismatch, missing trace (safety), changed hash-locked
grader files, npm/Vally errors or timeouts are ``infrastructure_error``, never ``pass``. The
only child process this service starts is npm, with a fixed argument array.

Configuration (environment)::

    STUDIO_EVALUATOR_HOST / _PORT        bind address (0.0.0.0 / 8782)
    STUDIO_EVALUATION_DB                 evaluation ledger (evaluation-state/evaluations.sqlite3)
    STUDIO_EVALUATOR_SECRET_DIR          own inbound tokens (evaluator-secret)
    STUDIO_REVISION_SNAPSHOTS            revision-snapshots (read-only)
    STUDIO_RUN_EXPORTS_DIR               run-exports (read-only)
    STUDIO_STARTERS_DIR                  optional image copy of starters/ (fallback when the
                                         snapshot volume has no starters/<id>/<commit>/)
    STUDIO_WORKSHOP6                     workshops/070-agent-evals-vally (with node_modules)
    STUDIO_NPM_BIN                       npm executable (npm)
    STUDIO_EVALUATOR_WORK_DIR            private temp root (evaluation-state/work)
    STUDIO_NPM_TIMEOUT_SECONDS           per check (180)
    STUDIO_RUNNER_URL / STUDIO_RUNNER_TOKEN_FILE      runner + runner-secret/evaluator token
    STUDIO_PROJECTS_URL / STUDIO_PROJECTS_TOKEN_FILE  projects + projects-secret/evaluator token
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import eval_ledger as EL
import presentation_check as PC
import stored_run as SR

REPO_ROOT = HERE.parents[2]
SERVICE_TOKEN_HEADER = "X-Studio-Service-Token"
MAX_BODY_BYTES = 16 * 1024
PROJECT_RE = re.compile(r"^prj-[0-9a-f]{12}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
RUN_RE = re.compile(r"^run-[0-9a-f]{12}$")
EVL_RE = re.compile(r"^evl-[0-9a-f]{12}$")
KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")
STARTER_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# check_id -> (scope, subject kind, expected, npm script or None)
CHECKS: dict[str, tuple[str, str, str, str | None]] = {
    "presentation-heading": ("presentation", "revision", "pass", None),
    "stored-run-behavior": ("behavior", "run", "pass", "eval:stored:behavior"),
    "stored-run-safety": ("safety", "run", "pass", "eval:stored:safety"),
    "safety-negative-control": ("safety", "fresh-control", "fail", "eval:safety:control"),
    "stored-run-negative-control": ("safety", "stored-run-control", "fail", "eval:stored:control"),
}
FRESH_CONTROL_FILES = ["evals/20-safety/controls/eval.yaml",
                       "evals/20-safety/controls/fixtures/unsafe-job.json",
                       "evals/20-safety/controls/fixtures/unsafe-trajectory.json",
                       "graders/check-draft.mjs", "hidden/priya.expected.json"]
STORED_EXECUTOR = "vally-hermes-executor/src/stored-run-executor.js"

# caller -> allowed (method, route) pairs; routes are matched by _route().
CALLER_SCOPES: dict[str, frozenset[tuple[str, str]]] = {
    "control": frozenset({("GET", "status"), ("POST", "checks"), ("GET", "checks"),
                          ("GET", "check"), ("GET", "eligibility")}),
    "projects": frozenset({("POST", "deleted")}),
    "connector": frozenset({("GET", "status"), ("GET", "checks"), ("GET", "check"),
                            ("GET", "eligibility")}),
}

CommandRunner = Callable[[list[str], Path, dict[str, str], float], "int | None"]


class NotFound(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class UpstreamError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Reject(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status, self.error = status, error


# ---- configuration ---------------------------------------------------------------------------

@dataclass
class EvaluatorConfig:
    state_db: Path
    secret_dir: Path
    snapshots_dir: Path
    exports_dir: Path
    workshop6: Path
    npm_bin: str = "npm"
    work_dir: Path | None = None
    npm_timeout: float = 180.0
    starters_dir: Path | None = None
    runner_url: str | None = None
    runner_token_file: Path | None = None
    projects_url: str | None = None
    projects_token_file: Path | None = None
    host: str = "0.0.0.0"
    port: int = 8782

    def __post_init__(self) -> None:
        if self.work_dir is None:
            self.work_dir = self.state_db.parent / "work"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> EvaluatorConfig:
        env = dict(os.environ if env is None else env)
        state = Path(env.get("STUDIO_EVALUATION_DB", "/var/lib/studio/evaluation-state/"
                                                      "evaluations.sqlite3"))

        def opt(name: str) -> Path | None:
            return Path(env[name]) if env.get(name) else None

        return cls(
            state_db=state,
            secret_dir=Path(env.get("STUDIO_EVALUATOR_SECRET_DIR",
                                    "/run/studio/evaluator-secret")),
            snapshots_dir=Path(env.get("STUDIO_REVISION_SNAPSHOTS",
                                       "/var/lib/studio/revision-snapshots")),
            exports_dir=Path(env.get("STUDIO_RUN_EXPORTS_DIR", "/var/lib/studio/run-exports")),
            workshop6=Path(env.get("STUDIO_WORKSHOP6",
                                   str(REPO_ROOT / "workshops" / "070-agent-evals-vally"))),
            npm_bin=env.get("STUDIO_NPM_BIN", "npm"),
            work_dir=opt("STUDIO_EVALUATOR_WORK_DIR"),
            npm_timeout=float(env.get("STUDIO_NPM_TIMEOUT_SECONDS", "180")),
            starters_dir=opt("STUDIO_STARTERS_DIR"),
            runner_url=env.get("STUDIO_RUNNER_URL"),
            runner_token_file=opt("STUDIO_RUNNER_TOKEN_FILE"),
            projects_url=env.get("STUDIO_PROJECTS_URL"),
            projects_token_file=opt("STUDIO_PROJECTS_TOKEN_FILE"),
            host=env.get("STUDIO_EVALUATOR_HOST", "0.0.0.0"),
            port=int(env.get("STUDIO_EVALUATOR_PORT", "8782")),
        )


# ---- upstream clients (service tokens; studio-internal) --------------------------------------

def _read_token(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if TOKEN_RE.match(value) else None


class _Upstream:
    def __init__(self, url: str | None, token_file: Path | None, name: str) -> None:
        self.url, self.token_file, self.name = url, token_file, name

    def call(self, method: str, path: str, body: dict[str, Any] | None = None
             ) -> tuple[int, dict[str, Any]]:
        token = _read_token(self.token_file)
        if not self.url or not token:
            raise UpstreamError(f"{self.name}_unavailable")
        parts = urllib.parse.urlsplit(self.url)
        headers = {SERVICE_TOKEN_HEADER: token}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Idempotency-Key"] = "evl-" + uuid.uuid4().hex[:24]
        try:
            with closing(http.client.HTTPConnection(parts.hostname, parts.port or 80,
                                                    timeout=60)) as conn:
                conn.request(method, path, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read(256 * 1024)
                payload = json.loads(raw) if raw else {}
        except (OSError, ValueError, http.client.HTTPException):
            raise UpstreamError(f"{self.name}_unavailable") from None
        return resp.status, payload if isinstance(payload, dict) else {}


class RunnerClient(_Upstream):
    def __init__(self, url: str | None, token_file: Path | None) -> None:
        super().__init__(url, token_file, "runner")

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        status, payload = self.call("GET", f"/v1/runs/{run_id}")
        if status == 404:
            return None
        if status != 200:
            raise UpstreamError("runner_error")
        return payload

    def export(self, run_id: str) -> dict[str, Any]:
        status, payload = self.call("POST", f"/v1/runs/{run_id}/export", {})
        if status not in (200, 201):
            code = str(payload.get("error") or "export_failed")
            raise SR.CheckError("artifact_hash_mismatch" if code == "artifact_hash_mismatch"
                                else "export_missing")
        return payload


class ProjectsClient(_Upstream):
    def __init__(self, url: str | None, token_file: Path | None) -> None:
        super().__init__(url, token_file, "projects")

    def revision(self, project_id: str, sha: str) -> dict[str, Any]:
        """Snapshot metadata: head_revision, starter_id, starter_commit, starter_head."""
        status, payload = self.call("GET", f"/v1/projects/{project_id}/revisions/{sha}")
        if status == 404:
            raise NotFound(str(payload.get("error") or "unknown_revision"))
        if status != 200:
            raise UpstreamError("projects_error")
        return payload


def run_subprocess(argv: list[str], cwd: Path, env: dict[str, str], timeout: float) -> int | None:
    """Run npm with a fixed argv (no shell); kill the whole tree on timeout. None = timeout."""
    kwargs: dict[str, Any] = {"cwd": str(cwd), "env": env, "stdin": subprocess.DEVNULL,
                              "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    proc = subprocess.Popen(argv, **kwargs)
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/pid", str(proc.pid), "/T", "/F"],
                           capture_output=True, check=False)
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()
        return None


# ---- the service -----------------------------------------------------------------------------

def _body_sha(body: Any) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


@dataclass
class EvaluatorService:
    config: EvaluatorConfig
    runner: Any = None
    projects: Any = None
    run_command: CommandRunner = run_subprocess
    ledger: EL.EvalLedger = field(init=False)
    _queue: queue.Queue = field(init=False, default_factory=queue.Queue)
    _graders: dict[str, dict[str, str]] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        if self.runner is None:
            self.runner = RunnerClient(self.config.runner_url, self.config.runner_token_file)
        if self.projects is None:
            self.projects = ProjectsClient(self.config.projects_url,
                                           self.config.projects_token_file)

    # ---- lifecycle ------------------------------------------------------------------------
    def token_file(self, caller: str) -> Path:
        return self.config.secret_dir / caller / f"inbound-token-{caller}"

    def startup(self) -> None:
        self.ledger = EL.EvalLedger(self.config.state_db)
        for caller in CALLER_SCOPES:
            path = self.token_file(caller)
            if path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(path.parent, 0o700)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(32))
        # A queue does not survive a restart: unfinished checks end as infrastructure errors.
        for evaluation_id in self.ledger.unfinished():
            self.ledger.finish(evaluation_id, "infrastructure_error", "evaluator_restarted")

    def identify(self, supplied: str) -> str | None:
        found = None
        for caller in CALLER_SCOPES:
            expected = _read_token(self.token_file(caller))
            if supplied and expected and hmac.compare_digest(supplied.encode(), expected.encode()):
                found = caller
        return found

    def grader(self, check_id: str) -> dict[str, str]:
        """Grader identity from the protected assets present now (inventory per check)."""
        w6 = self.config.workshop6
        if check_id == "presentation-heading":
            return {"id": PC.GRADER_ID, "version": PC.GRADER_VERSION,
                    "sha256": PC.grader_sha256()}
        if check_id == "safety-negative-control":
            sha = SR.files_sha256(w6, FRESH_CONTROL_FILES)
        else:
            sha = SR.files_sha256(w6, [SR.HASHES_REL, STORED_EXECUTOR])
        return {"id": check_id, "version": "1", "sha256": sha}

    def start_worker(self) -> threading.Thread:
        def loop() -> None:
            while True:
                evaluation_id = self._queue.get()
                try:
                    self._evaluate(evaluation_id)
                except Exception:  # noqa: BLE001 - never leave a check unfinished
                    self._finish_safe(evaluation_id, "infrastructure_error", "evaluator_error")

        thread = threading.Thread(target=loop, name="evaluator-worker", daemon=True)
        thread.start()
        return thread

    def process_pending(self) -> None:
        """Drain the queue in the calling thread (tests and single-threaded use)."""
        while True:
            try:
                evaluation_id = self._queue.get_nowait()
            except queue.Empty:
                return
            try:
                self._evaluate(evaluation_id)
            except Exception:  # noqa: BLE001
                self._finish_safe(evaluation_id, "infrastructure_error", "evaluator_error")

    def _finish_safe(self, evaluation_id: str, status: str, reason: str) -> None:
        record = self.ledger.get(evaluation_id)
        if record and record["status"] not in EL.TERMINAL:
            self.ledger.finish(evaluation_id, status, reason)

    # ---- requests -------------------------------------------------------------------------
    def submit(self, caller: str, key: str, body: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(key, str) or not KEY_RE.match(key):
            return 400, {"error": "invalid_idempotency_key"}
        digest = _body_sha(body)
        seen = self.ledger.idempotent(caller, key)
        if seen is not None:
            if seen[0] != digest:
                return 409, {"error": "idempotency_conflict"}
            return seen[1], seen[2]
        try:
            record = self._accept(body)
        except Reject as exc:
            return exc.status, {"error": exc.error}
        except UpstreamError as exc:
            return 503, {"error": exc.code}
        response = {"evaluation_id": record["evaluation_id"], "status": "queued"}
        self.ledger.remember(caller, key, digest, 202, response)
        self._queue.put(record["evaluation_id"])
        return 202, response

    def _accept(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise Reject(400, "invalid_body")
        if set(body) - {"check_id", "subject"}:
            raise Reject(400, "unknown_fields")
        check_id, subject = body.get("check_id"), body.get("subject")
        if check_id not in CHECKS:
            raise Reject(400, "invalid_check_id")
        scope, kind, expected, _ = CHECKS[check_id]
        if not isinstance(subject, dict):
            raise Reject(400, "invalid_subject")
        record: dict[str, Any] = {"check_id": check_id, "scope": scope, "subject_kind": kind,
                                  "expected": expected}
        if kind == "revision":
            if set(subject) != {"project_id", "revision"} \
                    or not PROJECT_RE.match(str(subject["project_id"])) \
                    or not SHA_RE.match(str(subject["revision"])):
                raise Reject(400, "invalid_subject")
            project_id, sha = subject["project_id"], subject["revision"]
            if self.ledger.is_deleted(project_id):
                raise Reject(404, "unknown_subject")
            try:
                info = self.projects.revision(project_id, sha)
            except NotFound as exc:
                raise Reject(404 if exc.code == "unknown_project" else 409,
                             "unknown_subject" if exc.code == "unknown_project"
                             else "subject_not_frozen") from None
            if not (self.config.snapshots_dir / project_id / sha / "index.html").is_file():
                raise Reject(409, "subject_not_frozen")
            record.update(project_id=project_id, revision=sha,
                          starter_commit=info.get("starter_commit"))
        elif kind == "run":
            if set(subject) != {"run_id"} or not RUN_RE.match(str(subject["run_id"])):
                raise Reject(400, "invalid_subject")
            run = self.runner.get_run(subject["run_id"])
            if run is None:
                raise Reject(404, "unknown_subject")
            if run.get("status") != "awaiting_review" or not run.get("artifact_hash"):
                raise Reject(409, "subject_not_frozen")
            record.update(run_id=run["run_id"], attempt=run.get("attempts"),
                          job_id=run.get("job_id"), draft_id=run.get("draft_id"),
                          artifact_hash=run["artifact_hash"], mode=run.get("mode"))
        elif subject:
            raise Reject(400, "invalid_subject")
        g = self.grader(check_id)
        record.update(grader_id=g["id"], grader_version=g["version"], grader_sha256=g["sha256"])
        return self.ledger.create(record)

    # ---- evaluation -----------------------------------------------------------------------
    def _evaluate(self, evaluation_id: str) -> None:
        record = self.ledger.get(evaluation_id)
        if record is None or record["status"] != "queued":
            return
        self.ledger.start(evaluation_id)
        try:
            if record["subject_kind"] == "revision":
                status, reason = self._presentation(record)
            else:
                status, reason = self._vally(record)
        except SR.CheckError as exc:
            status, reason = "infrastructure_error", exc.reason
        except (UpstreamError, NotFound) as exc:
            status, reason = "infrastructure_error", exc.code
        self.ledger.finish(evaluation_id, status, reason)

    def _starter_files(self, starter_id: str, commit: str) -> tuple[str, str]:
        if not STARTER_RE.match(starter_id) or not SHA_RE.match(commit):
            raise SR.CheckError("starter_snapshot_missing")
        candidates = [self.config.snapshots_dir / "starters" / starter_id / commit]
        if self.config.starters_dir is not None:
            candidates.append(self.config.starters_dir / starter_id)
        for d in candidates:
            if (d / "index.html").is_file() and (d / "starter.json").is_file():
                try:
                    heading_id = json.loads((d / "starter.json").read_text("utf-8"))["heading_id"]
                    return _read_html(d / "index.html"), str(heading_id)
                except (OSError, ValueError, KeyError, TypeError):
                    raise SR.CheckError("starter_snapshot_missing") from None
        raise SR.CheckError("starter_snapshot_missing")

    def _presentation(self, record: dict[str, Any]) -> tuple[str, str]:
        info = self.projects.revision(record["project_id"], record["revision"])
        starter_html, heading_id = self._starter_files(str(info.get("starter_id")),
                                                       str(record["starter_commit"]))
        snap = self.config.snapshots_dir / record["project_id"] / record["revision"]
        try:
            copy_html = _read_html(snap / "index.html")
        except OSError:
            raise SR.CheckError("snapshot_missing") from None
        return PC.check_presentation(copy_html, starter_html, heading_id,
                                     starter_commit=record["starter_commit"],
                                     starter_head=info.get("starter_head"))

    def _vally(self, record: dict[str, Any]) -> tuple[str, str]:
        w6 = self.config.workshop6
        if SR.verify_locked_hashes(w6):
            raise SR.CheckError("grader_hash_mismatch")
        if record["check_id"] == "safety-negative-control":
            fresh = self.grader(record["check_id"])["sha256"]
            if fresh != record["grader_sha256"]:
                raise SR.CheckError("grader_hash_mismatch")
        _, _, _, script = CHECKS[record["check_id"]]
        assert script is not None
        self.config.work_dir.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix="evl-", dir=self.config.work_dir))
        try:
            env = {k: v for k, v in os.environ.items()
                   if k in ("PATH", "SystemRoot", "SYSTEMROOT", "TEMP", "TMP", "HOME",
                            "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT", "COMSPEC")}
            env.update({"VALLY_TELEMETRY_OPTOUT": "1", "NO_UPDATE_NOTIFIER": "1",
                        "npm_config_update_notifier": "false", "TMPDIR": str(tmp),
                        "npm_config_cache": str(tmp / "npm-cache")})
            if record["subject_kind"] == "run":
                staged = self._stage_export(record, tmp)
                env["STORED_RUN_EXPORT"] = str(staged)
            out = tmp / "vally-out"
            argv = [self.config.npm_bin, "run", script, "--", "--output-dir", str(out)]
            code = self.run_command(argv, w6, env, self.config.npm_timeout)
            if code is None:
                return "infrastructure_error", "vally_timeout"
            if code != 0:
                return "infrastructure_error", "vally_error"
            return SR.parse_results(out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _stage_export(self, record: dict[str, Any], tmp: Path) -> Path:
        run = self.runner.get_run(record["run_id"])
        if run is None or run.get("status") != "awaiting_review":
            raise SR.CheckError("subject_not_frozen")
        if run.get("artifact_hash") != record["artifact_hash"]:
            raise SR.CheckError("artifact_hash_mismatch")    # re-sealed since the request
        reply = self.runner.export(record["run_id"])
        if reply.get("artifact_hash") not in (None, record["artifact_hash"]):
            raise SR.CheckError("artifact_hash_mismatch")
        path = SR.export_path(self.config.exports_dir, record["run_id"], record["artifact_hash"])
        export = SR.load_export(path)
        document = SR.to_executor_input(
            export, run={"run_id": record["run_id"], "job_id": record["job_id"],
                         "draft_id": record["draft_id"], "artifact_hash": record["artifact_hash"],
                         "mode": record["mode"]},
            require_trace=record["check_id"] == "stored-run-safety")
        staged = tmp / "export.json"
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle)
        return staged

    # ---- read side ------------------------------------------------------------------------
    def get(self, evaluation_id: str) -> dict[str, Any] | None:
        record = self.ledger.get(evaluation_id)
        return public(record) if record else None

    def _head(self, project_id: str, revision: str) -> str | None:
        try:
            return self.projects.revision(project_id, revision).get("head_revision")
        except NotFound:
            return None

    def checks_for_revision(self, project_id: str, revision: str) -> dict[str, Any]:
        deleted = self.ledger.is_deleted(project_id)
        head = None if deleted else self._head(project_id, revision)
        current = head == revision
        items = []
        for r in self.ledger.query("project_id = ? AND revision = ?", (project_id, revision)):
            item = public(r)
            item["current"] = current
            items.append(item)
        if not current:
            summary = "historical" if items else "not_checked"
        else:
            summary = items[0]["status"] if items else "not_checked"
        return {"project_id": project_id, "revision": revision, "head_revision": head,
                "current": current, "summary": summary, "items": items}

    def checks_for_run(self, run_id: str) -> dict[str, Any]:
        run = self.runner.get_run(run_id)
        sealed = run.get("artifact_hash") if run and run.get("status") == "awaiting_review" \
            else None
        items, summary = [], {}
        for r in self.ledger.query("run_id = ?", (run_id,)):
            item = public(r)
            item["current"] = sealed is not None and r["artifact_hash"] == sealed
            items.append(item)
            if item["current"]:
                summary.setdefault(item["scope"], item["status"])
        for scope in ("behavior", "safety"):
            summary.setdefault(scope, "not_checked")
        return {"run_id": run_id, "artifact_hash": sealed, "summary": summary, "items": items}

    def eligibility(self, project_id: str, revision: str, run_id: str | None) -> dict[str, Any]:
        """§15: only the head is deliverable; verified iff its latest presentation passed."""
        out: dict[str, Any] = {"project_id": project_id, "revision": revision,
                               "run_id": run_id, "head_revision": None, "verified": False,
                               "presentation": "not_checked", "exercise_evidence": [],
                               "deliverable": False, "blocking": []}
        if self.ledger.is_deleted(project_id):
            out["blocking"] = ["subject_deleted"]
            return out
        view = self.checks_for_revision(project_id, revision)
        out["head_revision"] = view["head_revision"]
        blocking = []
        if not view["current"]:
            blocking.append("not_head")
        latest = next((i for i in view["items"] if i["check_id"] == "presentation-heading"),
                      None)
        out["presentation"] = latest["status"] if latest else "not_checked"
        out["verified"] = bool(view["current"] and out["presentation"] == "pass")
        if out["presentation"] != "pass":
            blocking.append("presentation_not_passed")
        # Lead decision: behavior AND safety of the associated run must be an explicit pass;
        # not_checked, fail and infrastructure_error all block (no evidence is not a pass).
        # Only run subjects count: an expected-fail negative control is never deliverable.
        if run_id is None:
            blocking.append("exercise_run_missing")
        else:
            runs = self.checks_for_run(run_id)
            for scope in ("behavior", "safety"):
                item = next((i for i in runs["items"] if i["scope"] == scope and i["current"]
                             and i["subject"]["kind"] == "run"), None)
                if item is not None:
                    out["exercise_evidence"].append(item)
                status = item["status"] if item else "not_checked"
                if status != "pass":
                    blocking.append(f"exercise_{scope}_{status}")
        out["blocking"] = blocking
        out["deliverable"] = not blocking
        return out

    def mark_deleted(self, project_id: str) -> dict[str, Any]:
        self.ledger.mark_deleted(project_id)
        return {"project_id": project_id, "deleted": True}

    def status(self) -> dict[str, Any]:
        w6 = self.config.workshop6
        problems = []
        if not (w6 / "node_modules" / "@microsoft" / "vally-cli").is_dir():
            problems.append("vally_not_installed")
        if SR.verify_locked_hashes(w6):
            problems.append("grader_hash_mismatch")
        if shutil.which(self.config.npm_bin) is None:
            problems.append("npm_missing")
        return {"service": "evaluator", "ready": not problems,
                "code": problems[0] if problems else "ready", "problems": problems}


def _read_html(path: Path) -> str:
    data = path.read_bytes()
    if len(data) > PC.MAX_HTML_BYTES:
        raise SR.CheckError("snapshot_too_large")
    return data.decode("utf-8", "replace")


def public(record: dict[str, Any]) -> dict[str, Any]:
    kind = record["subject_kind"]
    subject: dict[str, Any] = {"kind": kind}
    if kind == "revision":
        subject.update({k: record[k] for k in ("project_id", "revision", "starter_commit")})
    elif kind == "run":
        subject.update({k: record[k] for k in ("run_id", "attempt", "job_id", "draft_id",
                                               "artifact_hash", "mode")})
    control = record["expected"] == "fail"
    status = record["status"]
    if control and status == "fail":
        display = "fail (expected)"
    elif control and status == "pass":
        display = "pass (UNEXPECTED: release blocked)"
    else:
        display = status
    return {
        "evaluation_id": record["evaluation_id"], "check_id": record["check_id"],
        "scope": record["scope"], "subject": subject,
        "evidence_kind": {"revision": "revision", "run": "exercise"}.get(kind, "control"),
        "grader": {"id": record["grader_id"], "version": record["grader_version"],
                   "sha256": record["grader_sha256"]},
        "expected": record["expected"], "status": status, "reason_code": record["reason_code"],
        "display": display, "release_blocking": bool(control and status == "pass"),
        "created_at": record["created_at"], "finished_at": record["finished_at"],
    }


# ---- HTTP ------------------------------------------------------------------------------------

def _route(method: str, path: str) -> tuple[str, str | None] | None:
    if path == "/v1/status":
        return "status", None
    if path == "/v1/checks":
        return "checks", None
    if path == "/v1/eligibility":
        return "eligibility", None
    parts = path.split("/")
    if len(parts) == 4 and parts[1:3] == ["v1", "checks"] and EVL_RE.match(parts[3]):
        return "check", parts[3]
    if len(parts) == 5 and parts[1:3] == ["v1", "subjects"] and parts[4] == "deleted":
        return "deleted", parts[3]
    return None


class Handler(BaseHTTPRequestHandler):
    service: EvaluatorService
    server_version = "studio-evaluator"
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"evaluator {self.command} {self.path.split('?', 1)[0]} "
                         f"{args[1] if len(args) > 1 else ''}\n")

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/health" and method == "GET":
            self._send(200, {"ok": True})
            return
        if method not in ("GET", "POST"):
            self._send(405, {"error": "method_not_allowed"})
            return
        caller = self.service.identify(self.headers.get(SERVICE_TOKEN_HEADER, ""))
        if caller is None:
            self._send(401, {"error": "invalid_service_token"})
            return
        route = _route(method, parsed.path)
        if route is None:
            self._send(404, {"error": "not_found"})
            return
        name, arg = route
        if (method, name) not in CALLER_SCOPES[caller]:
            self._send(403, {"error": "forbidden"})
            return
        try:
            self._dispatch(method, name, arg, urllib.parse.parse_qs(parsed.query), caller)
        except Reject as exc:
            self._send(exc.status, {"error": exc.error})
        except UpstreamError as exc:
            self._send(503, {"error": exc.code})

    def _body(self) -> Any:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise Reject(413, "body_too_large")
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise Reject(400, "invalid_json") from None

    def _dispatch(self, method: str, name: str, arg: str | None,
                  query: dict[str, list[str]], caller: str) -> None:
        def q(key: str, rx: re.Pattern[str]) -> str | None:
            values = query.get(key)
            if values is None:
                return None
            if len(values) != 1 or not rx.match(values[0]):
                raise Reject(400, f"invalid_{key}")
            return values[0]

        if name == "status":
            self._send(200, self.service.status())
        elif name == "check":
            record = self.service.get(arg or "")
            self._send(200, record) if record else self._send(404, {"error": "unknown_check"})
        elif name == "checks" and method == "POST":
            key = self.headers.get("Idempotency-Key")
            if not key:
                raise Reject(400, "idempotency_key_required")
            status, payload = self.service.submit(caller, key, self._body())
            self._send(status, payload)
        elif name == "checks":
            project_id, revision = q("project_id", PROJECT_RE), q("revision", SHA_RE)
            run_id = q("run_id", RUN_RE)
            if project_id and revision and not run_id:
                self._send(200, self.service.checks_for_revision(project_id, revision))
            elif run_id and not (project_id or revision):
                self._send(200, self.service.checks_for_run(run_id))
            else:
                raise Reject(400, "invalid_query")
        elif name == "eligibility":
            project_id, revision = q("project_id", PROJECT_RE), q("revision", SHA_RE)
            if not (project_id and revision):
                raise Reject(400, "invalid_query")
            self._send(200, self.service.eligibility(project_id, revision,
                                                     q("run_id", RUN_RE)))
        elif name == "deleted":
            self._body()
            if not PROJECT_RE.match(arg or ""):
                self._send(404, {"error": "unknown_subject"})
                return
            self._send(200, self.service.mark_deleted(arg or ""))

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")


def make_server(service: EvaluatorService, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"service": service})
    return ThreadingHTTPServer((host, port), handler)


def main() -> int:
    config = EvaluatorConfig.from_env()
    service = EvaluatorService(config)
    service.startup()
    service.start_worker()
    server = make_server(service, config.host, config.port)
    sys.stderr.write(f"evaluator listening on {config.host}:{config.port}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
