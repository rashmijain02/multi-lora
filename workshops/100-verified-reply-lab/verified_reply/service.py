"""Stdlib HTTP service exposing the verifier host. Binds to loopback unless told otherwise."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .client import classify_error
from .contracts import check_keys
from .host import Principals, VerifierHost
from .ledger import Ledger
from .policy import PolicyStore

MAX_BODY_BYTES = 64 * 1024
_DRAIN_LIMIT = 1024 * 1024
WORKSHOP_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY_DIR = WORKSHOP_ROOT / "policies"
DEFAULT_CASE_DIR = WORKSHOP_ROOT / "fixtures" / "cases"
DEFAULT_OPERATOR_DIR = WORKSHOP_ROOT / "artifacts" / "operator"


class _HttpError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class VerifierRequestHandler(BaseHTTPRequestHandler):
    server_version = "verified-reply-verifier"
    sys_version = ""

    @property
    def host_obj(self) -> VerifierHost:
        return self.server.host_obj  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"{self.address_string()} {format % args}\n")

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, code: str, message: str) -> None:
        if not self._consumed:
            # Unread request bytes would make some stacks reset the socket before the reply.
            try:
                self._drain(max(int(self.headers.get("Content-Length") or 0), 0))
            except (ValueError, OSError):
                pass
        self.close_connection = True
        self._send(status, {"ok": False, "error": code, "message": message})

    def _token(self) -> str | None:
        header = self.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return None
        return token.strip()

    def _drain(self, length: int) -> None:
        remaining = min(length, _DRAIN_LIMIT)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                break
            remaining -= len(chunk)

    def _body(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1
        if length < 0:
            raise _HttpError(400, "bad_request", "A Content-Length header is required.")
        self._consumed = True
        if length > MAX_BODY_BYTES:
            self._drain(length)
            raise _HttpError(413, "payload_too_large",
                             f"Request body exceeds {MAX_BODY_BYTES} bytes.")
        data = self.rfile.read(length)
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise _HttpError(400, "bad_request", "Content-Type must be application/json.")
        try:
            body = json.loads(data.decode("utf-8"))
        except ValueError:
            raise _HttpError(400, "bad_request", "Request body must be valid JSON.") from None
        if not isinstance(body, dict):
            raise _HttpError(400, "bad_request", "Request body must be a JSON object.")
        return body

    def _dispatch(self, method: str) -> None:
        self._consumed = False
        path = self.path.split("?", 1)[0]
        try:
            if method == "GET" and path == "/healthz":
                self._send(200, {"ok": True, "version": __version__})
                return
            payload = self._route(method, path)
        except _HttpError as exc:
            self._error(exc.status, exc.code, exc.message)
            return
        except Exception as exc:
            self._error(*classify_error(exc))
            return
        self._send(200, {"ok": True, **payload})

    def _route(self, method: str, path: str) -> dict[str, Any]:
        host = self.host_obj
        if path == "/v1/intake/next" or path.startswith("/v1/intake/messages/"):
            if method != "GET":
                raise _HttpError(405, "method_not_allowed", "Use GET.")
            if path == "/v1/intake/next":
                return host.intake_next(self._token())
            key = urllib.parse.unquote(path[len("/v1/intake/messages/"):])
            return host.intake_message(self._token(), key)
        if path.startswith("/v1/cases/"):
            if method != "GET":
                raise _HttpError(405, "method_not_allowed", "Use GET.")
            return host.case_view(self._token(), path[len("/v1/cases/"):])
        routes = ("/v1/verify", "/v1/render", "/v1/check")
        if path not in routes:
            raise _HttpError(404, "not_found", "Not found.")
        if method != "POST":
            raise _HttpError(405, "method_not_allowed", "Use POST.")
        token = self._token()
        host.principals.persona_for(token)
        body = self._body()
        if path == "/v1/verify":
            check_keys(body, {"plan"}, {"backend"}, "verify request")
            return host.verify(token, body["plan"], body.get("backend"))
        if path == "/v1/render":
            check_keys(body, {"verification_id"}, set(), "render request")
            return host.render(token, body["verification_id"])
        check_keys(body, {"envelope_id", "draft"}, {"operation"}, "check request")
        return host.check(token, body["envelope_id"], body["draft"],
                          body.get("operation", "review_draft"))

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")


def make_server(host_obj: VerifierHost, bind: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((bind, port), VerifierRequestHandler)
    server.daemon_threads = True
    server.host_obj = host_obj  # type: ignore[attr-defined]
    return server


def build_host(args: argparse.Namespace) -> VerifierHost:
    operator_dir = Path(args.operator_dir)
    principals_path = Path(args.principals) if args.principals else (
        operator_dir / "principals.json")
    intake = None
    if getattr(args, "intake_tier", None):
        from .intake.accesslog import IntakeDelivery
        from .intake.store import store_path

        path = store_path(args.intake_tier)
        if not path.is_file():
            raise ValueError(f"No gate store for tier {args.intake_tier}; run "
                             f"`vrl intake route --tier {args.intake_tier}` first.")
        intake = IntakeDelivery(path)
    return VerifierHost(
        policy_store=PolicyStore(Path(args.policy_dir), operator_dir),
        case_dir=Path(args.case_dir),
        principals=Principals.from_file(principals_path),
        ledger=Ledger(args.ledger),
        default_backend=args.backend,
        intake=intake,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="vrl serve", description="Run the verifier host.")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default loopback)")
    parser.add_argument("--port", type=int, default=8796)
    parser.add_argument("--policy-dir", default=str(DEFAULT_POLICY_DIR))
    parser.add_argument("--case-dir", default=str(DEFAULT_CASE_DIR))
    parser.add_argument("--operator-dir", default=str(DEFAULT_OPERATOR_DIR))
    parser.add_argument("--ledger", default=":memory:")
    parser.add_argument("--principals", default=None,
                        help="principals file (default <operator-dir>/principals.json)")
    parser.add_argument("--backend", default="z3")
    parser.add_argument("--intake-tier", default=None,
                        choices=("mini", "1k", "10k", "100k", "1m"),
                        help="serve admitted intake mail from artifacts/intake/<tier>/gate.sqlite3 "
                             "(off by default)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        host_obj = build_host(args)
        server = make_server(host_obj, args.host, args.port)
    except (OSError, ValueError) as exc:
        print(f"verifier: cannot start: {exc}", file=sys.stderr)
        return 2
    bound_host, bound_port = server.server_address[:2]
    print(f"verifier listening on http://{bound_host}:{bound_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
