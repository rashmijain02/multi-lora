# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Deterministic offline fake drafter, recorded through PersonaDesk's job/draft/review ledger.

Phase 1 drafts only threads inside an approved synthetic snapshot. A dataset that is real,
quarantined, pending approval, or whose snapshot changed after approval is refused with an
explicit code. A sealed-test converted snapshot is refused too (``SEALED_TEST_RESTRICTED``):
it is read only by ``replay --sealed-evaluation``, which records the exposure. The drafter
makes no model or network call and nothing is ever sent: the result is an unsent draft
awaiting operator review.

``store`` is PersonaDesk's ``hermes_plugin.store.Store`` (passed in, so this module does not
import the plugin). Jobs use ``source_type='replyops_snapshot'`` with ``fixture_id`` NULL.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

from .errors import PermissionDenied, ReplyOpsError
from .records import EmailMessage, canonical_json, digest_json, sha256_bytes
from .registry import Snapshot, Workspace, now

SOURCE_TYPE = "replyops_snapshot"
# Owner decision 2026-12-05 (two modes): production drafting may use a real import of the
# account directly; learning paths (conversion, replay, feedback, optimization, evaluation)
# stay synthetic-guarded. Real-import jobs use their own source type.
SOURCE_TYPE_REAL = "replyops_real_import"
SOURCE_TYPES = (SOURCE_TYPE, SOURCE_TYPE_REAL)
MODES = {SOURCE_TYPE: ("synthetic", "synthetic"), SOURCE_TYPE_REAL: ("real", "production")}
TASK = "draft_reply"
WRITER = {"backend": "replyops-fake", "version": "1", "model": None, "network": False}
BLOCKED_ACTIONS = ["send_email"]


def sealed_test_import(ws: Workspace, import_id: str | None) -> bool:
    """Whether a dataset is the output of a sealed-test conversion."""
    return import_id is not None and ws.conn.execute(
        "SELECT 1 FROM conversions WHERE output_import_id = ? AND scope = 'sealed_test'",
        (import_id,)).fetchone() is not None


SEALED_MESSAGE = ("Sealed test data is used only by replay --sealed-evaluation (which records "
                  "the exposure); it cannot be drafted, shown or revised.")


def resolve_snapshot(ws: Workspace, account_id: str, dataset_id: str, *,
                     allow_sealed: bool = False) -> Snapshot:
    """Map a dataset handle to its approved snapshot, refusing everything else explicitly.
    Only the sealed-evaluation replay passes ``allow_sealed``."""
    item = ws.get_import(dataset_id, account_id)
    if item["input_class"] != "synthetic":
        raise ReplyOpsError("REAL_INPUT_QUARANTINED",
                            "Real/default input is quarantined and cannot be drafted.")
    snapshot = ws.snapshot_for_import(dataset_id)
    if item["stage"] != "approved" or snapshot is None:
        raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY",
                            "Dataset has no approved synthetic snapshot yet.")
    if not allow_sealed and sealed_test_import(ws, dataset_id):
        raise ReplyOpsError("SEALED_TEST_RESTRICTED", SEALED_MESSAGE)
    return ws.load_snapshot(account_id, snapshot["snapshot_id"])


@dataclass(frozen=True)
class DraftSource:
    """What a draft is made from: an approved synthetic snapshot, or (production mode) a real
    import's private records. ``snapshot`` has the :class:`Snapshot` interface either way; for
    a real import its ID is the import handle and its digest the records digest."""

    snapshot: Snapshot
    source_type: str

    @property
    def input_class(self) -> str:
        return MODES[self.source_type][0]

    @property
    def mode(self) -> str:
        return MODES[self.source_type][1]


