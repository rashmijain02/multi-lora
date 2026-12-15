"""Registers Part A command groups (`vrl corpus`, `vrl mailbox`, `vrl intake`).

Each area owns its own ``cmd_*`` module exposing ``register(groups)``; this module only creates
the three top-level groups and calls every area that is present, so areas can be built
independently without editing a shared file.
"""

from __future__ import annotations

import argparse
import importlib

AREAS = (
    "cmd_gate", "cmd_rules", "cmd_corpus", "cmd_export", "cmd_ops", "cmd_measure", "cmd_viewer",
)


def register_intake(sub: argparse._SubParsersAction) -> None:
    groups = {}
    for name, help_text in (
        ("corpus", "Fetch and inspect the opt-in scale corpus."),
        ("mailbox", "Build, list, and export per-person mailboxes."),
        ("intake", "Route mail through the intake gate and manage its rules."),
    ):
        parser = sub.add_parser(name, help=help_text)
        groups[name] = parser.add_subparsers(dest=f"{name}_cmd", required=True)
    for area in AREAS:
        try:
            module = importlib.import_module(f"{__package__}.{area}")
        except ModuleNotFoundError as exc:
            if exc.name != f"{__package__}.{area}":
                raise
            continue
        module.register(groups)
