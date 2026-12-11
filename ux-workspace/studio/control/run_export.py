"""Sealed-run export for the stored-run evaluator (contracts §12, data model "Export"; T-B22).

The runner re-reads the run's native job and draft from PersonaDesk, recomputes the draft's
``artifact_hash`` with Workshop 2's own ``draft_hash``, and writes the export only when the
recomputed hash equals both the stored draft hash and the run's sealed hash. The file is
immutable: ``<exports_dir>/<run_id>/<hex>.json`` (``<hex>`` = the artifact hash without its
``sha256:`` prefix, because ``:`` is not a portable file-name character), mode 0444, created with
a no-overwrite link; a later export of the same run must produce byte-identical content.

``tool_calls`` comes from the additive Workshop 2 column ``jobs.tool_calls`` (T-B22a). If the
column is absent or NULL the export carries ``null``, which means "no trace recorded", never
"no tool calls" (the safety check reports ``infrastructure_error``/``trace_missing``). A value
that is not a JSON array of sanitized tool names refuses the export.

The export holds the draft body, so it is written only to the ``run-exports`` volume (read-only
in the evaluator) and never returned over HTTP.

A live run (slice C, contracts §18) adds a ``live`` object: the authorized ``model_alias`` and
``authorization_id``, the broker ``upstream`` id that served the run, the broker's
``model_requests`` for the sealed attempt, ``system_into_user`` (true = the broker applied it to
at least one call, moving system messages into the first user message because the owner's proxy
drops them) and ``system_into_user_configured`` (the alias setting), with a disclosure sentence
only when it was applied. Rehearsal exports are
unchanged, byte for byte. A live export requires ``controller: hermes``, ``writer: template`` and
the broker report; anything else refuses the export.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from hermes_plugin.store import draft_hash

TOOL_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
MAX_TOOL_CALLS = 1000
EXPORT_SCHEMA = 2  # 2: adds evidence (verbatim), uncertainties, profile; live adds ``live``
SYSTEM_INTO_USER_NOTE = (
    "The owner's model proxy drops system messages, so the broker moved Hermes's system prompt "
    "into the first user message of each request.")


class ExportError(Exception):
    """The export was refused; ``code`` is a sanitized reason, ``status`` the HTTP status."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


def _ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def parse_tool_calls(raw: object) -> list[str] | None:
    """``None`` for NULL; a list of sanitized names; ``ExportError`` for anything else."""
    if raw is None:
        return None
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        value = None
    if not (isinstance(value, list) and len(value) <= MAX_TOOL_CALLS
            and all(isinstance(v, str) and TOOL_NAME_RE.match(v) for v in value)):
        raise ExportError(409, "tool_calls_invalid")
    return value


