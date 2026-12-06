# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Read-only ReplyOps sidecar for the Hermes WebUI "ReplyOps" extension (Phase 5).

The WebUI extension cannot add backend routes, so its data comes from this small loopback
service (the same pattern as the Workshop 5 PersonaDesk sidecar). WebUI's same-origin proxy
forwards ``/api/extensions/replyops/sidecar/<path>`` to it and adds the
``X-Hermes-Sidecar-Token`` header (``proxy_auth: token-v1``).

Rules this service enforces:

* It binds to ``127.0.0.1`` only (any other host is refused before a socket is opened) and
  answers ``GET`` only; every other method gets 405 and nothing is ever written.
* Every route except ``/health`` needs the token-v1 secret: 503 while the token file does not
  exist, 401 when the header is missing or wrong. The file is re-read per request so WebUI
  can rotate it.
* One sidecar serves one ReplyOps account, bound from ``--profile`` through the registry's
  *pinned* account configuration; the OS user running it must be one of that account's pinned
  operators (403 otherwise), as for every ``replyops`` command.
* The registry (``registry.db``) and the PersonaDesk job ledger are opened read-only
  (``file:...?mode=ro`` plus ``PRAGMA query_only``). :class:`ReadOnlyWorkspace` reuses the
  registry's public read helpers but never migrates, pins, audits or creates the handle key;
  release files are read only when the account's release folder already exists.

What it shows (metadata unless stated):

* overview: the account binding, counts, the active program release;
* imports: :func:`replyops.service.dataset_view` (class, stage, source, counts, digests,
  blocking codes);
* production drafting: job receipts (:func:`replyops.drafter.job_receipt`), and per job the
  revision chain with hashes, draft text, plan, citations, writer receipts, reviews with their
  approval-binding validity (``STALE_REVISION`` when the approval names an older revision) and
  correction metadata. Source mail text (the owner's own real mail in production mode) is
  returned only by ``/v1/jobs/<job>/context``: the point-in-time context of that draft, up to
  its cutoff. Lists never carry message or draft text, and nothing is logged unless
  ``REPLYOPS_SIDECAR_VERBOSE`` is set (then only the request line);
* learning (synthetic only): conversions with gate codes and counts, approved snapshots,
  source-family split summaries (opaque handles), replay summaries, optimization jobs,
  evaluations (decision, interval, reasons, counts; never per-case rows), program releases;
* audit: the content-free registry audit trail.

Sealed-test cases and hidden reference replies are never read; private keys, the handle key,
lineage files and correction texts are never opened. Drafting, reviews and every other change
stay on the ``replyops`` CLI. Nothing is ever sent.

Run (from ``workshops/prompt-evolution-lab``)::

    uv run replyops-sidecar --profile ro-demo [--home <replyops-home>] [--state-db <ledger>]
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .accounts import Account, accounts_from_raw, authorize_operator, operators_from_raw
from .errors import ReplyOpsError
from .paths import HOME_ENV, LAB_ROOT
from .registry import CONFIG_PIN, Snapshot, Workspace

EXTENSION_ID = "replyops"
TOKEN_HEADER = "X-Hermes-Sidecar-Token"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")
JOB_ID_RE = re.compile(r"^job-[0-9a-f]{12}$")
IMPORT_ID_RE = re.compile(r"^imp-[0-9a-f]{12}$")
SNAPSHOT_ID_RE = re.compile(r"^snap-[0-9a-f]{12}$")
REPLAY_ID_RE = re.compile(r"^rpl-[0-9a-f]{12}$")
CONVERSION_ID_RE = re.compile(r"^conv-[0-9a-f]{12}$")
PREVIEW_CHARS = 140
LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8767  # must match the replyops origin in the WebUI manifests
VERBOSE_ENV = "REPLYOPS_SIDECAR_VERBOSE"
LIST_LIMIT = 200
AUDIT_LIMIT = 200
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
}
RELEASE_AUDIT_FIELDS = ("at", "action", "approver", "release_id", "revoked")
EVALUATION_REPORT_FIELDS = ("decision", "reasons", "gain", "ci95", "resamples", "holdout_fresh",
                            "scorer", "lm", "network", "counts", "metrics", "passed",
                            "decision_rule", "note")


class NotFound(Exception):
    pass


class Unavailable(Exception):
    """A data source is missing (503); the message names no path."""


class ReadOnlyViolation(ReplyOpsError):
    code = "SIDECAR_READ_ONLY"


def resolve_token_file(env: dict[str, str] | None = None, ext_id: str = EXTENSION_ID) -> Path:
    """Same lookup order as hermes-webui ``docs/EXTENSIONS.md`` (sidecar proxy auth)."""
    env = dict(os.environ) if env is None else env
    if env.get("HERMES_EXT_SIDECAR_TOKEN_FILE"):
        return Path(env["HERMES_EXT_SIDECAR_TOKEN_FILE"]).expanduser()
    name = Path("sidecar-auth") / f"{ext_id}.token"
    if env.get("HERMES_WEBUI_STATE_DIR"):
        return Path(env["HERMES_WEBUI_STATE_DIR"]).expanduser() / name
    if env.get("HERMES_HOME"):
        return Path(env["HERMES_HOME"]).expanduser() / "webui" / name
    if os.name == "nt" and env.get("LOCALAPPDATA"):
        return Path(env["LOCALAPPDATA"]) / "hermes" / "webui" / name
    return Path.home() / ".hermes" / "webui" / name


def default_home(env: dict[str, str] | None = None) -> Path:
    """``REPLYOPS_HOME`` or the lab's ``artifacts/replyops``, like :func:`paths.replyops_home`
    but without creating anything."""
    env = dict(os.environ) if env is None else env
    value = env.get(HOME_ENV)
    return Path(value).expanduser() if value else LAB_ROOT / "artifacts" / "replyops"


class OperatorDenied(Exception):
    """The OS user running the sidecar is not a pinned operator of the account."""


def connect_read_only(db: Path) -> sqlite3.Connection:
    """Open an existing SQLite file read-only; never creates it and writes no data.

    For a WAL-mode database (the PersonaDesk ledger) SQLite may still create its ``-wal`` and
    ``-shm`` coordination files beside it; they carry no content written by the sidecar."""
    if not db.is_file():
        raise Unavailable("database not found")
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


