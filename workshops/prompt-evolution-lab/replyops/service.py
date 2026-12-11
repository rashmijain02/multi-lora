# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Operator workflows: import, declare, approve, list (SYNTHETIC_DATA.md section 1).

Classification is decided here and only here:

* omitted declaration -> ``real`` (default), quarantined, blocked from drafting;
* explicit ``real`` -> quarantined; only Phase 3 conversion (:mod:`replyops.conversion`)
  turns it into a separate, approved synthetic dataset;
* explicit ``synthetic`` by the authorized importing operator, confirmed against the exact
  file digest and accompanied by a provenance manifest -> validation, then an approval by a
  *different* authorized operator creates an immutable synthetic snapshot.

Unknown values, repeated or conflicting declarations, and unauthorized actors are rejected.
File names, mapping contents, and record fields are never consulted for classification.
A declared-synthetic import is also compared with the account's quarantined real imports
(Phase 3 copying gate), so lightly edited real mail cannot be declared synthetic.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .adapters import parse_export
from .errors import ReplyOpsError
from .leakage import copying_codes
from .mapping import FieldMapping
from .paths import restrict_dir
from .records import EmailMessage, digest_json, dump_records, records_digest, sha256_bytes
from .registry import SNAPSHOT_GRANTS, Workspace, atomic_write, now
from .validation import DETECTOR_NOTE, ValidationReport, validate_synthetic

DECLARATION_VALUES = ("real", "synthetic")


def parse_declaration(value: Any) -> str | None:
    """``None`` means omitted (default real). Anything but the exact two values is rejected."""
    if value is None:
        return None
    if not isinstance(value, str) or value not in DECLARATION_VALUES:
        raise ReplyOpsError("UNKNOWN_DECLARATION",
                            "Declaration must be exactly 'real' or 'synthetic'.")
    return value


def dataset_view(ws: Workspace, item: dict[str, Any]) -> dict[str, Any]:
    """Metadata-only description of an import: no subjects, bodies, or addresses."""
    view = {k: item[k] for k in (
        "import_id", "account_id", "stage", "input_class", "class_source", "format",
        "record_count", "duplicate_count", "file_digest", "records_digest", "blocking_codes",
        "imported_at", "updated_at")}
    view["dataset_id"] = view.pop("import_id")
    snapshot = ws.snapshot_for_import(item["import_id"])
    if snapshot:
        view["snapshot"] = {k: snapshot[k] for k in (
            "snapshot_id", "snapshot_digest", "message_count", "thread_count", "approved_at")}
        problem = ws.snapshot_problem(snapshot)
        view["snapshot"]["integrity"] = "verified" if problem is None else problem
        view.update(ws.demo_fields(snapshot["approver"]))
    if ws.is_demo:
        view["demo_home"] = True
    if item["class_source"] == "explicit" and ws.declaration(item["import_id"]):
        view["validation_note"] = DETECTOR_NOTE
    if item["class_source"] == "converted":
        from .conversion import conversion_summary

        view["conversion"] = conversion_summary(ws, item["import_id"])
    return view


def declared_report(ws: Workspace, account_id: str, import_id: str, records: list[Any],
                    provenance: Any) -> ValidationReport:
    """Phase 1 validation plus the Phase 3 copying gate against the account's quarantined
    real imports (read inside the conversion boundary; findings carry codes only)."""
    report = validate_synthetic(records, provenance)
    sources: list[str] = []
    rows = ws.conn.execute(
        "SELECT import_id FROM imports WHERE account_id = ? AND input_class = 'real'"
        " AND import_id != ? ORDER BY import_id", (account_id, import_id)).fetchall()
    for row in rows:
        real = ws.get_import(row["import_id"], account_id)
        try:
            sources += [t for r in ws.read_private_records(real)
                        for t in (r.subject, r.body_text)]
        except (OSError, ReplyOpsError):
            report.findings.append({"record": None, "field": "records",
                                    "code": "REAL_SOURCE_UNREADABLE"})
    texts = [t for r in records for t in (r.subject, r.body_text)]
    for code in sorted(copying_codes(texts, sources)):
        report.findings.append({"record": None, "field": "records", "code": code})
    if report.findings:
        unique = {(f["record"], f["field"], f["code"]) for f in report.findings}
        report.findings = [{"record": r, "field": f, "code": c} for r, f, c in sorted(
            unique, key=lambda t: (t[0] or 0, t[1], t[2]))]
        report.counts["findings"] = len(report.findings)
        report.passed = False
    return report


