# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Operator-only ReplyOps commands (never model-callable).

Inside Hermes (PersonaDesk plugin setting ``replyops: true``) these run as
``hermes -p <profile> replyops <command>``; the account comes from the active profile and the
operator is the local OS account (:func:`replyops.identity.os_principal`, never an environment
variable) listed in ``config/operators.json``. The standalone console
script ``replyops --profile <profile> <command>`` runs the same handlers for tests and labs.

Commands: ``digest``, ``import``, ``declare``, ``approve``, ``list``, ``status``,
``fake-draft`` (Phase 1 baseline), ``draft`` (Phase 2 DSPy planner -> writer, or
``--program triage_reply``; offline fake LM by default), ``revise``, ``review``, ``show``,
``history``, ``correct``, ``approve-correction``, ``purge``, ``withdraw``, ``config-pin``,
and Phase 3 ``split``, ``convert``,
``conversion-status`` (alias ``gates``), ``approve-conversion``, ``convert-correction`` and
``replay``, and Phase 4 ``optimize``, ``opt-status``, ``evaluate``, ``release-candidate``,
``promote``, ``rollback``, ``revoke-release`` and ``releases``. Nothing here sends mail. Only
``draft --lm litellm/<model>`` calls a networked model (production drafting); every learning
command runs offline.

``serve`` and ``api`` expose the ReplyOps API (:mod:`replyops.api`), the one operation catalog
shared by every client: ``serve`` is its HTTP transport on ``127.0.0.1`` (used by the WebUI
ReplyOps panel and other local systems; ``--scope draft`` enables drafting runs), ``api``
calls one operation in-process.

The standalone script also has ``replyops demo`` (:mod:`replyops.demo`), a scripted
single-user walkthrough with a simulated second operator in its own demo home. It is not part
of :func:`setup_parser`, so Hermes never exposes it, and a demo home opened here is read-only.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import conversion, corrections, drafter, drafting, identity, service, splits
from .accounts import require_id
from .errors import ReplyOpsError
from .mapping import load_mapping
from .paths import replyops_home, restrict_sqlite, shared_umask
from .records import sha256_bytes
from .registry import Workspace


@dataclass
class CommandContext:
    profile: str | None
    principal: str
    workspace_factory: Callable[..., Workspace]  # accepts verify_config=False
    store_factory: Callable[[], Any]
    out: Callable[[str], None] = print
    home: Path | None = None  # runtime home for serve/api (default: REPLYOPS_HOME or artifacts/)
    state_db: Path | None = None  # job ledger for serve/api (default: from store_factory)


