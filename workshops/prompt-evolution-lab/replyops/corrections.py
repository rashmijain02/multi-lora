# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Operator corrections (default real) and retention purges.

Corrections follow the same classification rule as imports (SYNTHETIC_DATA.md section 1):

* omitted declaration or explicit ``real`` -> the text is stored only in the private
  quarantine (``private/<account>/corrections``) and is never feedback/learning material
  itself; Phase 3 ``convert-correction`` derives a generic synthetic correction from it
  (:func:`replyops.conversion.convert_correction`), which again needs a second operator's
  approval;
* explicit ``synthetic`` by the authorized submitting operator, confirming the SHA-256 of the
  exact text bytes and supplying a provenance manifest, is validated (provenance/license plus
  identifier/secret patterns). A passing declaration is held as ``pending_approval``; only an
  approval by a *different* authorized operator (``approve_correction``, consistent with
  imports) moves it into the synthetic feedback ledger (``feedback/<account>``). A failing
  declaration is quarantined as real and refused.

Unknown or repeated declaration values are rejected. A correction is bound to the exact draft
revision hash it corrects. Purge deletes a quarantined real import or a quarantined correction
(registry rows and private files) together with everything derived from it (split manifest,
conversions, converted datasets and their snapshots, replay reports, converted corrections);
its audit entry records only the actor, handle, and outcome.

Real-history guard: every real, quarantined, rejected-synthetic, purged or withdrawn correction
text leaves a keyed one-way fingerprint (:meth:`Workspace.index_correction_text`). A synthetic
declaration is refused (``OVERLAPS_REAL_INPUT``) at submission *and* at approval when its folded
text equals an indexed text or at least half of its word 3-grams occur in one indexed text, so
a rejected text cannot be resubmitted with the flagged token removed. Larger rewrites evade
this near-duplicate check (documented limitation).

Withdraw (``withdraw``) takes back a pending/approved synthetic import or correction: it is
re-classified real and quarantined (``WITHDRAWN``), its snapshot/feedback files are deleted,
and its digests count as real history from then on. Withdrawing (or later purging) a converted
dataset marks its conversion ``withdrawn`` (so the scope may be converted again) and deletes
its replay runs and reports. Purge and withdraw revoke every snapshot they delete: the
PersonaDesk drafts made from it are blanked (``Store.revoke_snapshot_drafts``, snapshot jobs
only) immediately when a job ledger is passed, otherwise on the next operator job command.