def _refuse_real_overlap(ws: Workspace, principal: str, account_id: str, action: str,
                         subject: str | None, records: list[EmailMessage],
                         exclude_import_id: str | None = None) -> None:
    """A synthetic claim may not cover records already held as real input (quarantined,
    rejected-declaration, purged, or withdrawn), exactly or after normalization
    (:meth:`EmailMessage.overlap_digest`). The error carries a code only, never content."""
    if ws.overlaps_real_input(account_id, [r.content_digest for r in records],
                              exclude_import_id, [r.overlap_digest() for r in records]):
        ws.audit(principal, account_id, action, subject, "denied", "OVERLAPS_REAL_INPUT")
        raise ReplyOpsError(
            "OVERLAPS_REAL_INPUT",
            "Records in this file are already held as real input for this account; they "
            "cannot be declared synthetic.")


def _update(ws: Workspace, import_id: str, **fields: Any) -> None:
    if "blocking_codes" in fields:
        fields["blocking_codes"] = json.dumps(fields["blocking_codes"])
    sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
    ws.conn.execute(f"UPDATE imports SET {sets} WHERE import_id = ?",
                    (*fields.values(), now(), import_id))


def import_file(
    ws: Workspace, *, principal: str, account_id: str, data: bytes, mapping: FieldMapping,
    declare: str | None = None, confirm_digest: str | None = None,
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws.authorize(principal, account_id, "import")
    declared = parse_declaration(declare)
    file_digest = sha256_bytes(data)
    if declared is not None and confirm_digest != file_digest:
        ws.audit(principal, account_id, "import", None, "denied", "DECLARATION_UNCONFIRMED")
        raise ReplyOpsError("DECLARATION_UNCONFIRMED",
                            "An explicit declaration must confirm the file's SHA-256 digest.")
    account = ws.accounts.get(account_id)
    existing = ws.conn.execute(
        "SELECT import_id FROM imports WHERE account_id = ? AND file_digest = ?"
        " AND mapping_digest = ?", (account_id, file_digest, mapping.digest)).fetchone()
    if existing:
        import_id, created = existing["import_id"], False
    else:
        import_id = "imp-" + uuid.uuid4().hex[:12]
        stamp = now()
        try:
            records, duplicates = parse_export(
                data, mapping, account_id=account_id, source_id=import_id,
                owned_addresses=account.owned_addresses, imported_at=stamp)
        except ReplyOpsError as exc:
            ws.audit(principal, account_id, "import", None, "rejected", exc.code)
            raise
        if declared == "synthetic":
            _refuse_real_overlap(ws, principal, account_id, "import", None, records)
        stored = dump_records(records)
        path = ws.private_records_path(account_id, import_id)
        # Registry row first, raw file second, one commit: a UNIQUE conflict (a concurrent
        # import of the same file) or a failed write leaves neither a row nor an orphan file.
        try:
            ws.conn.execute(
                "INSERT INTO imports (import_id, account_id, importer, imported_at, file_digest,"
                " mapping_digest, format, record_count, duplicate_count, records_digest,"
                " store_digest, input_class, class_source, stage, blocking_codes, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'real', 'default', 'quarantined', ?,"
                " ?)",
                (import_id, account_id, principal, stamp, file_digest, mapping.digest,
                 mapping.format, len(records), duplicates, records_digest(records),
                 sha256_bytes(stored), json.dumps(["REAL_INPUT_QUARANTINED"]), stamp))
            ws.index_records(import_id, account_id, records)
            atomic_write(path, stored, base=ws.home)
            ws.conn.commit()
        except BaseException as exc:
            ws.conn.rollback()
            path.unlink(missing_ok=True)
            _remove_empty(path.parent)
            if not isinstance(exc, sqlite3.IntegrityError):
                raise
            existing = ws.conn.execute(
                "SELECT import_id FROM imports WHERE account_id = ? AND file_digest = ?"
                " AND mapping_digest = ?", (account_id, file_digest, mapping.digest)).fetchone()
            if existing is None:
                raise
        if existing:  # lost the race: the concurrent import is the same dataset
            import_id, created = existing["import_id"], False
        else:
            ws.audit(principal, account_id, "import", import_id, "quarantined")
            created = True
    if declared is not None:
        declare_import(ws, principal=principal, account_id=account_id, import_id=import_id,
                       declared_class=declared, confirm_digest=confirm_digest,
                       provenance=provenance)
    view = dataset_view(ws, ws.get_import(import_id, account_id))
    return {"ok": True, "created": created, **view,
            "note": "Real/default imports stay quarantined; nothing is drafted or sent."}


def _remove_empty(directory: Path) -> None:
    try:
        directory.rmdir()
    except OSError:
        pass


def declare_import(
    ws: Workspace, *, principal: str, account_id: str, import_id: str, declared_class: Any,
    confirm_digest: str | None, provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws.authorize(principal, account_id, "declare", import_id)
    item = ws.get_import(import_id, account_id)
    declared = parse_declaration(declared_class)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "declare", import_id, "denied", code)
        return ReplyOpsError(code, message)

    if declared is None:
        raise deny("UNKNOWN_DECLARATION", "Declaration must be exactly 'real' or 'synthetic'.")
    if item["class_source"] == "converted":
        raise deny("NOT_DECLARABLE", "A converted dataset is not an import; it cannot be "
                   "declared (approve it with approve-conversion).")
    if principal != item["importer"]:
        raise deny("DECLARATION_NOT_BY_IMPORTER",
                   "Only the authorized importing operator may declare this import.")
    if ws.declaration(import_id) is not None:
        raise deny("CONFLICTING_DECLARATION", "This import already has a declaration.")
    if confirm_digest != item["file_digest"]:
        raise deny("DECLARATION_UNCONFIRMED",
                   "The declaration must confirm the file's SHA-256 digest.")
    stamp = now()
    if declared == "real":
        ws.conn.execute(
            "INSERT INTO declarations (import_id, declared_class, operator, declared_at,"
            " file_digest, scope) VALUES (?, 'real', ?, ?, ?, 'whole_import')",
            (import_id, principal, stamp, item["file_digest"]))
        _update(ws, import_id, class_source="explicit")
        ws.conn.commit()
        ws.audit(principal, account_id, "declare", import_id, "real")
        return dataset_view(ws, ws.get_import(import_id, account_id))

    records = ws.read_private_records(item)
    _refuse_real_overlap(ws, principal, account_id, "declare", import_id, records,
                         exclude_import_id=import_id)
    report = declared_report(ws, account_id, import_id, records, provenance)
    ws.conn.execute(
        "INSERT INTO validations (import_id, ran_at, passed, report_digest, findings, counts)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (import_id, stamp, int(report.passed), report.digest, json.dumps(report.findings),
         json.dumps(report.counts)))
    provenance_json = json.dumps(provenance, sort_keys=True) if isinstance(provenance,
                                                                           dict) else None
    ws.conn.execute(
        "INSERT INTO declarations (import_id, declared_class, operator, declared_at,"
        " file_digest, scope, provenance, provenance_digest)"
        " VALUES (?, 'synthetic', ?, ?, ?, 'whole_import', ?, ?)",
        (import_id, principal, stamp, item["file_digest"], provenance_json,
         digest_json(provenance) if provenance_json else None))
    if report.passed:
        _update(ws, import_id, input_class="synthetic", class_source="explicit",
                stage="pending_approval", blocking_codes=["APPROVAL_REQUIRED"])
        ws.conn.commit()
        ws.audit(principal, account_id, "declare", import_id, "synthetic_pending_approval")
        return dataset_view(ws, ws.get_import(import_id, account_id))
    # A failed synthetic declaration is quarantined as real; it needs conversion, not a retry.
    _update(ws, import_id, input_class="real", class_source="explicit", stage="quarantined",
            blocking_codes=["SYNTHETIC_DECLARATION_REJECTED", *report.codes()])
    ws.conn.commit()
    ws.audit(principal, account_id, "declare", import_id, "rejected",
             "SYNTHETIC_DECLARATION_REJECTED")
    raise ReplyOpsError(
        "SYNTHETIC_DECLARATION_REJECTED",
        "Synthetic declaration failed validation; the import stays quarantined as real.",
        {"dataset_id": import_id, "codes": report.codes(), "findings": report.findings,
         "report_digest": report.digest, "validation_note": DETECTOR_NOTE})


