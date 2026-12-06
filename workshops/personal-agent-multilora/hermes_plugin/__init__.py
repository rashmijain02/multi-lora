"""PersonaDesk Hermes plugin entry point.

Install with ``scripts/setup_hermes.py``, which links this directory into each persona profile's
``plugins/personadesk`` and enables it there (each Hermes profile has its own plugin folder). The
plugin registers five persona-scoped tools in
the ``personadesk`` toolset (plus seven ``mail_*`` tools when the ``mail_url`` setting names a
loopback JMAP playground), a ``pre_tool_call`` guard, and the ``hermes personadesk``
operator command tree. The opt-in ``replyops`` setting additionally registers ReplyOps
(``replyops_hooks.py``); without it nothing ReplyOps-related is loaded.
"""

from __future__ import annotations

import getpass
import logging
import os
from functools import partial
from pathlib import Path
from typing import Any

from .commands import CommandContext, dispatch, setup_parser
from .mail_tools import SCHEMAS as MAIL_SCHEMAS
from .paths import workshop_root
from .store import open_store
from .tools import SCHEMAS, TOOLSET, Runtime, make_handlers, make_pre_tool_call

log = logging.getLogger(__name__)

SETTING_KEYS = (
    "workshop_root", "writer_backend", "writer_url", "writer_timeout_seconds", "classifier",
    "extra_allowed_tools", "hermes_bin", "mail_url", "replyops", "replyops_root",
    "replyops_home", "replyops_python", "state_db",
)


def _settings(ctx: Any) -> dict[str, Any]:
    values = {}
    for key in SETTING_KEYS:
        value = ctx.get_config(key, default=None)
        if value is not None:
            values[key] = value
    return values


def register(ctx: Any) -> None:
    settings = _settings(ctx)
    root = workshop_root(settings.get("workshop_root"))

    def profile_name() -> str | None:
        return getattr(ctx, "profile_name", None)

    # Optional ``state_db`` setting: the job ledger path instead of this profile's Hermes
    # plugin_db, so several Hermes homes (one per operator OS account) share one ledger.
    store_factory = (partial(open_store, Path(str(settings["state_db"])).expanduser())
                     if settings.get("state_db") else open_store)
    runtime = Runtime(root=root, settings=settings, profile_name=profile_name,
                      store_factory=store_factory)
    handlers = make_handlers(runtime)
    schemas = dict(SCHEMAS)
    if settings.get("mail_url"):  # mailbox tools exist only when a JMAP server is configured
        schemas.update(MAIL_SCHEMAS)
    for name, schema in schemas.items():
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handlers[name])
    ctx.register_hook("pre_tool_call", make_pre_tool_call(runtime))
    replyops_tools = 0
    if settings.get("replyops") in (True, "true"):  # opt-in only, like mail_url above
        from .replyops_hooks import register_replyops

        replyops_tools = register_replyops(ctx, settings=settings, persona_root=root,
                                           profile_name=profile_name, store_factory=store_factory)

    def handle_cli(args: Any) -> int:
        cc = CommandContext(
            root=root, profile=profile_name(), store_factory=store_factory,
            principal=getpass.getuser(),
            hermes_bin=settings.get("hermes_bin") or os.environ.get("PERSONADESK_HERMES_BIN",
                                                                    "hermes"),
        )
        return dispatch(cc, args)

    ctx.register_cli_command(
        name="personadesk",
        help="PersonaDesk jobs, reviews, feedback, and releases",
        setup_fn=setup_parser,
        handler_fn=handle_cli,
    )
    log.info("personadesk: registered %d tools for profile %s", len(schemas) + replyops_tools,
             profile_name())
