# SPDX-License-Identifier: MIT
"""Launcher wiring: sidecar ports match the WebUI manifest, and every sidecar is loopback."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "start_workspace.py"
spec = importlib.util.spec_from_file_location("start_workspace", SCRIPT)
sw = importlib.util.module_from_spec(spec)
sys.modules["start_workspace"] = sw
spec.loader.exec_module(sw)


def test_replyops_sidecar_command_is_loopback_and_read_only_module():
    cmd = sw.replyops_sidecar_cmd("ro-demo", home="h", state_db="s.db")
    assert cmd[1:3] == ["-m", "replyops.sidecar"]
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--port") + 1] == str(sw.RO_PORT)
    assert cmd[cmd.index("--profile") + 1] == "ro-demo"
    assert cmd[cmd.index("--home") + 1] == "h" and cmd[cmd.index("--state-db") + 1] == "s.db"
    assert "--home" not in sw.replyops_sidecar_cmd("ro-demo")
    assert Path(cmd[0]).parts[-3] == ".venv"  # the workshop's own environment
    assert "--scope" not in cmd  # read scope only unless drafting models are given
    drafting = sw.replyops_sidecar_cmd("ro-demo", draft_models=["fake", "litellm/m"])
    assert drafting[drafting.index("--scope") + 1] == "draft"
    assert [drafting[i + 1] for i, a in enumerate(drafting) if a == "--model"] == [
        "fake", "litellm/m"]
    assert "--models-from-proxy" not in drafting
    assert sw.replyops_sidecar_cmd("ro-demo", draft_models=["fake"],
                                   models_from_proxy=True)[-1] == "--models-from-proxy"
    assert sw.replyops_sidecar_cmd("ro-demo", prompt_variants=True)[-2:] == ["--scope", "prompts"]
    assert sw.replyops_sidecar_cmd("ro-demo", evals=True)[-2:] == ["--scope", "evals"]


@pytest.mark.skipif(not (sw.EXTENSION_DIR / sw.MANIFEST).is_file(),
                    reason="external/hermes-webui is not initialized")
def test_sidecar_ports_match_the_combined_manifest():
    manifest = json.loads((sw.EXTENSION_DIR / sw.MANIFEST).read_text(encoding="utf-8"))
    origins = {e["id"]: e["sidecar"]["origin"] for e in manifest["extensions"]}
    assert origins == {"workshop-hub": f"http://127.0.0.1:{sw.HUB_PORT}",
                       "personadesk": f"http://127.0.0.1:{sw.PD_PORT}",
                       "replyops": f"http://127.0.0.1:{sw.RO_PORT}"}


def test_replyops_sidecar_does_not_inherit_the_personadesk_ledger():
    env = sw.replyops_sidecar_env({"PERSONADESK_STATE_DB": "w2.db", "KEEP": "1"})
    assert "PERSONADESK_STATE_DB" not in env and env["KEEP"] == "1"
