# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 4 job records shared by the optimizer and the independent evaluator.

Only registry rows live here (job status, the cost ledger, the consent check). The evaluator
imports this module and :mod:`replyops.programs`, never :mod:`replyops.optimizer`: what it
evaluates is the frozen candidate artifact named by a ``completed`` job row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from .errors import ReplyOpsError
from .registry import Workspace, now

GRACE_SECONDS = 60
_ACTIVE: set[str] = set()  # optimization jobs running in this process


def reap_stale_jobs(ws: Workspace, account_id: str) -> int:
    """Mark ``running`` jobs not active in this process and past deadline + grace ``aborted``
    (a crashed run is never resumed in place and never promotable)."""
    limit = (datetime.now(UTC) - timedelta(seconds=GRACE_SECONDS)).isoformat(timespec="seconds")
    rows = ws.conn.execute(
        "SELECT job_id FROM optimization_jobs WHERE account_id = ? AND status = 'running'"
        " AND deadline_at < ?", (account_id, limit)).fetchall()
    count = 0
    for row in rows:
        if row["job_id"] in _ACTIVE:
            continue
        cur = ws.conn.execute(
            "UPDATE optimization_jobs SET status = 'aborted', code = 'CRASHED_OR_TIMED_OUT',"
            " finished_at = ? WHERE job_id = ? AND status = 'running'", (now(), row["job_id"]))
        ws.conn.commit()
        if cur.rowcount:
            ws.audit("system", account_id, "optimize", row["job_id"], "aborted",
                     "CRASHED_OR_TIMED_OUT")
            count += 1
    return count


def ledger(ws: Workspace, account_id: str, ref_id: str, role: str, kind: str, lm: str,
           calls: int) -> None:
    """Cost ledger row (no commit). Offline fake LMs: zero tokens and USD, calls counted."""
    ws.conn.execute(
        "INSERT INTO cost_ledger (account_id, ref_id, role, kind, lm, calls, input_tokens,"
        " output_tokens, usd, at) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0.0, ?)",
        (account_id, ref_id, role, kind, lm, calls, now()))


def require_learning_consent(ws: Workspace, principal: str, account_id: str,
                             action: str, subject: str | None = None) -> None:
    if not ws.accounts.get(account_id).learning_consent:
        ws.audit(principal, account_id, action, subject, "denied", "LEARNING_CONSENT_REQUIRED")
        raise ReplyOpsError("LEARNING_CONSENT_REQUIRED",
                            "This account has no learning consent (learning_consent: true in "
                            "the pinned config/accounts.json); nothing was optimized, evaluated "
                            "or released.")


def job_row(ws: Workspace, account_id: str, job_id: str) -> dict[str, Any]:
    row = ws.conn.execute("SELECT * FROM optimization_jobs WHERE job_id = ? AND account_id = ?",
                          (job_id, account_id)).fetchone()
    if row is None:
        raise ReplyOpsError("UNKNOWN_HANDLE", "No such optimization job for this account.")
    return dict(row)


def completed_job(ws: Workspace, account_id: str, job_id: str) -> dict[str, Any]:
    """A job that may be evaluated or released: ``completed`` with a frozen candidate."""
    reap_stale_jobs(ws, account_id)
    row = job_row(ws, account_id, job_id)
    if row["status"] != "completed" or not row["candidate_digest"]:
        raise ReplyOpsError("JOB_NOT_PROMOTABLE",
                            f"Only a completed optimization job can be evaluated or released "
                            f"(this one is {row['status']}).")
    return row
