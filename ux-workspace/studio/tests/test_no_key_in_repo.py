"""No upstream key, key value or key-file path in the repository (owner decisions 2026-12-06).

The broker authenticates upstream with the owner's LiteLLM master key (env file) or the lab vLLM
key (key file). Both files live outside the repository, are bind-mounted read-only into the broker
only, and their host paths come from untracked environment variables at launch. This test fails
if any tracked or untracked-but-not-ignored file (``git ls-files -co --exclude-standard``)
contains:

* a key-shaped assignment: ``sk-...`` after ``=``/``:``/``Bearer``, a ``LITELLM_MASTER_KEY``
  or ``VLLM_API_KEY`` line with a concrete value, or ``--api-key <value>``;
* a concrete value for the launch variables ``STUDIO_LITELLM_ENV_FILE`` /
  ``STUDIO_VLLM_KEY_FILE``;
* a path to the owner's Copilot credential files, or a host path to a vLLM key file.

Placeholders such as ``<value>``, ``${VAR}``, ``...`` and empty values are allowed, as are
PowerShell ``Read-Host`` prompts that obtain a key without embedding one. Optionally,
with ``STUDIO_SCAN_OWNER_KEYS=1`` and the launch variables set, the actual key values are read
into memory and searched for verbatim; they are never printed (assertion messages name files
only).

Every pattern below is assembled from pieces so this file does not match itself.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
MAX_BYTES = 5 * 1024 * 1024

SK = "s" + "k-"
VALUE = r"""["']?(?![<${.\s"'])[^\s"'<>]{4,}"""
LITELLM_VAR = "LITELLM_" + "MASTER_KEY"
VLLM_VAR = "VLLM_" + "API_KEY"
ENV_VARS = ("STUDIO_LITELLM_" + "ENV_FILE", "STUDIO_VLLM_" + "KEY_FILE")
COPILOT_FILES = (".env." + "claude-copilot", ".github-" + "copilot-auth")

PATTERNS: dict[str, re.Pattern[str]] = {
    "sk_assignment": re.compile(r"""(?:[=:]|Bearer)\s*["']?""" + re.escape(SK)
                                + r"[A-Za-z0-9_\-]{4,}"),
    "litellm_master_key_value": re.compile(re.escape(LITELLM_VAR)
                                         + r"\s*[=:]\s*(?!Read-Host(?:\s|$))" + VALUE),
    "vllm_api_key_value": re.compile(re.escape(VLLM_VAR) + r"\s*[=:]\s*" + VALUE),
    "api_key_flag_value": re.compile(r"--api" + r"-key[=\s]+" + VALUE),
    "launch_var_value": re.compile("(?:" + "|".join(map(re.escape, ENV_VARS)) + r")\s*=\s*"
                                   + VALUE),
    "copilot_credential_path": re.compile("|".join(map(re.escape, COPILOT_FILES))),
    "vllm_key_host_path": re.compile(
        r"(?i)(?:\b[A-Z]:[\\/]|/home/|/Users/|~[\\/])[^\s\"'<>]*vllm[^\s\"'<>]*key"),
}


def _candidate_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=REPO,
                         capture_output=True, check=True).stdout
    return [REPO / p for p in out.decode("utf-8").split("\0") if p]


def _text(path: Path) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


@pytest.fixture(scope="module")
def files() -> list[tuple[str, str]]:
    found = []
    for path in _candidate_files():
        text = _text(path)
        if text is not None:
            found.append((path.relative_to(REPO).as_posix(), text))
    assert found, "git ls-files returned nothing"
    return found


@pytest.mark.parametrize("name", sorted(PATTERNS))
def test_no_key_or_key_path_in_repository(files, name: str) -> None:
    rx = PATTERNS[name]
    hits = sorted({rel for rel, text in files if rx.search(text)})
    assert hits == [], f"{name} found in: {hits}"  # file names only, never the match


