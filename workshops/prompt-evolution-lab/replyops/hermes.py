# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Model-callable ReplyOps tools and the ReplyOps profile guard (HERMES_INTEGRATION.md section 3).

Only two read-only tools exist in Phase 1; both return metadata-only receipts (stage, counts,
digests, reason codes). No tool accepts an account, path, URL, or classification from the model,
returns message text, or truncates output into an apparent success. Import, declaration,
approval, fake drafting, and review stay operator-only CLI commands.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .accounts import MODEL_TOOLS, Account, Accounts
from .drafter import job_receipt, owned_job
from .errors import ReplyOpsError
from .registry import Workspace
from .service import dataset_view

TOOLSET = "replyops"
MAX_RESULT_CHARS = 4000
HANDLE_PATTERN = re.compile(r"[a-z0-9-]{1,64}")
HANDLE = {"type": "string", "pattern": f"^{HANDLE_PATTERN.pattern}$"}

SCHEMAS: dict[str, dict[str, Any]] = {
    "pd_ro_dataset_status": {
        "name": "pd_ro_dataset_status",
        "description": "Stage, counts, digests, and blocking codes for one ReplyOps dataset of "
                       "the current account. Never returns message content.",
        "parameters": {"type": "object", "properties": {"dataset_id": HANDLE},
                       "required": ["dataset_id"], "additionalProperties": False},
    },
    "pd_ro_job_status": {
        "name": "pd_ro_job_status",
        "description": "Status and draft artifact hash of one ReplyOps job of the current "
                       "account. The draft body stays in the operator review view.",
        "parameters": {"type": "object", "properties": {"job_id": HANDLE},
                       "required": ["job_id"], "additionalProperties": False},
    },
}
assert tuple(SCHEMAS) == MODEL_TOOLS


@dataclass
class ToolRuntime:
    profile_name: Callable[[], str | None]
    workspace_factory: Callable[[], Workspace]
    store_factory: Callable[[], Any]


def _error(code: str, message: str) -> str:
    return json.dumps({"ok": False, "error": code, "message": message})


def _safe_audit(ws: Workspace, *args: Any) -> None:
    """Audit, but never let an audit failure (e.g. a locked registry) escape a tool."""
    try:
        ws.audit(*args)
    except Exception:  # noqa: BLE001 - tools must never raise into Hermes
        try:
            ws.conn.rollback()
        except Exception:  # noqa: BLE001
            pass


def _guarded(rt: ToolRuntime, tool: str,
             fn: Callable[[Workspace, Account, dict[str, Any]], dict[str, Any]]):
    def handler(args: dict[str, Any] | None = None, **_kwargs: Any) -> str:
        try:
            return _run(args)
        except Exception:  # noqa: BLE001 - last resort: a handler never raises into Hermes
            return _error("INTERNAL_ERROR", "Tool failed.")

    def _run(args: dict[str, Any] | None) -> str:
        try:
            profile = rt.profile_name()
            ws = rt.workspace_factory()
        except ReplyOpsError as exc:
            return _error(exc.code, "ReplyOps registry is unavailable.")
        except Exception:  # noqa: BLE001 - tools must never raise into Hermes
            return _error("UNAVAILABLE", "ReplyOps registry is unavailable.")
        account_id = None
        try:
            account = ws.accounts.for_profile(profile)
            account_id = account.account_id
            if tool not in account.tools:
                raise ReplyOpsError("PERMISSION_DENIED", "Tool is not granted to this account.")
            args = dict(args or {})
            if set(args) - set(SCHEMAS[tool]["parameters"]["properties"]):
                raise ReplyOpsError("INVALID_REQUEST", "Unexpected arguments.")
            payload = fn(ws, account, args)
            _safe_audit(ws, f"tool:{profile}", account_id, tool, None, "ok")
        except ReplyOpsError as exc:
            # Static messages only: never echo arguments or stored content.
            _safe_audit(ws, f"tool:{profile}", account_id, tool, None, "denied", exc.code)
            payload = {"ok": False, "error": exc.code, "message": str(exc)}
        except Exception:  # noqa: BLE001
            payload = {"ok": False, "error": "INTERNAL_ERROR", "message": "Tool failed."}
        finally:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
        text = json.dumps(payload, ensure_ascii=False, default=str)
        if len(text) > MAX_RESULT_CHARS:  # an explicit failure, never a truncated success
            return _error("RESULT_TOO_LARGE", "Result exceeds the receipt size limit.")
        return text

    return handler


def _handle(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not HANDLE_PATTERN.fullmatch(value):
        raise ReplyOpsError("INVALID_REQUEST", f"{key} must be a ReplyOps handle.")
    return value


def make_handlers(rt: ToolRuntime) -> dict[str, Callable[..., str]]:
    def dataset_status(ws: Workspace, account: Account, args: dict[str, Any]) -> dict[str, Any]:
        item = ws.get_import(_handle(args, "dataset_id"), account.account_id)
        return {"ok": True, "dataset": dataset_view(ws, item)}

    def job_status(ws: Workspace, account: Account, args: dict[str, Any]) -> dict[str, Any]:
        store = rt.store_factory()
        job = owned_job(store, _handle(args, "job_id"), account.account_id)
        return {"ok": True, "job": job_receipt(store, job, ws)}

    impls = {"pd_ro_dataset_status": dataset_status, "pd_ro_job_status": job_status}
    return {name: _guarded(rt, name, fn) for name, fn in impls.items()}


def make_pre_tool_call(rt: ToolRuntime, accounts: Accounts | None = None):
    """Block every tool a ReplyOps-bound profile is not explicitly granted (defense in depth;
    other profiles are left to their own guards).

    A profile is ReplyOps-bound when the current ``accounts.json`` names it (enabled or not)
    or any configuration ever pinned to the registry named it (``bound_profiles``), so
    disabling or deleting an account denies its profile everything instead of releasing it.
    A disabled or removed account has no grants: every tool is blocked.

    The account view is reloaded on every call through ``rt.workspace_factory`` (the same
    path, config pin included, the tool handlers use), so the guard and the handlers never
    disagree. If the configuration cannot be loaded or verified, the guard fails closed and
    blocks the call. ``accounts`` is accepted for backward compatibility and ignored.
    """

    def blocked(message: str) -> dict[str, str]:
        return {"action": "block", "message": message}

    def pre_tool_call(tool_name: str = "", args: Any = None, task_id: str = "", **_kw: Any):
        try:
            profile = rt.profile_name()
            ws = rt.workspace_factory()
            try:
                current = ws.accounts
                ever_bound = ws.ever_bound_profiles()
            finally:
                ws.close()
            if not (current.is_bound_profile(profile) or profile in ever_bound):
                return None
            account = next((a for a in current.accounts.values()
                            if a.hermes_profile == profile), None)  # enabled accounts only
            if account is not None and tool_name in account.tools:
                return None
        except Exception:  # noqa: BLE001 - fail closed
            return blocked("ReplyOps: configuration unavailable; tool call blocked.")
        return blocked(f"ReplyOps: tool '{tool_name}' is not granted to this account.")

    return pre_tool_call
