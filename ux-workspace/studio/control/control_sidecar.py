"""AetherWorks Studio control sidecar: the browser-facing contract §1 behind WebUI's proxy.

The hermes-webui ``aetherworks-studio`` extension cannot add backend routes, so its data comes
from this small loopback service. WebUI's same-origin proxy forwards browser requests from
``/api/extensions/aetherworks-studio/sidecar/<path>`` to it (after login, consent, provenance
and CSRF checks) and adds the ``X-Hermes-Sidecar-Token`` header (``proxy_auth: token-v1``).

Routes (everything else is 404, or 405 for another method on a listed path). Upstreams and
tokens follow contracts §9: each upstream gets only its own inbound token for this caller
(``<callee>-secret/inbound-token-control``), read per request from its own configured file::

    GET  /health                                   data-free liveness probe (no token)
    GET  /v1/catalog, /v1/readiness                computed here (+ runner /v1/status)
    GET  /v1/runs?limit=N, POST /v1/runs           runner    (bound runs: head from projects)
    GET  /v1/runs/<run_id>                         runner
    POST /v1/runs/<run_id>/stop | /retry           runner
    POST /v1/exercises/<exercise_id>/reset         runner
    GET  /v1/starters, /v1/forge                   projects
    GET  /v1/projects, POST /v1/projects           projects
    GET  /v1/projects/<project_id>                 projects
    POST /v1/projects/<project_id>/revisions       projects
    GET  /v1/projects/<id>/revisions/<sha>/diff?against=parent|starter   projects (256 KiB)
    GET  /v1/projects/<id>/revisions/<sha>/preview projects
    POST /v1/projects/<id>/export | /delete-preview | /delete            projects
    POST /v1/checks, GET /v1/checks?project_id=&revision= | ?run_id=     evaluator
    GET  /v1/checks/<evaluation_id>                evaluator
    GET  /v1/eligibility?project_id=&revision=[&run_id=]                 evaluator (§15)

Upstream paths equal the browser paths. Proposals (C), live (C) and deliveries (D) are not
routed yet.

Rules this service enforces:

* Binds to 127.0.0.1 only. It is the only Studio sidecar that accepts a ``POST``, and only on
  the listed paths with ``Content-Type: application/json``, a valid ``Idempotency-Key`` and a
  body of at most 1 KiB (runner) or 16 KiB (projects, evaluator). Bodies are forwarded
  unchanged so the upstream's idempotency check still runs first; every upstream re-validates
  schemas strictly.
* Identifiers in paths and query parameters are matched exactly (``prj-``/``evl-``/``run-``
  ids, 40-hex revisions, ``against`` enum); a query is rebuilt from validated values.
* For a project-bound ``POST /v1/runs`` the sidecar asks the projects service for the copy's
  head and passes it to the runner as ``X-Studio-Project-Head`` (``unknown`` for no such
  project, omitted when the projects service is unavailable). A browser-supplied value is never
  forwarded; the runner holds no projects token.
* Every route except ``/health`` needs the token-v1 secret: 503 if the token file does not exist
  yet, 401 if the header is missing or wrong (constant-time compare). The file is re-read per
  request so WebUI can rotate it.
* Nothing from the browser reaches the runner except the exercise request body, the
  ``Idempotency-Key`` and a validated ``limit``. Client headers are not forwarded; the runner URL
  and the service token come from this process's configuration.
* Responses are capped at 64 KiB (diff 256 KiB). Upstream 401/403 and unexpected statuses become
  502 with a sanitized code; a missing upstream is 503 ``<name>_unavailable`` and the others
  stay usable. Catalog and readiness are pure reads: the PersonaDesk state is
  opened read-only and the runner is asked only for ``/v1/status``.

Run (from the repository root)::

    python ux-workspace/studio/control/control_sidecar.py

Configuration (environment): ``STUDIO_SIDECAR_PORT`` (8767), ``STUDIO_RUNNER_URL``
(``http://127.0.0.1:8780``), ``STUDIO_RUNNER_TOKEN_FILE`` (falls back to slice A's
``STUDIO_SERVICE_TOKEN_FILE``), ``STUDIO_PROJECTS_URL`` + ``STUDIO_PROJECTS_TOKEN_FILE``,
``STUDIO_EVALUATOR_URL`` + ``STUDIO_EVALUATOR_TOKEN_FILE`` (unset = that upstream is
unavailable), ``STUDIO_RELEASE_INVENTORY``, ``STUDIO_PERSONADESK_DB`` (read-only), plus the
WebUI token-file variables below.
"""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import os
import re
import sys
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import catalog
from registry import REGISTRY_PATH, default_inventory_path, load_registry

