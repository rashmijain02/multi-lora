# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The ReplyOps API: one versioned operation catalog for every client.

ReplyOps is a Hermes extension first. Its product interface is this catalog of operations
over the core service layer (:mod:`replyops.service`, :mod:`replyops.drafting`, ...), where
every guard lives (operator identity, quarantine, consent, cutoff, audit). Clients:

* ``hermes replyops api <operation>`` / ``replyops api <operation>``: in-process (CLI);
* ``hermes replyops serve`` / ``replyops serve``: the HTTP transport of the same catalog on
  ``127.0.0.1`` (token-v1), used by the WebUI ReplyOps panel through WebUI's authenticated
  proxy and by other local systems;
* the Hermes agent's read-only ``pd_ro_*`` tools (metadata only).

Scopes decide what a server may do:

* ``read`` (always on): metadata and the point-in-time views of the read-only viewer. Read
  operations open the registry and ledger read-only (:mod:`replyops.sidecar`) and never write.
* ``draft`` (opt-in, ``--scope draft``): start, inspect and cancel drafting **runs**
  (:mod:`replyops.runner`). Runs call :func:`replyops.drafting.draft_reply`, the function
  behind ``replyops draft``; only models from the server's allowlist may be used, and the
  model key stays in the server's environment. Drafts are unsent and await human review.

Approvals, reviews, conversion and learning stay on the CLI: they need a second authorized
OS identity that one API server cannot provide.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import ReplyOpsError
from .runner import (
    DEFAULT_MAX_LIMIT,
    FAKE_LM,
    HARD_MAX_LIMIT,
    LITELLM_KEY_ENV,
    MAX_BODY_BYTES,
    RequestRejected,
    RunManager,
    draftable_datasets,
    open_workspace,
    parse_run_request,
    valid_model,
)
from .sidecar import (
    EXTENSION_ID,
    LOOPBACK,
    SECURITY_HEADERS,
    TOKEN_HEADER,
    TOKEN_RE,
    NotFound,
    OperatorDenied,
    Unavailable,
    _DataScope,
)

API_VERSION = 1
DEFAULT_PORT = 8767  # the replyops origin in the WebUI manifests
SCOPES = ("read", "draft")
VERBOSE_ENV = "REPLYOPS_API_VERBOSE"


@dataclass(frozen=True)
class ApiConfig:
    profile: str
    home: Path
    token_file: Path
    principal: str
    state_db: Path | None = None
    labels_file: Path | None = None
    scopes: frozenset[str] = frozenset({"read"})
    models: tuple[str, ...] = (FAKE_LM,)
    max_limit: int = DEFAULT_MAX_LIMIT

    @property
    def ledger(self) -> Path:
        return self.state_db or self.home / "state" / f"{self.profile}.db"

    def validate(self) -> None:
        if not set(self.scopes) <= set(SCOPES) or "read" not in self.scopes:
            raise ValueError(f"Scopes must include read and be among {', '.join(SCOPES)}.")
        for model in self.models:
            if not valid_model(model):
                raise ValueError("Every --model must be 'fake' or 'litellm/<model>'.")
        if not 1 <= self.max_limit <= HARD_MAX_LIMIT:
            raise ValueError(f"--max-limit must be between 1 and {HARD_MAX_LIMIT}.")


@dataclass
class ApiContext:
    config: ApiConfig
    manager: RunManager | None = None

    def runs(self) -> RunManager:
        if "draft" not in self.config.scopes or self.manager is None:
            raise RequestRejected(HTTPStatus.FORBIDDEN, "SCOPE_NOT_ENABLED")
        return self.manager


Handler = Callable[[ApiContext, tuple[str, ...], Any], tuple[int, dict[str, Any]]]


@dataclass(frozen=True)
class Operation:
    name: str
    method: str
    path: str  # regex, anchored
    scope: str
    summary: str
    handler: Handler
    pattern: re.Pattern[str] = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "pattern", re.compile("^" + self.path + "$"))

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "method": self.method, "path": self.path,
                "scope": self.scope, "summary": self.summary}