def approve_import(
    ws: Workspace, *, principal: str, account_id: str, import_id: str,
    confirm_digest: str | None,
) -> dict[str, Any]:
    ws.authorize(principal, account_id, "approve", import_id)
    item = ws.get_import(import_id, account_id)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "approve", import_id, "denied", code)
        return ReplyOpsError(code, message)

    if item["input_class"] != "synthetic":
        raise deny("REAL_INPUT_QUARANTINED",
                   "Real/default input stays quarantined; convert it into a separate synthetic "
                   "dataset instead (split, convert, approve-conversion).")
    if item["class_source"] == "converted":
        raise deny("CONVERSION_APPROVAL_REQUIRED",
                   "A converted dataset is approved with approve-conversion.")
    if item["stage"] == "approved":
        raise deny("ALREADY_APPROVED", "This import already has an approved snapshot.")
    if item["stage"] != "pending_approval":
        raise deny("NOT_PENDING_APPROVAL", "This import is not awaiting approval.")
    declaration = ws.declaration(import_id)
    if declaration is None:
        raise deny("SYNTHETIC_DATA_NOT_READY", "No synthetic declaration is recorded.")
    if principal in (item["importer"], declaration["operator"]):
        raise deny("SELF_APPROVAL", "The importer/declarer cannot approve their own import.")
    if confirm_digest != item["records_digest"]:
        raise deny("APPROVAL_UNCONFIRMED", "Approval must confirm the records digest.")
    records = ws.read_private_records(item)
    provenance = json.loads(declaration["provenance"]) if declaration["provenance"] else None
    _refuse_real_overlap(ws, principal, account_id, "approve", import_id, records,
                         exclude_import_id=import_id)
    report = declared_report(ws, account_id, import_id, records, provenance)
    latest = ws.conn.execute(
        "SELECT report_digest FROM validations WHERE import_id = ?"
        " ORDER BY validation_id DESC LIMIT 1", (import_id,)).fetchone()
    if not report.passed or latest is None or latest["report_digest"] != report.digest:
        raise deny("VALIDATION_CHANGED", "Validation no longer matches the declared content.")

    create_snapshot(ws, principal=principal, account_id=account_id, item=item,
                    records=records, report_digest=report.digest, extra={
                        "provenance_digest": declaration["provenance_digest"],
                        "declared_by": declaration["operator"],
                        "derivation": (provenance or {}).get("derivation")})
    ws.audit(principal, account_id, "approve", import_id, "approved")
    return {"ok": True, **dataset_view(ws, ws.get_import(import_id, account_id)),
            "note": "Approval grants synthetic drafting only, not publication or sending."}