EXTENSION_ID = "aetherworks-studio"
TOKEN_HEADER = "X-Hermes-Sidecar-Token"
SERVICE_TOKEN_HEADER = "X-Studio-Service-Token"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
RUN_PATH_RE = re.compile(r"^/v1/runs/(run-[0-9a-f]{12})$")
PROJECT_ID_RE = re.compile(r"^prj-[0-9a-f]{12}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PROJECT_HEAD_HEADER = "X-Studio-Project-Head"
DEFAULT_PORT = 8767
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_WORKSHOP_STATE = REPO_ROOT / "workshops" / "040-personal-agent-multilora" / "artifacts" / "studio"
MAX_BODY_BYTES = 1024
MAX_AUTHORING_BODY_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
MAX_DIFF_RESPONSE_BYTES = 256 * 1024
# Project export (application/zip) is the one binary response; it stays below WebUI's 512 KiB
# sidecar-proxy cap. A larger copy is downloaded from Forgejo instead.
MAX_EXPORT_RESPONSE_BYTES = 480 * 1024
RUNNER_TIMEOUT = 9.0  # below WebUI's 10 s proxy timeout
ROUTES = {"/v1/catalog": ("GET",), "/v1/readiness": ("GET",), "/v1/runs": ("GET", "POST")}
RELAYED_STATUSES = (200, 201, 202, 400, 404, 409, 413, 415, 422, 502, 503)

_RUN = r"/v1/runs/run-[0-9a-f]{12}"
_PRJ = r"/v1/projects/prj-[0-9a-f]{12}"
_SHA = r"[0-9a-f]{40}"


@dataclass(frozen=True)
class Route:
    pattern: re.Pattern[str]
    methods: tuple[str, ...]
    upstream: str  # runner | projects | evaluator
    query: str = "none"  # none | runs | diff | checks
    response_cap: int = MAX_RESPONSE_BYTES
    binary_zip: bool = False  # relay an upstream application/zip 200 as bytes
    list_ok: bool = False  # a 200 body may be a bare JSON array (contracts §10 GET starters)


def _r(pattern: str, methods: tuple[str, ...], upstream: str, **kw: Any) -> Route:
    return Route(re.compile(pattern), methods, upstream, **kw)


# Browser path -> upstream (contracts §9 routing table, slice B). Upstream path = browser path.
UPSTREAM_ROUTES: tuple[Route, ...] = (
    _r(r"/v1/runs", ("GET", "POST"), "runner", query="runs"),
    _r(_RUN, ("GET",), "runner"),
    _r(_RUN + r"/(?:stop|retry)", ("POST",), "runner"),
    _r(r"/v1/exercises/[a-z0-9]+(?:-[a-z0-9]+)*/reset", ("POST",), "runner"),
    _r(r"/v1/starters", ("GET",), "projects", list_ok=True),
    _r(r"/v1/forge", ("GET",), "projects"),
    _r(r"/v1/projects", ("GET", "POST"), "projects"),
    _r(_PRJ, ("GET",), "projects"),
    _r(_PRJ + r"/revisions", ("POST",), "projects"),
    _r(_PRJ + r"/revisions/" + _SHA + r"/diff", ("GET",), "projects", query="diff",
       response_cap=MAX_DIFF_RESPONSE_BYTES),
    _r(_PRJ + r"/revisions/" + _SHA + r"/preview", ("GET",), "projects"),
    _r(_PRJ + r"/export", ("POST",), "projects", binary_zip=True,
       response_cap=MAX_EXPORT_RESPONSE_BYTES),
    _r(_PRJ + r"/(?:delete-preview|delete)", ("POST",), "projects"),
    _r(r"/v1/checks", ("GET", "POST"), "evaluator", query="checks"),
    _r(r"/v1/checks/evl-[0-9a-f]{12}", ("GET",), "evaluator"),
    _r(r"/v1/eligibility", ("GET",), "evaluator", query="eligibility"),
)


def match_route(path: str) -> Route | None:
    if "/." in path or "//" in path:
        return None
    return next((r for r in UPSTREAM_ROUTES if r.pattern.fullmatch(path)), None)


def resolve_token_file(env: dict[str, str] | None = None, ext_id: str = EXTENSION_ID) -> Path:
    """Same lookup order as hermes-webui ``docs/EXTENSIONS.md`` (sidecar proxy auth)."""
    env = dict(os.environ) if env is None else env
    if env.get("HERMES_EXT_SIDECAR_TOKEN_FILE"):
        return Path(env["HERMES_EXT_SIDECAR_TOKEN_FILE"]).expanduser()
    name = Path("sidecar-auth") / f"{ext_id}.token"
    if env.get("HERMES_WEBUI_STATE_DIR"):
        return Path(env["HERMES_WEBUI_STATE_DIR"]).expanduser() / name
    if env.get("HERMES_HOME"):
        return Path(env["HERMES_HOME"]).expanduser() / "webui" / name
    if os.name == "nt" and env.get("LOCALAPPDATA"):
        return Path(env["LOCALAPPDATA"]) / "hermes" / "webui" / name
    return Path.home() / ".hermes" / "webui" / name


@dataclass(frozen=True)
class SidecarConfig:
    token_file: Path
    runner_url: str
    service_token_file: Path
    repo_root: Path = REPO_ROOT
    inventory_path: Path | None = None
    personadesk_db: Path | None = None
    registry_path: Path = REGISTRY_PATH
    projects_url: str | None = None
    projects_token_file: Path | None = None
    evaluator_url: str | None = None
    evaluator_token_file: Path | None = None

    def __post_init__(self) -> None:
        for name, value in (("runner_url", self.runner_url), ("projects_url", self.projects_url),
                            ("evaluator_url", self.evaluator_url)):
            if value is None and name != "runner_url":
                continue
            url = urlsplit(value or "")
            if url.scheme != "http" or not url.hostname or url.path not in ("", "/") \
                    or url.query or url.username:
                raise ValueError(f"{name} must be http://host:port")

    def upstream(self, name: str) -> tuple[str | None, Path | None]:
        """(base URL, this caller's token file for that callee); never another callee's."""
        return {
            "runner": (self.runner_url, self.service_token_file),
            "projects": (self.projects_url, self.projects_token_file),
            "evaluator": (self.evaluator_url, self.evaluator_token_file),
        }[name]


class UpstreamError(Exception):
    """A request that ends with a sanitized error (upstream failure or a rejected query)."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status, self.error = status, error


RunnerError = UpstreamError  # slice-A name


class UpstreamClient:
    """One internal upstream, called with that upstream's own inbound token for this caller."""

    def __init__(self, name: str, base_url: str | None, token_file: Path | None) -> None:
        self.name, self.token_file = name, token_file
        url = urlsplit(base_url or "")
        self.host = url.hostname
        self.port = url.port or 80

    def _service_token(self) -> str:
        if not self.host or self.token_file is None:
            raise UpstreamError(503, f"{self.name}_unavailable")
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise UpstreamError(503, f"{self.name}_unavailable") from None
        if not TOKEN_RE.match(token):
            raise UpstreamError(503, f"{self.name}_unavailable")
        return token

    def call_raw(self, method: str, path: str, body: bytes | None = None,
                 headers: dict[str, str] | None = None,
                 cap: int = MAX_RESPONSE_BYTES) -> tuple[int, str, bytes]:
        """``(status, media type, body)``; auth failures and oversize bodies raise."""
        send = {SERVICE_TOKEN_HEADER: self._service_token(), **(headers or {})}
        conn = http.client.HTTPConnection(self.host, self.port, timeout=RUNNER_TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=send)
            resp = conn.getresponse()
            raw = resp.read(cap + 1)
            status = resp.status
            ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        except (OSError, http.client.HTTPException):
            raise UpstreamError(503, f"{self.name}_unavailable") from None
        finally:
            conn.close()
        if len(raw) > cap:
            raise UpstreamError(502, f"{self.name}_response_too_large")
        if status in (401, 403):
            raise UpstreamError(502, f"{self.name}_auth_failed")
        return status, ctype, raw

    def call(self, method: str, path: str, body: bytes | None = None,
             headers: dict[str, str] | None = None,
             cap: int = MAX_RESPONSE_BYTES, list_ok: bool = False) -> tuple[int, Any]:
        status, _ctype, raw = self.call_raw(method, path, body=body, headers=headers, cap=cap)
        return status, self.parse(raw, list_ok=list_ok and status == 200)

    def parse(self, raw: bytes, *, list_ok: bool = False) -> Any:
        """A JSON object; a JSON array of objects only where the route allows one."""
        try:
            payload = json.loads(raw)
        except ValueError:
            raise UpstreamError(502, f"{self.name}_bad_response") from None
        if list_ok and isinstance(payload, list) and all(isinstance(i, dict) for i in payload):
            return payload
        if not isinstance(payload, dict):
            raise UpstreamError(502, f"{self.name}_bad_response")
        return payload


class RunnerClient(UpstreamClient):
    def __init__(self, config: SidecarConfig) -> None:
        super().__init__("runner", config.runner_url, config.service_token_file)
        self.config = config

    def probe(self) -> dict[str, Any]:
        """Readiness view of the runner; never raises."""
        try:
            status, payload = self.call("GET", "/v1/status")
        except RunnerError as exc:
            return {"reachable": exc.error != "runner_unavailable", "ready": False,
                    "code": exc.error}
        if status != 200:
            return {"reachable": True, "ready": False, "code": "runner_unavailable"}
        return {"reachable": True, "ready": payload.get("ready") is True,
                "code": str(payload.get("code") or "runner_unavailable"),
                "busy": bool(payload.get("busy"))}


class ControlHandler(BaseHTTPRequestHandler):
    server_version = "AetherWorksStudioSidecar/1"
    config: SidecarConfig  # set by make_server

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("STUDIO_SIDECAR_VERBOSE"):
            super().log_message(fmt, *args)

    def _send(self, status: int, payload: dict[str, Any] | list[dict[str, Any]],
              extra: dict[str, str] | None = None, cap: int = MAX_RESPONSE_BYTES) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(body) > cap:
            status, body = 502, b'{"error": "response_too_large"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        try:
            expected = self.config.token_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            self._send(HTTPStatus.SERVICE_UNAVAILABLE,
                       {"error": "sidecar token not provisioned; enable proxy consent in WebUI"})
            return False
        supplied = self.headers.get(TOKEN_HEADER, "")
        if not TOKEN_RE.match(expected) or not hmac.compare_digest(
            supplied.encode("utf-8"), expected.encode("utf-8")
        ):
            self._send(HTTPStatus.UNAUTHORIZED, {"error": "missing or invalid sidecar token"})
            return False
        return True

    def _dispatch(self, method: str) -> None:
        url = urlsplit(self.path)
        if url.path == "/health":
            if method != "GET":
                self._send(405, {"error": "method_not_allowed"}, {"Allow": "GET"})
                return
            # WebUI's Settings -> Extensions monitor probes /health straight from the browser
            # (cross-origin). Only this data-free route allows that.
            self._send(HTTPStatus.OK, {"ok": True, "extension": EXTENSION_ID},
                       {"Access-Control-Allow-Origin": "*"})
            return
        if not self._authorised():
            return
        local = ROUTES.get(url.path) if url.path in ("/v1/catalog", "/v1/readiness") else None
        route = None if local else match_route(url.path)
        allowed = local or (route.methods if route else None)
        if allowed is None:
            self._send(404, {"error": "unknown route"})
            return
        if method not in allowed:
            self._send(405, {"error": "method_not_allowed"}, {"Allow": ", ".join(allowed)})
            return
        try:
            if local:
                self._local(url.path)
                return
            assert route is not None
            client = self._client(route.upstream)
            if method == "GET":
                path = url.path + self._query(route, url.query)
                self._relay(client.name, *client.call("GET", path, cap=route.response_cap,
                                                      list_ok=route.list_ok),
                            cap=route.response_cap)
            else:
                self._post(client, url.path, route)
        except UpstreamError as exc:
            payload = {"error": exc.error}
            if exc.error.endswith("_unavailable"):
                name = exc.error.removesuffix("_unavailable")
                payload["reason"] = (f"The Studio {name} service is not reachable; start it and"
                                     " retry.")
            self._send(exc.status, payload)

    def _client(self, name: str) -> UpstreamClient:
        if name == "runner":
            return RunnerClient(self.config)
        return UpstreamClient(name, *self.config.upstream(name))

    def _local(self, path: str) -> None:
        client = RunnerClient(self.config)
        reg = self._registry()
        readiness = catalog.build_readiness(reg, self.config.personadesk_db, client.probe(),
                                            catalog.probe_upstreams(self.config))
        if path == "/v1/catalog":
            self._send(200, catalog.build_catalog(self.config.repo_root, reg, readiness))
        else:
            self._send(200, readiness)

    def _registry(self):
        return load_registry(self.config.registry_path,
                             self.config.inventory_path or default_inventory_path())

    @staticmethod
    def _params(query: str) -> dict[str, list[str]]:
        try:
            params = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query))
        except ValueError:
            raise UpstreamError(400, "invalid_query") from None
        if any(len(v) != 1 for v in params.values()):
            raise UpstreamError(400, "invalid_query")
        return params

    def _query(self, route: Route, query: str) -> str:
        """Validate the query for ``route`` and rebuild it from the validated values."""
        if route.query == "runs":
            return self._list_path(query).removeprefix("/v1/runs")
        params = self._params(query)
        if route.query == "diff":
            if set(params) != {"against"} or params["against"][0] not in ("parent", "starter"):
                raise UpstreamError(400, "invalid_query")
            return "?" + urlencode({"against": params["against"][0]})
        if route.query == "checks":
            keys = set(params)
            one = {k: v[0] for k, v in params.items()}
            if keys == {"run_id"} and RUN_PATH_RE.match("/v1/runs/" + one["run_id"]):
                return "?" + urlencode({"run_id": one["run_id"]})
            if keys == {"project_id", "revision"} and PROJECT_ID_RE.match(one["project_id"]) \
                    and SHA_RE.match(one["revision"]):
                return "?" + urlencode({"project_id": one["project_id"],
                                        "revision": one["revision"]})
            raise UpstreamError(400, "invalid_query")
        if route.query == "eligibility":  # §15: ?project_id=&revision=[&run_id=]
            one = {k: v[0] for k, v in params.items()}
            if set(one) - {"run_id"} != {"project_id", "revision"} \
                    or not PROJECT_ID_RE.match(one["project_id"]) \
                    or not SHA_RE.match(one["revision"]) \
                    or ("run_id" in one and not RUN_PATH_RE.match("/v1/runs/" + one["run_id"])):
                raise UpstreamError(400, "invalid_query")
            ordered = {k: one[k] for k in ("project_id", "revision", "run_id") if k in one}
            return "?" + urlencode(ordered)
        if params:
            raise UpstreamError(400, "invalid_query")
        return ""

    @staticmethod
    def _list_path(query: str) -> str:
        try:
            params = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query))
        except ValueError:
            raise UpstreamError(400, "invalid_query") from None
        if set(params) - {"limit"} or any(len(v) != 1 for v in params.values()):
            raise UpstreamError(400, "invalid_query")
        if not params:
            return "/v1/runs"
        raw = params["limit"][0]
        if not raw.isdigit() or not 1 <= int(raw) <= 50:
            raise UpstreamError(400, "invalid_limit")
        return "/v1/runs?" + urlencode({"limit": int(raw)})

    def _post(self, client: UpstreamClient, path: str, route: Route) -> None:
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            self._send(415, {"error": "unsupported_media_type"})
            return
        key = self.headers.get("Idempotency-Key", "")
        if not IDEMPOTENCY_KEY_RE.match(key) or not key.isascii():
            self.close_connection = True
            self._send(400, {"error": "invalid_idempotency_key"})
            return
        raw_len = self.headers.get("Content-Length")
        if self.headers.get("Transfer-Encoding") or raw_len is None or not raw_len.isdigit():
            self.close_connection = True
            self._send(411, {"error": "length_required"})
            return
        limit = MAX_BODY_BYTES if route.upstream == "runner" else MAX_AUTHORING_BODY_BYTES
        if int(raw_len) > limit:
            self.close_connection = True
            self._send(413, {"error": "body_too_large"})
            return
        body = self.rfile.read(int(raw_len))
        headers = {"Content-Type": "application/json", "Idempotency-Key": key}
        if path == "/v1/runs":
            head = self._project_head(body)
            if head is not None:
                headers[PROJECT_HEAD_HEADER] = head
        if route.binary_zip:
            status, ctype, raw = client.call_raw("POST", path, body=body, headers=headers,
                                                 cap=route.response_cap)
            if status == 200 and ctype == "application/zip":
                self._send_zip(raw, path.rsplit("/", 2)[-2] + ".zip")
                return
            self._relay(client.name, status, client.parse(raw))
            return
        self._relay(client.name, *client.call("POST", path, body=body, headers=headers))

    def _send_zip(self, data: bytes, filename: str) -> None:
        # ``filename`` comes from the matched route (``prj-<12 hex>``), never from upstream.
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _project_head(self, body: bytes) -> str | None:
        """Head of the copy a run is bound to (contracts §13), or None if not known."""
        try:
            parsed = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return None
        project_id = parsed.get("project_id") if isinstance(parsed, dict) else None
        if not isinstance(project_id, str) or not PROJECT_ID_RE.match(project_id):
            return None
        try:
            status, payload = self._client("projects").call("GET", f"/v1/projects/{project_id}")
        except UpstreamError:
            return None
        if status == 404:
            return "unknown"
        head = payload.get("head_revision") if status == 200 else None
        return head if isinstance(head, str) and SHA_RE.match(head) else None

    def _relay(self, name: str, status: int, payload: dict[str, Any] | list[dict[str, Any]],
               cap: int = MAX_RESPONSE_BYTES) -> None:
        if status not in RELAYED_STATUSES:
            status, payload = 502, {"error": f"{name}_error"}
        self._send(status, payload, cap=cap)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:
        self._dispatch("OPTIONS")


