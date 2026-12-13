# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
# ReplyOps addition to PersonaDesk. Licensed under the MIT license in
# workshops/090-prompt-evolution-lab/LICENSE; it does not relicense the rest of this workshop.
"""Opt-in ReplyOps registration (plugin setting ``replyops: true``).

Nothing here runs unless the setting is enabled, so existing persona profiles, tools, and
commands are unchanged. When enabled it adds, under the separate ``replyops`` toolset:

* two read-only, metadata-only tools (``pd_ro_dataset_status``, ``pd_ro_job_status``);
* a ``pre_tool_call`` guard that restricts ReplyOps-bound profiles to their granted tools;
* the operator-only ``hermes replyops`` command tree (import/declare/approve/list/fake-draft,
  and Phase 2-4 draft/revise/review/history/correct/purge/split/convert/replay/optimize...;
  ``draft`` and the learning commands need DSPy, Faker and Presidio, which are not installed
  into Hermes, so in-process they fail with ``DSPY_UNAVAILABLE`` and similar codes), plus
  ``serve`` and ``api``: the ReplyOps API (``replyops.api``), one operation catalog for the
  WebUI panel, the CLI and other local systems.

The optional ``replyops_python`` setting names the interpreter of the lab's own locked
environment (an absolute path). Then every ``hermes replyops`` command is parsed by Hermes and
run by that interpreter's fixed entry point ``replyops.worker``, with the profile, ReplyOps
home and this profile's job ledger passed as JSON on standard input. The operator stays the OS
account running ``hermes`` (the worker is a child process of the same user); the model-callable
tools always run in-process and need only the standard library.

The ``replyops`` package is standard-library only and lives in
``workshops/090-prompt-evolution-lab``; it is located from this file (or the ``replyops_root``
setting) and shares PersonaDesk's profile-scoped job/draft/review store.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .paths import PERMISSIONS_RELATIVE


def lab_root(persona_root: Path, configured: str | None = None) -> Path:
    root = Path(configured).expanduser().resolve() if configured else (
        persona_root.parent / "090-prompt-evolution-lab")
    if not (root / "replyops" / "__init__.py").is_file():
        raise FileNotFoundError("ReplyOps package not found; set the 'replyops_root' setting.")
    return root


WORKER_SCHEMA = "replyops.worker/1"


def worker_python(configured: Any) -> Path | None:
    """The ``replyops_python`` setting: an absolute path to an existing interpreter, or None."""
    if configured in (None, ""):
        return None
    path = Path(str(configured))
    if not path.is_absolute() or not path.is_file():
        raise ValueError("The 'replyops_python' setting must be an absolute path to the "
                         "ReplyOps environment's Python.")
    return path


def ledger_path(configured: Any = None) -> Path:
    """This profile's PersonaDesk job ledger, resolved as the plugin's store factory does: the
    ``state_db`` setting, else ``PERSONADESK_STATE_DB``, else Hermes' plugin_db."""
    from .store import STATE_DB_ENV

    if configured:
        return Path(str(configured)).expanduser()
    if os.environ.get(STATE_DB_ENV):
        return Path(os.environ[STATE_DB_ENV]).expanduser()
    from plugins.plugin_storage import plugin_data_dir  # type: ignore[import-not-found]

    return plugin_data_dir("personadesk") / "data.db"


def _json_args(args: Any) -> dict[str, Any]:
    """The parsed command's plain values (Hermes' own callables and objects are dropped)."""
    def plain(value: Any) -> bool:
        if isinstance(value, list):
            return all(isinstance(v, str) for v in value)
        return value is None or isinstance(value, (str, int, float, bool))

    return {key: value for key, value in vars(args).items() if plain(value)}


def run_worker(python: Path, *, profile: str | None, home: str | None, state_db: Path,
               args: Any) -> int:
    payload = {"schema": WORKER_SCHEMA, "profile": profile, "home": home,
               "state_db": str(state_db), "args": _json_args(args)}
    # -I: ignore PYTHON* variables, the user site and the current directory on sys.path. The
    # child inherits the working directory (relative file arguments) and the environment
    # (LITELLM_MASTER_KEY for --lm litellm/<model>); its output goes straight to the terminal.
    done = subprocess.run([str(python), "-I", "-m", "replyops.worker"],
                          input=json.dumps(payload), text=True, check=False)
    return done.returncode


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

    # Registration must not depend on the pin: after an operator edits accounts.json or
    # operators.json every command is refused with CONFIG_CHANGED until re-pinned, and the
    # re-pin itself (``hermes replyops config-pin``) is one of the commands registered here.
    # The persona-reuse check below reads the edited (unpinned) accounts, the stricter view.
    probe = workspace(verify_config=False)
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

    worker = worker_python(settings.get("replyops_python"))

    def handle_cli(args: Any) -> int:
        if worker is not None:
            return run_worker(worker, profile=profile_name(), home=home,
                              state_db=ledger_path(settings.get("state_db")), args=args)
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