# ---- read-only registry and ledger ---------------------------------------------------------
class ReadOnlyWorkspace(Workspace):
    """The registry's read helpers over a read-only connection.

    Unlike :class:`Workspace` it does not run the schema script or migrations, pin the
    configuration, record bound profiles or backfill indexes. Accounts and operators come from
    the configuration *pinned* in the registry (what every command is authorized against).
    Anything that would write (audit, authorize, re-pin) or read the private handle key
    raises :class:`ReadOnlyViolation`.
    """

    def __init__(self, home: Path, conn: sqlite3.Connection):  # deliberately no super()
        self.home = home.resolve()
        self.config = None
        self.conn = conn
        try:
            pinned = conn.execute("SELECT * FROM config_pins WHERE name = ?",
                                  (CONFIG_PIN,)).fetchone()
            demo = conn.execute("SELECT * FROM demo_registry WHERE id = 1").fetchone()
        except sqlite3.OperationalError:
            raise Unavailable("registry not initialized") from None
        if pinned is None:
            raise Unavailable("registry not initialized")
        self.pinned = dict(pinned)
        try:
            self.document = json.loads(pinned["content"])
            self.accounts = accounts_from_raw(self.document.get("accounts"))
            self.operators = operators_from_raw(self.document.get("operators"))
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            raise Unavailable("pinned configuration unreadable") from None
        self.config_digest = pinned["digest"]
        self.demo_token = demo["token"] if demo else None
        self.simulated_principals = frozenset(
            json.loads(demo["simulated_principals"]) if demo else ())
        self.demo_runner = False
        self._records: dict[tuple[str, str], Any] = {}

    def audit(self, *args: Any, **kwargs: Any) -> None:
        raise ReadOnlyViolation(None, "The sidecar never writes the audit trail.")

    def authorize(self, *args: Any, **kwargs: Any) -> None:
        raise ReadOnlyViolation(None, "The sidecar authorizes once, without auditing.")

    def repin_config(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ReadOnlyViolation(None, "The sidecar never re-pins the configuration.")

    def handle_key(self) -> bytes:
        raise ReadOnlyViolation(None, "The sidecar never reads the private handle key.")

    def snapshot_for_import_of(self, snapshot_id: str) -> str | None:
        """The dataset (import) handle of a snapshot, if ``snapshot_id`` is one."""
        row = self.conn.execute("SELECT import_id FROM snapshots WHERE snapshot_id = ?",
                                (snapshot_id,)).fetchone()
        return row["import_id"] if row else None

    def read_private_records(self, item: dict[str, Any]) -> list[Any]:
        """Digest-checked private records, cached for the life of one request."""
        key = (item["import_id"], item["store_digest"])
        if key not in self._records:
            self._records[key] = super().read_private_records(item)
        return self._records[key]


def read_only_store(conn: sqlite3.Connection) -> Any:
    """PersonaDesk's :class:`Store` read methods over a read-only connection (no schema
    script, no migrations)."""
    from hermes_plugin.store import Store

    class ReadOnlyStore(Store):
        def __post_init__(self) -> None:
            self.conn.row_factory = sqlite3.Row

    return ReadOnlyStore(conn)


@dataclass(frozen=True)
class SidecarConfig:
    profile: str
    home: Path
    token_file: Path
    principal: str
    state_db: Path | None = None  # default: <home>/state/<profile>.db (the replyops CLI's)
    labels_file: Path | None = None  # optional labels.json for read-only triage eval view

    @property
    def ledger(self) -> Path:
        return self.state_db or self.home / "state" / f"{self.profile}.db"


class ReplyOpsData:
    """One request's read-only view of one account."""

    def __init__(self, config: SidecarConfig, ws: ReadOnlyWorkspace, store: Any | None):
        self.config, self.ws, self.store = config, ws, store
        try:
            self.account: Account = ws.accounts.for_profile(config.profile)
        except ReplyOpsError:
            raise NotFound("profile not bound to a ReplyOps account") from None
        self.account_id = self.account.account_id
        self._sources: dict[str, Any] = {}

    def _resolve_source(self, dataset_id: str) -> Any:
        from .drafter import resolve_draft_source

        if dataset_id not in self._sources:
            self._sources[dataset_id] = resolve_draft_source(
                self.ws, self.account_id, dataset_id)
        return self._sources[dataset_id]

    # ---- overview and imports ------------------------------------------------------------
    def overview(self) -> dict[str, Any]:
        ws, account_id = self.ws, self.account_id
        imports: dict[str, int] = {}
        for row in ws.conn.execute(
                "SELECT input_class, stage, COUNT(*) AS n FROM imports WHERE account_id = ?"
                " GROUP BY input_class, stage", (account_id,)):
            imports[f"{row['input_class']}/{row['stage']}"] = row["n"]
        jobs: dict[str, int] = {}
        for job in self._job_rows():
            mode = "production" if job["source_type"] == "replyops_real_import" else "synthetic"
            jobs[f"{mode}/{job['status']}"] = jobs.get(f"{mode}/{job['status']}", 0) + 1

        def count(table: str) -> int:
            return ws.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE account_id = ?",
                                   (account_id,)).fetchone()[0]

        releases = self.releases()
        return {
            "account": {"account_id": account_id, "hermes_profile": self.account.hermes_profile,
                        "fictional_demo": self.account.fictional_demo,
                        "learning_consent": self.account.learning_consent,
                        "owned_address_count": len(self.account.owned_addresses)},
            "registry": {"demo_home": ws.is_demo, "config_digest": ws.pinned["digest"],
                         "config_pinned_at": ws.pinned["pinned_at"]},
            "ledger_available": self.store is not None,
            "counts": {"imports": imports, "jobs": jobs,
                       "corrections": count("corrections"), "conversions": count("conversions"),
                       "snapshots": count("snapshots"), "replays": count("replay_runs"),
                       "optimization_jobs": count("optimization_jobs"),
                       "evaluations": count("evaluations"),
                       "program_releases": count("program_releases")},
            "active_release": releases["active_release"],
            "baseline_active": releases["baseline_active"],
            "note": "Read-only. Drafts are never sent; review them with the replyops CLI. "
                    "Production drafting may use your own real mail; every learning path uses "
                    "approved synthetic data only.",
        }

    def imports(self) -> list[dict[str, Any]]:
        from .service import dataset_view

        rows = self.ws.conn.execute(
            "SELECT import_id FROM imports WHERE account_id = ? ORDER BY imported_at,"
            " import_id LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        return [dataset_view(self.ws, self.ws.get_import(r["import_id"], self.account_id))
                for r in rows]

    def import_messages(self, dataset_id: str) -> dict[str, Any]:
        """Threads and messages of one import (real or approved synthetic), read through the
        same integrity check drafting uses. Sealed-test datasets are always refused."""
        from .drafter import sealed_test_import

        if not IMPORT_ID_RE.match(dataset_id):
            raise NotFound("unknown import")
        try:
            self.ws.get_import(dataset_id, self.account_id)
        except ReplyOpsError:
            raise NotFound("unknown import") from None
        if sealed_test_import(self.ws, dataset_id):
            return {"dataset_id": dataset_id, "available": False,
                    "code": "SEALED_TEST_RESTRICTED"}
        try:
            source = self._resolve_source(dataset_id)
        except ReplyOpsError as exc:
            return {"dataset_id": dataset_id, "available": False, "code": exc.code}
        grouped: dict[str, list[Any]] = {}
        for rec in source.snapshot.records:
            grouped.setdefault(rec.thread_id, []).append(rec)
        threads = []
        for tid, msgs in grouped.items():
            ordered = sorted(msgs, key=lambda m: (m.sent_at, m.message_id))
            threads.append({
                "thread_id": tid,
                "subject": ordered[0].subject,
                "message_count": len(ordered),
                "started_at": ordered[0].sent_at,
                "last_at": ordered[-1].sent_at,
                "messages": [{
                    "message_id": m.message_id, "sent_at": m.sent_at,
                    "direction": m.direction, "from": m.from_addr,
                    "to": list(m.to), "cc": list(m.cc),
                    "subject": m.subject, "body": m.body_text,
                } for m in ordered],
            })
        threads.sort(key=lambda t: (t["started_at"], t["thread_id"]))
        return {
            "dataset_id": dataset_id, "available": True, "mode": source.mode,
            "input_class": source.input_class,
            "snapshot_id": source.snapshot.snapshot_id,
            "snapshot_digest": source.snapshot.snapshot_digest,
            "thread_count": len(threads),
            "message_count": len(source.snapshot.records),
            "threads": threads,
            "note": "Read-only view of stored records after integrity verification. "
                    "Never cached or stored by the browser.",
        }

    def snapshot_messages(self, snapshot_id: str) -> dict[str, Any]:
        """Threads and messages of one approved synthetic snapshot (never sealed-test)."""
        if not SNAPSHOT_ID_RE.match(snapshot_id):
            raise NotFound("unknown snapshot")
        row = self.ws.conn.execute(
            "SELECT import_id FROM snapshots WHERE snapshot_id = ? AND account_id = ?",
            (snapshot_id, self.account_id)).fetchone()
        if row is None:
            raise NotFound("unknown snapshot")
        result = self.import_messages(row["import_id"])
        result["snapshot_id"] = snapshot_id
        return result

    # ---- drafting jobs -------------------------------------------------------------------
    def _job_rows(self) -> list[dict[str, Any]]:
        from .drafter import SOURCE_TYPES, job_snapshot_id, sealed_test_import

        if self.store is None:
            return []
        marks = ", ".join("?" * len(SOURCE_TYPES))
        try:
            rows = self.store.conn.execute(
                f"SELECT * FROM jobs WHERE client_id = ? AND source_type IN ({marks})"
                " ORDER BY created_at DESC, job_id LIMIT ?",
                (self.account_id, *SOURCE_TYPES, LIST_LIMIT)).fetchall()
        except sqlite3.OperationalError:  # a ledger from before ReplyOps: no ReplyOps jobs
            return []
        out = []
        for row in rows:
            job = dict(row)
            snap = self.ws.snapshot_for_import_of(job_snapshot_id(job))
            if snap is not None and sealed_test_import(self.ws, snap):
                continue  # sealed test data is never shown (it cannot be drafted either)
            out.append(job)
        return out

    def _target_preview(self, job: dict[str, Any]) -> dict[str, Any] | None:
        from .drafter import job_snapshot_id, job_snapshot_problem

        if job_snapshot_problem(self.ws, job) is not None:
            return None
        drafts = self.store.drafts(job["job_id"])
        if not drafts or drafts[-1]["writer"].get("revoked"):
            return None
        first = drafts[0]
        cutoff = first["writer"].get("cutoff") or {}
        target = cutoff.get("target_message_id") or next(
            (e.get("message_id") for e in first["evidence"] if e.get("message_id")), None)
        if not target:
            return None
        snapshot_id = job_snapshot_id(job)
        dataset_id = self.ws.snapshot_for_import_of(snapshot_id) or snapshot_id
        try:
            source = self._resolve_source(dataset_id)
        except ReplyOpsError:
            return None
        msg = next((m for m in source.snapshot.records if m.message_id == target), None)
        if msg is None:
            return None
        return {
            "subject": msg.subject, "from": msg.from_addr, "sent_at": msg.sent_at,
            "body_preview": _body_preview(msg.body_text),
        }

    def jobs(self) -> list[dict[str, Any]]:
        from .drafter import job_receipt

        out = []
        for job in self._job_rows():
            receipt = job_receipt(self.store, job, self.ws)
            reviews = self.store.job_reviews(job["job_id"])
            receipt["approval_state"] = approval_state(job, receipt, reviews)
            receipt["revisions"] = receipt.get("draft", {}).get("revision", 0)
            receipt["corrections"] = self.ws.conn.execute(
                "SELECT COUNT(*) FROM corrections WHERE account_id = ? AND job_id = ?",
                (self.account_id, job["job_id"])).fetchone()[0]
            writer = (receipt.get("draft") or {}).get("writer") or {}
            receipt["triage"] = ({k: writer.get(k) for k in ("priority", "tag")}
                                 if "priority" in writer else None)
            receipt["target_preview"] = self._target_preview(job)
            out.append(receipt)
        return out

    def _owned_job(self, job_id: str) -> dict[str, Any]:
        if not JOB_ID_RE.match(job_id) or self.store is None:
            raise NotFound("unknown job")
        for job in self._job_rows():
            if job["job_id"] == job_id:
                return job
        raise NotFound("unknown job")

    def job_detail(self, job_id: str) -> dict[str, Any]:
        from .corrections import corrections_for_job
        from .drafter import approval_binding_valid, job_receipt

        job = self._owned_job(job_id)
        receipt = job_receipt(self.store, job, self.ws)
        drafts = self.store.drafts(job_id)
        reviews = self.store.job_reviews(job_id)
        latest = drafts[-1] if drafts else None
        revisions = []
        for draft in drafts:
            revisions.append({
                "revision": draft["revision"], "draft_id": draft["draft_id"],
                "artifact_hash": draft["artifact_hash"], "created_at": draft["created_at"],
                "latest": draft is latest, "revoked": draft["writer"].get("revoked"),
                "body": draft["body"], "uncertainties": draft["uncertainties"],
                "blocked_actions": draft["blocked_actions"], "evidence": draft["evidence"],
                "writer": draft["writer"],
                "reviews": [{
                    "review_id": r["review_id"], "decision": r["decision"],
                    "reviewer": r["reviewer"], "created_at": r["created_at"],
                    "draft_hash": r["draft_hash"],
                    "applies_to_latest": latest is not None
                    and r["draft_hash"] == latest["artifact_hash"],
                    "binding_valid": approval_binding_valid(self.ws, r, draft)
                    if r["decision"] == "approve" else None,
                } for r in reviews if r["draft_hash"] == draft["artifact_hash"]],
            })
        labels = None if latest is None or "priority" not in latest["writer"] else {
            k: latest["writer"].get(k) for k in ("priority", "tag")}
        return {"job": receipt, "approval_state": approval_state(job, receipt, reviews),
                "triage": labels, "revisions": revisions,
                "corrections": corrections_for_job(self.ws, self.account_id, job_id),
                "send_blocked": True,
                "note": "Unsent draft for human review. Approve, reject, revise or correct it "
                        "with the replyops CLI; this view cannot change anything."}

    def job_context(self, job_id: str) -> dict[str, Any]:
        """The point-in-time context of one draft: the messages the program could see, up to
        and including the target message (the owner's own mail for a production draft)."""
        from .context import build_context
        from .drafter import job_snapshot_id, job_snapshot_problem, resolve_draft_source

        job = self._owned_job(job_id)
        problem = job_snapshot_problem(self.ws, job)
        if problem is not None:
            return {"job_id": job_id, "available": False, "code": problem}
        snapshot_id = job_snapshot_id(job)
        dataset_id = self.ws.snapshot_for_import_of(snapshot_id) or snapshot_id
        latest = self.store.latest_draft(job_id)
        if latest is None or latest["writer"].get("revoked"):
            return {"job_id": job_id, "available": False, "code": "NO_DRAFT"}
        first = self.store.drafts(job_id)[0]
        cutoff = first["writer"].get("cutoff") or {}
        target = cutoff.get("target_message_id") or next(
            (e.get("message_id") for e in first["evidence"] if e.get("message_id")), None)
        try:
            source = resolve_draft_source(self.ws, self.account_id, dataset_id)
            snapshot: Snapshot = source.snapshot
            thread_id = next((m.thread_id for m in snapshot.records if m.message_id == target),
                             None)
            if thread_id is None:
                return {"job_id": job_id, "available": False, "code": "UNKNOWN_MESSAGE"}
            context = build_context(snapshot, thread_id, target)
        except ReplyOpsError as exc:
            return {"job_id": job_id, "available": False, "code": exc.code}
        expected = cutoff.get("context_message_ids")
        if expected is not None and expected != [m.message_id for m in context.messages]:
            return {"job_id": job_id, "available": False, "code": "CONTEXT_CHANGED"}
        return {
            "job_id": job_id, "available": True, "mode": source.mode,
            "input_class": source.input_class, "cutoff": context.cutoff,
            "context_digest": context.digest,
            "matches_draft": first["writer"].get("context_digest") in (None, context.digest),
            "excluded_later_messages": context.excluded_count,
            "messages": [{"context_id": cid, "target": m is context.target,
                          "sent_at": m.sent_at, "direction": m.direction,
                          "from": m.from_addr, "to": list(m.to), "cc": list(m.cc),
                          "subject": m.subject, "body": m.body_text}
                         for cid, m in context.context_ids().items()],
            "note": "Point-in-time context: only messages up to the draft's cutoff. Shown "
                    "here only; never in lists, logs or browser storage.",
        }

    def corrections(self) -> list[dict[str, Any]]:
        from .corrections import correction_view

        rows = self.ws.conn.execute(
            "SELECT * FROM corrections WHERE account_id = ? ORDER BY submitted_at,"
            " correction_id LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        return [correction_view(dict(r)) for r in rows]

    # ---- learning (synthetic only) -------------------------------------------------------
    def conversions(self) -> list[dict[str, Any]]:
        from .conversion import conversion_view

        rows = self.ws.conn.execute(
            "SELECT * FROM conversions WHERE account_id = ? ORDER BY started_at,"
            " conversion_id LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        return [conversion_view(self.ws, dict(r)) for r in rows]  # codes and counts only

    def conversion_detail(self, conversion_id: str) -> dict[str, Any]:
        """Per-case conversion view: abstract spec, generated fictional thread, gate results,
        and (read-only, same account, owner's own real import only) the real source thread.
        Sealed-test conversions are always refused."""
        from . import conversion as conv_mod
        from .drafter import resolve_snapshot, sealed_test_import
        from .records import digest_json
        from .splits import LEARNING_SPLITS, family_handle, group_families

        if not CONVERSION_ID_RE.match(conversion_id):
            raise NotFound("unknown conversion")
        row = self.ws.conn.execute(
            "SELECT * FROM conversions WHERE conversion_id = ? AND account_id = ?",
            (conversion_id, self.account_id)).fetchone()
        if row is None:
            raise NotFound("unknown conversion")
        row = dict(row)
        out_id = row.get("output_import_id")
        if row["scope"] != "development" or (out_id and sealed_test_import(self.ws, out_id)):
            return {"conversion_id": conversion_id, "available": False,
                    "code": "SEALED_TEST_RESTRICTED"}
        if not row.get("report"):
            return {"conversion_id": conversion_id, "available": False, "code": "REPORT_MISSING"}
        try:
            report = json.loads(row["report"])
        except ValueError:
            return {"conversion_id": conversion_id, "available": False,
                    "code": "REPORT_INTEGRITY_FAILED"}
        if row.get("report_digest") and digest_json(report) != row["report_digest"]:
            return {"conversion_id": conversion_id, "available": False,
                    "code": "REPORT_INTEGRITY_FAILED"}

        # Load generated fictional messages and case records (approved snapshot or candidate)
        gen_records: list[Any] = []
        case_meta: dict[str, dict[str, Any]] = {}
        if out_id:
            try:
                if row["status"] == "approved":
                    snap = resolve_snapshot(self.ws, self.account_id, out_id, allow_sealed=False)
                    gen_records = list(snap.records)
                    raw_cases = conv_mod.load_snapshot_extra(
                        self.ws, snap, "cases.jsonl", "cases_digest")
                    for line in raw_cases.decode("utf-8").splitlines():
                        if line.strip():
                            c = json.loads(line)
                            case_meta[c["case_id"]] = c
                else:
                    out_item = self.ws.get_import(out_id, self.account_id)
                    gen_records = list(self.ws.read_private_records(out_item))
                    cpath = self.ws.private_import_file(self.account_id, out_id, "cases.jsonl")
                    if cpath.is_file():
                        for line in cpath.read_text(encoding="utf-8").splitlines():
                            if line.strip():
                                c = json.loads(line)
                                case_meta[c["case_id"]] = c
            except (ReplyOpsError, OSError, ValueError):
                gen_records = []

        gen_by_thread: dict[str, list[dict[str, Any]]] = {}
        for m in sorted(gen_records, key=lambda r: (r.sent_at, r.message_id)):
            gen_by_thread.setdefault(m.thread_id, []).append({
                "message_id": m.message_id, "sent_at": m.sent_at, "direction": m.direction,
                "from": m.from_addr, "to": list(m.to), "cc": list(m.cc),
                "subject": m.subject, "body": m.body_text,
            })

        # Optional read-only real source thread (owner's own real import in same account)
        source_by_family: dict[str, list[dict[str, Any]]] = {}
        src_id = row.get("source_import_id")
        if src_id:
            try:
                src_item = self.ws.get_import(src_id, self.account_id)
                key_path = self.ws.private_import_file(self.account_id, "keys", "family.key")
                can_read_key = (
                    conv_mod.account_secret is not conv_mod.stored_account_secret
                    or key_path.is_file()
                )
                if src_item.get("input_class") == "real" and can_read_key:
                    src_records = self.ws.read_private_records(src_item)
                    fkey = conv_mod.family_key(self.ws, self.account_id,
                                               src_item["records_digest"])
                    by_tid: dict[str, list[Any]] = {}
                    for m in src_records:
                        by_tid.setdefault(m.thread_id, []).append(m)
                    for thread_ids in group_families(src_records):
                        fmsgs = [m for tid in thread_ids for m in by_tid.get(tid, ())]
                        fmsgs.sort(key=lambda r: (r.sent_at, r.message_id))
                        source_by_family[family_handle(fkey, thread_ids)] = [{
                            "message_id": m.message_id, "sent_at": m.sent_at,
                            "direction": m.direction, "from": m.from_addr,
                            "to": list(m.to), "cc": list(m.cc),
                            "subject": m.subject, "body": m.body_text,
                        } for m in fmsgs]
            except (ReplyOpsError, OSError, ValueError):
                source_by_family = {}

        outcomes = {f["family"]: f for f in report.get("family_outcomes") or []}
        cases_out = []
        for entry in report.get("cases") or []:
            if entry.get("split") not in LEARNING_SPLITS:
                continue
            fam_id = entry["family"]
            full = case_meta.get(entry["case_id"]) or {}
            tid = full.get("thread_id")
            fo = outcomes.get(fam_id) or {}
            cases_out.append({
                "case_id": entry["case_id"], "family": fam_id, "split": entry["split"],
                "attempt": entry.get("attempt"),
                "spec": entry.get("scenario") or full.get("scenario") or {},
                "gate_outcome": fo.get("outcome", "accepted"),
                "gate_attempts": fo.get("attempts", entry.get("attempt")),
                "gate_codes": list(fo.get("codes") or []),
                "fictional_thread": gen_by_thread.get(tid, []) if tid else [],
                "source_thread": source_by_family.get(fam_id),
            })
        return {
            "conversion_id": conversion_id, "available": True, "scope": row["scope"],
            "status": row["status"], "source_dataset_id": src_id,
            "output_dataset_id": out_id, "gates": report.get("gates"),
            "budget": report.get("budget"), "complete": bool(report.get("complete")),
            "source_available": bool(source_by_family), "cases": cases_out,
            "note": "Read-only conversion view. Real source threads appear only for the "
                    "owner's own real imports in this account; sealed-test conversions stay "
                    "hidden.",
        }

    def snapshots(self) -> list[dict[str, Any]]:
        from .conversion import learning_eligible_snapshot
        from .drafter import sealed_test_import

        rows = self.ws.conn.execute(
            "SELECT s.*, i.class_source, i.stage FROM snapshots s JOIN imports i"
            " ON i.import_id = s.import_id WHERE s.account_id = ? ORDER BY s.approved_at,"
            " s.snapshot_id LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            problem = self.ws.snapshot_problem(item)
            view = {k: item[k] for k in ("snapshot_id", "snapshot_digest", "records_digest",
                                         "approver", "approved_at", "message_count",
                                         "thread_count", "class_source", "stage")}
            view["dataset_id"] = item["import_id"]
            view["integrity"] = "verified" if problem is None else problem
            view["sealed_test"] = sealed_test_import(self.ws, item["import_id"])
            view["revoked"] = self.ws.conn.execute(
                "SELECT 1 FROM revoked_snapshots WHERE snapshot_id = ?",
                (item["snapshot_id"],)).fetchone() is not None
            view["learning_eligible"] = learning_eligible_snapshot(
                self.ws, self.account_id, item["snapshot_id"])
            view.update(self.ws.demo_fields(item["approver"]))
            out.append(view)
        return out

    def splits(self) -> list[dict[str, Any]]:
        from .conversion import split_view

        rows = self.ws.conn.execute(
            "SELECT * FROM split_manifests WHERE account_id = ? ORDER BY created_at, import_id"
            " LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        return [split_view(dict(r)) for r in rows]  # opaque family handles, splits, counts

    def replays(self) -> list[dict[str, Any]]:
        rows = self.ws.conn.execute(
            "SELECT * FROM replay_runs WHERE account_id = ? ORDER BY ran_at, replay_id"
            " LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        return [{**{k: r[k] for k in ("replay_id", "dataset_id", "snapshot_id", "split",
                                      "operator", "ran_at", "report_digest")},
                 "summary": json.loads(r["summary"])} for r in rows]

    def replay_detail(self, replay_id: str) -> dict[str, Any]:
        """Per-case replay view for development splits (train/validation) only: draft, hidden
        reference, token F1 and prohibited claims. Sealed-test replays are always refused."""
        from . import dspy_program, metric, triage_reply
        from .context import build_context
        from .conversion import load_snapshot_extra
        from .drafter import resolve_snapshot, sealed_test_import
        from .records import EmailMessage, digest_json
        from .splits import LEARNING_SPLITS

        if not REPLAY_ID_RE.match(replay_id):
            raise NotFound("unknown replay")
        row = self.ws.conn.execute(
            "SELECT * FROM replay_runs WHERE replay_id = ? AND account_id = ?",
            (replay_id, self.account_id)).fetchone()
        if row is None:
            raise NotFound("unknown replay")
        if sealed_test_import(self.ws, row["dataset_id"]):
            return {"replay_id": replay_id, "available": False,
                    "code": "SEALED_TEST_RESTRICTED"}
        report_path = self.ws.replay_report_path(self.account_id, replay_id)
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"replay_id": replay_id, "available": False, "code": "REPORT_MISSING"}
        if digest_json(report) != row["report_digest"]:
            return {"replay_id": replay_id, "available": False, "code": "REPORT_INTEGRITY_FAILED"}
        splits = list(report.get("splits") or [])
        if report.get("sealed_test_exposure") or any(s not in LEARNING_SPLITS for s in splits):
            return {"replay_id": replay_id, "available": False,
                    "code": "SEALED_TEST_RESTRICTED"}
        try:
            snapshot = resolve_snapshot(self.ws, self.account_id, row["dataset_id"],
                                        allow_sealed=False)
            cases_map = {c["case_id"]: c for c in (json.loads(x) for x in load_snapshot_extra(
                self.ws, snapshot, "cases.jsonl", "cases_digest"
            ).decode("utf-8").splitlines() if x)}
            refs_map = {r["reference_id"]: EmailMessage.from_dict(r["message"]) for r in (
                json.loads(x) for x in load_snapshot_extra(
                    self.ws, snapshot, "references.jsonl", "references_digest"
                ).decode("utf-8").splitlines() if x)}
        except ReplyOpsError as exc:
            return {"replay_id": replay_id, "available": False, "code": exc.code}
        prog = report.get("program") or {}
        is_fake = prog.get("lm") == "fake"
        is_triage = prog.get("id") == triage_reply.PROGRAM_ID
        out_cases = []
        for entry in report.get("cases") or []:
            if entry.get("split") not in LEARNING_SPLITS:
                continue  # defense in depth: never expose non-dev split rows
            case = cases_map.get(entry["case_id"])
            if case is None or case.get("split") not in LEARNING_SPLITS:
                continue
            ref = refs_map.get(case["reference_id"])
            draft_body = None
            if is_fake:
                ctx = build_context(snapshot, case["thread_id"], case["target_message_id"])
                try:
                    if is_triage:
                        draft_body = triage_reply.run_program(
                            ctx, triage_reply.FakeTriageLM()).body
                    else:
                        draft_body = dspy_program.run_program(
                            ctx, dspy_program.FakeReplyLM()).body
                except ReplyOpsError:
                    draft_body = None
            prohibited_codes = (
                [code for code, pat in metric.prohibited_claims(case["scenario"])
                 if re.search(pat, draft_body, re.IGNORECASE)]
                if isinstance(draft_body, str) else []
            )
            metrics = entry.get("metrics") or {}
            out_cases.append({
                "case_id": entry["case_id"], "family": entry["family"],
                "split": entry["split"], "cutoff": entry["cutoff"],
                "excluded_after_cutoff": entry.get("excluded_after_cutoff", 0),
                "hidden_in_prompt": bool(entry.get("hidden_in_prompt")),
                "reference_token_f1": metrics.get("reference_token_f1"),
                "prohibited_claims": metrics.get("prohibited_claims", 0),
                "prohibited_claim_codes": prohibited_codes,
                "draft_body": draft_body,
                "reference_body": ref.body_text if ref is not None else None,
            })
        return {
            "replay_id": replay_id, "available": True, "dataset_id": row["dataset_id"],
            "snapshot_id": row["snapshot_id"], "splits": splits, "program": prog,
            "counts": report.get("counts"), "metrics": report.get("metrics"),
            "leakage_free": bool(report.get("leakage_free")),
            "ran_at": row["ran_at"], "cases": out_cases,
            "note": "Development splits (train/validation) only. Sealed-test references and "
                    "drafts stay hidden.",
        }

    def triage_evaluation(self) -> dict[str, Any]:
        """Predicted versus dataset priority and tag per triage job, with confusion tables.
        Dataset labels come only from the optional --labels file and never reach any prompt."""
        from collections import Counter

        from .triage_reply import TAG_FOR_QUEUE

        labels = _load_labels(self.config.labels_file)
        rows = []
        p_conf: Counter[tuple[str, str]] = Counter()
        t_conf: Counter[tuple[str, str]] = Counter()
        p_ok = t_ok = labeled = 0
        for job in self._job_rows():
            drafts = self.store.drafts(job["job_id"])
            if not drafts:
                continue
            latest = drafts[-1]
            writer = latest["writer"]
            if "priority" not in writer or "tag" not in writer or writer.get("revoked"):
                continue
            first = drafts[0]
            cutoff = first["writer"].get("cutoff") or {}
            target = cutoff.get("target_message_id") or next(
                (e.get("message_id") for e in first["evidence"] if e.get("message_id")), None)
            pred_p, pred_t = writer.get("priority"), writer.get("tag")
            gold = labels.get(target) if (labels is not None and target) else None
            gold_p = gold.get("priority") if isinstance(gold, dict) else None
            gold_q = gold.get("queue") if isinstance(gold, dict) else None
            gold_t = TAG_FOR_QUEUE.get(gold_q, gold_q) if gold_q is not None else None
            p_match = (pred_p == gold_p) if gold_p is not None else None
            t_match = (pred_t == gold_t) if gold_t is not None else None
            if gold_p is not None and gold_t is not None:
                labeled += 1
                p_ok += int(bool(p_match))
                t_ok += int(bool(t_match))
                p_conf[(gold_p, str(pred_p))] += 1
                t_conf[(gold_t, str(pred_t))] += 1
            preview = self._target_preview(job)
            rows.append({
                "job_id": job["job_id"], "target_message_id": target,
                "subject": preview["subject"] if preview else None,
                "predicted_priority": pred_p, "gold_priority": gold_p,
                "priority_correct": p_match,
                "predicted_tag": pred_t, "gold_tag": gold_t, "tag_correct": t_match,
            })
        return {
            "labels_configured": self.config.labels_file is not None,
            "labels_loaded": labels is not None,
            "total_triage_jobs": len(rows), "labeled_jobs": labeled,
            "priority_accuracy": round(p_ok / labeled, 4) if labeled else None,
            "tag_accuracy": round(t_ok / labeled, 4) if labeled else None,
            "priority_confusion": [
                {"gold": g, "predicted": p, "count": n, "correct": g == p}
                for (g, p), n in sorted(p_conf.items())
            ],
            "tag_confusion": [
                {"gold": g, "predicted": p, "count": n, "correct": g == p}
                for (g, p), n in sorted(t_conf.items())
            ],
            "rows": rows,
            "note": "Read-only sidecar evaluation view. Dataset labels are read only from "
                    "--labels by the sidecar and never enter any prompt.",
        }

    def optimizations(self) -> list[dict[str, Any]]:
        from .optimizer import job_view

        rows = self.ws.conn.execute(
            "SELECT * FROM optimization_jobs WHERE account_id = ? ORDER BY started_at, job_id"
            " LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        return [job_view(self.ws, dict(r)) for r in rows]

    def evaluations(self) -> list[dict[str, Any]]:
        from .evaluation import evaluation_row

        rows = self.ws.conn.execute(
            "SELECT * FROM evaluations WHERE account_id = ? ORDER BY created_at, evaluation_id"
            " LIMIT ?", (self.account_id, LIST_LIMIT)).fetchall()
        out = []
        for row in rows:
            view = {k: row[k] for k in ("evaluation_id", "job_id", "evaluator", "dataset_id",
                                        "snapshot_id", "exposure_id", "candidate_digest",
                                        "baseline_digest", "decision", "report_digest",
                                        "created_at")}
            try:  # the stored report must still match its recorded digest
                report = evaluation_row(self.ws, self.account_id, row["evaluation_id"])["report"]
                view["report_integrity"] = "verified"
                # Aggregates only: the per-case rows of a sealed-test run are never returned.
                view["report"] = {k: report.get(k) for k in EVALUATION_REPORT_FIELDS}
            except ReplyOpsError as exc:
                view["report_integrity"] = exc.code
            out.append(view)
        return out

    def releases(self) -> dict[str, Any]:
        from .program_release import release_view

        root = self.ws.home
        folder = root / "artifacts" / "releases" / self.account_id
        rows = self.ws.conn.execute(
            "SELECT release_id FROM program_releases WHERE account_id = ? ORDER BY created_at,"
            " release_id", (self.account_id,)).fetchall()
        if not folder.is_dir():  # nothing released yet; never create the folder
            return {"active_release": None, "pointer_integrity": "verified",
                    "baseline_active": True, "releases": [], "audit": []}
        from hermes_plugin import releases

        try:
            active = releases.active_release(root, self.account_id)
            active_id, integrity = (None if active is None else active["release_id"]), "verified"
        except releases.ReleaseError:
            active_id, integrity = None, "FAILED"
        audit = [{k: entry[k] for k in RELEASE_AUDIT_FIELDS if k in entry}
                 for entry in releases.release_audit(root, self.account_id)]
        return {"active_release": active_id, "pointer_integrity": integrity,
                "baseline_active": active_id is None and integrity == "verified",
                "releases": [{**release_view(self.ws, self.account_id, r["release_id"]),
                              "active": r["release_id"] == active_id} for r in rows],
                "audit": audit}

    def audit(self) -> list[dict[str, Any]]:
        rows = self.ws.conn.execute(
            "SELECT event_id, at, actor, action, subject, outcome, code, simulated FROM audit"
            " WHERE account_id = ? ORDER BY event_id DESC LIMIT ?",
            (self.account_id, AUDIT_LIMIT)).fetchall()
        return [{**dict(r), "simulated": bool(r["simulated"])} for r in rows]


def _load_labels(path: Path | None) -> dict[str, dict[str, Any]] | None:
    if path is None or not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(raw, dict) and isinstance(raw.get("labels"), dict):
        return raw["labels"]
    return raw if isinstance(raw, dict) else None


def _body_preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    collapsed = " ".join(str(text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"


def approval_state(job: dict[str, Any], receipt: dict[str, Any],
                   reviews: list[dict[str, Any]]) -> str:
    """One label for the job's review state.

    ``APPROVED`` only when :func:`drafter.job_receipt` says the approval is valid (latest
    revision, intact source, intact approval binding); ``STALE_REVISION`` when the last approval
    names an older revision; ``APPROVAL_INVALID`` for an approved job whose source or binding no
    longer verifies; ``SOURCE_REVOKED`` for a draft blanked by a purge or withdrawal; otherwise
    the job status in upper case."""
    if job.get("error") == "SOURCE_REVOKED":
        return "SOURCE_REVOKED"
    if receipt.get("approval_valid"):
        return "APPROVED"
    latest = (receipt.get("draft") or {}).get("artifact_hash")
    approvals = [r for r in reviews if r["decision"] == "approve"]
    if latest and approvals and approvals[-1]["draft_hash"] != latest:
        return "STALE_REVISION"
    if job["status"] == "approved":
        return "APPROVAL_INVALID"
    return str(job["status"]).upper()


# ---- HTTP ----------------------------------------------------------------------------------
Route = Callable[[ReplyOpsData], Any]
ROUTES: dict[str, tuple[str, Route]] = {
    "/v1/overview": ("overview", ReplyOpsData.overview),
    "/v1/imports": ("imports", ReplyOpsData.imports),
    "/v1/jobs": ("jobs", ReplyOpsData.jobs),
    "/v1/triage": ("triage", ReplyOpsData.triage_evaluation),
    "/v1/corrections": ("corrections", ReplyOpsData.corrections),
    "/v1/learning/conversions": ("conversions", ReplyOpsData.conversions),
    "/v1/learning/snapshots": ("snapshots", ReplyOpsData.snapshots),
    "/v1/learning/splits": ("splits", ReplyOpsData.splits),
    "/v1/learning/replays": ("replays", ReplyOpsData.replays),
    "/v1/learning/optimizations": ("optimizations", ReplyOpsData.optimizations),
    "/v1/learning/evaluations": ("evaluations", ReplyOpsData.evaluations),
    "/v1/learning/releases": ("releases", ReplyOpsData.releases),
    "/v1/audit": ("audit", ReplyOpsData.audit),
}
JOB_ROUTE = re.compile(r"^/v1/jobs/([^/]+)(/context)?$")
IMPORT_MESSAGES_ROUTE = re.compile(r"^/v1/imports/([^/]+)/messages$")
SNAPSHOT_MESSAGES_ROUTE = re.compile(r"^/v1/learning/snapshots/([^/]+)/messages$")
REPLAY_DETAIL_ROUTE = re.compile(r"^/v1/learning/replays/([^/]+)$")
CONVERSION_DETAIL_ROUTE = re.compile(r"^/v1/learning/conversions/([^/]+)$")


class SidecarHandler(BaseHTTPRequestHandler):
    server_version = "ReplyOpsSidecar/1"
    sys_version = ""
    config: SidecarConfig  # set by make_server

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get(VERBOSE_ENV):  # request line and status only, never bodies
            super().log_message(fmt, *args)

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
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "read-only sidecar: GET only"},
                   {"Allow": "GET"})

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _reject_method
    do_TRACE = do_CONNECT = _reject_method

    def _authorised(self) -> bool:
        try:
            expected = self.config.token_file.read_text(encoding="utf-8").strip()
        except OSError:  # absent, unreadable, or not a file
            self._send(HTTPStatus.SERVICE_UNAVAILABLE,
                       {"error": "sidecar token not provisioned; grant proxy consent for "
                                 "'replyops' in WebUI Settings -> Extensions"})
            return False
        supplied = self.headers.get(TOKEN_HEADER, "")
        if not TOKEN_RE.match(expected) or not hmac.compare_digest(
                supplied.encode("utf-8"), expected.encode("utf-8")):
            self._send(HTTPStatus.UNAUTHORIZED, {"error": "missing or invalid sidecar token"})
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        url = urlsplit(self.path)
        if url.path == "/health":
            # WebUI's Settings -> Extensions monitor probes /health from the browser
            # (cross-origin). Only this data-free route allows that.
            self._send(HTTPStatus.OK, {"ok": True, "extension": EXTENSION_ID},
                       {"Access-Control-Allow-Origin": "*"})
            return
        if not self._authorised():
            return
        try:
            status, payload = self._dispatch(url.path)
        except NotFound as exc:
            status, payload = HTTPStatus.NOT_FOUND, {"error": str(exc)}
        except Unavailable as exc:
            status, payload = HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(exc)}
        except OperatorDenied:
            status, payload = HTTPStatus.FORBIDDEN, {
                "error": "the OS user running the sidecar is not a pinned operator of this "
                         "account"}
        except ReplyOpsError as exc:  # an unexpected refusal: code only, never content
            status, payload = HTTPStatus.CONFLICT, {"error": exc.code}
        except sqlite3.Error:
            status, payload = HTTPStatus.SERVICE_UNAVAILABLE, {"error": "registry busy or "
                                                                        "unreadable; retry"}
        except Exception:  # noqa: BLE001 - never drop the connection or print a traceback
            status, payload = HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal error"}
        self._send(status, payload)

    def _dispatch(self, path: str) -> tuple[int, dict[str, Any]]:
        job_match = JOB_ROUTE.match(path)
        imp_match = IMPORT_MESSAGES_ROUTE.match(path)
        snap_match = SNAPSHOT_MESSAGES_ROUTE.match(path)
        rpl_match = REPLAY_DETAIL_ROUTE.match(path)
        conv_match = CONVERSION_DETAIL_ROUTE.match(path)
        if path not in ROUTES and not (job_match or imp_match or snap_match or rpl_match
                                       or conv_match):
            return HTTPStatus.NOT_FOUND, {"error": "unknown route"}
        with self._data() as data:
            base = {"account_id": data.account_id, "read_only": True}
            if job_match:
                job_id, context = job_match.groups()
                result = data.job_context(job_id) if context else data.job_detail(job_id)
                return HTTPStatus.OK, {**base, **result}
            if imp_match:
                return HTTPStatus.OK, {**base, **data.import_messages(imp_match.group(1))}
            if snap_match:
                return HTTPStatus.OK, {**base, **data.snapshot_messages(snap_match.group(1))}
            if rpl_match:
                return HTTPStatus.OK, {**base, **data.replay_detail(rpl_match.group(1))}
            if conv_match:
                return HTTPStatus.OK, {**base, **data.conversion_detail(conv_match.group(1))}
            key, route = ROUTES[path]
            return HTTPStatus.OK, {**base, key: route(data)}

    def _data(self) -> _DataScope:
        return _DataScope(self.config)