def resolve_draft_source(ws: Workspace, account_id: str, dataset_id: str) -> DraftSource:
    """Production drafting input (never a learning path).

    * a real import of the account (default or explicit real, quarantined) is drafted directly
      from its private records (``mode: production``), unless it was withdrawn
      (``SOURCE_WITHDRAWN``) or its stored records changed (``DIGEST_MISMATCH``);
    * a synthetic import must be approved (``SYNTHETIC_DATA_NOT_READY`` for a pending
      declaration or an unapproved conversion: those are learning-path artifacts awaiting the
      second operator), and a sealed-test snapshot is refused (``SEALED_TEST_RESTRICTED``).
    """
    item = ws.get_import(dataset_id, account_id)
    if item["input_class"] != "real":
        return DraftSource(resolve_snapshot(ws, account_id, dataset_id), SOURCE_TYPE)
    if "WITHDRAWN" in item["blocking_codes"]:
        raise ReplyOpsError("SOURCE_WITHDRAWN", "This dataset was withdrawn; it is not drafted.")
    try:
        records = ws.read_private_records(item)
    except OSError:
        raise ReplyOpsError("SOURCE_MISSING",
                            "The import's records are no longer stored.") from None
    return DraftSource(Snapshot(snapshot_id=dataset_id, account_id=account_id,
                                import_id=dataset_id, snapshot_digest=item["records_digest"],
                                records=records), SOURCE_TYPE_REAL)


def opaque_handle(prefix: str, snapshot: Snapshot, value: str, *, key: bytes) -> str:
    """A content-free handle for a thread or message ID inside one snapshot.

    Thread IDs can be subject lines or provider IDs, so they never appear in a job's
    ``source_ref``/``source_key`` (which tool receipts show). The handle is an HMAC under the
    registry's private key (:meth:`Workspace.handle_key`, never in receipts), so knowing the
    snapshot digest (which receipts do show) does not let anyone confirm a guessed ID.
    """
    material = canonical_json([snapshot.snapshot_digest, value]).encode("utf-8")
    return f"{prefix}-{hmac.new(key, material, hashlib.sha256).hexdigest()[:16]}"


def _greeting_name(address: str) -> str:
    local = address.split("@", 1)[0]
    first = local.replace("_", ".").replace("-", ".").split(".")[0]
    return first[:1].upper() + first[1:] if first else "there"


def fake_draft_text(message: EmailMessage) -> str:
    """Deterministic text derived only from the approved synthetic message."""
    subject = message.subject.strip() or "your message"
    marker = sha256_bytes(message.content_digest.encode("ascii"))[:8]
    return (
        f"Hello {_greeting_name(message.from_addr)},\n\n"
        f"Thank you for your message about \"{subject}\". I have read it and will follow up "
        "once I have checked the details.\n\n"
        "Best regards,\n\n"
        f"[ReplyOps offline fake draft {marker}: generated without a model; not sent.]"
    )


def draft_thread(
    ws: Workspace, store: Any, *, principal: str, account_id: str, dataset_id: str,
    thread_id: str,
) -> dict[str, Any]:
    ws.authorize(principal, account_id, "fake_draft", dataset_id)
    account = ws.accounts.get(account_id)
    try:
        source = resolve_draft_source(ws, account_id, dataset_id)
    except ReplyOpsError as exc:
        ws.audit(principal, account_id, "fake_draft", dataset_id, "denied", exc.code)
        raise
    snapshot = source.snapshot
    messages = snapshot.thread(thread_id)
    if not messages:
        raise ReplyOpsError("UNKNOWN_THREAD", "No such thread in the approved snapshot.")
    incoming = [m for m in messages if m.direction != "outbound"]
    if not incoming:
        raise ReplyOpsError("NO_INCOMING_MESSAGE", "Thread has no incoming message to answer.")
    target = incoming[-1]
    source_ref = (f"{snapshot.snapshot_id}#"
                  f"{opaque_handle('th', snapshot, thread_id, key=ws.handle_key())}")
    job, created = store.create_job(
        source_key=f"replyops:{account_id}:{source_ref}:{TASK}", principal=principal,
        client_id=account_id, profile=account.hermes_profile, task=TASK, release_id=None,
        source_type=source.source_type, source_ref=source_ref,
        source_digest=snapshot.snapshot_digest)
    if job["status"] == "queued":
        store.transition(job["job_id"], "running")
        try:
            store.save_draft(
                job_id=job["job_id"], client_id=account_id, body=fake_draft_text(target),
                evidence=[{"kind": source.source_type, "snapshot_id": snapshot.snapshot_id,
                           "snapshot_digest": snapshot.snapshot_digest, "thread_id": thread_id,
                           "message_id": target.message_id,
                           "content_digest": target.content_digest}],
                uncertainties=["Offline fake draft: placeholder text, not a real answer."],
                blocked_actions=list(BLOCKED_ACTIONS),
                writer=dict(WRITER) if source.input_class == "synthetic" else {
                    **WRITER, "input_class": source.input_class, "mode": source.mode})
            job = store.transition(job["job_id"], "awaiting_review")
        except Exception:
            store.transition(job["job_id"], "failed", error="fake drafter failed")
            raise
    ws.audit(principal, account_id, "fake_draft", dataset_id, job["status"])
    return {"ok": True, "created": created, **job_receipt(store, job, ws)}


