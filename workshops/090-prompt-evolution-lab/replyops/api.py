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
* ``prompts`` (opt-in, ``--scope prompts``): create, update and delete **prompt variants**
  (:mod:`replyops.prompt_variants`) of a program. Programs and variants are resources: read
  operations list and describe them (shipped files, revisions, digests), and a run may name a
  variant. Every write is validated like the shipped files, authorized and audited.
* ``evals`` (opt-in, ``--scope evals``): author, approve (self-approval allowed) and delete
  **evaluation definitions** (:mod:`replyops.eval_definitions`) and start **evaluation runs**
  (:mod:`replyops.eval_runs`) over existing drafts. The AI judge sees approved synthetic
  drafts only and is advisory; the learning release gate is unchanged.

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
from .eval_definitions import EvalRejected
from .prompt_variants import VariantRejected
from .runner import (
    DEFAULT_MAX_LIMIT,
    FAKE_LM,
    HARD_MAX_LIMIT,
    LITELLM_KEY_ENV,
    MAX_BODY_BYTES,
    ModelCatalog,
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
SCOPES = ("read", "draft", "prompts", "evals")
VERBOSE_ENV = "REPLYOPS_API_VERBOSE"
MAX_VARIANT_BODY_BYTES = 256 * 1024  # prompt files are larger than run requests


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
    models_from_proxy: bool = False  # also allow every model the LiteLLM proxy serves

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
    catalog: ModelCatalog | None = None
    evals: Any = None  # replyops.eval_runs.EvalRunManager with the evals scope

    def models(self) -> list[str]:
        """The models a run may use right now (server allowlist, plus the proxy's models)."""
        return self.catalog.models() if self.catalog else list(self.config.models)

    def runs(self) -> RunManager:
        if "draft" not in self.config.scopes or self.manager is None:
            raise RequestRejected(HTTPStatus.FORBIDDEN, "SCOPE_NOT_ENABLED")
        return self.manager

    def eval_runs(self) -> Any:
        if "evals" not in self.config.scopes or self.evals is None:
            raise RequestRejected(HTTPStatus.FORBIDDEN, "SCOPE_NOT_ENABLED")
        return self.evals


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
    from . import prompt_variants
    from .drafting import PROGRAMS

    ctx.runs()
    models = ctx.models()
    ws = open_workspace(ctx.config)
    try:
        account_id = ws.accounts.for_profile(ctx.config.profile).account_id
        datasets = draftable_datasets(ws, ctx.config)
        variants = {p: [{"name": v["name"], "revision": v["revision"],
                         "description": v["description"], "changed_files": v["changed_files"]}
                        for v in prompt_variants.list_variants(ws.home, account_id, p)]
                    for p in PROGRAMS}
    finally:
        ws.close()
    return HTTPStatus.OK, {
        "account_id": account_id, "profile": ctx.config.profile,
        "models": [{"id": m, "network": m != FAKE_LM} for m in models],
        "models_source": "server allowlist and LiteLLM proxy" if ctx.config.models_from_proxy
        else "server allowlist",
        "proxy_error": ctx.catalog.error if ctx.catalog else None,
        "key_configured": bool(os.environ.get(LITELLM_KEY_ENV, "").strip()),
        "programs": list(PROGRAMS), "default_program": "triage_reply",
        "variants": variants,
        "prompts_scope": "prompts" in ctx.config.scopes,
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
    request = parse_run_request(body, ctx.config, models=ctx.models())
    return HTTPStatus.ACCEPTED, {"run": manager.start(request)}


def _run_cancel(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    return HTTPStatus.OK, {"run": ctx.runs().cancel(args[0])}


def _describe(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    return HTTPStatus.OK, describe(ctx.config)


# ---- programs and prompt variants (control plane) -----------------------------------------
def _strip_bodies(summary: dict[str, Any]) -> dict[str, Any]:
    return {**summary,
            "skills": [{k: v for k, v in s.items() if k != "body"} for s in summary["skills"]],
            "references": [{k: v for k, v in r.items() if k != "body"}
                           for r in summary["references"]]}


def _program_view(data: Any, program: str, *, bodies: bool) -> dict[str, Any]:
    from . import prompt_variants

    summary = _shipped_summary(program)
    release = data.releases() if program == "plan_write" else None
    active = release["active_release"] if release else None
    return {
        "name": program, **(summary if bodies else _strip_bodies(summary)),
        "variants": [v["name"] for v in prompt_variants.list_variants(
            data.ws.home, data.account_id, program)],
        "active_release": active,
        "baseline_runs": ("the active release's instructions with these references"
                          if active else "these shipped prompt files"),
        "note": "The baseline is the shipped files under prompts/ (read-only). Variants are "
                "operator-authored copies stored per account in the runtime home.",
    }


def _shipped_summary(program: str) -> dict[str, Any]:
    from . import prompts

    with prompts.using(None):
        return prompts.program_summary(program)


def _check_program_arg(program: str) -> None:
    from .drafting import PROGRAMS

    if program not in PROGRAMS:
        raise NotFound("unknown program")


def _programs_list(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from .drafting import PROGRAMS

    with _DataScope(ctx.config) as data:
        return HTTPStatus.OK, {"account_id": data.account_id,
                               "programs": [_program_view(data, p, bodies=False)
                                            for p in PROGRAMS]}


def _program_get(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    _check_program_arg(args[0])
    with _DataScope(ctx.config) as data:
        return HTTPStatus.OK, {"account_id": data.account_id,
                               "program": _program_view(data, args[0], bodies=True)}


def _variants_list(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from . import prompt_variants

    _check_program_arg(args[0])
    with _DataScope(ctx.config) as data:
        return HTTPStatus.OK, {"account_id": data.account_id, "program": args[0],
                               "variants": prompt_variants.list_variants(
                                   data.ws.home, data.account_id, args[0])}


def _variant_get(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from . import prompt_variants

    _check_program_arg(args[0])
    revision = int(args[2]) if len(args) > 2 else None
    with _DataScope(ctx.config) as data:
        return HTTPStatus.OK, {"account_id": data.account_id,
                               "variant": prompt_variants.detail(
                                   data.ws.home, data.account_id, args[0], args[1], revision)}


def _variant_write(action: str) -> Handler:
    def handler(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
        from . import prompt_variants

        _check_program_arg(args[0])
        ws = open_workspace(ctx.config)
        try:
            account_id = ws.accounts.for_profile(ctx.config.profile).account_id
            common = {"principal": ctx.config.principal, "account_id": account_id,
                      "program": args[0]}
            if action == "create":
                result = prompt_variants.create(ws, body=body, **common)
                return HTTPStatus.CREATED, {"variant": result}
            if action == "update":
                result = prompt_variants.update(ws, name=args[1], body=body, **common)
            else:
                result = prompt_variants.delete(ws, name=args[1], **common)
            return HTTPStatus.OK, {"variant": result}
        finally:
            ws.close()
    return handler


RUN = r"(run-[0-9a-f]{12})"
PROGRAM = r"([a-z_]{1,40})"
VARIANT = r"([a-z0-9-]{1,40})"
EVAL_RUN = r"(evr-[0-9a-f]{12})"


# ---- evaluation definitions and runs (control plane) ---------------------------------------
def _eval_options(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from . import eval_definitions as ed
    from .drafting import PROGRAMS
    from .sidecar import _variant_label

    with _DataScope(ctx.config) as data:
        lms, variants = set(), set()
        for job in data._job_rows():
            drafts = data.store.drafts(job["job_id"])
            if drafts:
                lms.add(str(drafts[-1]["writer"].get("lm")))
                variants.add(_variant_label(drafts[-1]["writer"]))
        datasets = [{"dataset_id": i["dataset_id"], "input_class": i["input_class"],
                     "stage": i["stage"]} for i in data.imports()]
        writable = "evals" in ctx.config.scopes
        return HTTPStatus.OK, {
            "account_id": data.account_id, "evals_scope": writable,
            "dimensions": list(ed.dimensions()), "default_weights": ed.default_weights(),
            "claims": ed.claim_catalog(),
            "text_rules": [{"rule": k, "label": v} for k, v in ed.TEXT_RULES.items()],
            "limits": {"text_checks": ed.MAX_TEXT_CHECKS, "phrases": ed.MAX_PHRASES,
                       "criteria": ed.MAX_CRITERIA, "question_chars": ed.MAX_QUESTION_CHARS},
            "judge_models": ctx.models() if writable else [],
            "programs": list(PROGRAMS), "lms": sorted(lms), "variants": sorted(variants),
            "datasets": datasets, "labels_configured": ctx.config.labels_file is not None,
            "note": "Evaluations are advisory and never change a draft or a release. The AI "
                    "judge only ever receives approved synthetic drafts.",
        }


def _eval_definitions(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from . import eval_definitions

    with _DataScope(ctx.config) as data:
        return HTTPStatus.OK, {"account_id": data.account_id,
                               "definitions": eval_definitions.list_definitions(
                                   data.ws.home, data.account_id)}


def _eval_definition(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from . import eval_definitions

    revision = int(args[1]) if len(args) > 1 else None
    with _DataScope(ctx.config) as data:
        return HTTPStatus.OK, {"account_id": data.account_id,
                               "definition": eval_definitions.detail(
                                   data.ws.home, data.account_id, args[0], revision)}


def _eval_write(action: str) -> Handler:
    def handler(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
        from . import eval_definitions as ed

        ws = open_workspace(ctx.config)
        try:
            common = {"principal": ctx.config.principal,
                      "account_id": ws.accounts.for_profile(ctx.config.profile).account_id}
            if action == "create":
                return HTTPStatus.CREATED, {"definition": ed.create(ws, body=body, **common)}
            if action == "update":
                result = ed.update(ws, name=args[0], body=body, **common)
            elif action == "approve":
                result = ed.approve(ws, name=args[0], revision=int(args[1]), **common)
            else:
                result = ed.delete(ws, name=args[0], **common)
            return HTTPStatus.OK, {"definition": result}
        finally:
            ws.close()
    return handler


def _eval_runs_list(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from .eval_runs import list_reports

    with _DataScope(ctx.config) as data:
        done = list_reports(data.ws.home, data.account_id)
        account_id = data.account_id
    active = ctx.evals.active() if ctx.evals is not None else []
    known = {r["run_id"] for r in active}
    return HTTPStatus.OK, {"account_id": account_id,
                           "runs": active + [r for r in done if r["run_id"] not in known]}


def _eval_run_get(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from .eval_runs import load_report

    with _DataScope(ctx.config) as data:
        account_id = data.account_id
    if ctx.evals is not None:
        return HTTPStatus.OK, {"run": ctx.evals.get(args[0], account_id)}
    report = load_report(ctx.config.home, account_id, args[0])
    if report is None:
        raise NotFound("unknown evaluation run")
    return HTTPStatus.OK, {"run": report}


def _eval_run_start(ctx: ApiContext, args: tuple[str, ...], body: Any) -> tuple[int, dict]:
    from .eval_runs import parse_request

    manager = ctx.eval_runs()
    return HTTPStatus.ACCEPTED, {"run": manager.start(parse_request(body, ctx.models()))}


EVAL = r"([a-z0-9-]{1,40})"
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
    Operation("programs.list", "GET", "/v1/programs", "read",
              "Drafting programs: their shipped prompt files (skills, references, digests), "
              "variant names and the active release.", _programs_list),
    Operation("programs.get", "GET", "/v1/programs/" + PROGRAM, "read",
              "One program's shipped prompt files, with their text.", _program_get),
    Operation("variants.list", "GET", "/v1/programs/" + PROGRAM + "/variants", "read",
              "Prompt variants of one program (current revision, changed files).",
              _variants_list),
    Operation("variants.get", "GET", "/v1/programs/" + PROGRAM + "/variants/" + VARIANT, "read",
              "One variant: its current files, prompt summary and revision history.",
              _variant_get),
    Operation("variants.revision", "GET",
              "/v1/programs/" + PROGRAM + "/variants/" + VARIANT + r"/revisions/(\d{1,6})",
              "read", "One stored revision of a variant (also of a deleted one).", _variant_get),
    Operation("variants.create", "POST", "/v1/programs/" + PROGRAM + "/variants", "prompts",
              "Create a variant: {name, description?, from?: baseline|<variant>, "
              "files?: {path: text}}. Validated like the shipped files; returns 201.",
              _variant_write("create")),
    Operation("variants.update", "PUT", "/v1/programs/" + PROGRAM + "/variants/" + VARIANT,
              "prompts", "New immutable revision: {base_revision, description?, "
              "files?: {path: text}}; a stale base_revision is refused (409).",
              _variant_write("update")),
    Operation("variants.delete", "DELETE", "/v1/programs/" + PROGRAM + "/variants/" + VARIANT,
              "prompts", "Retire a variant; its revisions stay for the drafts that used them.",
              _variant_write("delete")),
    Operation("runs.options", "GET", "/v1/runs/options", "draft",
              "What a run may use: allowed models, programs, datasets, batch limit.",
              _run_options),
    Operation("runs.list", "GET", "/v1/runs", "draft",
              "Recent runs (metadata only).", _run_list),
    Operation("runs.get", "GET", "/v1/runs/" + RUN, "draft",
              "One run: status, counts, per-thread job IDs and error codes.", _run_get),
    Operation("runs.start", "POST", "/v1/runs", "draft",
              "Start a drafting run: {dataset_id, program, lm, scope: batch|thread, "
              "limit | thread_id, variant?}. Returns 202 with the run.", _run_start),
    Operation("runs.cancel", "POST", "/v1/runs/" + RUN + "/cancel", "draft",
              "Cancel a run between threads.", _run_cancel),
    Operation("evals.options", "GET", "/v1/evals/options", "read",
              "What an evaluation definition may use: rubric dimensions and default weights, "
              "prohibited claims, text-check rules, limits, judge models and run filters.",
              _eval_options),
    Operation("evals.definitions.list", "GET", "/v1/evals/definitions", "read",
              "Evaluation definitions: the built-in default and operator-authored ones.",
              _eval_definitions),
    Operation("evals.definitions.get", "GET", "/v1/evals/definitions/" + EVAL, "read",
              "One definition: its current revision's content and approval history.",
              _eval_definition),
    Operation("evals.definitions.revision", "GET",
              "/v1/evals/definitions/" + EVAL + r"/revisions/(\d{1,6})", "read",
              "One stored revision of a definition (also of a deleted one).",
              _eval_definition),
    Operation("evals.definitions.create", "POST", "/v1/evals/definitions", "evals",
              "Create a definition: {name, description?, from?: default|<name>, "
              "definition?}. Revision 1 starts unapproved; returns 201.",
              _eval_write("create")),
    Operation("evals.definitions.update", "PUT", "/v1/evals/definitions/" + EVAL, "evals",
              "New immutable, unapproved revision: {base_revision, description?, "
              "definition?}; a stale base_revision is refused (409).", _eval_write("update")),
    Operation("evals.definitions.approve", "POST",
              "/v1/evals/definitions/" + EVAL + r"/revisions/(\d{1,6})/approve", "evals",
              "Approve one revision for runs (self-approval allowed and recorded).",
              _eval_write("approve")),
    Operation("evals.definitions.delete", "DELETE", "/v1/evals/definitions/" + EVAL, "evals",
              "Retire a definition; its revisions and run reports stay.",
              _eval_write("delete")),
    Operation("evals.runs.list", "GET", "/v1/evals/runs", "read",
              "Evaluation runs: active ones and stored reports (summaries).", _eval_runs_list),
    Operation("evals.runs.get", "GET", "/v1/evals/runs/" + EVAL_RUN, "read",
              "One evaluation run: summary and per-job results (codes and numbers).",
              _eval_run_get),
    Operation("evals.runs.start", "POST", "/v1/evals/runs", "evals",
              "Evaluate existing drafts: {definition, revision?, dataset_id?, program?, lm?, "
              "variant?, judge_lm?, limit?}. Returns 202 with the run.", _eval_run_start),
)
BY_NAME = {op.name: op for op in CATALOG}
BODY_OPS = frozenset({"runs.start", "variants.create", "variants.update",
                      "evals.definitions.create", "evals.definitions.update",
                      "evals.runs.start"})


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
    except VariantRejected as exc:  # the prompt-file rule is safe to show the operator
        return exc.status, {"error": exc.code, "detail": exc.detail}
    except EvalRejected as exc:  # the definition rule is safe to show the operator
        return exc.status, {"error": exc.code, "detail": exc.detail}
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
        scopes = self.ctx.config.scopes
        methods = ["GET"]
        if scopes & {"draft", "prompts", "evals"}:
            methods.append("POST")
        if scopes & {"prompts", "evals"}:
            methods += ["PUT", "DELETE"]
        return ", ".join(methods)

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
                    else self._allow + " only"}, {"Allow": self._allow})

    do_PATCH = do_OPTIONS = do_HEAD = do_TRACE = do_CONNECT = _reject_method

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
        self._write("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._write("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._write("DELETE")

    def _write(self, method: str) -> None:
        if method not in self._allow.split(", "):
            self._reject_method()  # a read-only server answers GET only
            return
        path = urlsplit(self.path).path
        if not self._authorised():
            return
        found = match(method, path)
        if found is None:
            self._send(HTTPStatus.NOT_FOUND, {"error": "unknown route"})
            return
        name = found[0].name
        limit = (MAX_VARIANT_BODY_BYTES if name.startswith(("variants.", "evals.definitions."))
                 else MAX_BODY_BYTES)
        try:
            body = self._read_json(limit) if name in BODY_OPS else None
        except RequestRejected as exc:
            self._send(exc.status, {"error": exc.code})
            return
        self._send(*invoke(self.ctx, found[0], found[1], body))

    def _read_json(self, limit: int) -> Any:
        content_type = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise RequestRejected(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "JSON_REQUIRED")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST") from None
        if length > limit:
            raise RequestRejected(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "INVALID_REQUEST")
        if length <= 0:
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST")
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RequestRejected(HTTPStatus.BAD_REQUEST, "INVALID_REQUEST") from None


def make_context(config: ApiConfig, manager: RunManager | None = None,
                 evals: Any = None) -> ApiContext:
    from .eval_runs import EvalRunManager

    config.validate()
    if "draft" in config.scopes and manager is None:
        manager = RunManager(config)
    if "evals" in config.scopes and evals is None:
        evals = EvalRunManager(config)
    catalog = ModelCatalog(config.models, config.models_from_proxy) if (
        config.scopes & {"draft", "evals"}) else None
    return ApiContext(config=config, manager=manager, catalog=catalog, evals=evals)


def make_server(config: ApiConfig, port: int = DEFAULT_PORT, host: str = LOOPBACK, *,
                manager: RunManager | None = None, evals: Any = None) -> ThreadingHTTPServer:
    """A threading HTTP server on ``127.0.0.1`` only (anything else is refused)."""
    if host != LOOPBACK:
        raise ValueError(f"The ReplyOps API binds to {LOOPBACK} only.")
    ctx = make_context(config, manager, evals)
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
    extra = (f"; models: {', '.join(config.models)}"
             + (" + the LiteLLM proxy's models" if config.models_from_proxy else "")
             ) if config.scopes & {"draft", "evals"} else ""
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
    parser.add_argument("--scope", action="append", choices=["draft", "prompts", "evals"],
                        dest="scopes",
                        help="Also enable a scope, repeatable: draft (drafting runs), "
                             "prompts (create, update and delete prompt variants) or evals "
                             "(author, approve and run evaluation definitions); read is "
                             "always on")
    parser.add_argument("--model", action="append", dest="models",
                        help="With --scope draft or evals: an allowed model (drafting, or the "
                             "AI judge), repeatable: 'fake' or 'litellm/<model>' "
                             "(default: fake only)")
    parser.add_argument("--models-from-proxy", action="store_true",
                        help="With --scope draft or evals: also allow every model the "
                             "LiteLLM proxy serves (listed by the server with "
                             "LITELLM_MASTER_KEY)")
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
    hosted = any(m != FAKE_LM for m in models) or args.models_from_proxy
    if scopes & {"draft", "evals"} and hosted and not dspy_available():
        print("Refused: --scope draft or evals with a litellm/ model needs DSPy, which this "
              "Python environment lacks (DSPY_UNAVAILABLE). Serve from the 090-prompt-evolution-lab "
              "environment (uv run replyops serve ...) or install its dspy group.",
              file=sys.stderr)
        return 2
    config = ApiConfig(
        profile=require_id(profile, "profile"), home=home, state_db=state_db,
        labels_file=Path(args.labels).expanduser().resolve() if args.labels else None,
        token_file=resolve_token_file(), principal=os_principal(), scopes=scopes,
        models=models, max_limit=args.max_limit, models_from_proxy=args.models_from_proxy)
    return serve(config, args.port, args.host)
