# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Registration probe: load PersonaDesk (and opt-in ReplyOps) through real Hermes plugin APIs.

Run with the *Hermes* interpreter and an isolated ``HERMES_HOME`` pointing at a profile that
has the plugin linked and enabled; never against the default Hermes home. Outbound network
connections are refused for the whole run. Example (from the repository root; adjust the
interpreter to your Hermes install)::

    HERMES_HOME=<isolated-home>/profiles/ro-demo \\
        <hermes-python> workshops/090-prompt-evolution-lab/scripts/hermes_probe.py \\
        --dataset <dataset-id> --job <job-id>

It prints JSON: the plugin's load record, each registered tool's toolset, metadata-only tool
results dispatched through Hermes's tool registry, and ``pre_tool_call`` hook decisions.
"""

from __future__ import annotations

import argparse
import json
import socket


def _deny(*_args, **_kwargs):
    raise RuntimeError("network disabled during the ReplyOps registration probe")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dataset", help="ReplyOps dataset ID to query via pd_ro_dataset_status")
    parser.add_argument("--job", help="ReplyOps job ID to query via pd_ro_job_status")
    args = parser.parse_args()
    socket.socket.connect = _deny  # type: ignore[method-assign]
    socket.create_connection = _deny  # type: ignore[assignment]

    from hermes_cli.plugins import discover_plugins, get_plugin_manager, invoke_hook
    from hermes_cli.profiles import get_active_profile_name
    from tools.registry import registry

    discover_plugins(force=True)
    loaded = get_plugin_manager()._plugins.get("personadesk")
    report: dict = {"profile": get_active_profile_name(), "plugin": None}
    if loaded is not None:
        report["plugin"] = {
            "enabled": loaded.enabled, "error": loaded.error,
            "version": loaded.manifest.version,
            "tools": sorted(loaded.tools_registered),
            "hooks": list(loaded.hooks_registered),
            "commands": list(loaded.commands_registered),
        }
        report["toolsets"] = {
            name: getattr(registry.get_entry(name), "toolset", None)
            for name in sorted(loaded.tools_registered)}
    calls = {}
    if args.dataset:
        calls["pd_ro_dataset_status"] = {"dataset_id": args.dataset}
    if args.job:
        calls["pd_ro_job_status"] = {"job_id": args.job}
    report["dispatch"] = {}
    for name, call_args in calls.items():
        result = registry.dispatch(name, call_args)
        report["dispatch"][name] = json.loads(result) if isinstance(result, str) else result
    report["pre_tool_call"] = {
        tool: invoke_hook("pre_tool_call", tool_name=tool, args={}, task_id="probe")
        for tool in ("terminal", "write_file", "pd_read_fixture", "pd_ro_dataset_status")}
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
