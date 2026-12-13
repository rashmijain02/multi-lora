# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 2 draft lifecycle: DSPy draft, immutable revisions, hash-bound reviews, history.

All records live in PersonaDesk's job/draft/review ledger (one approval authority):

* ``draft_reply`` runs the two-stage program (:mod:`replyops.dspy_program`), or with
  ``program="triage_reply"`` the one-call baseline (:mod:`replyops.triage_reply`, strict JSON
  priority/tag/body; the labels are stored in the draft's writer record), on the
  point-in-time context of one approved synthetic snapshot thread and saves revision 1;
* ``revise_draft`` appends revision n+1 only if the operator presents the latest revision's
  hash (optimistic concurrency); a stale hash is rejected, never merged. Any new revision
  re-opens the job, so an earlier approval stops applying;
* ``review_draft`` approves or rejects exactly the presented hash, atomically;
* ``draft_history`` lists every revision, review, and correction (metadata, no bodies).

Operator edits are typed by a person and are treated as real (default-real rule): they stay
in the private review ledger and are never learning material. Nothing is sent.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from .context import build_context
from .drafter import (
    BLOCKED_ACTIONS,
    TASK,
    approval_digest,
    job_receipt,
    job_snapshot_problem,
    opaque_handle,
    owned_job,
    resolve_draft_source,
)
from .errors import ReplyOpsError
from .records import normalize_text
from .registry import Workspace, now

MAX_REVISION_CHARS = 20000
PROGRAMS = ("plan_write", "triage_reply")  # drafting programs selectable by name
# A draft job left ``running`` longer than this (or one this process started and is no longer
# running) is recovered on the next ``draft`` call. A live run of the offline program takes
# seconds; the threshold keeps recovery from racing a slow live run in another process.
STALE_RUNNING_SECONDS = 900
_ACTIVE: set[str] = set()  # jobs this process is running right now
_STARTED: set[str] = set()  # jobs this process has started


def _recover_running(store: Any, job: dict[str, Any]) -> dict[str, Any]:
    """Resolve a job found ``running``: refuse if it may be live, else recover it.

    A saved draft means the run finished but crashed before its last transition (moved to
    review); no draft means it failed (then retried by the caller). The transitions are
    conditional on the job still being ``running``, so a concurrent finisher wins cleanly.
    """
    from hermes_plugin.store import InvalidTransition

    job_id = job["job_id"]
    age = time.time() - datetime.fromisoformat(job["updated_at"]).timestamp()
    if job_id in _ACTIVE or (job_id not in _STARTED and age < STALE_RUNNING_SECONDS):
        raise ReplyOpsError("JOB_RUNNING", "The draft job is running; try again later.")
    try:
        if store.latest_draft(job_id) is not None:
            return store.transition(job_id, "awaiting_review")
        return store.transition(job_id, "failed", error="STALE_RUNNING_RECOVERED")
    except InvalidTransition:
        return store.get_job(job_id)


def _ledger_error(exc: Exception) -> ReplyOpsError:
    """Map PersonaDesk ledger exceptions to stable codes without echoing content."""
    from hermes_plugin.store import InvalidTransition, StaleRevision

    if isinstance(exc, StaleRevision):
        return ReplyOpsError("STALE_REVISION",
                             "The presented draft hash is not the latest revision.")
    if isinstance(exc, InvalidTransition):
        return ReplyOpsError("INVALID_STATE", "The job is not in a state that allows this.")
    if isinstance(exc, PermissionError):
        return ReplyOpsError("UNKNOWN_HANDLE", "No such job for this account.")
    raise exc


def draft_reply(
    ws: Workspace, store: Any, *, principal: str, account_id: str, dataset_id: str,
    thread_id: str, message_id: str | None = None, lm: Any = None,
    program: str = "plan_write", variant: str | None = None,
) -> dict[str, Any]:
    """Run the DSPy planner -> writer program, or ``program="triage_reply"`` (fake LM by
    default), and save revision 1. ``variant`` names a prompt variant
    (:mod:`replyops.prompt_variants`) whose files replace the shipped prompt files for this
    draft; plan_write then runs the variant's skills instead of any active release."""
    from . import prompt_variants, prompts

    ws.authorize(principal, account_id, "draft", dataset_id)
    if program not in PROGRAMS:
        ws.audit(principal, account_id, "draft", dataset_id, "denied", "PROGRAM_NOT_CONFIGURED")
        raise ReplyOpsError("PROGRAM_NOT_CONFIGURED",
                            "No drafting program is configured under that name.")
    files = variant_ref = None
    if variant is not None:
        try:
            files, variant_ref = prompt_variants.resolve(ws.home, account_id, program, variant)
        except ReplyOpsError as exc:
            ws.audit(principal, account_id, "draft", dataset_id, "denied", exc.code)
            raise
    with prompts.using(files):
        return _draft(ws, store, principal=principal, account_id=account_id,
                      dataset_id=dataset_id, thread_id=thread_id, message_id=message_id,
                      lm=lm, program=program, variant_ref=variant_ref)


def _draft(ws: Workspace, store: Any, *, principal: str, account_id: str, dataset_id: str,
           thread_id: str, message_id: str | None, lm: Any, program: str,
           variant_ref: dict[str, Any] | None) -> dict[str, Any]:
    from . import dspy_program, programs, triage_reply

    account = ws.accounts.get(account_id)
    try:
        source = resolve_draft_source(ws, account_id, dataset_id)
        snapshot = source.snapshot
        context = build_context(snapshot, thread_id, message_id)
    except ReplyOpsError as exc:
        ws.audit(principal, account_id, "draft", dataset_id, "denied", exc.code)
        raise
    triage = program == "triage_reply"
    if triage:  # releases hold plan_write artifacts only; the triage baseline is unreleased
        active = None
        # the digest too: an edited prompt file is a new job, never a reused draft
        program_key = (f"{triage_reply.PROGRAM_ID}@{triage_reply.PROGRAM_VERSION}"
                       f"#{triage_reply.program_digest()[:16]}")
        lm = lm if lm is not None else triage_reply.FakeTriageLM()
    elif variant_ref is not None:  # an explicit prompt experiment: the variant's skills
        artifact = programs.baseline_artifact()  # read through the variant's files
        active = programs.ActiveProgram(artifact, programs.artifact_digest(artifact), None)
        program_key = (f"{dspy_program.PROGRAM_ID}@{dspy_program.PROGRAM_VERSION}"
                       f"#{active.digest[:12]}:{dspy_program.prompt_digest()[:12]}")
        lm = lm if lm is not None else dspy_program.FakeReplyLM()
    else:
        try:
            active = programs.active_program(ws, account_id)  # released program or baseline
        except ReplyOpsError as exc:
            ws.audit(principal, account_id, "draft", dataset_id, "denied", exc.code)
            raise
        # the instructions' artifact digest and every prompt file: an edited prompt is a new job
        program_key = (f"{dspy_program.PROGRAM_ID}@{dspy_program.PROGRAM_VERSION}"
                       f"#{active.digest[:12]}:{dspy_program.prompt_digest()[:12]}")
        lm = lm if lm is not None else dspy_program.FakeReplyLM()
    release_id = active.release_id if active is not None else None
    lm_id = getattr(lm, "lm_id", "custom")
    release_key = f":{release_id}" if release_id else ""
    if variant_ref is not None:
        release_key += f":pv={variant_ref['name']}@{variant_ref['revision']}"
    key = ws.handle_key()
    source_ref = (f"{snapshot.snapshot_id}#{opaque_handle('th', snapshot, thread_id, key=key)}"
                  f"@{opaque_handle('msg', snapshot, context.target.message_id, key=key)}")
    job, created = store.create_job(
        source_key=(f"replyops:{account_id}:{source_ref}:{TASK}:{program_key}:{lm_id}"
                    f"{release_key}"),
        principal=principal, client_id=account_id, profile=account.hermes_profile, task=TASK,
        release_id=release_id, source_type=source.source_type, source_ref=source_ref,
        source_digest=snapshot.snapshot_digest)
    if job["status"] == "running":  # a crashed or stale earlier attempt
        job = _recover_running(store, job)
    if job["status"] == "failed":  # an explicit retry of a failed attempt
        job = store.transition(job["job_id"], "queued")
    if job["status"] == "queued":
        store.transition(job["job_id"], "running")
        _STARTED.add(job["job_id"])
        _ACTIVE.add(job["job_id"])
        try:
            job = _run_and_save(ws, store, job, source, context, lm, thread_id,
                                principal=principal, account_id=account_id,
                                dataset_id=dataset_id, program=active, triage=triage,
                                variant_ref=variant_ref)
        finally:
            _ACTIVE.discard(job["job_id"])
    ws.audit(principal, account_id, "draft", dataset_id, job["status"])
    return {"ok": True, "created": created, **job_receipt(store, job, ws),
            "note": "Unsent draft for operator review; nothing was sent." + (
                " Production mode: drafted from real mail; never learning material."
                if source.input_class == "real" else "")}


def _run_and_save(ws: Workspace, store: Any, job: dict[str, Any], source: Any, context: Any,
                  lm: Any, thread_id: str, *, principal: str, account_id: str,
                  dataset_id: str, program: Any, triage: bool = False,
                  variant_ref: dict[str, Any] | None = None) -> dict[str, Any]:
    from . import dspy_program, triage_reply

    try:
        if triage:
            result = triage_reply.run_program(context, lm)
        else:
            result = dspy_program.run_program(
                context, lm, instructions=program.artifact["instructions"]
                if program.release_id else None, program_meta=program.meta)
    except ReplyOpsError as exc:
        store.transition(job["job_id"], "failed", error=exc.code)
        ws.audit(principal, account_id, "draft", dataset_id, "failed", exc.code)
        raise
    except Exception:
        store.transition(job["job_id"], "failed", error="PROGRAM_FAILED")
        ws.audit(principal, account_id, "draft", dataset_id, "failed", "PROGRAM_FAILED")
        raise
    snapshot = source.snapshot
    ids = context.context_ids()
    evidence = [{"kind": source.source_type, "context_id": cid,
                 "snapshot_id": snapshot.snapshot_id,
                 "snapshot_digest": snapshot.snapshot_digest, "thread_id": thread_id,
                 "message_id": ids[cid].message_id, "content_digest": ids[cid].content_digest}
                for cid in result.cited]
    writer = {**result.writer,
              "input_snapshot_id": snapshot.snapshot_id,
              "input_snapshot_digest": snapshot.snapshot_digest,
              "context_digest": context.digest,
              "cutoff": {"target_message_id": context.target.message_id,
                         "sent_at": context.cutoff,
                         "context_message_ids": [m.message_id for m in context.messages],
                         "excluded_later_messages": context.excluded_count},
              "subject": result.subject, "plan": result.plan,
              "reason_codes": result.reason_codes, "input_class": source.input_class,
              "mode": source.mode,
              "priority": result.priority, "tags": list(result.tags),  # reply contract
              "prompt_variant": variant_ref}  # None: the shipped (baseline) prompt files
    store.save_draft(
        job_id=job["job_id"], client_id=account_id, body=result.body, evidence=evidence,
        uncertainties=[*dict.fromkeys([*(result.plan or {}).get("unresolved_questions", []),
                                       *result.unresolved]),
                       *(["Offline fake LM output: placeholder text, not a quality claim."]
                         if result.writer.get("lm") == dspy_program.FAKE_LM_ID else [])],
        blocked_actions=list(BLOCKED_ACTIONS), writer=writer)
    return store.transition(job["job_id"], "awaiting_review")


def revise_draft(
    ws: Workspace, store: Any, *, principal: str, account_id: str, job_id: str,
    expected_hash: str, body: str, reason: str | None = None,
) -> dict[str, Any]:
    ws.authorize(principal, account_id, "revise", job_id)
    owned_job(store, job_id, account_id, ws, principal)
    if not isinstance(body, str) or not body.strip():
        raise ReplyOpsError("EMPTY_REVISION", "A revision needs a non-empty body.")
    body = normalize_text(body)
    if len(body) > MAX_REVISION_CHARS:
        raise ReplyOpsError("REVISION_TOO_LARGE", "The revision exceeds the size limit.")
    parent = next((d for d in store.drafts(job_id) if d["artifact_hash"] == expected_hash), None)
    if parent is None:  # unknown hash: same refusal as a stale one, checked again atomically
        ws.audit(principal, account_id, "revise", job_id, "denied", "STALE_REVISION")
        raise ReplyOpsError("STALE_REVISION",
                            "The presented draft hash is not the latest revision.")
    writer = {"backend": "operator-edit", "author": principal,
              "parent_revision": parent["revision"], "parent_hash": expected_hash,
              "reason": reason, "input_class": "real", "learning_eligible": False,
              "network": False,
              # triage labels of the model draft stay visible on the edited revision
              **{k: parent["writer"][k] for k in ("priority", "tags", "tag")
                 if k in parent["writer"]}}
    try:
        draft = store.revise_snapshot_draft(
            job_id=job_id, client_id=account_id, expected_hash=expected_hash, body=body,
            evidence=parent["evidence"], uncertainties=parent["uncertainties"],
            blocked_actions=list(BLOCKED_ACTIONS), writer=writer)
    except Exception as exc:  # noqa: BLE001 - mapped to a stable code or re-raised
        err = _ledger_error(exc)
        ws.audit(principal, account_id, "revise", job_id, "denied", err.code)
        raise err from None
    ws.audit(principal, account_id, "revise", job_id, f"revision {draft['revision']}")
    return {"ok": True, **job_receipt(store, store.get_job(job_id), ws),
            "note": "New revision recorded; earlier approvals no longer apply."}


def review_draft(
    ws: Workspace, store: Any, *, principal: str, account_id: str, job_id: str,
    presented_hash: str, decision: str, reason: str | None = None,
) -> dict[str, Any]:
    ws.authorize(principal, account_id, "review", job_id)
    job = owned_job(store, job_id, account_id, ws, principal)
    problem = job_snapshot_problem(ws, job)
    if decision == "approve" and problem is not None:
        ws.audit(principal, account_id, "review", job_id, "denied", "SNAPSHOT_INTEGRITY_FAILED")
        raise ReplyOpsError("SNAPSHOT_INTEGRITY_FAILED",
                            "The source snapshot changed after approval; the draft cannot be "
                            "approved.", {"integrity": problem})
    presented = next((d for d in store.drafts(job_id) if d["artifact_hash"] == presented_hash),
                     None)
    try:
        review = store.review_snapshot_draft(
            job_id=job_id, client_id=account_id, reviewer=principal,
            presented_hash=presented_hash, decision=decision, reason=reason)
    except ValueError:
        raise ReplyOpsError("INVALID_REQUEST", "decision must be approve or reject.") from None
    except Exception as exc:  # noqa: BLE001
        err = _ledger_error(exc)
        ws.audit(principal, account_id, "review", job_id, "denied", err.code)
        raise err from None
    if decision == "approve" and presented is not None:
        # Bind the whole approved record (subject, plan, uncertainties, input class...); if
        # this write fails the approval exists without a binding and approval_valid is False.
        ws.conn.execute(
            "INSERT INTO review_bindings (review_id, account_id, job_id, draft_hash,"
            " approval_digest, bound_at) VALUES (?, ?, ?, ?, ?, ?)",
            (review["review_id"], account_id, job_id, presented_hash,
             approval_digest(presented), now()))
        ws.conn.commit()
    ws.audit(principal, account_id, "review", job_id, decision)
    return {"ok": True, "review_id": review["review_id"], "draft_hash": review["draft_hash"],
            **ws.demo_fields(principal), "job": job_receipt(store, store.get_job(job_id), ws),
            "note": "Reviewed as an unsent draft; nothing was sent."}


def draft_history(ws: Workspace, store: Any, *, principal: str, account_id: str,
                  job_id: str) -> dict[str, Any]:
    """Every revision, review, and correction of one job: metadata only, no bodies."""
    ws.authorize(principal, account_id, "history", job_id)
    job = owned_job(store, job_id, account_id, ws, principal)
    revisions = [{"revision": d["revision"], "draft_id": d["draft_id"],
                  "artifact_hash": d["artifact_hash"], "created_at": d["created_at"],
                  "backend": d["writer"].get("backend"), "author": d["writer"].get("author"),
                  "parent_hash": d["writer"].get("parent_hash"),
                  "priority": d["writer"].get("priority"), "tag": d["writer"].get("tag"),
                  "tags": d["writer"].get("tags"),
                  "cited_message_ids": [e.get("message_id") for e in d["evidence"]]}
                 for d in store.drafts(job_id)]
    reviews = [{k: r[k] for k in ("review_id", "draft_hash", "reviewer", "decision",
                                  "created_at")} for r in store.job_reviews(job_id)]
    from .corrections import corrections_for_job

    return {"ok": True, "job": job_receipt(store, job, ws), "revisions": revisions,
            "reviews": reviews,
            "corrections": corrections_for_job(ws, account_id, job_id)}