def make_server(config: SidecarConfig, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    handler = type("BoundControlHandler", (ControlHandler,), {"config": config})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def config_from_env(env: dict[str, str] | None = None) -> SidecarConfig:
    env = dict(os.environ) if env is None else env

    def path(name: str, default: Path) -> Path:
        return Path(env[name]).expanduser() if env.get(name) else default

    def optional(name: str) -> Path | None:
        return Path(env[name]).expanduser() if env.get(name) else None

    return SidecarConfig(
        token_file=resolve_token_file(env),
        runner_url=env.get("STUDIO_RUNNER_URL", "http://127.0.0.1:8780"),
        service_token_file=optional("STUDIO_RUNNER_TOKEN_FILE") or path(
            "STUDIO_SERVICE_TOKEN_FILE", DEFAULT_WORKSHOP_STATE / "service-token"),
        projects_url=env.get("STUDIO_PROJECTS_URL") or None,
        projects_token_file=optional("STUDIO_PROJECTS_TOKEN_FILE"),
        evaluator_url=env.get("STUDIO_EVALUATOR_URL") or None,
        evaluator_token_file=optional("STUDIO_EVALUATOR_TOKEN_FILE"),
        inventory_path=default_inventory_path(env),
        personadesk_db=path("STUDIO_PERSONADESK_DB",
                            DEFAULT_WORKSHOP_STATE / "state" / "pd-priya.db"),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AetherWorks Studio control sidecar")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("STUDIO_SIDECAR_PORT", DEFAULT_PORT)))
    args = parser.parse_args(argv)
    config = config_from_env()
    server = make_server(config, args.port)
    print(f"AetherWorks Studio sidecar on http://127.0.0.1:{args.port}"
          f" (token file: {config.token_file})", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