# Writer fields safe for receipts. Plans, subjects, edit reasons and authors stay in the
# operator review view. ``priority`` and ``tag`` are the triage_reply program's enum labels.
WRITER_RECEIPT_FIELDS = ("backend", "version", "model", "program", "program_version", "lm",
                         "lm_version", "dspy", "network", "lm_endpoint", "input_snapshot_digest",
                         "context_digest", "program_digest", "program_release", "prompt_digest",
                         "priority", "tag", "tags", "prompt_variant")


def job_snapshot_problem(ws: Workspace, job: dict[str, Any]) -> str | None:
    """Integrity of the snapshot a job was drafted from (``None`` when still as approved).
    For a production draft of a real import: the import still exists, is real and not
    withdrawn, and its records digest is unchanged."""
    snapshot_id = job_snapshot_id(job)
    if job.get("source_type") == SOURCE_TYPE_REAL:
        row = ws.conn.execute("SELECT * FROM imports WHERE import_id = ? AND account_id = ?",
                              (snapshot_id, job["client_id"])).fetchone()
        if row is None or row["input_class"] != "real" or "WITHDRAWN" in json.loads(
                row["blocking_codes"]):
            return "SOURCE_MISSING"
        if row["records_digest"] != job.get("source_digest"):
            return "SOURCE_CONTENT_CHANGED"
        try:  # re-hash the stored records, as the synthetic path re-hashes its snapshot
            ws.read_private_records(dict(row))
        except (OSError, ReplyOpsError):
            return "SOURCE_CONTENT_CHANGED"
        return None
    row = ws.conn.execute("SELECT * FROM snapshots WHERE snapshot_id = ? AND account_id = ?",
                          (snapshot_id, job["client_id"])).fetchone()
    if row is None:
        return "SNAPSHOT_MISSING"
    if row["snapshot_digest"] != job.get("source_digest"):
        return "SNAPSHOT_CONTENT_CHANGED"
    return ws.snapshot_problem(dict(row))


APPROVAL_SCHEMA = "replyops.approval/1"


def approval_digest(draft: dict[str, Any]) -> str:
    """ReplyOps approval binding over the whole draft record.

    PersonaDesk's ``artifact_hash`` covers job, revision, account, body and evidence only;
    this digest also binds the subject, plan, reason codes, input class and the rest of the
    writer record, the uncertainties and the blocked actions. It is stored at approval
    (``review_bindings``) and recomputed for ``approval_valid``; legacy fixture jobs are not
    affected."""
    return digest_json({"schema": APPROVAL_SCHEMA, **{k: draft[k] for k in (
        "job_id", "revision", "client_id", "artifact_hash", "body", "evidence",
        "uncertainties", "blocked_actions", "writer")}})


def approval_binding_valid(ws: Workspace, review: dict[str, Any],
                           draft: dict[str, Any]) -> bool:
    row = ws.conn.execute("SELECT * FROM review_bindings WHERE review_id = ?",
                          (review["review_id"],)).fetchone()
    return bool(row is not None and row["draft_hash"] == draft["artifact_hash"]
                and row["approval_digest"] == approval_digest(draft))