@pytest.mark.parametrize("name,sample,hit", [
    ("sk_assignment", "key = '" + SK + "abcd1234'", True),
    ("sk_assignment", "Authorization: Bearer " + SK + "abcd1234", True),
    ("sk_assignment", "prefix " + SK + " only", False),
    ("litellm_master_key_value", LITELLM_VAR + "=" + SK + "x1234", True),
    ("litellm_master_key_value", LITELLM_VAR + "=hunter22", True),
    ("litellm_master_key_value", LITELLM_VAR + "=...", False),
    ("litellm_master_key_value", LITELLM_VAR + "=<value>", False),
    ("litellm_master_key_value", "$env:" + LITELLM_VAR + '=Read-Host -MaskInput "key"', False),
    ("litellm_master_key_value", LITELLM_VAR + '="Read-Host"', True),
    ("litellm_master_key_value", 'PREFIX = "' + LITELLM_VAR + '="', False),
    ("vllm_api_key_value", VLLM_VAR + "=abcdef123", True),
    ("vllm_api_key_value", VLLM_VAR + "=${VAR}", False),
    ("api_key_flag_value", "vllm serve m --api" + "-key abcdef123", True),
    ("api_key_flag_value", "--api" + "-key <key>", False),
    ("launch_var_value", ENV_VARS[0] + "=" + "C:" + "\\Users\\x\\o.env", True),
    ("launch_var_value", ENV_VARS[1] + "=/srv/keys/lab", True),
    ("launch_var_value", ENV_VARS[1] + "=<path outside the repo>", False),
    ("launch_var_value", "source: ${" + ENV_VARS[0] + ":?set it}", False),
    ("copilot_credential_path", "../litellm/" + COPILOT_FILES[0], True),
    ("vllm_key_host_path", "D:" + "\\secrets\\vllm.key", True),
    ("vllm_key_host_path", "/home/" + "me/.config/vllm/api-key", True),
    ("vllm_key_host_path", "target: /run/studio/vllm/key", False),
])
def test_patterns_catch_what_they_should(name: str, sample: str, hit: bool) -> None:
    assert bool(PATTERNS[name].search(sample)) is hit


def _ignored(rel: str) -> bool:
    return subprocess.run(["git", "check-ignore", "-q", "--no-index", rel], cwd=REPO,
                          capture_output=True, check=False).returncode == 0


@pytest.mark.parametrize("rel", [
    ".env",
    ".env.local",
    COPILOT_FILES[0],
    "ux-workspace/studio/.env",
    "ux-workspace/studio/.env.owner",
    "ux-workspace/studio/broker/.env",
    "ux-workspace/studio/.state/secrets/broker.json",
    "ux-workspace/studio/.state/secrets/vllm.key",
    "ux-workspace/studio/.state/secrets/owner.env",
    "ux-workspace/studio/.state/anything",
])
def test_secret_locations_are_git_ignored(rel: str) -> None:
    assert _ignored(rel), rel


def test_broker_template_is_tracked_not_ignored() -> None:
    assert not _ignored("ux-workspace/studio/broker/broker.example.json")


def test_studio_build_context_excludes_state() -> None:
    lines = (REPO / "ux-workspace" / "studio" / ".dockerignore").read_text("utf-8").splitlines()
    assert ".state/" in lines or "*" in lines


def _owner_values() -> list[str]:
    values = []
    env_file = os.environ.get(ENV_VARS[0])
    if env_file and Path(env_file).is_file():
        for line in Path(env_file).read_text("utf-8").splitlines():
            line = line.strip().removeprefix("export ").strip()
            if line.startswith(LITELLM_VAR + "="):
                value = line.split("=", 1)[1].strip().strip("'\"")
                if value:
                    values.append(value)
    key_file = os.environ.get(ENV_VARS[1])
    if key_file and Path(key_file).is_file():
        value = Path(key_file).read_text("utf-8").strip()
        if value:
            values.append(value)
    return values


@pytest.mark.skipif(os.environ.get("STUDIO_SCAN_OWNER_KEYS") != "1",
                    reason="opt-in: set STUDIO_SCAN_OWNER_KEYS=1 and the launch variables")
def test_actual_owner_keys_appear_nowhere(files) -> None:
    values = _owner_values()
    assert values, "launch variables not set or files without a key"
    hits = sorted({rel for rel, text in files for v in values if v in text})
    assert hits == [], f"an owner key value was found in: {hits}"
