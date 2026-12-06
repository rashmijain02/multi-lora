"""Projects HTTP service (contracts §9, §10, §11, §14; internal port 8781 on studio-internal).

Every route except ``/health`` needs ``X-Studio-Service-Token``. This service is a *callee*: it
generates one inbound token per caller at first start into its own secret volume
(``projects-secret/<caller>/inbound-token-<caller>``, see ``control/service_auth.py``) and allows
each caller only its scope (403 ``out_of_scope`` otherwise)::

    control    everything below
    evaluator  GET /v1/projects/<id>/revisions/<sha>, GET /v1/starters/<id>
    connector  GET /v1/projects/<id>

Routes::

    GET  /v1/status
    GET  /v1/starters                              [{starter_id, title, starter_commit, files, forge_url}]
    GET  /v1/starters/<starter_id>                 + starter_head, heading_id, snapshot
    GET  /v1/forge                                 {web_url, learner_user, repos[]}
    GET  /v1/projects                              {projects: [...]}
    POST /v1/projects                              create a learner copy (201)
    GET  /v1/projects/<id>                         detail + revisions + working state
    POST /v1/projects/<id>/revisions               save revision (201 | 200 unchanged | 409 | 422)
    GET  /v1/projects/<id>/revisions/<sha>         snapshot metadata
    GET  /v1/projects/<id>/revisions/<sha>/diff?against=parent|starter
    GET  /v1/projects/<id>/revisions/<sha>/preview
    POST /v1/projects/<id>/export                  application/zip (git bundle + briefs.json)
    POST /v1/projects/<id>/delete-preview          confirm token (single use, 10 min)
    POST /v1/projects/<id>/delete                  {confirm_token}

All writes are POST with ``Content-Type: application/json``, a valid ``Idempotency-Key``
(key check first: same key + same body -> the stored response; different body -> 409
``idempotency_conflict``) and a strict body (unknown fields -> 400). Only successful responses
are stored, so a corrected retry may reuse its key. Export responses are regenerated on replay.

Configuration (environment; container defaults)::

    STUDIO_PROJECTS_HOST / STUDIO_PROJECTS_PORT   0.0.0.0 / 8781
    STUDIO_PROJECTS_DB            /var/lib/studio/project-state/projects.sqlite3
    STUDIO_PROJECT_GIT            /var/lib/studio/project-git
    STUDIO_LEARNER_PROJECTS       /var/lib/studio/learner-projects
    STUDIO_REVISION_SNAPSHOTS     /var/lib/studio/revision-snapshots
    STUDIO_PROJECTS_SECRET_DIR    /run/studio/projects-secret   (own inbound tokens)
    STUDIO_FORGE_URL              http://forgejo:3000
    STUDIO_FORGE_SECRET_DIR       /run/studio/forge-secret      (projects-token, service-user,
                                                                learner-user; read-only)
    STUDIO_FORGE_WEB_URL          http://127.0.0.1:8788
    STUDIO_PREVIEW_ORIGIN         http://127.0.0.1:8790
    STUDIO_EVALUATOR_URL          http://evaluator:8782 (optional)
    STUDIO_EVALUATOR_TOKEN_FILE   /run/studio/evaluator-secret/inbound-token-projects (optional)
    STUDIO_WORKTREE_OWNER         1000:1000 (UID:GID of the IDE user; empty = do not chown)
    STUDIO_STARTER_DIR            ux-workspace/studio/starters/review-panel (from this file)

Run (from the repository root): ``python ux-workspace/studio/projects/project_service.py``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent / "control"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import project_ledger as PL
import service_auth as SA
from forge_client import ForgeClient, ForgeConfig, ForgeError, ForgeUnavailable
from gitops import GitError

from projects import (
    STARTERS_DIR,
    EvaluatorNotifier,
    ProjectsConfig,
    ProjectsService,
    Reject,
)

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
MAX_BODY_BYTES = 32 * 1024
CALLEE = "projects"
_PRJ = r"(prj-[0-9a-f]{12})"
_SHA = r"([0-9a-f]{40})"
ROUTES: tuple[tuple[str, re.Pattern[str], str], ...] = tuple(
    (method, re.compile(pattern), name) for method, pattern, name in (
        ("GET", r"/v1/status", "status"),
        ("GET", r"/v1/starters", "starters"),
        ("GET", r"/v1/starters/([a-z0-9]+(?:-[a-z0-9]+)*)", "starter"),
        ("GET", r"/v1/forge", "forge"),
        ("GET", r"/v1/projects", "projects"),
        ("POST", r"/v1/projects", "create"),
        ("GET", rf"/v1/projects/{_PRJ}", "project"),
        ("POST", rf"/v1/projects/{_PRJ}/revisions", "save"),
        ("GET", rf"/v1/projects/{_PRJ}/revisions/{_SHA}", "revision"),
        ("GET", rf"/v1/projects/{_PRJ}/revisions/{_SHA}/diff", "diff"),
        ("GET", rf"/v1/projects/{_PRJ}/revisions/{_SHA}/preview", "preview"),
        ("POST", rf"/v1/projects/{_PRJ}/export", "export"),
        ("POST", rf"/v1/projects/{_PRJ}/delete-preview", "delete_preview"),
        ("POST", rf"/v1/projects/{_PRJ}/delete", "delete"),
    ))


@dataclass(frozen=True)
class ServiceConfig:
    projects: ProjectsConfig
    forge: ForgeConfig
    secret_dir: Path
    host: str = "0.0.0.0"
    port: int = 8781
    evaluator_url: str | None = None
    evaluator_token_file: Path | None = None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> ServiceConfig:
        env = dict(os.environ) if env is None else env

        def path(name: str, default: str) -> Path:
            return Path(env.get(name) or default)

        forge_secret = path("STUDIO_FORGE_SECRET_DIR", "/run/studio/forge-secret")

        def secret_text(name: str, default: str) -> str:
            try:
                return (forge_secret / name).read_text(encoding="utf-8").strip() or default
            except OSError:
                return default

        owner_raw = env.get("STUDIO_WORKTREE_OWNER", "1000:1000")
        owner = None
        if owner_raw:
            uid, _, gid = owner_raw.partition(":")
            owner = (int(uid), int(gid or uid))
        projects = ProjectsConfig(
            state_db=path("STUDIO_PROJECTS_DB", "/var/lib/studio/project-state/projects.sqlite3"),
            git_root=path("STUDIO_PROJECT_GIT", "/var/lib/studio/project-git"),
            worktree_root=path("STUDIO_LEARNER_PROJECTS", "/var/lib/studio/learner-projects"),
            snapshot_root=path("STUDIO_REVISION_SNAPSHOTS", "/var/lib/studio/revision-snapshots"),
            starter_dir=path("STUDIO_STARTER_DIR", str(STARTERS_DIR / "review-panel")),
            learner_user=secret_text("learner-user", "learner"),
            preview_origin=env.get("STUDIO_PREVIEW_ORIGIN", "http://127.0.0.1:8790"),
            worktree_owner=owner,
        )
        forge = ForgeConfig(
            base_url=env.get("STUDIO_FORGE_URL", "http://forgejo:3000"),
            token_file=forge_secret / "projects-token",
            service_user=secret_text("service-user", "studio-projects"),
            web_url=env.get("STUDIO_FORGE_WEB_URL", "http://127.0.0.1:8788"),
        )
        token_file = env.get("STUDIO_EVALUATOR_TOKEN_FILE")
        return cls(
            projects=projects, forge=forge,
            secret_dir=path("STUDIO_PROJECTS_SECRET_DIR", "/run/studio/projects-secret"),
            host=env.get("STUDIO_PROJECTS_HOST", "0.0.0.0"),
            port=int(env.get("STUDIO_PROJECTS_PORT", "8781")),
            evaluator_url=env.get("STUDIO_EVALUATOR_URL") or None,
            evaluator_token_file=Path(token_file) if token_file else None,
        )


def build_service(config: ServiceConfig) -> tuple[ProjectsService, SA.InboundTokens]:
    tokens = SA.InboundTokens(CALLEE, SA.token_files(CALLEE, config.secret_dir))
    tokens.ensure()
    service = ProjectsService(
        config=config.projects, forge=ForgeClient(config.forge),
        notifier=EvaluatorNotifier(config.evaluator_url, config.evaluator_token_file))
    service.startup()
    return service, tokens


def _log(message: str) -> None:
    if os.environ.get("STUDIO_PROJECTS_QUIET") != "1":
        print(f"[studio-projects] {message}", file=sys.stderr, flush=True)


class ProjectsHandler(BaseHTTPRequestHandler):
    server_version = "StudioProjects/1"
    service: ProjectsService
    tokens: SA.InboundTokens

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("STUDIO_PROJECTS_VERBOSE"):
            super().log_message(fmt, *args)

    def _send_bytes(self, status: int, body: bytes, ctype: str,
                    extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send(self, status: int, payload: Any, extra: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", extra)

    def _route(self, method: str) -> None:
        url = urlsplit(self.path)
        if url.path == "/health":
            if method != "GET":
                self._send(405, {"error": "method_not_allowed"}, {"Allow": "GET"})
            else:
                self._send(200, {"ok": True})
            return
        caller = self.tokens.identify(self.headers.get(SA.SERVICE_TOKEN_HEADER, ""))
        if caller is None:
            self._send(401, {"error": "invalid_service_token"})
            return
        matches = [(m, rx.fullmatch(url.path), name) for m, rx, name in ROUTES]
        matches = [(m, match, name) for m, match, name in matches if match]
        if not matches:
            self._send(404, {"error": "unknown_route"})
            return
        chosen = next(((m, match, name) for m, match, name in matches if m == method), None)
        if chosen is None:
            allowed = ", ".join(sorted({m for m, _, _ in matches}))
            self._send(405, {"error": "method_not_allowed"}, {"Allow": allowed})
            return
        if not self.tokens.allowed(caller, method, url.path):
            self._send(403, {"error": "out_of_scope"})
            return
        _, match, name = chosen
        try:
            if method == "POST":
                self._post(name, url.path, match.groups())
            else:
                self._get(name, match.groups(), url.query)
        except Reject as rej:
            self._send(rej.status, rej.payload)
        except ForgeUnavailable:
            self._send(503, {"error": "forge_unavailable"})
        except ForgeError:
            self._send(502, {"error": "forge_error"})
        except GitError as exc:
            _log(f"git {exc.action} failed ({exc.returncode})")
            self._send(502, {"error": "git_error"})
        except Exception as exc:  # noqa: BLE001
            _log(f"request error ({type(exc).__name__})")
            self._send(500, {"error": "projects_error"})

    def _get(self, name: str, args: tuple[str, ...], query: str) -> None:
        svc = self.service
        params = _query(query, {"against"} if name == "diff" else set())
        if name == "status":
            self._send(200, svc.status())
        elif name == "starters":
            self._send(200, svc.list_starters())
        elif name == "starter":
            self._send(200, svc.starter_detail(args[0]))
        elif name == "forge":
            self._send(200, svc.forge_info())
        elif name == "projects":
            self._send(200, svc.list_projects())
        elif name == "project":
            self._send(200, svc.get_project(args[0]))
        elif name == "revision":
            self._send(200, svc.revision_meta(*args))
        elif name == "diff":
            self._send(200, svc.diff(args[0], args[1], params.get("against", "parent")))
        elif name == "preview":
            self._send(200, svc.preview(*args))

    def _post(self, name: str, path: str, args: tuple[str, ...]) -> None:
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise Reject(415, "unsupported_media_type")
        key = self.headers.get("Idempotency-Key", "")
        if not IDEMPOTENCY_KEY_RE.match(key) or not key.isascii():
            raise Reject(400, "invalid_idempotency_key")
        raw = _read_body(self)
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError):
            body = None
            req_hash = PL.request_hash(path, {"raw": raw.hex()})
        else:
            req_hash = PL.request_hash(path, body)
        db = self.service.db
        stored = db.stored(key)
        if stored is not None:  # key check first
            if stored["request_hash"] != req_hash:
                raise Reject(409, "idempotency_conflict")
            if stored["response_json"] is not None:
                self._send(stored["status"], json.loads(stored["response_json"]))
                return
        if body is None:
            raise Reject(400, "invalid_json")
        svc = self.service
        if name == "export":
            data = svc.export(args[0], body)
            db.store(key, req_hash, 200, None)
            self._send_bytes(200, data, "application/zip", {
                "Content-Disposition": f'attachment; filename="{args[0]}.zip"'})
            return
        if name == "create":
            status, payload = svc.create_project(body)
        elif name == "save":
            status, payload = svc.save_revision(args[0], body)
        elif name == "delete_preview":
            status, payload = svc.delete_preview(args[0], body)
        else:
            status, payload = svc.delete(args[0], body)
        if 200 <= status < 300:
            db.store(key, req_hash, status, payload)
        self._send(status, payload)

    def do_GET(self) -> None:
        self._route("GET")

    def do_HEAD(self) -> None:
        self._route("HEAD")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    def do_PATCH(self) -> None:
        self._route("PATCH")

    def do_DELETE(self) -> None:
        self._route("DELETE")


def _query(query: str, allowed: set[str]) -> dict[str, str]:
    try:
        params = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query))
    except ValueError:
        raise Reject(400, "invalid_query") from None
    if set(params) - allowed or any(len(v) != 1 for v in params.values()):
        raise Reject(400, "invalid_query")
    return {k: v[0] for k, v in params.items()}


def _read_body(handler: BaseHTTPRequestHandler) -> bytes:
    raw = handler.headers.get("Content-Length")
    if handler.headers.get("Transfer-Encoding") or raw is None or not raw.isdigit():
        handler.close_connection = True
        raise Reject(411, "length_required")
    if int(raw) > MAX_BODY_BYTES:
        handler.close_connection = True
        raise Reject(413, "body_too_large")
    return handler.rfile.read(int(raw))


def make_server(service: ProjectsService, tokens: SA.InboundTokens, host: str,
                port: int) -> ThreadingHTTPServer:
    handler = type("BoundProjectsHandler", (ProjectsHandler,),
                   {"service": service, "tokens": tokens})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main() -> int:
    config = ServiceConfig.from_env()
    service, tokens = build_service(config)
    server = make_server(service, tokens, config.host, config.port)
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