def create_snapshot(ws: Workspace, *, principal: str, account_id: str, item: dict[str, Any],
                    records: list[Any], report_digest: str, extra: dict[str, Any],
                    files: dict[str, bytes] | None = None) -> str:
    """Write an immutable approved snapshot (messages, manifest, optional extra files) and
    mark the import approved, atomically. Returns the snapshot ID."""
    snapshot_id = "snap-" + uuid.uuid4().hex[:12]
    data = dump_records(records)
    snapshot_digest = sha256_bytes(data)
    stamp = now()
    threads = len({r.thread_id for r in records})
    manifest = {
        "schema": "replyops.snapshot/1", "snapshot_id": snapshot_id, "account_id": account_id,
        "dataset_id": item["import_id"], "snapshot_digest": snapshot_digest,
        "records_digest": item["records_digest"], "report_digest": report_digest,
        "approved_by": principal, "approved_at": stamp,
        "message_count": len(records), "thread_count": threads,
        "grants": list(SNAPSHOT_GRANTS), **extra,
        **({"demo_simulated_approval": True} if ws.simulated(principal) else {}),
    }
    manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
    target = ws.snapshot_dir(account_id, snapshot_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=target.parent))
    try:
        restrict_dir(staging)  # mkdtemp's 0700, or 2770 in a group-shared home
        (staging / "messages.jsonl").write_bytes(data)
        (staging / "manifest.json").write_bytes(manifest_bytes)
        for name, content in (files or {}).items():
            (staging / name).write_bytes(content)
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    try:
        ws.conn.execute(
            "INSERT INTO snapshots (snapshot_id, account_id, import_id, snapshot_digest,"
            " records_digest, report_digest, approver, approved_at, message_count,"
            " thread_count, manifest_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (snapshot_id, account_id, item["import_id"], snapshot_digest,
             item["records_digest"], report_digest, principal, stamp, len(records), threads,
             sha256_bytes(manifest_bytes)))
        _update(ws, item["import_id"], stage="approved", blocking_codes=[])
        ws.conn.commit()
    except BaseException:
        ws.conn.rollback()
        shutil.rmtree(target, ignore_errors=True)
        raise
    return snapshot_id


def list_datasets(ws: Workspace, *, principal: str, account_id: str) -> list[dict[str, Any]]:
    ws.authorize(principal, account_id, "list")
    rows = ws.conn.execute(
        "SELECT import_id FROM imports WHERE account_id = ? ORDER BY imported_at, import_id",
        (account_id,)).fetchall()
    return [dataset_view(ws, ws.get_import(r["import_id"], account_id)) for r in rows]