# ---- read operations (the read-only viewer's data layer) -----------------------------------
def _read_list(key: str, name: str) -> Handler:
    def handler(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
        with _DataScope(ctx.config) as data:
            return HTTPStatus.OK, {"account_id": data.account_id, "read_only": True,
                                   key: getattr(data, name)()}
    return handler


def _read_item(name: str) -> Handler:
    def handler(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
        with _DataScope(ctx.config) as data:
            return HTTPStatus.OK, {"account_id": data.account_id, "read_only": True,
                                   **getattr(data, name)(*args)}
    return handler


# ---- draft operations (runs) ---------------------------------------------------------------
def _run_options(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from .drafting import PROGRAMS

    ctx.runs()
    ws = open_workspace(ctx.config)
    try:
        account_id = ws.accounts.for_profile(ctx.config.profile).account_id
        datasets = draftable_datasets(ws, ctx.config)
    finally:
        ws.close()
    return HTTPStatus.OK, {
        "account_id": account_id, "profile": ctx.config.profile,
        "models": [{"id": m, "network": m != FAKE_LM} for m in ctx.config.models],
        "key_configured": bool(os.environ.get(LITELLM_KEY_ENV, "").strip()),
        "programs": list(PROGRAMS), "default_program": "triage_reply",
        "max_limit": ctx.config.max_limit, "datasets": datasets,
        "note": "Runs draft unsent replies for human review; nothing is sent. Clients never "
                "call a model: the ReplyOps server runs the replyops drafting code.",
    }


def _run_list(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    return HTTPStatus.OK, {"runs": ctx.runs().list()}


def _run_get(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    return HTTPStatus.OK, {"run": ctx.runs().get(args[0])}


def _run_start(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    manager = ctx.runs()
    return HTTPStatus.ACCEPTED, {"run": manager.start(parse_run_request(body, ctx.config))}


def _run_cancel(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    return HTTPStatus.OK, {"run": ctx.runs().cancel(args[0])}


def _describe(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    return HTTPStatus.OK, describe(ctx.config)


RUN = r"(run-[0-9a-f]{12})"
CATALOG: tuple[Operation, ...] = (
    Operation("api.describe", "GET", "/v1/api", "read",
              "This catalog: operations, enabled scopes and version.", _describe),
    Operation("overview", "GET", "/v1/overview", "read",
              "Account binding, counts and the active program.",
              _read_list("overview", "overview")),
    Operation("imports.list", "GET", "/v1/imports", "read",
              "Imports: class, stage, counts, digests, blocking codes.",
              _read_list("imports", "imports")),
    Operation("imports.messages", "GET", r"/v1/imports/([^/]+)/messages", "read",
              "Stored threads of one import (integrity-checked).",
              _read_item("import_messages")),
    Operation("jobs.list", "GET", "/v1/jobs", "read",
              "Drafting jobs: receipts, review state, triage, model; never draft text.",
              _read_list("jobs", "jobs")),
    Operation("jobs.get", "GET", r"/v1/jobs/([^/]+)", "read",
              "One job: revision timeline, receipts, reviews, correction metadata.",
              _read_item("job_detail")),
    Operation("jobs.context", "GET", r"/v1/jobs/([^/]+)/context", "read",
              "The point-in-time input of one draft, up to its cutoff.",
              _read_item("job_context")),
    Operation("triage.evaluation", "GET", "/v1/triage", "read",
              "Predicted priority and tag against the --labels file (never in a prompt).",
              _read_list("triage", "triage_evaluation")),
    Operation("corrections.list", "GET", "/v1/corrections", "read",
              "Correction metadata (never correction text).",
              _read_list("corrections", "corrections")),
    Operation("learning.conversions", "GET", "/v1/learning/conversions", "read",
              "Conversions with gate codes and counts.",
              _read_list("conversions", "conversions")),
    Operation("learning.conversion", "GET", r"/v1/learning/conversions/([^/]+)", "read",
              "One development conversion's cases.", _read_item("conversion_detail")),
    Operation("learning.snapshots", "GET", "/v1/learning/snapshots", "read",
              "Approved synthetic snapshots.", _read_list("snapshots", "snapshots")),
    Operation("learning.snapshot_messages", "GET", r"/v1/learning/snapshots/([^/]+)/messages",
              "read", "Messages of one approved development snapshot.",
              _read_item("snapshot_messages")),
    Operation("learning.splits", "GET", "/v1/learning/splits", "read",
              "Source-family split summaries (opaque handles).",
              _read_list("splits", "splits")),
    Operation("learning.replays", "GET", "/v1/learning/replays", "read",
              "Replay summaries.", _read_list("replays", "replays")),
    Operation("learning.replay", "GET", r"/v1/learning/replays/([^/]+)", "read",
              "One development replay's cases.", _read_item("replay_detail")),
    Operation("learning.optimizations", "GET", "/v1/learning/optimizations", "read",
              "Optimization jobs.", _read_list("optimizations", "optimizations")),
    Operation("learning.evaluations", "GET", "/v1/learning/evaluations", "read",
              "Independent evaluations.", _read_list("evaluations", "evaluations")),
    Operation("learning.releases", "GET", "/v1/learning/releases", "read",
              "Program releases and their history.", _read_list("releases", "releases")),
    Operation("audit.list", "GET", "/v1/audit", "read",
              "The content-free audit trail.", _read_list("audit", "audit")),
    Operation("runs.options", "GET", "/v1/runs/options", "draft",
              "What a run may use: allowed models, programs, datasets, batch limit.",
              _run_options),
    Operation("runs.list", "GET", "/v1/runs", "draft",
              "Recent runs (metadata only).", _run_list),
    Operation("runs.get", "GET", "/v1/runs/" + RUN, "draft",
              "One run: status, counts, per-thread job IDs and error codes.", _run_get),
    Operation("runs.start", "POST", "/v1/runs", "draft",
              "Start a drafting run: {dataset_id, program, lm, scope: batch|thread, "
              "limit | thread_id}. Returns 202 with the run.", _run_start),
    Operation("runs.cancel", "POST", "/v1/runs/" + RUN + "/cancel", "draft",
              "Cancel a run between threads.", _run_cancel),
)
BY_NAME = {op.name: op for op in CATALOG}


def describe(config: ApiConfig) -> dict[str, Any]:
    return {"api": "replyops", "version": API_VERSION, "account_profile": config.profile,
            "scopes_enabled": [s for s in SCOPES if s in config.scopes],
            "operations": [op.describe() for op in CATALOG]}


def match(method: str, path: str) -> tuple[Operation, tuple[str, ...]] | None:
    for op in CATALOG:
        if op.method == method:
            found = op.pattern.match(path)
            if found:
                return op, found.groups()
    return None


def invoke(ctx: ApiContext, op: Operation, args: tuple[str, ...] = (),
           body: Any = None) -> tuple[int, dict[str, Any]]:
    """Run one operation; every expected failure becomes a status and a content-free code."""
    if op.scope not in ctx.config.scopes:
        return HTTPStatus.FORBIDDEN, {"error": "SCOPE_NOT_ENABLED"}
    try:
        return op.handler(ctx, args, body)
    except RequestRejected as exc:
        return exc.status, {"error": exc.code}
    except NotFound as exc:
        return HTTPStatus.NOT_FOUND, {"error": str(exc)}
    except Unavailable as exc:
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)}
    except OperatorDenied:
        return HTTPStatus.FORBIDDEN, {
            "error": "the OS user running the server is not a pinned operator of this account"}
    except ReplyOpsError as exc:  # a refusal from the ReplyOps guards: code only
        return HTTPStatus.CONFLICT, {"error": exc.code}
    except sqlite3.Error:
        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "registry busy or unreadable; retry"}
    except Exception:  # noqa: BLE001 - never drop the connection or print a traceback
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal error"}


# ---- HTTP transport -----------------------------------------------------------------------
class ApiHandler(BaseHTTPRequestHandler):
    server_version = "ReplyOpsAPI/1"
    sys_version = ""
    ctx: ApiContext  # set by make_server

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get(VERBOSE_ENV) or os.environ.get("REPLYOPS_SIDECAR_VERBOSE"):
            super().log_message(fmt, *args)  # request line and status only, never bodies

    @property
    def _allow(self) -> str:
        return "GET, POST" if "draft" in self.ctx.config.scopes else "GET"

    def _send(self, status: int, payload: dict[str, Any],
              extra: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _reject_method(self) -> None:
        self._send(HTTPStatus.METHOD_NOT_ALLOWED,
                   {"error": "read-only server: GET only" if self._allow == "GET"
                    else "GET and POST only"}, {"Allow": self._allow})

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = (
        _reject_method)

    def _authorised(self) -> bool:
        try:
            expected = self.ctx.config.token_file.read_text(encoding="utf-8").strip()
        except OSError:  # absent, unreadable, or not a file
            self._send(HTTPStatus.SERVICE_UNAVAILABLE,
                       {"error": "sidecar token not provisioned; grant proxy consent for "
                                 f"'{EXTENSION_ID}' in WebUI Settings -> Extensions"})
            return False
        supplied = self.headers.get(TOKEN_HEADER, "")
        if not TOKEN_RE.match(expected) or not hmac.compare_digest(
                supplied.encode("utf-8"), expected.encode("utf-8")):
            self._send(HTTPStatus.UNAUTHORIZED, {"error": "missing or invalid sidecar token"})
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        path = urlsplit(self.path).path
        if path == "/health":
            # WebUI's Settings -> Extensions monitor probes /health from the browser
            # (cross-origin). Only this data-free route allows that.
            self._send(HTTPStatus.OK, {"ok": True, "extension": EXTENSION_ID},
                       {"Access-Control-Allow-Origin": "*"})
            return
        if not self._authorised():
            return
        found = match("GET", path)
        if found is None:
            self._send(HTTPStatus.NOT_FOUND, {"error": "unknown route"})
            return
        self._send(*invoke(self.ctx, found[0], found[1]))

    def do_POST(self) -> None:  # noqa: N802
        if "draft" not in self.ctx.config.scopes:
            self._reject_method()  # a read-only server answers GET only
            return
        path = urlsplit(self.path).path
        if not self._authorised():
            return
        found = match("POST", path)
        if found is None:
            self._send(HTTPStatus.NOT_FOUND, {"error": "unknown route"})
            return
        try:
            body = self._read_json() if found[0].name == "runs.start" else None
        except RequestRejected as exc:
            self._send(exc.status, {"error": exc.code})
            return
        self._send(*invoke(self.ctx, found[0], found[1], body))

    def _read_json(self) -> Any:
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise RequestRejected(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "JSON_REQUIRED")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST") from None
        if length > MAX_BODY_BYTES:
            raise RequestRejected(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "INVALID_REQUEST")
        if length <= 0:
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST")
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST") from None


def make_context(config: ApiConfig, manager: RunManager | None = None) -> ApiContext:
    config.validate()
    if "draft" in config.scopes and manager is None:
        manager = RunManager(config)
    return ApiContext(config=config, manager=manager)


def make_server(config: ApiConfig, port: int = DEFAULT_PORT, host: str = LOOPBACK, *,
                manager: RunManager | None = None) -> ThreadingHTTPServer:
    """A threading HTTP server on ``127.0.0.1`` only (anything else is refused)."""
    if host != LOOPBACK:
        raise ValueError(f"The ReplyOps API binds to {LOOPBACK} only.")
    ctx = make_context(config, manager)
    handler = type("BoundReplyOpsApiHandler", (ApiHandler,), {"ctx": ctx})
    return ThreadingHTTPServer((LOOPBACK, port), handler)


def serve(config: ApiConfig, port: int = DEFAULT_PORT, host: str = LOOPBACK) -> int:
    import sys

    try:
        server = make_server(config, port, host)
    except ValueError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    scopes = ", ".join(s for s in SCOPES if s in config.scopes)
    extra = f"; models: {', '.join(config.models)}" if "draft" in config.scopes else ""
    print(f"ReplyOps API for profile {config.profile} on http://{LOOPBACK}:{port} "
          f"(scopes: {scopes}{extra}; token-v1)", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


# ---- serve (shared by replyops serve, hermes replyops serve and replyops-sidecar) ----------
def add_serve_arguments(parser: Any) -> None:
    parser.add_argument("--scope", action="append", choices=["draft"], dest="scopes",
                        help="Also enable the draft scope (drafting runs); read is always on")
    parser.add_argument("--model", action="append", dest="models",
                        help="With --scope draft: an allowed model, repeatable: 'fake' or "
                             "'litellm/<model>' (default: fake only)")
    parser.add_argument("--max-limit", type=int, default=DEFAULT_MAX_LIMIT,
                        help=f"With --scope draft: most threads per batch run "
                             f"(default {DEFAULT_MAX_LIMIT})")
    parser.add_argument("--labels", help="Optional labels.json for the triage evaluation "
                                         "view (never reaches any prompt)")
    parser.add_argument("--host", default=LOOPBACK, help="Must be 127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get(
        "REPLYOPS_API_PORT", os.environ.get("REPLYOPS_SIDECAR_PORT", DEFAULT_PORT))))


def dspy_available() -> bool:
    try:
        from .dspy_program import load_dspy

        load_dspy()
    except ReplyOpsError:
        return False
    return True


def run_serve(args: Any, *, profile: str | None, home: Path, state_db: Path | None) -> int:
    import sys

    from .accounts import require_id
    from .identity import os_principal
    from .sidecar import resolve_token_file

    if args.host != LOOPBACK:
        print(f"Refused: the ReplyOps API binds to {LOOPBACK} only.", file=sys.stderr)
        return 2
    scopes = frozenset({"read", *(args.scopes or [])})
    models = tuple(dict.fromkeys(args.models or [FAKE_LM]))
    if "draft" in scopes and any(m != FAKE_LM for m in models) and not dspy_available():
        print("Refused: --scope draft with a litellm/ model needs DSPy, which this Python "
              "environment lacks (DSPY_UNAVAILABLE). Serve from the prompt-evolution-lab "
              "environment (uv run replyops serve ...) or install its dspy group.",
              file=sys.stderr)
        return 2
    config = ApiConfig(
        profile=require_id(profile, "profile"), home=home, state_db=state_db,
        labels_file=Path(args.labels).expanduser().resolve() if args.labels else None,
        token_file=resolve_token_file(), principal=os_principal(), scopes=scopes,
        models=models, max_limit=args.max_limit)
    return serve(config, args.port, args.host)