class _DataScope:
    """Opens the read-only registry and ledger for one request and closes them after."""

    def __init__(self, config: SidecarConfig):
        self.config = config
        self.conns: list[sqlite3.Connection] = []

    def __enter__(self) -> ReplyOpsData:
        try:
            return self._open()
        except BaseException:
            self.__exit__()
            raise

    def _open(self) -> ReplyOpsData:
        config = self.config
        try:
            conn = connect_read_only(config.home / "registry.db")
        except Unavailable:
            raise Unavailable("ReplyOps registry not found; check --home") from None
        self.conns.append(conn)
        ws = ReadOnlyWorkspace(config.home, conn)
        try:
            account = ws.accounts.for_profile(config.profile)
        except ReplyOpsError:
            raise NotFound("profile not bound to a ReplyOps account") from None
        try:
            authorize_operator(ws.operators, config.principal, account.account_id)
        except ReplyOpsError:
            raise OperatorDenied from None
        store = None
        try:
            ledger = connect_read_only(config.ledger)
        except Unavailable:
            ledger = None  # no drafts yet: imports and learning views still work
        if ledger is not None:
            self.conns.append(ledger)
            store = read_only_store(ledger)
        return ReplyOpsData(config, ws, store)

    def __exit__(self, *exc: Any) -> None:
        while self.conns:
            self.conns.pop().close()


