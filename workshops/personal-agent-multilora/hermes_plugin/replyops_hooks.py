# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
# ReplyOps addition to PersonaDesk. Licensed under the MIT license in
# workshops/prompt-evolution-lab/LICENSE; it does not relicense the rest of this workshop.
"""Opt-in ReplyOps registration (plugin setting ``replyops: true``).

Nothing here runs unless the setting is enabled, so existing persona profiles, tools, and
commands are unchanged. When enabled it adds, under the separate ``replyops`` toolset:

* two read-only, metadata-only tools (``pd_ro_dataset_status``, ``pd_ro_job_status``);
* a ``pre_tool_call`` guard that restricts ReplyOps-bound profiles to their granted tools;
* the operator-only ``hermes replyops`` command tree (import/declare/approve/list/fake-draft,
  and Phase 2 draft/revise/review/history/correct/purge; ``draft`` needs DSPy, which is not
  installed into Hermes, so there it fails with ``DSPY_UNAVAILABLE``), plus ``serve`` and
  ``api``: the ReplyOps API (``replyops.api``), one operation catalog for the WebUI panel, the
  CLI and other local systems.

The ``replyops`` package is standard-library only and lives in
``workshops/prompt-evolution-lab``; it is located from this file (or the ``replyops_root``
setting) and shares PersonaDesk's profile-scoped job/draft/review store.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .paths import PERMISSIONS_RELATIVE


def lab_root(persona_root: Path, configured: str | None = None) -> Path:
    root = Path(configured).expanduser().resolve() if configured else (
        persona_root.parent / "prompt-evolution-lab")
    if not (root / "replyops" / "__init__.py").is_file():
        raise FileNotFoundError("ReplyOps package not found; set the 'replyops_root' setting.")
    return root


def _persona_identities(persona_root: Path) -> tuple[set[str], set[str]]:
    """Every configured persona ID and profile, enabled or not (they must never be reused)."""
    raw = json.loads((persona_root / PERMISSIONS_RELATIVE).read_text(encoding="utf-8-sig"))
    ids = set(raw["personas"])
    profiles = {p["hermes_profile"] for p in raw["personas"].values()}
    return ids, profiles


def register_replyops(ctx: Any, *, settings: dict[str, Any], persona_root: Path,
                      profile_name: Callable[[], str | None],
                      store_factory: Callable[[], Any]) -> int:
    root = lab_root(persona_root, settings.get("replyops_root"))
    if str(root) not in sys.path:
        sys.path.append(str(root))
    from replyops import cli as ro_cli
    from replyops import hermes as ro_hermes
    from replyops import identity as ro_identity
    from replyops.registry import Workspace

    home = settings.get("replyops_home")

    def workspace(verify_config: bool = True) -> Workspace:
        return Workspace.open(home, verify_config=verify_config)

    probe = workspace()
    try:
        accounts = probe.accounts
    finally:
        probe.close()
    persona_ids, persona_profiles = _persona_identities(persona_root)
    for account in accounts.accounts.values():
        if account.account_id in persona_ids or account.hermes_profile in persona_profiles:
            raise ValueError("A ReplyOps account reuses a PersonaDesk persona ID or profile.")
    # Disabled ReplyOps accounts stay bound (their profile is denied everything), so they
    # may not name a persona profile either.
    if set(getattr(accounts, "named_profiles", ())) & persona_profiles:
        raise ValueError("A ReplyOps account reuses a PersonaDesk persona ID or profile.")

    rt = ro_hermes.ToolRuntime(profile_name=profile_name, workspace_factory=workspace,
                               store_factory=store_factory)
    handlers = ro_hermes.make_handlers(rt)
    for name, schema in ro_hermes.SCHEMAS.items():
        ctx.register_tool(name=name, toolset=ro_hermes.TOOLSET, schema=schema,
                          handler=handlers[name])
    ctx.register_hook("pre_tool_call", ro_hermes.make_pre_tool_call(rt))

    def handle_cli(args: Any) -> int:
        # The operator is the OS account (never LOGNAME/USER/USERNAME, which getpass honors).
        cc = ro_cli.CommandContext(profile=profile_name(), principal=ro_identity.os_principal(),
                                   workspace_factory=workspace, store_factory=store_factory,
                                   home=Path(home).expanduser() if home else None)
        return ro_cli.dispatch(cc, args)

    ctx.register_cli_command(
        name="replyops",
        help="ReplyOps operator commands and the ReplyOps API (serve, api)",
        setup_fn=ro_cli.setup_parser,
        handler_fn=handle_cli,
    )
    return len(ro_hermes.SCHEMAS)
