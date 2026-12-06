# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Account bindings and the operator allowlist.

Mirrors PersonaDesk's identity model (``hermes_plugin/permissions.py``): the account comes from
the *host* (the active Hermes profile), and the operator is the local OS account checked
against ``config/operators.json`` (git-ignored). Nothing in an imported file, a mapping, or a
tool argument can select an account, widen access, or act as an operator.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import PermissionDenied

ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ACCOUNTS_FILE = "accounts.json"
OPERATORS_FILE = "operators.json"
MODEL_TOOLS = ("pd_ro_dataset_status", "pd_ro_job_status")


@dataclass(frozen=True)
class Account:
    account_id: str
    hermes_profile: str
    owned_addresses: tuple[str, ...]
    tools: tuple[str, ...]
    # ``"fictional_demo": true`` in accounts.json: the account's "real" inputs are original
    # fictional repository fixtures. Only such accounts may convert real/default input until
    # per-operator credentials exist (owner decision 2026-12-05). Part of the pinned config.
    fictional_demo: bool = False
    # ``"learning_consent": true`` in accounts.json: the account owner agreed that approved
    # synthetic learning material may be used to optimize and release a drafting program
    # (Phase 4). Absent or false refuses every learning command. Part of the pinned config.
    learning_consent: bool = False


@dataclass(frozen=True)
class Accounts:
    version: str
    accounts: dict[str, Account]
    # Every profile named in accounts.json, enabled or not: such a profile is ReplyOps-bound
    # (deny-all-unless-granted) even while its account is disabled.
    named_profiles: frozenset[str] = field(default_factory=frozenset)

    def get(self, account_id: str) -> Account:
        account = self.accounts.get(account_id)
        if account is None:
            raise PermissionDenied(None, "Account is not provisioned for ReplyOps.")
        return account

    def for_profile(self, profile_name: str | None) -> Account:
        """Bind the account from the active Hermes profile; unknown profiles get nothing."""
        if not profile_name:
            raise PermissionDenied(None, "No active Hermes profile; ReplyOps is disabled.")
        for account in self.accounts.values():
            if account.hermes_profile == profile_name:
                return account
        raise PermissionDenied(None, "Profile is not bound to a ReplyOps account.")

    def is_bound_profile(self, profile_name: str | None) -> bool:
        return profile_name in self.named_profiles or any(
            a.hermes_profile == profile_name for a in self.accounts.values())


def require_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise ValueError(f"{label} must match {ID_PATTERN.pattern}.")
    return value


def load_accounts(config: Path) -> Accounts:
    return accounts_from_raw(json.loads((config / ACCOUNTS_FILE).read_text(encoding="utf-8-sig")))


def accounts_from_raw(raw: Any) -> Accounts:
    """Build the account view from an already parsed ``accounts.json`` document."""
    if raw is None:
        raise FileNotFoundError(f"{ACCOUNTS_FILE} is missing.")
    accounts: dict[str, Account] = {}
    profiles: set[str] = set()
    named: set[str] = set()
    for account_id, item in raw["accounts"].items():
        require_id(account_id, "account_id")
        if isinstance(item.get("hermes_profile"), str):
            named.add(item["hermes_profile"])
        if not item.get("enabled"):
            continue
        profile = require_id(item["hermes_profile"], "hermes_profile")
        if profile in profiles:
            raise ValueError(f"Profile '{profile}' is mapped to more than one account.")
        profiles.add(profile)
        tools = tuple(item.get("tools", ()))
        unknown = set(tools) - set(MODEL_TOOLS)
        if unknown:
            raise ValueError(f"Unknown ReplyOps tools for {account_id}: {sorted(unknown)}")
        owned = tuple(str(a).strip().lower() for a in item.get("owned_addresses", ()))
        demo = item.get("fictional_demo", False)
        if not isinstance(demo, bool):
            raise ValueError(f"fictional_demo for {account_id} must be true or false.")
        consent = item.get("learning_consent", False)
        if not isinstance(consent, bool):
            raise ValueError(f"learning_consent for {account_id} must be true or false.")
        accounts[account_id] = Account(account_id, profile, owned, tools, demo, consent)
    return Accounts(version=str(raw["version"]), accounts=accounts,
                    named_profiles=frozenset(named))


def load_operators(config: Path) -> dict[str, tuple[str, ...]]:
    """Return ``{os_user: allowed account IDs}``. A missing file means nobody is allowed."""
    path = config / OPERATORS_FILE
    if not path.is_file():
        return {}
    return operators_from_raw(json.loads(path.read_text(encoding="utf-8-sig")))


def operators_from_raw(raw: Any) -> dict[str, tuple[str, ...]]:
    """``{os_user: allowed account IDs}`` from a parsed document (``None``: nobody)."""
    if raw is None:
        return {}
    return {user: tuple(ids) for user, ids in raw.get("operators", {}).items()}


def authorize_operator(operators: dict[str, tuple[str, ...]], principal: str,
                       account_id: str) -> None:
    if account_id not in operators.get(principal, ()):
        raise PermissionDenied(
            None, f"Operator may not act for this account. Add it to config/{OPERATORS_FILE}.")