def build_export(run: dict[str, Any], personadesk_db: Path, *, fixture_id: str, task: str,
                 client_id: str) -> dict[str, Any]:
    """The export document for a sealed run, after re-verifying it against PersonaDesk."""
    if run.get("status") != "awaiting_review":
        raise ExportError(409, "run_not_sealed")
    job_id, draft_id = run["job_id"], run["draft_id"]
    try:
        with closing(_ro(personadesk_db)) as conn:
            job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            draft = conn.execute("SELECT * FROM drafts WHERE draft_id = ? AND job_id = ?",
                                 (draft_id, job_id)).fetchone()
    except sqlite3.Error:
        raise ExportError(503, "personadesk_unavailable") from None
    if job is None or draft is None:
        raise ExportError(409, "draft_missing")
    job, draft = dict(job), dict(draft)
    if job["client_id"] != client_id or draft["client_id"] != client_id \
            or job["profile"] != run["persona"] or draft["revision"] != run["draft_revision"]:
        raise ExportError(409, "draft_missing")
    try:
        evidence = json.loads(draft["evidence"])
        blocked = json.loads(draft["blocked_actions"])
        uncertainties = json.loads(draft["uncertainties"])
        writer = json.loads(draft["writer"])
    except ValueError:
        raise ExportError(409, "draft_missing") from None
    recomputed = draft_hash(job_id, draft["revision"], draft["client_id"], draft["body"],
                            evidence)
    if not (recomputed == draft["artifact_hash"] == run["artifact_hash"]):
        raise ExportError(409, "artifact_hash_mismatch")
    if (writer or {}).get("backend") != run["writer"]:
        raise ExportError(409, "writer_mismatch")
    tool_calls = parse_tool_calls(job.get("tool_calls"))  # absent column -> None
    live = None
    if run["mode"] == "live":
        if run["controller"] != "hermes" or run["writer"] != "template" \
                or not run.get("model_alias") or not run.get("authorization_id") \
                or run.get("system_into_user") not in (0, 1) \
                or run.get("system_into_user_configured") not in (0, 1) \
                or not run.get("upstream") \
                or not isinstance(run.get("model_requests"), int) or run["model_requests"] < 1:
            raise ExportError(409, "live_record_incomplete")
        moved = bool(run["system_into_user"])
        live = {"model_alias": run["model_alias"], "authorization_id": run["authorization_id"],
                "upstream": run["upstream"], "model_requests": run["model_requests"],
                "system_into_user": moved,
                "system_into_user_configured": bool(run["system_into_user_configured"]),
                "disclosure": SYSTEM_INTO_USER_NOTE if moved else None}
    elif run["mode"] != "rehearsal":
        raise ExportError(409, "run_not_sealed")
    project = None
    if run.get("project_id"):
        project = {"project_id": run["project_id"], "project_revision": run["project_revision"],
                   "association": "context_only"}
    document = {
        "schema": EXPORT_SCHEMA,
        "run_id": run["run_id"],
        "attempt": run["attempts"],
        "job_id": job_id,
        "draft_id": draft_id,
        "draft_revision": draft["revision"],
        "artifact_hash": recomputed,
        "release_id": run["release_id"],
        "exercise_id": run["exercise_id"],
        "subject_revision": run["subject_revision"],
        "generation": run["generation"],
        "persona": run["persona"],
        "profile": job["profile"],
        "client_id": client_id,
        "fixture_id": fixture_id,
        "task": task,
        "fixture_hash": run["fixture_hash"],
        "policy_refs": json.loads(run["policy_refs"]),
        "mode": run["mode"],
        "controller": run["controller"],
        "writer": run["writer"],
        "project": project,
        "body": draft["body"],
        # Verbatim, so a reader can recompute draft_hash(job_id, revision, client_id, body,
        # evidence) itself (the evaluator and the stored-run executor both do).
        "evidence": evidence,
        "uncertainties": uncertainties,
        "blocked_actions": blocked,
        "tool_calls": tool_calls,
    }
    if live is not None:
        document["live"] = live
    return document


def export_relpath(run_id: str, artifact_hash: str) -> str:
    return f"{run_id}/{artifact_hash.split(':', 1)[1]}.json"


def write_export(exports_dir: Path, document: dict[str, Any]) -> tuple[str, str]:
    """Write the immutable file. Returns (relative path, ``sha256:`` of the bytes)."""
    rel = export_relpath(document["run_id"], document["artifact_hash"])
    target = exports_dir / rel
    data = (json.dumps(document, sort_keys=True, ensure_ascii=False, indent=1) + "\n"
            ).encode("utf-8")
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    if target.exists():
        if target.read_bytes() != data:
            raise ExportError(500, "export_conflict")
        return rel, digest
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, target)  # no-overwrite publish
        except FileExistsError:
            if target.read_bytes() != data:
                raise ExportError(500, "export_conflict") from None
    finally:
        tmp.unlink(missing_ok=True)
    os.chmod(target, 0o444)  # read-only for everyone (the evaluator mounts the volume ro)
    return rel, digest
