"""Owner intake for the live model route (contracts §16; plan "Master-key handling"; T-C09).

Writes or validates ``ux-workspace/studio/.state/secrets/broker.json`` (git-ignored) and checks
that the active upstream's key file exists, is readable and holds a key, **without printing the
value or the path and without copying the file**. The broker holds no key in ``broker.json``;
the key files stay where the owner keeps them, outside the repository, and are bind-mounted
read-only into the broker container only.

Upstreams are fixed in ``broker/broker_service.py``; ``broker.json`` only selects one:

* ``owner-litellm``: the owner's local LiteLLM proxy, master key from the owner's env file (the
  line ``LITELLM_MASTER_KEY=...``). **Owner's manual testing only**; never automation.
* ``lab-vllm``: the LAN vLLM server; the key file holds the API key on one line.

The key-file host paths are given at launch through untracked environment variables (never
committed): ``STUDIO_LITELLM_ENV_FILE`` (owner env file) and ``STUDIO_VLLM_KEY_FILE`` (vLLM key
file), or ``--env-file`` / ``--vllm-key-file``. Run from the repository root::

    python ux-workspace/studio/scripts/configure_live.py init [--upstream lab-vllm]
        [--alias NAME=MODEL ...] [--for-automation]
    python ux-workspace/studio/scripts/configure_live.py check [--for-automation]

``--for-automation`` (acceptance and other automated runs) refuses ``owner-litellm``.
Exit status 0 = ok. Output lines are ``name: value`` and never contain a key or a path.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, TextIO

HERE = Path(__file__).resolve().parent
STUDIO = HERE.parent
REPO_ROOT = STUDIO.parents[1]
BROKER_DIR = STUDIO / "broker"
if str(BROKER_DIR) not in sys.path:
    sys.path.insert(0, str(BROKER_DIR))

import broker_service as BS

DEFAULT_BROKER_JSON = STUDIO / ".state" / "secrets" / "broker.json"
EXAMPLE = BROKER_DIR / "broker.example.json"
KEY_ENV = {"owner-litellm": "STUDIO_LITELLM_ENV_FILE", "lab-vllm": "STUDIO_VLLM_KEY_FILE"}
KEY_DESCRIPTION = {"owner-litellm": "owner LiteLLM env file (master-key line)",
                   "lab-vllm": "lab vLLM key file (one line)"}
AUTOMATION_REFUSED = BS.AUTOMATION_REFUSED


def validate_policy(data: Any) -> list[str]:
    return BS.validate_policy(data)


def _inside_repo(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    root = REPO_ROOT.resolve()
    return resolved == root or root in resolved.parents


def _check_key(upstream_id: str, path_arg: str | None, environ: dict[str, str],
               out: TextIO) -> bool:
    var = KEY_ENV[upstream_id]
    out.write(f"key_source: {KEY_DESCRIPTION[upstream_id]} ({var})\n")
    raw = path_arg or environ.get(var)
    if not raw:
        out.write(f"key_file: not_set (set {var} to its path outside the repository)\n")
        out.write("key_value: missing\n")
        return False
    path = Path(raw)
    if _inside_repo(path):
        out.write("key_file: inside_repository (keep key files outside the checkout)\n")
        out.write("key_value: missing\n")
        return False
    if not path.is_file():
        out.write("key_file: missing\nkey_value: missing\n")
        return False
    if not os.access(path, os.R_OK):
        out.write("key_file: unreadable\nkey_value: missing\n")
        return False
    out.write("key_file: present\n")
    if os.name != "nt":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            out.write("key_file_permissions: warning (readable by group or others; "
                      "chmod 600 recommended)\n")
    key, status = BS.read_key(BS.UPSTREAMS[upstream_id], path)
    present = key is not None
    del key
    out.write(f"key_value: {'present' if present else 'missing'}"
              f"{'' if present else ' (' + status + ')'}\n")
    return present


def cmd_check(args: argparse.Namespace, environ: dict[str, str], out: TextIO) -> int:
    path = Path(args.broker_json)
    policy, problems = BS.load_policy(path)
    if policy is None:
        state = "missing" if problems == ["broker_json: missing"] else "invalid"
        out.write(f"broker_json: {state}\n")
        out.writelines(f"  - {p}\n" for p in problems)
        out.write("result: failed\n")
        return 1
    ok = True
    out.write("broker_json: ok\n")
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o022:
        out.write("broker_json_permissions: writable by group or others\n")
        ok = False
    active = policy.active_upstream
    out.write(f"active_upstream: {active}\n")
    aliases = policy.active_aliases()
    out.write(f"aliases: {', '.join(aliases)}\n")
    out.write("system_into_user: " + ", ".join(
        f"{n}={'on' if a.system_into_user else 'off'}" for n, a in aliases.items()) + "\n")
    if args.for_automation and active == AUTOMATION_REFUSED:
        out.write("automation: owner_upstream_not_for_automation "
                  "(select lab-vllm for automated runs)\nresult: failed\n")
        return 1
    if args.for_automation:
        out.write("automation: ok\n")
    path_arg = args.env_file if active == "owner-litellm" else args.vllm_key_file
    ok = _check_key(active, path_arg, environ, out) and ok
    out.write(f"result: {'ok' if ok else 'failed'}\n")
    return 0 if ok else 1


def cmd_init(args: argparse.Namespace, out: TextIO) -> int:
    target = Path(args.broker_json)
    upstream = args.upstream or "lab-vllm"
    if args.for_automation and upstream == AUTOMATION_REFUSED:
        out.write("automation: owner_upstream_not_for_automation; nothing written\n")
        return 1
    if target.exists():
        out.write("broker_json: exists; not overwritten (edit it, then run check)\n")
        return 1
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    data["active_upstream"] = upstream
    if args.alias:
        aliases = {}
        for spec in args.alias:
            name, sep, model = spec.partition("=")
            if not sep:
                out.write("alias: expected NAME=MODEL\n")
                return 2
            aliases[name] = {"upstream": upstream, "model": model,
                             "system_into_user": BS.DEFAULT_SYSTEM_INTO_USER[upstream]}
        data["aliases"] = aliases
    problems = validate_policy(data)
    if problems:
        out.write("broker_json: invalid; nothing written\n")
        out.writelines(f"  - {p}\n" for p in problems)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, indent=2) + "\n")
    out.write(f"broker_json: written (active_upstream {upstream}, "
              f"{len([a for a in data['aliases'].values() if a['upstream'] == upstream])}"
              " alias(es)); no key is stored in it\n")
    return 0


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None,
         out: TextIO | None = None) -> int:
    out = out or sys.stdout
    environ = dict(os.environ) if environ is None else environ
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "check"):
        p = sub.add_parser(name)
        p.add_argument("--broker-json", default=str(DEFAULT_BROKER_JSON))
        p.add_argument("--for-automation", action="store_true")
    init = sub.choices["init"]
    init.add_argument("--upstream", choices=sorted(BS.UPSTREAMS))
    init.add_argument("--alias", action="append", metavar="NAME=MODEL")
    check = sub.choices["check"]
    check.add_argument("--env-file", help="owner LiteLLM env file (else STUDIO_LITELLM_ENV_FILE)")
    check.add_argument("--vllm-key-file", help="lab vLLM key file (else STUDIO_VLLM_KEY_FILE)")
    args = parser.parse_args(argv)
    if args.command == "init":
        return cmd_init(args, out)
    return cmd_check(args, environ, out)


if __name__ == "__main__":
    sys.exit(main())
