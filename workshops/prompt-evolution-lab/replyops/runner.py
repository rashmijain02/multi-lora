# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Drafting runs: the ``runs.*`` operations of the ReplyOps API (:mod:`replyops.api`).

A run drafts one thread, or the first ``limit`` threads, of a dataset with one program and one
model, by calling :func:`replyops.drafting.draft_reply` (the function behind ``replyops draft``
and ``hermes replyops draft``) once per thread. Every CLI guard therefore applies:
authorization of the OS user running the server, source resolution, point-in-time context,
strict output checks, audit, and drafts that stay unsent and await human review.

* Models come only from the server's allowlist (``--model``); a client picks one of them and can
  never name another. The LiteLLM key stays in the server's environment.
* ``limit`` is capped by ``--max-limit``. Runs execute one at a time on a background thread
  (WebUI's proxy times out after 10 s) and can be cancelled between threads.
* Run records are metadata only (job IDs, statuses, error codes) and live in memory; the
  drafts themselves are in the job ledger.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any

from .errors import ReplyOpsError

FAKE_LM = "fake"
DEFAULT_MAX_LIMIT = 20
HARD_MAX_LIMIT = 200
MAX_BODY_BYTES = 4096
RUN_HISTORY = 50
LITELLM_KEY_ENV = "LITELLM_MASTER_KEY"
MODEL_NAME_RE = re.compile(r"^litellm/[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
DATASET_ID_RE = re.compile(r"^[a-z]{2,8}-[0-9a-f]{12}$")
MAX_THREAD_ID = 998
SCOPES = ("batch", "thread")
TERMINAL = ("completed", "failed", "cancelled")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


LITELLM_PREFIX = "litellm/"
PROXY_MODELS_TTL = 60.0  # seconds between refreshes of the proxy's model list
PROXY_RETRY_AFTER = 5.0  # seconds before retrying a failed refresh


class ModelCatalog:
    """The models a run may use: the server's ``--model`` list, plus every model the LiteLLM
    proxy serves when ``--models-from-proxy`` is on. The proxy list is fetched by the server
    (``dspy_program.proxy_model_ids``, key from the server's environment), refreshed at most
    every minute; on failure the last good list is kept and ``error`` holds the code."""

    def __init__(self, static: tuple[str, ...] | list[str], from_proxy: bool = False,
                 fetch: Callable[[], list[str]] | None = None):
        self.static = tuple(static)
        self.from_proxy = from_proxy
        self._fetch = fetch
        self._lock = threading.Lock()
        self._next = 0.0
        self._proxy: list[str] = []
        self.error: str | None = None

    def models(self) -> list[str]:
        if not self.from_proxy:
            return list(self.static)
        with self._lock:
            now = time.monotonic()
            if now >= self._next:
                fetch = self._fetch
                if fetch is None:
                    from .dspy_program import proxy_model_ids as fetch
                try:
                    found = [LITELLM_PREFIX + m for m in fetch()]
                    self._proxy = [m for m in found if valid_model(m)]
                    self.error = None
                    self._next = now + PROXY_MODELS_TTL
                except ReplyOpsError as exc:
                    self.error = exc.code
                    self._next = now + PROXY_RETRY_AFTER
            return list(dict.fromkeys([*self.static, *self._proxy]))


def valid_model(name: str) -> bool:
    return name == FAKE_LM or bool(MODEL_NAME_RE.match(name))


class RequestRejected(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


# ---- workspace and ledger access --------------------------------------------------------
def open_workspace(config: Any) -> Any:
    from .demo import config_for_home
    from .registry import Workspace

    return Workspace.open(config.home, config_for_home(config.home))


def open_ledger(config: Any) -> Any:
    from hermes_plugin.store import open_store  # PersonaDesk's ledger (path dependency)

    config.ledger.parent.mkdir(parents=True, exist_ok=True)
    return open_store(config.ledger)


def account_id_for(ws: Any, config: Any) -> str:
    return ws.accounts.for_profile(config.profile).account_id


def draftable_datasets(ws: Any, config: Any) -> list[dict[str, Any]]:
    """Imports this operator may draft from: real input (production mode) or approved synthetic
    data. :func:`replyops.drafter.resolve_draft_source` still decides at run time."""
    from .service import list_datasets

    account_id = account_id_for(ws, config)
    out = []
    for item in list_datasets(ws, principal=config.principal, account_id=account_id):
        real = item.get("input_class") == "real"
        if (real and item.get("stage") != "withdrawn") or item.get("stage") == "approved":
            out.append({"dataset_id": item["dataset_id"], "input_class": item["input_class"],
                        "stage": item["stage"], "record_count": item.get("record_count"),
                        "mode": "production" if real else "synthetic"})
    return out


def select_threads(snapshot: Any, limit: int) -> list[str]:
    """Threads with an incoming message, ordered by their first incoming message (the same
    order as ``scripts/triage_tickets.py``), first ``limit``."""
    first: dict[str, tuple[str, str]] = {}
    for record in snapshot.records:
        if record.direction == "outbound":
            continue
        key = (record.sent_at, record.message_id)
        if record.thread_id not in first or key < first[record.thread_id]:
            first[record.thread_id] = key
    return sorted(first, key=lambda t: first[t])[:limit]


def resolve_lm(program: str, name: str) -> Any:
    """The same LM resolution as ``replyops draft --program <program> --lm <name>``."""
    if program == "triage_reply":
        from .triage_reply import resolve_lm as triage_lm

        return triage_lm(name)
    from .dspy_program import production_lm

    return production_lm(name)


# ---- request validation -----------------------------------------------------------------
def parse_run_request(body: Any, config: Any,
                      models: list[str] | tuple[str, ...] | None = None) -> dict[str, Any]:
    """Validate a run request; ``lm`` must be in ``models`` (default: ``config.models``)."""
    from .drafting import PROGRAMS

    if not isinstance(body, dict):
        raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST")
    allowed = {"dataset_id", "program", "lm", "scope", "limit", "thread_id", "variant"}
    if set(body) - allowed:
        raise RequestRejected(HTTPStatus.BAD_REQUEST, "UNKNOWN_FIELD")
    dataset_id = body.get("dataset_id")
    if not isinstance(dataset_id, str) or not DATASET_ID_RE.match(dataset_id):
        raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_DATASET")
    program = body.get("program", "triage_reply")
    if program not in PROGRAMS:
        raise RequestRejected(HTTPStatus.BAD_REQUEST, "PROGRAM_NOT_CONFIGURED")
    lm = body.get("lm")
    if not isinstance(lm, str) or lm not in (config.models if models is None else models):
        raise RequestRejected(HTTPStatus.BAD_REQUEST, "MODEL_NOT_ALLOWED")
    scope = body.get("scope")
    if scope not in SCOPES:
        raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_SCOPE")
    request = {"dataset_id": dataset_id, "program": program, "lm": lm, "scope": scope}
    variant = body.get("variant")
    if variant is not None:
        from .prompt_variants import BASELINE, NAME_RE

        if not isinstance(variant, str) or not (variant == BASELINE or NAME_RE.match(variant)):
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "VARIANT_INVALID_NAME")
        if variant != BASELINE:
            request["variant"] = variant
    if scope == "batch":
        limit = body.get("limit")
        if isinstance(limit, bool) or not isinstance(limit, int) or not (
                1 <= limit <= config.max_limit):
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_LIMIT")
        if "thread_id" in body:
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "UNKNOWN_FIELD")
        request["limit"] = limit
    else:
        thread_id = body.get("thread_id")
        if (not isinstance(thread_id, str) or not thread_id.strip()
                or len(thread_id) > MAX_THREAD_ID or any(ord(c) < 32 for c in thread_id)):
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_THREAD")
        if "limit" in body:
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "UNKNOWN_FIELD")
        request["thread_id"] = thread_id
    return request