def make_server(config: SidecarConfig, port: int = DEFAULT_PORT,
                host: str = LOOPBACK) -> ThreadingHTTPServer:
    """A threading HTTP server on ``127.0.0.1`` only (anything else is refused)."""
    if host != LOOPBACK:
        raise ValueError(f"The ReplyOps sidecar binds to {LOOPBACK} only.")
    handler = type("BoundReplyOpsHandler", (SidecarHandler,), {"config": config})
    return ThreadingHTTPServer((LOOPBACK, port), handler)


def main(argv: list[str] | None = None) -> int:
    from .accounts import require_id
    from .identity import os_principal

    parser = argparse.ArgumentParser(
        prog="replyops-sidecar",
        description="Read-only ReplyOps sidecar for the Hermes WebUI ReplyOps extension")
    parser.add_argument("--profile", default=os.environ.get("REPLYOPS_SIDECAR_PROFILE"),
                        required=not os.environ.get("REPLYOPS_SIDECAR_PROFILE"),
                        help="Account profile (as in replyops --profile / hermes -p)")
    parser.add_argument("--home", help="ReplyOps runtime home (default: REPLYOPS_HOME or the "
                                       "lab's artifacts/replyops)")
    parser.add_argument("--state-db", default=os.environ.get("PERSONADESK_STATE_DB"),
                        help="Job ledger SQLite (default: <home>/state/<profile>.db)")
    parser.add_argument("--labels", help="Optional labels.json for the read-only triage "
                                         "evaluation view (never reaches any prompt)")
    parser.add_argument("--host", default=LOOPBACK, help="Must be 127.0.0.1")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("REPLYOPS_SIDECAR_PORT", DEFAULT_PORT)))
    args = parser.parse_args(argv)
    if args.host != LOOPBACK:
        print(f"Refused: the ReplyOps sidecar binds to {LOOPBACK} only.", file=sys.stderr)
        return 2
    config = SidecarConfig(
        profile=require_id(args.profile, "profile"),
        home=(Path(args.home).expanduser() if args.home else default_home()).resolve(),
        state_db=Path(args.state_db).expanduser().resolve() if args.state_db else None,
        labels_file=Path(args.labels).expanduser().resolve() if args.labels else None,
        token_file=resolve_token_file(), principal=os_principal())
    server = make_server(config, args.port, args.host)
    print(f"ReplyOps sidecar for profile {config.profile} on http://{LOOPBACK}:{args.port}"
          " (read-only; token-v1)", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
