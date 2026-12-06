"""AetherWorks Studio control sidecar: the browser-facing contract §1 behind WebUI's proxy.

The hermes-webui ``aetherworks-studio`` extension cannot add backend routes, so its data comes
from this small loopback service. WebUI's same-origin proxy forwards browser requests from
``/api/extensions/aetherworks-studio/sidecar/<path>`` to it (after login, consent, provenance
and CSRF checks) and adds the ``X-Hermes-Sidecar-Token`` header (``proxy_auth: token-v1``).

Routes (everything else is 404, or 405 for another method on a listed path)::

    GET  /health            data-free liveness probe (no token)
    GET  /v1/catalog        Hub manifests ⨝ curated registry ⨝ readiness   (computed here)
    GET  /v1/readiness      release_id + per-area readiness                (computed here)
    POST /v1/runs           forwarded to the runner with the service token
    GET  /v1/runs?limit=N   forwarded
    GET  /v1/runs/<run_id>  forwarded

Rules this service enforces:

* Binds to 127.0.0.1 only. It is the only Studio sidecar that accepts a ``POST``, and only on
  ``/v1/runs`` with ``Content-Type: application/json``, a valid ``Idempotency-Key`` and a body
  of at most 1 KiB. The runner re-validates everything.
* Every route except ``/health`` needs the token-v1 secret: 503 if the token file does not exist
  yet, 401 if the header is missing or wrong (constant-time compare). The file is re-read per
  request so WebUI can rotate it.
* Nothing from the browser reaches the runner except the exercise request body, the
  ``Idempotency-Key`` and a validated ``limit``. Client headers are not forwarded; the runner URL
  and the service token come from this process's configuration.
* Responses are capped at 64 KiB. Catalog and readiness are pure reads: the PersonaDesk state is
  opened read-only and the runner is asked only for ``/v1/status``.

Run (from the repository root)::

    python ux-workspace/studio/control/control_sidecar.py

Configuration (environment): ``STUDIO_SIDECAR_PORT`` (8767), ``STUDIO_RUNNER_URL``
(``http://127.0.0.1:8780``), ``STUDIO_SERVICE_TOKEN_FILE``, ``STUDIO_RELEASE_INVENTORY``,
``STUDIO_PERSONADESK_DB`` (read-only), plus the WebUI token-file variables below.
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
DEFAULT_PORT = 8767
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_WORKSHOP_STATE = REPO_ROOT / "workshops" / "personal-agent-multilora" / "artifacts" / "studio"
MAX_BODY_BYTES = 1024
MAX_RESPONSE_BYTES = 64 * 1024
RUNNER_TIMEOUT = 9.0  # below WebUI's 10 s proxy timeout
ROUTES = {"/v1/catalog": ("GET",), "/v1/readiness": ("GET",), "/v1/runs": ("GET", "POST")}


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

    def __post_init__(self) -> None:
        url = urlsplit(self.runner_url)
        if url.scheme != "http" or not url.hostname or url.path not in ("", "/") \
                or url.query or url.username:
            raise ValueError("runner_url must be http://host:port")


class RunnerError(Exception):
    """A request that ends with a sanitized error (runner failure or a rejected query)."""

    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status, self.error = status, error


class RunnerClient:
    def __init__(self, config: SidecarConfig) -> None:
        self.config = config
        url = urlsplit(config.runner_url)
        self.host, self.port = url.hostname, url.port or 80

    def _service_token(self) -> str:
        try:
            token = self.config.service_token_file.read_text(encoding="utf-8").strip()
        except OSError:
            raise RunnerError(503, "runner_unavailable") from None
        if not TOKEN_RE.match(token):
            raise RunnerError(503, "runner_unavailable")
        return token

    def call(self, method: str, path: str, body: bytes | None = None,
             headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        send = {SERVICE_TOKEN_HEADER: self._service_token(), **(headers or {})}
        conn = http.client.HTTPConnection(self.host, self.port, timeout=RUNNER_TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=send)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            status = resp.status
        except (OSError, http.client.HTTPException):
            raise RunnerError(503, "runner_unavailable") from None
        finally:
            conn.close()
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RunnerError(502, "runner_response_too_large")
        if status == 401:
            raise RunnerError(502, "runner_auth_failed")
        try:
            payload = json.loads(raw)
        except ValueError:
            raise RunnerError(502, "runner_bad_response") from None
        if not isinstance(payload, dict):
            raise RunnerError(502, "runner_bad_response")
        return status, payload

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

    def _send(self, status: int, payload: dict[str, Any],
              extra: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(body) > MAX_RESPONSE_BYTES:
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
        run_match = RUN_PATH_RE.match(url.path)
        allowed = ROUTES.get(url.path) or (("GET",) if run_match else None)
        if allowed is None:
            self._send(404, {"error": "unknown route"})
            return
        if method not in allowed:
            self._send(405, {"error": "method_not_allowed"}, {"Allow": ", ".join(allowed)})
            return
        client = RunnerClient(self.config)
        try:
            if url.path == "/v1/catalog":
                reg = self._registry()
                readiness = catalog.build_readiness(reg, self.config.personadesk_db,
                                                    client.probe())
                self._send(200, catalog.build_catalog(self.config.repo_root, reg, readiness))
            elif url.path == "/v1/readiness":
                reg = self._registry()
                self._send(200, catalog.build_readiness(reg, self.config.personadesk_db,
                                                        client.probe()))
            elif run_match:
                self._relay(*client.call("GET", f"/v1/runs/{run_match.group(1)}"))
            elif method == "GET":
                self._relay(*client.call("GET", self._list_path(url.query)))
            else:
                self._post(client)
        except RunnerError as exc:
            payload = {"error": exc.error}
            if exc.error == "runner_unavailable":
                payload["reason"] = "The Studio runner is not reachable; start it and retry."
            self._send(exc.status, payload)

    def _registry(self):
        return load_registry(self.config.registry_path,
                             self.config.inventory_path or default_inventory_path())

    @staticmethod
    def _list_path(query: str) -> str:
        try:
            params = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query))
        except ValueError:
            raise RunnerError(400, "invalid_query") from None
        if set(params) - {"limit"} or any(len(v) != 1 for v in params.values()):
            raise RunnerError(400, "invalid_query")
        if not params:
            return "/v1/runs"
        raw = params["limit"][0]
        if not raw.isdigit() or not 1 <= int(raw) <= 50:
            raise RunnerError(400, "invalid_limit")
        return "/v1/runs?" + urlencode({"limit": int(raw)})

    def _post(self, client: RunnerClient) -> None:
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
        if int(raw_len) > MAX_BODY_BYTES:
            self.close_connection = True
            self._send(413, {"error": "body_too_large"})
            return
        body = self.rfile.read(int(raw_len))
        self._relay(*client.call("POST", "/v1/runs", body=body, headers={
            "Content-Type": "application/json", "Idempotency-Key": key}))

    def _relay(self, status: int, payload: dict[str, Any]) -> None:
        if status not in (200, 202, 400, 404, 409, 413, 415, 502, 503):
            status, payload = 502, {"error": "runner_error"}
        self._send(status, payload)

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

    return SidecarConfig(
        token_file=resolve_token_file(env),
        runner_url=env.get("STUDIO_RUNNER_URL", "http://127.0.0.1:8780"),
        service_token_file=path("STUDIO_SERVICE_TOKEN_FILE",
                                DEFAULT_WORKSHOP_STATE / "service-token"),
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