def job_receipt(store: Any, job: dict[str, Any], ws: Workspace | None = None) -> dict[str, Any]:
    """Metadata-only job view: never the draft body, plan, reasons, or any message text.

    With ``ws`` the receipt also reports whether the source snapshot still matches what was
    approved; an approval only counts as valid while it does."""
    draft = store.latest_draft(job["job_id"])
    receipt = {k: job[k] for k in ("job_id", "status", "task", "source_type", "source_ref",
                                   "source_digest", "release_id", "created_at", "updated_at")
               if k in job}
    if job.get("source_type") in MODES:
        receipt["input_class"], receipt["mode"] = MODES[job["source_type"]]
    problem = None
    if ws is not None:
        problem = job_snapshot_problem(ws, job)
        receipt["snapshot_integrity"] = "verified" if problem is None else problem
    if draft is not None:
        receipt["draft"] = {k: draft[k] for k in ("draft_id", "revision", "artifact_hash")}
        receipt["draft"]["writer"] = {k: draft["writer"][k] for k in WRITER_RECEIPT_FIELDS
                                      if k in draft["writer"]}
        reviews = store.job_reviews(job["job_id"])
        last = reviews[-1] if reviews else None
        receipt["review"] = None if last is None else {
            "decision": last["decision"], "draft_hash": last["draft_hash"],
            "applies_to_latest": last["draft_hash"] == draft["artifact_hash"]}
        simulated = ws is not None and last is not None and ws.simulated(last["reviewer"])
        if simulated:  # a demo-only approval: never valid outside the demo runner
            receipt.update(ws.demo_fields(last["reviewer"]))
        receipt["approval_valid"] = bool(
            job["status"] == "approved" and last is not None and last["decision"] == "approve"
            and last["draft_hash"] == draft["artifact_hash"] and problem is None
            and ws is not None and approval_binding_valid(ws, last, draft)
            and (not simulated or ws.demo_runner))
    return receipt


def job_snapshot_id(job: dict[str, Any]) -> str:
    return str(job.get("source_ref") or "").split("#", 1)[0]


def scrub_revoked_drafts(ws: Workspace, store: Any, account_id: str) -> int:
    """Blank the PersonaDesk drafts of every snapshot of ``account_id`` revoked by a purge or
    withdrawal that this job ledger has not scrubbed yet (snapshot jobs only; legacy fixture
    jobs are never touched). Returns the number of jobs scrubbed."""
    rows = ws.conn.execute(
        "SELECT snapshot_id FROM revoked_snapshots WHERE account_id = ? AND scrubbed_at IS NULL",
        (account_id,)).fetchall()
    total = 0
    for row in rows:
        total += store.revoke_snapshot_drafts(client_id=account_id,
                                              snapshot_id=row["snapshot_id"])
        ws.conn.execute("UPDATE revoked_snapshots SET scrubbed_at = ? WHERE snapshot_id = ?",
                        (now(), row["snapshot_id"]))
        ws.conn.commit()
    return total


def owned_job(store: Any, job_id: str, account_id: str, ws: Workspace | None = None,
              principal: str | None = None) -> dict[str, Any]:
    """A ReplyOps job of this account. With ``ws`` (operator paths: show, revise, review,
    history, correct) pending draft revocations are applied first, and a job drafted from a
    sealed-test snapshot is refused (``SEALED_TEST_RESTRICTED``)."""
    if ws is not None:
        scrub_revoked_drafts(ws, store, account_id)
    try:
        job = store.get_job(job_id)
    except KeyError:
        raise ReplyOpsError("UNKNOWN_HANDLE", "No such job for this account.") from None
    if job.get("source_type") not in SOURCE_TYPES or job["client_id"] != account_id:
        raise PermissionDenied("UNKNOWN_HANDLE", "No such job for this account.")
    if ws is not None:
        row = ws.conn.execute("SELECT import_id FROM snapshots WHERE snapshot_id = ?",
                              (job_snapshot_id(job),)).fetchone()
        if row is not None and sealed_test_import(ws, row["import_id"]):
            ws.audit(principal or "unknown", account_id, "job", job_id, "denied",
                     "SEALED_TEST_RESTRICTED")
            raise ReplyOpsError("SEALED_TEST_RESTRICTED", SEALED_MESSAGE)
    return job
