# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Run one ``hermes replyops`` command in the ReplyOps worker environment.

Hermes' own Python does not carry ReplyOps' pinned learning dependencies (DSPy, Faker,
Presidio, spaCy): HERMES_INTEGRATION.md keeps them out of the Hermes environment. When the
PersonaDesk plugin setting ``replyops_python`` names the interpreter of the lab's locked
environment, the plugin's ``hermes replyops`` handler hands each parsed command to this fixed
entry point instead of running it in-process:

* Hermes parses the arguments, resolves the active profile, the ReplyOps home and the
  profile's job ledger (``plugin_db("personadesk")``), and writes them as one JSON object
  to this process's standard input. Nothing is taken from the command line.
* The operator is still :func:`replyops.identity.os_principal` of *this* process: the same OS
  account that ran ``hermes``. Nothing in the payload names an operator.
* The command runs through the same :func:`replyops.cli.dispatch` as in-process, so every
  gate, approval and refusal code is unchanged; only the import of DSPy and friends succeeds.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import cli, identity
from .accounts import require_id
from .paths import replyops_home, restrict_sqlite, shared_umask
from .registry import Workspace

PAYLOAD_SCHEMA = "replyops.worker/1"


def run(payload: dict[str, Any], out=print) -> int:
    if not isinstance(payload, dict) or payload.get("schema") != PAYLOAD_SCHEMA:
        raise ValueError("Not a ReplyOps worker payload.")
    profile = payload.get("profile")
    profile = None if profile is None else require_id(profile, "profile")
    home = payload.get("home")
    state_db = payload.get("state_db")
    values = payload.get("args")
    if not isinstance(state_db, str) or not state_db or not isinstance(values, dict):
        raise ValueError("The worker payload needs the job ledger path and the arguments.")

    def workspace(verify_config: bool = True) -> Workspace:
        return Workspace.open(home, verify_config=verify_config)

    def store():
        from hermes_plugin.store import open_store  # PersonaDesk's ledger (path dependency)

        db = Path(state_db)
        store = open_store(db)
        restrict_sqlite(db)  # 0600, or 0660 in a group-shared home (SQLite's default is 0644)
        return store

    shared_umask(replyops_home(home))  # group-shared home: files stay operator-group writable
    cc = cli.CommandContext(profile=profile, principal=identity.os_principal(),
                            workspace_factory=workspace, store_factory=store, out=out)
    return cli.dispatch(cc, argparse.Namespace(**values))


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
    except json.JSONDecodeError:
        print(json.dumps({"ok": False, "error": "INVALID_REQUEST",
                          "message": "The worker payload is not JSON."}))
        return 2
    try:
        return run(payload)
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": "INVALID_REQUEST", "message": str(exc)}))
        return 2


if __name__ == "__main__":
    sys.exit(main())
