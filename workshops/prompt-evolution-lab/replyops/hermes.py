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
HANDLE_PATTERN = re.compile(r"^[a-z0-9-]{1,64}$")
HANDLE = {"type": "string", "pattern": HANDLE_PATTERN.pattern}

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


def _guarded(rt: ToolRuntime, tool: str,
             fn: Callable[[Workspace, Account, dict[str, Any]], dict[str, Any]]):
    def handler(args: dict[str, Any] | None = None, **_kwargs: Any) -> str:
        try:
            ws = rt.workspace_factory()
        except Exception:  # noqa: BLE001 - tools must never raise into Hermes
            return _error("UNAVAILABLE", "ReplyOps registry is unavailable.")
        account_id = None
        try:
            account = ws.accounts.for_profile(rt.profile_name())
            account_id = account.account_id
            if tool not in account.tools:
                raise ReplyOpsError("PERMISSION_DENIED", "Tool is not granted to this account.")
            args = dict(args or {})
            if set(args) - set(SCHEMAS[tool]["parameters"]["properties"]):
                raise ReplyOpsError("INVALID_REQUEST", "Unexpected arguments.")
            payload = fn(ws, account, args)
            ws.audit(f"tool:{rt.profile_name()}", account_id, tool, None, "ok")
        except ReplyOpsError as exc:
            # Static messages only: never echo arguments or stored content.
            ws.audit(f"tool:{rt.profile_name()}", account_id, tool, None, "denied", exc.code)
            payload = {"ok": False, "error": exc.code, "message": str(exc)}
        except Exception:  # noqa: BLE001
            payload = {"ok": False, "error": "INTERNAL_ERROR", "message": "Tool failed."}
        finally:
            ws.close()
        text = json.dumps(payload, ensure_ascii=False, default=str)
        if len(text) > MAX_RESULT_CHARS:  # an explicit failure, never a truncated success
            return _error("RESULT_TOO_LARGE", "Result exceeds the receipt size limit.")
        return text

    return handler


def _handle(args: dict[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not HANDLE_PATTERN.match(value):
        raise ReplyOpsError("INVALID_REQUEST", f"{key} must be a ReplyOps handle.")
    return value


def make_handlers(rt: ToolRuntime) -> dict[str, Callable[..., str]]:
    def dataset_status(ws: Workspace, account: Account, args: dict[str, Any]) -> dict[str, Any]:
        item = ws.get_import(_handle(args, "dataset_id"), account.account_id)
        return {"ok": True, "dataset": dataset_view(ws, item)}

    def job_status(ws: Workspace, account: Account, args: dict[str, Any]) -> dict[str, Any]:
        store = rt.store_factory()
        job = owned_job(store, _handle(args, "job_id"), account.account_id)
        return {"ok": True, "job": job_receipt(store, job)}

    impls = {"pd_ro_dataset_status": dataset_status, "pd_ro_job_status": job_status}
    return {name: _guarded(rt, name, fn) for name, fn in impls.items()}


def make_pre_tool_call(rt: ToolRuntime, accounts: Accounts):
    """Block every tool a ReplyOps-bound profile is not explicitly granted (defense in depth;
    other profiles are left to their own guards)."""

    def pre_tool_call(tool_name: str = "", args: Any = None, task_id: str = "", **_kw: Any):
        profile = rt.profile_name()
        if not accounts.is_bound_profile(profile):
            return None
        if tool_name in accounts.for_profile(profile).tools:
            return None
        return {"action": "block",
                "message": f"ReplyOps: tool '{tool_name}' is not granted to this account."}

    return pre_tool_call