def setup_parser(parser: argparse.ArgumentParser) -> None:
    subs = parser.add_subparsers(dest="ro_command")
    digest = subs.add_parser("digest", help="Print a file's SHA-256 (to confirm a declaration)")
    digest.add_argument("file")

    imp = subs.add_parser("import", help="Import CSV/JSON/JSONL; default classification: real")
    imp.add_argument("file")
    imp.add_argument("--mapping", required=True, help="Field mapping manifest (JSON)")
    imp.add_argument("--declare", help="Explicit declaration: real or synthetic")
    imp.add_argument("--confirm-digest", help="SHA-256 of the file, required with --declare")
    imp.add_argument("--provenance", help="Provenance manifest (JSON), required for synthetic")

    dec = subs.add_parser("declare", help="Declare an undeclared import real or synthetic")
    dec.add_argument("dataset")
    dec.add_argument("--class", dest="declared_class", required=True)
    dec.add_argument("--confirm-digest", required=True)
    dec.add_argument("--provenance")

    app = subs.add_parser("approve", help="Approve a validated synthetic import (not your own)")
    app.add_argument("dataset")
    app.add_argument("--confirm-digest", required=True, help="The import's records_digest")

    subs.add_parser("list", help="List this account's datasets (metadata only)")
    status = subs.add_parser("status", help="Show one dataset (metadata only)")
    status.add_argument("dataset")

    fake = subs.add_parser("fake-draft", help="Offline fake draft of a real (production mode) or "
                           "approved synthetic thread")
    fake.add_argument("dataset")
    fake.add_argument("--thread", required=True)

    dsp = subs.add_parser("draft", help="DSPy planner -> writer draft (offline fake LM, or "
                          "--lm) of a thread of a real import (production mode) or an approved "
                          "synthetic dataset, cut off at the target message")
    dsp.add_argument("dataset")
    dsp.add_argument("--thread", required=True)
    dsp.add_argument("--message", help="Target incoming message (default: latest incoming)")
    dsp.add_argument("--lm", default="fake",
                     help="Drafting LM: 'fake' (offline, default) or 'litellm/<model>' (a model "
                          "on the LiteLLM proxy at REPLYOPS_LITELLM_BASE, key from "
                          "LITELLM_MASTER_KEY; networked, production drafting only)")
    dsp.add_argument("--program", choices=list(drafting.PROGRAMS), default="plan_write",
                     help="plan_write (DSPy planner -> writer, default; uses an active release) "
                          "or triage_reply (one call, strict JSON reply: priority, tags, "
                          "subject, body; baseline "
                          "from the prompt skill prompts/replyops-triage-reply/SKILL.md)")
    dsp.add_argument("--variant", help="A prompt variant of the program to draft with "
                                       "(see: replyops api variants.list <program>)")

    show = subs.add_parser("show", help="Show a ReplyOps job's draft for operator review")
    show.add_argument("job")

    revise = subs.add_parser("revise", help="Add a revision; must name the latest draft hash")
    revise.add_argument("job")
    revise.add_argument("--expected-hash", required=True)
    revise.add_argument("--body-file", required=True, help="UTF-8 file with the revised body")
    revise.add_argument("--reason")

    review = subs.add_parser("review", help="Approve or reject the exact draft revision")
    review.add_argument("job")
    review.add_argument("--draft-hash", required=True)
    review.add_argument("--decision", choices=["approve", "reject"], required=True)
    review.add_argument("--reason")

    history = subs.add_parser("history", help="Revisions, reviews, corrections (metadata only)")
    history.add_argument("job")

    correct = subs.add_parser("correct", help="Record a correction (default real: quarantined)")
    correct.add_argument("job")
    correct.add_argument("--draft-hash", required=True, help="Revision the correction is about")
    correct.add_argument("--text-file", required=True, help="UTF-8 correction text")
    correct.add_argument("--reason-code", required=True, choices=list(corrections.REASON_CODES))
    correct.add_argument("--declare", help="Explicit declaration: real or synthetic")
    correct.add_argument("--confirm-digest", help="SHA-256 of the text file, with --declare")
    correct.add_argument("--provenance", help="Provenance manifest (JSON), for synthetic")

    appc = subs.add_parser("approve-correction",
                           help="Approve a validated synthetic correction (not your own)")
    appc.add_argument("correction")
    appc.add_argument("--confirm-digest", required=True, help="The correction's text_digest")

    pin = subs.add_parser("config-pin", help="Re-pin a changed accounts/operators config "
                          "(an operator of the currently pinned allowlist only)")
    pin.add_argument("--confirm-digest", required=True,
                     help="config_digest reported by the CONFIG_CHANGED refusal")

    withdraw = subs.add_parser("withdraw", help="Withdraw a pending/approved synthetic import "
                               "or correction (re-classified real; files deleted)")
    withdraw.add_argument("handle", help="imp-... or cor-...")
    withdraw.add_argument("--confirm-digest", required=True,
                          help="The import's file_digest or the correction's text_digest")

    spl = subs.add_parser("split", help="Assign source families to train/validation/sealed "
                          "test (a quarantined real import; before any conversion; immutable)")
    spl.add_argument("dataset")
    spl.add_argument("--fractions", help="train,validation,test (default 0.6,0.2,0.2)")
    spl.add_argument("--domain", choices=list(conversion.DOMAINS), default="email",
                     help="Conversion recipe frozen with the split: email (template + Faker, "
                          "default) or helpdesk (enum spec -> generator LM)")
    spl.add_argument("--generator-lm", help="Helpdesk only, required: the generator LM frozen "
                     "with the split ('fake' or litellm/<model>); both conversions use it")

    conv = subs.add_parser("convert", help="Convert one scope of a split real import into a "
                           "candidate synthetic dataset (the split's recipe: template + Faker, or "
                           "helpdesk enum spec -> generator LM; all gates)")
    conv.add_argument("dataset")
    conv.add_argument("--scope", choices=sorted(conversion.SCOPES), required=True,
                      help="development (train+validation) or sealed_test (separate operator)")
    conv.add_argument("--attempt-cap", type=int,
                      help="Lower total attempt cap (at most ceil(N/0.8))")
    conv.add_argument("--labels", help="Helpdesk splits only: enum-only labels file (JSON, "
                      "replyops.helpdesk_labels/1, e.g. from scripts/prepare_hf_tickets.py)")
    conv.add_argument("--generator-lm", help="Helpdesk splits only, optional: must equal the "
                      "generator LM frozen with the split (GENERATOR_LM_MISMATCH otherwise); "
                      "omit it to use the frozen one")

    for name in ("conversion-status", "gates"):
        cst = subs.add_parser(name, help="Gate report, budget ledger, family outcomes "
                              "(codes and counts only)")
        cst.add_argument("conversion")

    apc = subs.add_parser("approve-conversion",
                          help="Approve a candidate conversion (not your own)")
    apc.add_argument("conversion")
    apc.add_argument("--confirm-digest", required=True,
                     help="The converted dataset's records_digest")
    apc.add_argument("--accept-incomplete", action="store_true",
                     help="Explicitly accept a reduced dataset (rejected/excluded families)")

    cvc = subs.add_parser("convert-correction",
                          help="Derive a generic synthetic correction from a quarantined one")
    cvc.add_argument("correction")

    rpl = subs.add_parser("replay", help="Point-in-time replay of an approved converted "
                          "dataset with the offline fake LM (metadata-only report)")
    rpl.add_argument("dataset")
    rpl.add_argument("--split", choices=list(splits.SPLITS))
    rpl.add_argument("--sealed-evaluation", action="store_true",
                     help="Required to replay sealed test cases; the exposure is recorded")
    rpl.add_argument("--program", choices=list(drafting.PROGRAMS), default="plan_write",
                     help="triage_reply also scores priority/tag accuracy against the helpdesk "
                          "spec and the reply rubric on the body")

    opt = subs.add_parser("optimize", help="Phase 4: bounded GEPA job on the writer "
                          "instructions (approved synthetic learning cases only; offline fake "
                          "LM and fake reflection; needs learning_consent)")
    opt.add_argument("--max-metric-calls", type=int, help="Program rollouts (default 100)")
    opt.add_argument("--max-reflection-calls", type=int, help="Proposals (default 3)")
    opt.add_argument("--max-seconds", type=int, help="Wall-clock deadline (default 900)")
    opt.add_argument("--seed", type=int, default=17)

    ost = subs.add_parser("opt-status", help="Optimization job status, budget, usage, cost "
                          "ledger and candidate instruction diff")
    ost.add_argument("job", nargs="?")

    evl = subs.add_parser("evaluate", help="Independent evaluation (not the optimizer's "
                          "operator) of a completed job's frozen candidate vs its baseline on an "
                          "approved sealed-test dataset; records the exposure first")
    evl.add_argument("job")
    evl.add_argument("--dataset", required=True, help="Approved sealed-test converted dataset")
    evl.add_argument("--seed", type=int, default=17)

    rc = subs.add_parser("release-candidate", help="Create a dspy_program release candidate "
                         "from a completed job and its evaluation")
    rc.add_argument("job")
    rc.add_argument("--evaluation", required=True)

    prm = subs.add_parser("promote", help="Promote a program release (not its creator; needs a "
                          "retained independent evaluation)")
    prm.add_argument("release")

    subs.add_parser("rollback", help="Re-activate the previous program release")
    rvk = subs.add_parser("revoke-release", help="Revoke a program release (never re-activated; "
                          "if active, falls back to the previous one or the baseline)")
    rvk.add_argument("release")
    rvk.add_argument("--reason", default="revoked")
    subs.add_parser("releases", help="Program releases, the active one and the release audit")

    purge = subs.add_parser("purge", help="Delete a quarantined real import or correction")
    purge.add_argument("handle", help="imp-... or cor-...")
    purge.add_argument("--confirm-digest", required=True,
                       help="The import's file_digest or the correction's text_digest")

    from .api import BY_NAME, add_serve_arguments

    srv = subs.add_parser("serve", help="Serve the ReplyOps API over HTTP on 127.0.0.1 "
                                        "(read scope; --scope draft enables runs)")
    add_serve_arguments(srv)
    api = subs.add_parser("api", help="Call one ReplyOps API operation in-process "
                                      "(the same catalog as replyops serve)")
    api.add_argument("operation", choices=sorted(BY_NAME),
                     help="Operation name (see: replyops api api.describe)")
    api.add_argument("args", nargs="*", help="Path arguments of the operation (IDs)")
    api.add_argument("--json", dest="body",
                     help="JSON request body (runs.start, variants.*, evals.*)")
    api.add_argument("--json-file", help="Read the JSON request body from this file")
    api.add_argument("--prompt-file", action="append", default=[], metavar="PATH=FILE",
                     help="variants.create/update: set prompt file PATH (relative to prompts/, "
                          "e.g. replyops-triage-reply/SKILL.md) to the text of FILE; repeatable")
    api.add_argument("--labels", help="labels.json for triage.evaluation")
    api.add_argument("--no-wait", action="store_true",
                     help="runs.start / evals.runs.start: return at once instead of waiting")


