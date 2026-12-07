# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Versioned DSPy program releases on PersonaDesk's release registry (Phase 4).

* ``release_candidate``: a ``completed`` optimization job's frozen candidate becomes a
  PersonaDesk release candidate with an explicit ``dspy_program`` component (path, digest,
  program ID/version, learning component, synthetic lineage) and the job's independent
  evaluation report bound by digest. ``created_by`` is the job's recorded optimizer operator,
  taken from the registry row, never from the caller.
* ``promote``: a different operator than the creator, a passing (``retain``) evaluation whose
  stored report still matches its recorded digest, the job still ``completed``; PersonaDesk
  then re-checks the manifest, the component checksum and the report (and that the report's
  evaluator is independent of the creator).
* ``rollback`` / ``revoke_release``: PersonaDesk's history stack: rollback never re-activates
  a rolled-back or revoked release; revoking the active release falls back to the previous
  non-revoked one or to the shipped baseline. Every action is audited (ReplyOps audit table
  and the release registry's ``AUDIT.jsonl``).

All of these need the account's learning consent except ``rollback``/``revoke_release`` and
the read-only ``releases`` listing (taking a learned program out of use is always allowed).
"""

from __future__ import annotations

from typing import Any

from .errors import ReplyOpsError
from .learning_jobs import completed_job, require_learning_consent
from .registry import Workspace, now


def _releases():
    from hermes_plugin import releases

    return releases


def _refused(ws: Workspace, principal: str, account_id: str, action: str,
             subject: str | None, exc: Exception) -> ReplyOpsError:
    ws.audit(principal, account_id, action, subject, "denied", "RELEASE_REFUSED")
    return ReplyOpsError("RELEASE_REFUSED", str(exc))


def release_candidate(ws: Workspace, *, principal: str, account_id: str, job_id: str,
                      evaluation_id: str) -> dict[str, Any]:
    from . import dspy_program, programs
    from .evaluation import evaluation_row
    from .records import digest_json

    ws.authorize(principal, account_id, "release_candidate", job_id)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "release_candidate", job_id, "denied", code)
        return ReplyOpsError(code, message)

    require_learning_consent(ws, principal, account_id, "release_candidate", job_id)
    try:
        job = completed_job(ws, account_id, job_id)
        evaluation = evaluation_row(ws, account_id, evaluation_id)
        programs.load_artifact(ws, account_id, job["candidate_digest"])
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    if evaluation["job_id"] != job_id or evaluation["candidate_digest"] != job[
            "candidate_digest"]:
        raise deny("EVALUATION_MISMATCH", "The evaluation is for another job or program.")
    existing = ws.conn.execute(
        "SELECT release_id FROM program_releases WHERE job_id = ? AND evaluation_id = ?",
        (job_id, evaluation_id)).fetchone()
    if existing is not None:
        return {"ok": True, "created": False, **release_view(ws, account_id,
                                                             existing["release_id"])}
    digest = job["candidate_digest"]
    report = evaluation["report"]
    component = {"path": programs.relative_path(account_id, digest),
                 "program_id": dspy_program.PROGRAM_ID,
                 "version": f"{dspy_program.PROGRAM_VERSION}+{digest[:12]}",
                 "program_digest": digest, "learning_component": job["component"],
                 "optimization_job": job_id,
                 "learning_set_digest": job["learning_set_digest"],
                 "synthetic_only": True}
    try:
        manifest = _releases().create_candidate(
            programs.release_root(ws), client_id=account_id, created_by=job["operator"],
            components={programs.COMPONENT_KIND: component},
            evaluation_report=f"evaluations/{account_id}/{evaluation_id}.json",
            base={"program_id": dspy_program.PROGRAM_ID,
                  "base_version": dspy_program.PROGRAM_VERSION,
                  "base_program_digest": job["base_program_digest"],
                  "base_release_id": job["base_release_id"], "lm": report["lm"]},
            policy_version="replyops-policy-" + digest_json(dspy_program.policy())[:12])
    except _releases().ReleaseError as exc:
        raise _refused(ws, principal, account_id, "release_candidate", job_id, exc) from None
    ws.conn.execute(
        "INSERT INTO program_releases (release_id, account_id, job_id, evaluation_id,"
        " program_digest, created_by, created_at, manifest_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (manifest["release_id"], account_id, job_id, evaluation_id, digest, job["operator"],
         now(), manifest["manifest_hash"]))
    ws.conn.commit()
    ws.audit(principal, account_id, "release_candidate", manifest["release_id"], "created")
    return {"ok": True, "created": True, **release_view(ws, account_id, manifest["release_id"])}


def _release_row(ws: Workspace, account_id: str, release_id: str) -> dict[str, Any]:
    row = ws.conn.execute("SELECT * FROM program_releases WHERE release_id = ? AND"
                          " account_id = ?", (release_id, account_id)).fetchone()
    if row is None:
        raise ReplyOpsError("UNKNOWN_HANDLE", "No such program release for this account.")
    return dict(row)


def release_view(ws: Workspace, account_id: str, release_id: str) -> dict[str, Any]:
    from . import programs

    row = _release_row(ws, account_id, release_id)
    releases = _releases()
    root = programs.release_root(ws)
    try:
        manifest = releases.load_release(root, account_id, release_id)
        integrity = "verified"
    except (releases.ReleaseError, OSError, ValueError):
        manifest, integrity = None, "FAILED"
    return {"release_id": release_id, "job_id": row["job_id"],
            "evaluation_id": row["evaluation_id"], "program_digest": row["program_digest"],
            "created_by": row["created_by"], "created_at": row["created_at"],
            "integrity": integrity,
            "evaluation_passed": None if manifest is None else manifest["evaluation"]["passed"],
            "revoked": releases.is_revoked(root, account_id, release_id),
            "component": None if manifest is None else manifest["components"].get(
                programs.COMPONENT_KIND)}


def promote(ws: Workspace, *, principal: str, account_id: str,
            release_id: str) -> dict[str, Any]:
    from . import programs
    from .evaluation import evaluation_row

    ws.authorize(principal, account_id, "promote", release_id)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "promote", release_id, "denied", code)
        return ReplyOpsError(code, message)

    require_learning_consent(ws, principal, account_id, "promote", release_id)
    try:
        row = _release_row(ws, account_id, release_id)
        completed_job(ws, account_id, row["job_id"])
        evaluation = evaluation_row(ws, account_id, row["evaluation_id"])
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    if principal == row["created_by"]:
        raise deny("CREATOR_CANNOT_APPROVE",
                   "The optimizer operator who created the candidate cannot approve it.")
    if evaluation["decision"] != "retain":
        raise deny("EVALUATION_NOT_PASSED",
                   "The independent evaluation rejected this candidate; the baseline stays.")
    try:
        active = _releases().promote(programs.release_root(ws), account_id, release_id,
                                     principal)
    except _releases().ReleaseError as exc:
        raise _refused(ws, principal, account_id, "promote", release_id, exc) from None
    ws.audit(principal, account_id, "promote", release_id, "active")
    return {"ok": True, "active_release": active["release_id"],
            "previous_active": active.get("previous_active"), **ws.demo_fields(principal)}


def rollback(ws: Workspace, *, principal: str, account_id: str) -> dict[str, Any]:
    from . import programs

    ws.authorize(principal, account_id, "rollback")
    try:
        active = _releases().rollback(programs.release_root(ws), account_id, principal)
    except _releases().ReleaseError as exc:
        raise _refused(ws, principal, account_id, "rollback", None, exc) from None
    ws.audit(principal, account_id, "rollback", active["release_id"], "active")
    return {"ok": True, "active_release": active["release_id"],
            "previous_active": active.get("previous_active")}


def revoke_release(ws: Workspace, *, principal: str, account_id: str, release_id: str,
                   reason: str = "revoked") -> dict[str, Any]:
    from . import programs

    ws.authorize(principal, account_id, "revoke_release", release_id)
    _release_row(ws, account_id, release_id)
    try:
        active = _releases().revoke(programs.release_root(ws), account_id, release_id,
                                    principal, reason)
    except _releases().ReleaseError as exc:
        raise _refused(ws, principal, account_id, "revoke_release", release_id, exc) from None
    ws.audit(principal, account_id, "revoke_release", release_id, "revoked")
    return {"ok": True, "revoked": release_id,
            "active_release": None if active is None else active["release_id"]}


def list_program_releases(ws: Workspace, *, principal: str, account_id: str) -> dict[str, Any]:
    from . import programs

    ws.authorize(principal, account_id, "releases")
    releases = _releases()
    root = programs.release_root(ws)
    try:
        active = releases.active_release(root, account_id)
        active_id, integrity = (None if active is None else active["release_id"]), "verified"
    except releases.ReleaseError:
        active_id, integrity = None, "FAILED"
    rows = ws.conn.execute("SELECT release_id FROM program_releases WHERE account_id = ?"
                           " ORDER BY created_at, release_id", (account_id,)).fetchall()
    return {"ok": True, "active_release": active_id, "pointer_integrity": integrity,
            "baseline_active": active_id is None and integrity == "verified",
            "releases": [release_view(ws, account_id, r["release_id"]) for r in rows],
            "audit": releases.release_audit(root, account_id)}