# ---- runs ---------------------------------------------------------------------------------
@dataclass
class Run:
    run_id: str
    request: dict[str, Any]
    status: str = "queued"
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    total: int | None = None
    error: str | None = None
    items: list[dict[str, Any]] = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event)

    def view(self) -> dict[str, Any]:
        failed: dict[str, int] = {}
        for item in self.items:
            if item["error"]:
                failed[item["error"]] = failed.get(item["error"], 0) + 1
        return {
            "run_id": self.run_id, "status": self.status, **self.request,
            "network": self.request["lm"] != FAKE_LM,
            "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "error": self.error,
            "cancel_requested": self.cancel.is_set() and self.status not in TERMINAL,
            "counts": {"total": self.total, "done": len(self.items),
                       "drafted": sum(1 for i in self.items if not i["error"]),
                       "new_jobs": sum(1 for i in self.items if i["created"]),
                       "failed": failed},
            "items": list(self.items),
        }


class RunManager:
    """Runs one drafting run at a time on a background thread; keeps the last runs in memory."""

    def __init__(self, config: Any, *,
                 workspace_factory: Callable[[Any], Any] = open_workspace,
                 ledger_factory: Callable[[Any], Any] = open_ledger,
                 lm_factory: Callable[[str, str], Any] = resolve_lm):
        self.config = config
        self._workspace, self._ledger, self._lm = workspace_factory, ledger_factory, lm_factory
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, Run] = OrderedDict()
        self._active: str | None = None

    def start(self, request: dict[str, Any]) -> dict[str, Any]:
        # Authorize up front so the browser gets an immediate refusal, not a failed run.
        ws = self._workspace(self.config)
        try:
            account_id = account_id_for(ws, self.config)
            ws.authorize(self.config.principal, account_id, "draft", request["dataset_id"])
            if request.get("variant"):
                from .prompt_variants import resolve

                resolve(ws.home, account_id, request["program"], request["variant"])
        finally:
            ws.close()
        with self._lock:
            if self._active is not None:
                raise RequestRejected(HTTPStatus.CONFLICT, "RUN_IN_PROGRESS")
            run = Run(run_id="run-" + uuid.uuid4().hex[:12], request=request)
            self._runs[run.run_id] = run
            while len(self._runs) > RUN_HISTORY:
                self._runs.popitem(last=False)
            self._active = run.run_id
            view = run.view()
        threading.Thread(target=self._execute, args=(run,), daemon=True,
                         name=f"replyops-run-{run.run_id}").start()
        return view

    def get(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise RequestRejected(HTTPStatus.NOT_FOUND, "UNKNOWN_RUN")
            return run.view()

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [run.view() for run in reversed(self._runs.values())]

    def cancel(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                raise RequestRejected(HTTPStatus.NOT_FOUND, "UNKNOWN_RUN")
            if run.status not in TERMINAL:
                run.cancel.set()
            return run.view()

    def wait(self, run_id: str, timeout: float = 30.0) -> dict[str, Any]:
        """Block until the run reaches a terminal status (used by tests and scripts)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            view = self.get(run_id)
            if view["status"] in TERMINAL:
                return view
            time.sleep(0.02)
        raise TimeoutError(run_id)

    def _set(self, run: Run, **changes: Any) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(run, key, value)

    def _execute(self, run: Run) -> None:
        from . import drafter, drafting

        config, req = self.config, run.request
        self._set(run, status="running", started_at=_now())
        ws = store = None
        final, error = "completed", None
        try:
            ws = self._workspace(config)
            store = self._ledger(config)
            account_id = account_id_for(ws, config)
            ws.authorize(config.principal, account_id, "draft", req["dataset_id"])
            source = drafter.resolve_draft_source(ws, account_id, req["dataset_id"])
            threads = ([req["thread_id"]] if req["scope"] == "thread"
                       else select_threads(source.snapshot, req["limit"]))
            self._set(run, total=len(threads))
            lm = self._lm(req["program"], req["lm"])
            for n, thread_id in enumerate(threads, start=1):
                if run.cancel.is_set():
                    final = "cancelled"
                    break
                item: dict[str, Any] = {"n": n, "job_id": None, "status": "failed",
                                        "created": False, "error": None}
                try:
                    receipt = drafting.draft_reply(
                        ws, store, principal=config.principal, account_id=account_id,
                        dataset_id=req["dataset_id"], thread_id=thread_id, lm=lm,
                        program=req["program"], variant=req.get("variant"))
                    item.update(job_id=receipt["job_id"], status=receipt["status"],
                                created=bool(receipt.get("created")))
                except ReplyOpsError as exc:
                    item["error"] = exc.code
                except Exception:  # noqa: BLE001 - one thread must not stop the run
                    item["error"] = "INTERNAL_ERROR"
                with self._lock:
                    run.items.append(item)
        except ReplyOpsError as exc:
            final, error = "failed", exc.code
        except Exception:  # noqa: BLE001 - never leak a traceback to the browser
            final, error = "failed", "INTERNAL_ERROR"
        finally:
            if ws is not None:
                ws.close()
            if store is not None:
                store.conn.close()
            with self._lock:
                run.status, run.error, run.finished_at = final, error, _now()
                if self._active == run.run_id:
                    self._active = None