def _emit(cc: CommandContext, payload: Any) -> None:
    cc.out(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def ledger_path(store_factory: Callable[[], Any]) -> Path:
    """The file behind the job ledger a store factory opens (Hermes: the plugin database)."""
    store = store_factory()
    try:
        row = store.conn.execute("PRAGMA database_list").fetchone()
    finally:
        store.conn.close()
    if row is None or not row[2]:
        raise ValueError("The job ledger is not a file; pass --state-db.")
    return Path(row[2])


def _api_command(cc: CommandContext, args: argparse.Namespace) -> int:
    """``serve`` (HTTP transport) and ``api`` (in-process call) of :mod:`replyops.api`."""
    from . import api

    home = (cc.home or replyops_home(None)).resolve()
    state_db = cc.state_db or ledger_path(cc.store_factory)
    if args.ro_command == "serve":
        return api.run_serve(args, profile=cc.profile, home=home, state_db=state_db)
    op = api.BY_NAME[args.operation]
    body = (json.loads(args.body) if args.body else
            json.loads(Path(args.json_file).read_text(encoding="utf-8-sig"))
            if args.json_file else None)
    for item in args.prompt_file:
        relative, sep, file = item.partition("=")
        if not sep or not relative or not file:
            raise ValueError("--prompt-file takes PATH=FILE.")
        body = body if isinstance(body, dict) else {}
        body.setdefault("files", {})[relative] = Path(file).read_text(encoding="utf-8-sig")
    lm = body.get("lm") if isinstance(body, dict) else None
    judge_lm = body.get("judge_lm") if isinstance(body, dict) else None
    # In-process, the operator may use any well-formed model, as with ``replyops draft --lm``.
    models = tuple(dict.fromkeys(m for m in (lm, judge_lm, api.FAKE_LM)
                                 if isinstance(m, str) and api.valid_model(m)))
    config = api.ApiConfig(
        profile=require_id(cc.profile, "profile"), home=home, state_db=state_db,
        token_file=home / "unused-in-process.token", principal=cc.principal,
        labels_file=Path(args.labels).resolve() if args.labels else None,
        scopes=frozenset({"read", "draft", "prompts", "evals"}), models=models,
        max_limit=api.HARD_MAX_LIMIT)
    ctx = api.make_context(config)
    status, payload = api.invoke(ctx, op, tuple(args.args), body)
    if op.name == "runs.start" and status == 202 and not args.no_wait:
        payload = {"run": ctx.manager.wait(payload["run"]["run_id"], timeout=24 * 3600)}
        status = 200
    if op.name == "evals.runs.start" and status == 202 and not args.no_wait:
        payload = {"run": ctx.evals.wait(payload["run"]["run_id"], timeout=24 * 3600)}
        status = 200
    _emit(cc, {"status": int(status), **payload})
    return 0 if status < 400 else 2


def _json_file(path: str | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Provenance is not valid JSON (line {exc.lineno}).") from None
    return value


def _labels_file(path: str | None) -> Any:
    if path is None:
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Labels file is not valid JSON (line {exc.lineno}).") from None


def _ledger_errors() -> tuple[type[Exception], ...]:
    try:
        from hermes_plugin.store import InvalidTransition
    except ImportError:  # the ledger is not importable: nothing of its kind can be raised
        return ()
    return (InvalidTransition,)


def dispatch(cc: CommandContext, args: argparse.Namespace) -> int:
    """Run one command; every expected failure becomes an explicit, content-free code."""
    try:
        return _dispatch(cc, args)
    except ReplyOpsError as exc:
        _emit(cc, exc.as_dict())
        return 2
    except sqlite3.IntegrityError:
        _emit(cc, {"ok": False, "error": "CONFLICT",
                   "message": "A concurrent change conflicted with this command; retry."})
        return 2
    except sqlite3.OperationalError:
        _emit(cc, {"ok": False, "error": "REGISTRY_BUSY",
                   "message": "The registry or ledger is busy or unavailable; retry."})
        return 2
    except _ledger_errors():
        _emit(cc, {"ok": False, "error": "INVALID_STATE",
                   "message": "The job changed state concurrently or does not allow this."})
        return 2
    except (ValueError, KeyError, OSError) as exc:
        _emit(cc, {"ok": False, "error": type(exc).__name__, "message": str(exc)})
        return 2


def _dispatch(cc: CommandContext, args: argparse.Namespace) -> int:
    command = getattr(args, "ro_command", None)
    if command is None:
        cc.out("Usage: replyops {digest,import,declare,approve,list,status,fake-draft,draft,"
               "show,revise,review,history,correct,approve-correction,purge,withdraw,"
               "config-pin,split,convert,conversion-status,gates,approve-conversion,"
               "convert-correction,replay,optimize,opt-status,evaluate,release-candidate,"
               "promote,rollback,revoke-release,releases,serve,api} ...")
        return 1
    if command == "config-pin":
        ws = cc.workspace_factory(verify_config=False)
        try:
            ws.accounts.for_profile(cc.profile)
            _emit(cc, ws.repin_config(cc.principal, args.confirm_digest))
            return 0
        finally:
            ws.close()
    if command in ("serve", "api"):
        return _api_command(cc, args)
    ws = cc.workspace_factory()
    try:
        account = ws.accounts.for_profile(cc.profile)
        account_id = account.account_id
        if command == "digest":
            _emit(cc, {"ok": True, "sha256": sha256_bytes(Path(args.file).read_bytes())})
            return 0
        if command == "import":
            result = service.import_file(
                ws, principal=cc.principal, account_id=account_id,
                data=Path(args.file).read_bytes(), mapping=load_mapping(Path(args.mapping)),
                declare=args.declare, confirm_digest=args.confirm_digest,
                provenance=_json_file(args.provenance))
        elif command == "declare":
            result = service.declare_import(
                ws, principal=cc.principal, account_id=account_id, import_id=args.dataset,
                declared_class=args.declared_class, confirm_digest=args.confirm_digest,
                provenance=_json_file(args.provenance))
        elif command == "approve":
            result = service.approve_import(
                ws, principal=cc.principal, account_id=account_id, import_id=args.dataset,
                confirm_digest=args.confirm_digest)
        elif command == "list":
            result = service.list_datasets(ws, principal=cc.principal, account_id=account_id)
        elif command == "status":
            ws.authorize(cc.principal, account_id, "status", args.dataset)
            result = service.dataset_view(ws, ws.get_import(args.dataset, account_id))
        elif command == "approve-correction":
            result = corrections.approve_correction(
                ws, principal=cc.principal, account_id=account_id,
                correction_id=args.correction, confirm_digest=args.confirm_digest)
        elif command == "split":
            result = conversion.assign_split(
                ws, principal=cc.principal, account_id=account_id, import_id=args.dataset,
                fractions=splits.parse_fractions(args.fractions), domain=args.domain,
                generator_lm=args.generator_lm)
        elif command == "convert":
            result = conversion.convert(
                ws, principal=cc.principal, account_id=account_id, import_id=args.dataset,
                scope=args.scope, attempt_cap=args.attempt_cap,
                labels=_labels_file(args.labels), generator_lm=args.generator_lm)
        elif command in ("conversion-status", "gates"):
            result = conversion.conversion_status(
                ws, principal=cc.principal, account_id=account_id,
                conversion_id=args.conversion)
        elif command == "approve-conversion":
            result = conversion.approve_conversion(
                ws, principal=cc.principal, account_id=account_id,
                conversion_id=args.conversion, confirm_digest=args.confirm_digest,
                accept_incomplete=args.accept_incomplete)
        elif command == "convert-correction":
            result = conversion.convert_correction(
                ws, principal=cc.principal, account_id=account_id,
                correction_id=args.correction)
        elif command == "replay":
            from .replay import replay

            result = replay(ws, principal=cc.principal, account_id=account_id,
                            dataset_id=args.dataset, split=args.split,
                            sealed_evaluation=args.sealed_evaluation, program=args.program)
        elif command == "optimize":
            from .optimizer import optimize

            result = optimize(ws, principal=cc.principal, account_id=account_id,
                              seed=args.seed, max_metric_calls=args.max_metric_calls,
                              max_reflection_calls=args.max_reflection_calls,
                              max_seconds=args.max_seconds)
        elif command == "opt-status":
            from .optimizer import opt_status

            result = opt_status(ws, principal=cc.principal, account_id=account_id,
                                job_id=args.job)
        elif command == "evaluate":
            from .evaluation import evaluate

            result = evaluate(ws, principal=cc.principal, account_id=account_id,
                              job_id=args.job, dataset_id=args.dataset, seed=args.seed)
        elif command in ("release-candidate", "promote", "rollback", "revoke-release",
                         "releases"):
            from . import program_release as pr

            if command == "release-candidate":
                result = pr.release_candidate(ws, principal=cc.principal, account_id=account_id,
                                              job_id=args.job, evaluation_id=args.evaluation)
            elif command == "promote":
                result = pr.promote(ws, principal=cc.principal, account_id=account_id,
                                    release_id=args.release)
            elif command == "rollback":
                result = pr.rollback(ws, principal=cc.principal, account_id=account_id)
            elif command == "revoke-release":
                result = pr.revoke_release(ws, principal=cc.principal, account_id=account_id,
                                           release_id=args.release, reason=args.reason)
            else:
                result = pr.list_program_releases(ws, principal=cc.principal,
                                                  account_id=account_id)
        elif command == "purge":
            result = corrections.purge(ws, principal=cc.principal, account_id=account_id,
                                       handle=args.handle, confirm_digest=args.confirm_digest,
                                       store=cc.store_factory())
        elif command == "withdraw":
            result = corrections.withdraw(ws, principal=cc.principal, account_id=account_id,
                                          handle=args.handle, confirm_digest=args.confirm_digest,
                                          store=cc.store_factory())
        else:
            ws.authorize(cc.principal, account_id, command, getattr(args, "job", None))
            store = cc.store_factory()
            if command == "fake-draft":
                result = drafter.draft_thread(
                    ws, store, principal=cc.principal, account_id=account_id,
                    dataset_id=args.dataset, thread_id=args.thread)
            elif command == "show":
                job = drafter.owned_job(store, args.job, account_id, ws, cc.principal)
                draft = store.latest_draft(job["job_id"])
                result = {"job": drafter.job_receipt(store, job, ws),
                          "draft": None if draft is None else {
                              k: draft[k] for k in ("draft_id", "revision", "body", "evidence",
                                                    "uncertainties", "blocked_actions",
                                                    "writer", "artifact_hash")}}
            elif command == "draft":
                from .dspy_program import production_lm
                from .triage_reply import resolve_lm

                result = drafting.draft_reply(
                    ws, store, principal=cc.principal, account_id=account_id,
                    dataset_id=args.dataset, thread_id=args.thread, message_id=args.message,
                    lm=resolve_lm(args.lm) if args.program == "triage_reply"
                    else production_lm(args.lm), program=args.program, variant=args.variant)
            elif command == "revise":
                result = drafting.revise_draft(
                    ws, store, principal=cc.principal, account_id=account_id, job_id=args.job,
                    expected_hash=args.expected_hash,
                    body=Path(args.body_file).read_text(encoding="utf-8-sig"),
                    reason=args.reason)
            elif command == "review":
                result = drafting.review_draft(
                    ws, store, principal=cc.principal, account_id=account_id, job_id=args.job,
                    presented_hash=args.draft_hash, decision=args.decision, reason=args.reason)
            elif command == "history":
                result = drafting.draft_history(ws, store, principal=cc.principal,
                                                account_id=account_id, job_id=args.job)
            elif command == "correct":
                result = corrections.submit_correction(
                    ws, store, principal=cc.principal, account_id=account_id, job_id=args.job,
                    draft_hash=args.draft_hash, data=Path(args.text_file).read_bytes(),
                    reason_code=args.reason_code, declare=args.declare,
                    confirm_digest=args.confirm_digest, provenance=_json_file(args.provenance))
            else:
                raise ValueError(f"Unknown command {command}")
        _emit(cc, result)
        return 0
    finally:
        ws.close()


def main(argv: list[str] | None = None) -> int:
    """Standalone entry point (no Hermes): ``replyops --profile ro-demo import ...``."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["demo"]:
        from .demo import main as demo_main

        return demo_main(argv[1:])
    parser = argparse.ArgumentParser(
        prog="replyops", description=__doc__.split("\n\n")[0],
        epilog="Also: replyops demo [--home NAME] [--keep] [--step], a scripted single-user "
               "walkthrough with a simulated second operator (docs: WALKTHROUGH.md).")
    parser.add_argument("--profile", required=True, help="Account profile (as in hermes -p)")
    parser.add_argument("--home", help="Runtime home (default: REPLYOPS_HOME or artifacts/)")
    parser.add_argument("--state-db", help="Job ledger SQLite (default: <home>/state/<profile>.db)")
    setup_parser(parser)
    args = parser.parse_args(argv)
    profile = require_id(args.profile, "profile")

    def workspace(verify_config: bool = True) -> Workspace:
        from .demo import config_for_home

        home = replyops_home(args.home)
        demo_config = config_for_home(home)
        ws = Workspace.open(home, demo_config, verify_config=verify_config)
        if demo_config is not None and not ws.is_demo:
            ws.close()
            raise ReplyOpsError("DEMO_MARKER_INVALID",
                                "This home has a demo marker but is not a demo registry.")
        return ws

    def store():
        from hermes_plugin.store import open_store  # PersonaDesk's ledger (path dependency)

        db = Path(args.state_db) if args.state_db else (
            replyops_home(args.home) / "state" / f"{profile}.db")
        ledger = open_store(db)
        restrict_sqlite(db)  # 0600, or 0660 in a group-shared home (SQLite's default is 0644)
        return ledger

    if args.ro_command is not None:
        shared_umask(replyops_home(args.home))  # group-shared home: operator-group writable
    cc = CommandContext(profile=profile, principal=identity.os_principal(),
                        workspace_factory=workspace, store_factory=store,
                        home=replyops_home(args.home),
                        state_db=Path(args.state_db) if args.state_db else (
                            replyops_home(args.home) / "state" / f"{profile}.db"))
    return dispatch(cc, args)


if __name__ == "__main__":
    sys.exit(main())