Learning material: :func:`synthetic_feedback` returns only approved synthetic corrections
whose job was drafted from a learning-eligible snapshot (an approved declared synthetic
dataset, or an approved development conversion); corrections on sealed-test or revoked
snapshots, and older corrections without a recorded snapshot, are never returned.
"""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from .drafter import SOURCE_TYPE_REAL, job_snapshot_id, owned_job, scrub_revoked_drafts
from .errors import ReplyOpsError
from .records import canonical_json, digest_json, normalize_text, sha256_bytes
from .registry import Workspace, atomic_write, now
from .service import parse_declaration
from .validation import scan_text, validate_provenance

# PROPOSAL.md section 4 "Feedback contract".
REASON_CODES = ("factual_correction", "missing_answer", "unsafe_commitment", "tone",
                "formatting", "temporary_preference", "workflow_error")
MAX_CORRECTION_BYTES = 20000


def correction_view(row: dict[str, Any]) -> dict[str, Any]:
    """Metadata only: never the correction text."""
    view = {k: row[k] for k in ("correction_id", "job_id", "draft_hash", "operator",
                                "submitted_at", "reason_code", "text_digest", "input_class",
                                "class_source", "stage", "approver", "approved_at")}
    if row.get("derived_from"):
        view["derived_from"] = row["derived_from"]
    view["blocking_codes"] = json.loads(row["blocking_codes"])
    return view


def corrections_for_job(ws: Workspace, account_id: str, job_id: str) -> list[dict[str, Any]]:
    rows = ws.conn.execute(
        "SELECT * FROM corrections WHERE account_id = ? AND job_id = ?"
        " ORDER BY submitted_at, correction_id", (account_id, job_id)).fetchall()
    return [correction_view(dict(r)) for r in rows]


def submit_correction(
    ws: Workspace, store: Any, *, principal: str, account_id: str, job_id: str,
    draft_hash: str, data: bytes, reason_code: str, declare: str | None = None,
    confirm_digest: str | None = None, provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws.authorize(principal, account_id, "correct", job_id)
    job = owned_job(store, job_id, account_id, ws, principal)
    snapshot_id = job_snapshot_id(job)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "correct", job_id, "denied", code)
        return ReplyOpsError(code, message)

    declared = parse_declaration(declare)
    if declared == "synthetic" and job.get("source_type") == SOURCE_TYPE_REAL:
        raise deny("REAL_DRAFT_CORRECTION",
                   "A correction of a production draft of real mail is real: it is quarantined "
                   "and can reach learning only through conversion (convert-correction).")
    if reason_code not in REASON_CODES:
        raise deny("UNKNOWN_REASON_CODE", f"reason_code must be one of {list(REASON_CODES)}.")
    if not any(d["artifact_hash"] == draft_hash for d in store.drafts(job_id)):
        raise deny("UNKNOWN_DRAFT_HASH", "The correction must name a revision of this job.")
    if len(data) > MAX_CORRECTION_BYTES:
        raise deny("CORRECTION_TOO_LARGE", "The correction exceeds the size limit.")
    try:
        text = normalize_text(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise deny("INVALID_ENCODING", "Correction text must be UTF-8.") from None
    if not text.strip():
        raise deny("EMPTY_CORRECTION", "The correction text is empty.")
    text_digest = sha256_bytes(data)
    if declared is not None and confirm_digest != text_digest:
        raise deny("DECLARATION_UNCONFIRMED",
                   "An explicit declaration must confirm the text's SHA-256 digest.")
    if declared == "synthetic" and ws.correction_overlaps_history(account_id, text):
        raise deny("OVERLAPS_REAL_INPUT", "This text matches real correction history for this "
                   "account; it cannot be declared synthetic.")

    codes: list[str] = []
    report_digest = provenance_digest = None
    if declared == "synthetic":
        codes = sorted(set(validate_provenance(provenance)) | set(scan_text(text)))
        report_digest = digest_json({"codes": codes})
        provenance_digest = digest_json(provenance) if isinstance(provenance, dict) else None
    accepted = declared == "synthetic" and not codes
    correction_id = "cor-" + uuid.uuid4().hex[:12]
    stamp = now()
    if accepted:
        input_class, stage, blocking = "synthetic", "pending_approval", ["APPROVAL_REQUIRED"]
        path = ws.feedback_path(account_id, correction_id)
    else:
        input_class, stage = "real", "quarantined"
        blocking = (["SYNTHETIC_DECLARATION_REJECTED", *codes] if declared == "synthetic"
                    else ["REAL_INPUT_QUARANTINED"])
        path = ws.private_correction_path(account_id, correction_id)
    record = {"schema": "replyops.correction/1", "correction_id": correction_id,
              "account_id": account_id, "job_id": job_id, "draft_hash": draft_hash,
              "reason_code": reason_code, "input_class": input_class, "text": text,
              "text_digest": text_digest, "provenance": provenance if accepted else None}
    stored = canonical_json(record).encode("utf-8")
    atomic_write(path, stored, base=ws.home)
    try:
        ws.conn.execute(
            "INSERT INTO corrections (correction_id, account_id, job_id, draft_hash, operator,"
            " submitted_at, reason_code, text_digest, input_class, class_source, stage,"
            " blocking_codes, provenance_digest, report_digest, store_digest, snapshot_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (correction_id, account_id, job_id, draft_hash, principal, stamp, reason_code,
             text_digest, input_class, "default" if declared is None else "explicit", stage,
             json.dumps(blocking), provenance_digest, report_digest, sha256_bytes(stored),
             snapshot_id))
        if input_class == "real":  # real, default, or a rejected synthetic declaration
            ws.index_correction_text(account_id, correction_id, text)
        ws.conn.commit()
    except BaseException:
        ws.conn.rollback()
        path.unlink(missing_ok=True)
        raise
    if declared == "synthetic" and not accepted:
        ws.audit(principal, account_id, "correct", correction_id, "rejected",
                 "SYNTHETIC_DECLARATION_REJECTED")
        raise ReplyOpsError(
            "SYNTHETIC_DECLARATION_REJECTED",
            "Synthetic declaration failed validation; the correction is quarantined as real.",
            {"correction_id": correction_id, "codes": codes})
    ws.audit(principal, account_id, "correct", correction_id, stage)
    return {"ok": True, **correction_view(dict(ws.conn.execute(
        "SELECT * FROM corrections WHERE correction_id = ?", (correction_id,)).fetchone())),
        "note": ("Declared synthetic and validated: awaiting approval by a second operator "
                 "before it enters the synthetic feedback ledger." if accepted else
                 "Treated as real: quarantined privately; never used as feedback itself. "
                 "convert-correction can derive a generic synthetic correction from it.")}


def approve_correction(ws: Workspace, *, principal: str, account_id: str, correction_id: str,
                       confirm_digest: str | None) -> dict[str, Any]:
    """A second authorized operator admits a validated synthetic correction to the ledger."""
    ws.authorize(principal, account_id, "approve_correction", correction_id)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "approve_correction", correction_id, "denied", code)
        return ReplyOpsError(code, message)

    row = ws.conn.execute("SELECT * FROM corrections WHERE correction_id = ?"
                          " AND account_id = ?", (correction_id, account_id)).fetchone()
    if row is None:
        raise deny("UNKNOWN_HANDLE", "No such correction for this account.")
    if row["input_class"] != "synthetic" or row["stage"] != "pending_approval":
        raise deny("NOT_PENDING_APPROVAL", "This correction is not awaiting approval.")
    if row["class_source"] == "converted":
        from .conversion import require_conversion_unlocked

        require_conversion_unlocked(ws, principal, account_id, "approve_correction",
                                    correction_id)
    if principal == row["operator"]:
        raise deny("SELF_APPROVAL", "The submitting operator cannot approve their correction.")
    if confirm_digest != row["text_digest"]:
        raise deny("APPROVAL_UNCONFIRMED", "Approval must confirm the correction's text digest.")
    try:
        data = ws.feedback_path(account_id, correction_id).read_bytes()
    except OSError:
        raise deny("DIGEST_MISMATCH", "The validated correction is missing.") from None
    if sha256_bytes(data) != row["store_digest"]:
        raise deny("DIGEST_MISMATCH", "The correction changed after validation.")
    record = json.loads(data)
    if row["class_source"] == "converted":
        from .conversion import verify_converted_correction

        codes = verify_converted_correction(ws, dict(row), record)
    else:
        codes = sorted(set(validate_provenance(record.get("provenance")))
                       | set(scan_text(record.get("text", ""))))
    if codes or digest_json({"codes": codes}) != row["report_digest"]:
        raise deny("VALIDATION_CHANGED", "Validation no longer matches the declared text.")
    if ws.correction_overlaps_history(account_id, record.get("text", "")):
        raise deny("OVERLAPS_REAL_INPUT", "This text matches real correction history for this "
                   "account; it cannot be approved as synthetic.")
    stamp = now()
    cursor = ws.conn.execute(
        "UPDATE corrections SET stage = 'synthetic_feedback', blocking_codes = '[]',"
        " approver = ?, approved_at = ? WHERE correction_id = ? AND stage = 'pending_approval'",
        (principal, stamp, correction_id))
    if cursor.rowcount != 1:
        ws.conn.rollback()
        raise deny("CONFLICT", "The correction changed concurrently.")
    ws.conn.commit()
    ws.audit(principal, account_id, "approve_correction", correction_id, "synthetic_feedback")
    return {"ok": True, **correction_view(dict(ws.conn.execute(
        "SELECT * FROM corrections WHERE correction_id = ?", (correction_id,)).fetchone())),
        "note": "Approved: recorded in the synthetic feedback ledger."}


def synthetic_feedback(ws: Workspace, account_id: str) -> list[dict[str, Any]]:
    """The only read path for future learning: validated synthetic corrections on drafts of
    learning-eligible snapshots only (:func:`replyops.conversion.learning_eligible_snapshot`)."""
    from .conversion import learning_eligible_snapshot

    rows = ws.conn.execute(
        "SELECT * FROM corrections WHERE account_id = ? AND input_class = 'synthetic'"
        " AND stage = 'synthetic_feedback' ORDER BY submitted_at, correction_id",
        (account_id,)).fetchall()
    out = []
    for row in rows:
        if not learning_eligible_snapshot(ws, account_id, row["snapshot_id"]):
            continue
        data = ws.feedback_path(account_id, row["correction_id"]).read_bytes()
        if sha256_bytes(data) != row["store_digest"]:
            raise ReplyOpsError("DIGEST_MISMATCH", "Feedback record changed after validation.")
        out.append(json.loads(data))
    return out


# ---- retention ---------------------------------------------------------------------------
def _derived_import_statements(ws: Workspace, account_id: str, handle: str,
                               targets: list[Any]) -> list[tuple[str, tuple[Any, ...]]]:
    """Deletion revokes derivatives (SYNTHETIC_DATA.md section 6): every conversion of the
    source, its candidate/approved dataset, snapshot files and replay reports."""
    statements: list[tuple[str, tuple[Any, ...]]] = []
    for conv in ws.conn.execute("SELECT conversion_id, output_import_id FROM conversions"
                                " WHERE source_import_id = ? AND account_id = ?",
                                (handle, account_id)).fetchall():
        output = conv["output_import_id"]
        if output:
            targets.append(ws.private_records_path(account_id, output).parent)
            for snap in ws.conn.execute("SELECT snapshot_id FROM snapshots WHERE import_id = ?",
                                        (output,)).fetchall():
                targets.append(ws.snapshot_dir(account_id, snap["snapshot_id"]))
                statements.append(_revoke_statement(account_id, snap["snapshot_id"]))
            for run in ws.conn.execute("SELECT replay_id FROM replay_runs WHERE dataset_id = ?",
                                       (output,)).fetchall():
                targets.append(ws.replay_report_path(account_id, run["replay_id"]))
            statements += [("DELETE FROM replay_runs WHERE dataset_id = ?", (output,))]
            statements += [(f"DELETE FROM {table} WHERE import_id = ?", (output,))
                           for table in ("validations", "declarations", "snapshots",
                                         "imports")]
        statements += [("DELETE FROM budget_ledger WHERE conversion_id = ?",
                         (conv["conversion_id"],)),
                       ("DELETE FROM conversions WHERE conversion_id = ?",
                        (conv["conversion_id"],))]
    return statements


def _revoke_statement(account_id: str, snapshot_id: str) -> tuple[str, tuple[Any, ...]]:
    return ("INSERT OR IGNORE INTO revoked_snapshots (snapshot_id, account_id, revoked_at)"
            " VALUES (?, ?, ?)", (snapshot_id, account_id, now()))


def _converted_output_statements(ws: Workspace, account_id: str, handle: str,
                                 targets: list[Any]) -> list[tuple[str, tuple[Any, ...]]]:
    """A converted dataset leaving use (withdraw, or purge after a withdrawal): its conversion
    is marked ``withdrawn`` (not a candidate/approved world, scope convertible again) and its
    replay runs and reports are deleted."""
    for run in ws.conn.execute("SELECT replay_id FROM replay_runs WHERE dataset_id = ?"
                               " AND account_id = ?", (handle, account_id)).fetchall():
        targets.append(ws.replay_report_path(account_id, run["replay_id"]))
    return [("UPDATE conversions SET status = 'withdrawn', code = 'WITHDRAWN'"
             " WHERE output_import_id = ? AND account_id = ? AND status != 'withdrawn'",
             (handle, account_id)),
            ("DELETE FROM replay_runs WHERE dataset_id = ? AND account_id = ?",
             (handle, account_id))]


def purge(ws: Workspace, *, principal: str, account_id: str, handle: str,
          confirm_digest: str | None, store: Any = None) -> dict[str, Any]:
    """Delete a quarantined real import (``imp-``) or quarantined correction (``cor-``).

    ``store`` (the account's PersonaDesk job ledger) lets the purge blank the drafts made from
    every revoked snapshot immediately."""
    ws.authorize(principal, account_id, "purge", handle)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "purge", handle, "denied", code)
        return ReplyOpsError(code, message)

    if handle.startswith("cor-"):
        row = ws.conn.execute("SELECT * FROM corrections WHERE correction_id = ?"
                              " AND account_id = ?", (handle, account_id)).fetchone()
        if row is None:
            raise deny("UNKNOWN_HANDLE", "No such correction for this account.")
        if row["stage"] != "quarantined" or row["input_class"] != "real":
            raise deny("NOT_QUARANTINED", "Only quarantined real corrections can be purged.")
        if confirm_digest != row["text_digest"]:
            raise deny("PURGE_UNCONFIRMED", "Purge must confirm the correction's text digest.")
        targets = [ws.private_correction_path(account_id, handle)]
        statements = [("DELETE FROM corrections WHERE correction_id = ?", (handle,))]
        for derived in ws.conn.execute("SELECT correction_id FROM corrections WHERE"
                                       " derived_from = ?", (handle,)).fetchall():
            targets.append(ws.feedback_path(account_id, derived["correction_id"]))
            statements.append(("DELETE FROM corrections WHERE correction_id = ?",
                               (derived["correction_id"],)))
    else:
        try:
            item = ws.get_import(handle, account_id)
        except ReplyOpsError as exc:
            raise deny(exc.code, str(exc)) from None
        if item["input_class"] != "real" or item["stage"] != "quarantined":
            raise deny("NOT_QUARANTINED", "Only quarantined real imports can be purged.")
        if confirm_digest != item["file_digest"]:
            raise deny("PURGE_UNCONFIRMED", "Purge must confirm the import's file digest.")
        targets = [ws.private_records_path(account_id, handle).parent]
        statements = _derived_import_statements(ws, account_id, handle, targets)
        # Production drafts of this real import (source_ref "<import>#...") are blanked too.
        statements.append(_revoke_statement(account_id, handle))
        # Corrections made on those drafts hold text about the real mail: delete them and
        # anything derived from them.
        for cor in ws.conn.execute("SELECT correction_id FROM corrections WHERE snapshot_id = ?"
                                   " AND account_id = ?", (handle, account_id)).fetchall():
            targets.append(ws.private_correction_path(account_id, cor["correction_id"]))
            for derived in ws.conn.execute("SELECT correction_id FROM corrections WHERE"
                                           " derived_from = ?",
                                           (cor["correction_id"],)).fetchall():
                targets.append(ws.feedback_path(account_id, derived["correction_id"]))
                statements.append(("DELETE FROM corrections WHERE correction_id = ?",
                                   (derived["correction_id"],)))
            statements.append(("DELETE FROM corrections WHERE correction_id = ?",
                               (cor["correction_id"],)))
        if item["class_source"] == "converted":  # a withdrawn converted dataset
            statements += _converted_output_statements(ws, account_id, handle, targets)
        statements += [(f"DELETE FROM {table} WHERE import_id = ?", (handle,))
                       for table in ("split_manifests", "split_lineage",
                                     "lineage_indexed_imports", "validations", "declarations",
                                     "snapshots", "imports")]
    # Move the private files aside first so a failed registry delete can be undone.
    moved = []
    try:
        for target in targets:
            if target.exists():
                tomb = target.with_name(f".purging-{target.name}")
                target.rename(tomb)
                moved.append((target, tomb))
        for sql, params in statements:
            ws.conn.execute(sql, params)
        ws.conn.commit()
    except BaseException:
        ws.conn.rollback()
        for target, tomb in moved:
            tomb.rename(target)
        raise
    for _, tomb in moved:
        if tomb.is_dir():
            shutil.rmtree(tomb)
        else:
            tomb.unlink()
    ws.audit(principal, account_id, "purge", handle, "purged")
    out = {"ok": True, "purged": handle,
           "note": "Registry rows and private files were deleted; the audit keeps no content."}
    if store is not None:  # else drafts are blanked on the next operator job command
        out["drafts_revoked"] = scrub_revoked_drafts(ws, store, account_id)
    return out


def _move_aside(paths: list[Path]) -> list[tuple[Path, Path]]:
    moved = []
    for target in paths:
        if target.exists():
            tomb = target.with_name(f".withdrawing-{target.name}")
            target.rename(tomb)
            moved.append((target, tomb))
    return moved


def withdraw(ws: Workspace, *, principal: str, account_id: str, handle: str,
             confirm_digest: str | None, store: Any = None) -> dict[str, Any]:
    """Withdraw a pending/approved synthetic import (``imp-``) or correction (``cor-``).

    It is re-classified real and quarantined (blocking code ``WITHDRAWN``), so it leaves
    drafting and feedback eligibility; its snapshot or feedback file (and an import's
    private records) are deleted; its digests stay in the real-history index (treated as
    suspect). The audit entry records only the actor, handle and outcome. Any authorized
    operator of the account may withdraw (a safety action, not an approval).
    """
    ws.authorize(principal, account_id, "withdraw", handle)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "withdraw", handle, "denied", code)
        return ReplyOpsError(code, message)

    blocking = json.dumps(["WITHDRAWN"])
    if handle.startswith("cor-"):
        row = ws.conn.execute("SELECT * FROM corrections WHERE correction_id = ?"
                              " AND account_id = ?", (handle, account_id)).fetchone()
        if row is None:
            raise deny("UNKNOWN_HANDLE", "No such correction for this account.")
        if row["input_class"] != "synthetic" or row["stage"] not in ("pending_approval",
                                                                    "synthetic_feedback"):
            raise deny("NOT_WITHDRAWABLE", "Only pending or approved synthetic corrections "
                       "can be withdrawn.")
        if confirm_digest != row["text_digest"]:
            raise deny("WITHDRAW_UNCONFIRMED", "Withdraw must confirm the text digest.")
        path = ws.feedback_path(account_id, handle)
        text = None
        try:
            text = json.loads(path.read_bytes()).get("text")
        except (OSError, ValueError, AttributeError):
            pass
        moved = _move_aside([path])
        try:
            cursor = ws.conn.execute(
                "UPDATE corrections SET input_class = 'real', stage = 'quarantined',"
                " blocking_codes = ? WHERE correction_id = ? AND stage = ?",
                (blocking, handle, row["stage"]))
            if cursor.rowcount != 1:
                raise ReplyOpsError("CONFLICT", "The correction changed concurrently.")
            if isinstance(text, str):
                ws.index_correction_text(account_id, handle, text)
            ws.conn.commit()
        except BaseException:
            ws.conn.rollback()
            for target, tomb in moved:
                tomb.rename(target)
            raise
    else:
        try:
            item = ws.get_import(handle, account_id)
        except ReplyOpsError as exc:
            raise deny(exc.code, str(exc)) from None
        if item["input_class"] != "synthetic" or item["stage"] not in ("pending_approval",
                                                                      "approved"):
            raise deny("NOT_WITHDRAWABLE", "Only pending or approved synthetic imports can be "
                       "withdrawn.")
        if confirm_digest != item["file_digest"]:
            raise deny("WITHDRAW_UNCONFIRMED", "Withdraw must confirm the import's file digest.")
        snapshot = ws.snapshot_for_import(handle)
        paths = [ws.private_records_path(account_id, handle).parent]
        statements: list[tuple[str, tuple[Any, ...]]] = []
        if snapshot is not None:
            paths.append(ws.snapshot_dir(account_id, snapshot["snapshot_id"]))
            statements.append(_revoke_statement(account_id, snapshot["snapshot_id"]))
        if item["class_source"] == "converted":
            statements += _converted_output_statements(ws, account_id, handle, paths)
        moved = _move_aside(paths)
        try:
            for sql, params in statements:
                ws.conn.execute(sql, params)
            ws.conn.execute("DELETE FROM snapshots WHERE import_id = ?", (handle,))
            cursor = ws.conn.execute(
                "UPDATE imports SET input_class = 'real', stage = 'quarantined',"
                " blocking_codes = ?, updated_at = ? WHERE import_id = ? AND stage = ?",
                (blocking, now(), handle, item["stage"]))
            if cursor.rowcount != 1:
                raise ReplyOpsError("CONFLICT", "The import changed concurrently.")
            ws.conn.commit()
        except BaseException:
            ws.conn.rollback()
            for target, tomb in moved:
                tomb.rename(target)
            raise
    for _target, tomb in moved:
        if tomb.is_dir():
            shutil.rmtree(tomb)
        else:
            tomb.unlink()
    ws.audit(principal, account_id, "withdraw", handle, "withdrawn")
    revoked = {} if store is None else {
        "drafts_revoked": scrub_revoked_drafts(ws, store, account_id)}
    return {"ok": True, "withdrawn": handle, **revoked,
            "note": "Re-classified real and quarantined; files deleted; its digests now count "
                    "as real history. The audit keeps no content."}
