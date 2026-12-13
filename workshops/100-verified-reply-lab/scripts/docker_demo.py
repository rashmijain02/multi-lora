"""Run the Verified Reply Lab capstone across containers.

The verifier runs in a hardened container published only on host loopback (port 8796 by
default; ``--port`` or ``VRL_HOST_PORT`` overrides it). The agent
container sits on an internal network with no egress and sees only plan scripts and its
state directory. The operator (this script, on the host) owns principals and the active
policy. Tokens travel only through the subprocess environment.

Usage (from anywhere): ``uv run python scripts/docker_demo.py [--port N] [--down]``
"""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import subprocess
import sys
from pathlib import Path

WORKSHOP_ROOT = Path(__file__).resolve().parents[1]
if str(WORKSHOP_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSHOP_ROOT))

from verified_reply.host import Principals  # noqa: E402
from verified_reply.policy import activate  # noqa: E402

PERSONA = "priya-raman-support"
OTHER_PERSONA = "daniel-okafor-cfo"
V2_BUNDLE = "priya-support.v2.json"
OPERATOR_DIR = WORKSHOP_ROOT / "artifacts" / "operator"
AGENT_STATE_DIR = WORKSHOP_ROOT / "artifacts" / "agent-state"
POLICY_DIR = WORKSHOP_ROOT / "policies"
DEFAULT_HOST_PORT = 8796
STACK_PREFIX = "verified-reply-lab-"


def compose(*args: str, env: dict[str, str] | None = None) -> int:
    command = ["docker", "compose", *args]
    print(f"$ {' '.join(command)}", flush=True)
    return subprocess.run(command, cwd=WORKSHOP_ROOT, env=env, check=False).returncode


def port_holder(port: int) -> str | None:
    """Name whatever holds ``port`` on the host, or None if it is free or held by this stack.

    Our own verifier is recreated by ``compose up --force-recreate``, so it is not a conflict.
    """
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) != 0:
            return None
    listing = subprocess.run(["docker", "ps", "--format", "{{.Names}}\t{{.Ports}}"],
                             capture_output=True, text=True, check=False).stdout
    ours = False
    for line in listing.splitlines():
        name, _, ports = line.partition("\t")
        for mapping in ports.split(", "):
            host = mapping.split("->")[0].rpartition(":")[2]
            low, _, high = host.partition("-")
            if low.isdigit() and int(low) <= port <= int(high or low):
                if not name.startswith(STACK_PREFIX):
                    return f"container {name}"
                ours = True
    return None if ours else "another process"


def write_principals() -> dict[str, str]:
    OPERATOR_DIR.mkdir(parents=True, exist_ok=True)
    tokens = {PERSONA: secrets.token_urlsafe(32), OTHER_PERSONA: secrets.token_urlsafe(32)}
    Principals.write_file(OPERATOR_DIR / "principals.json",
                          {Principals.hash_token(token): persona
                           for persona, token in tokens.items()})
    return tokens


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--down", action="store_true", help="Stop and remove the stack.")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("VRL_HOST_PORT", DEFAULT_HOST_PORT)),
                        help="Host loopback port for the verifier (default %(default)s).")
    args = parser.parse_args(argv)

    if args.down:
        return compose("--profile", "agent", "down", "--volumes", "--remove-orphans")

    holder = port_holder(args.port)
    if holder:
        print(f"Port 127.0.0.1:{args.port} is already used by {holder}. "
              f"Choose a free port, for example: --port {args.port + 1}")
        return 1

    AGENT_STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_file = AGENT_STATE_DIR / "demo.json"
    state_file.unlink(missing_ok=True)
    tokens = write_principals()
    activate(OPERATOR_DIR, PERSONA, None, POLICY_DIR)
    print("Operator: wrote two fresh principals (hashes only) and reset the active policy.")

    env = dict(os.environ)
    env["VRL_HOST_PORT"] = str(args.port)
    env["VRL_TOKEN"] = tokens[PERSONA]
    env["VRL_OTHER_TOKEN"] = tokens[OTHER_PERSONA]

    # Recreate so the verifier loads the freshly written principals file.
    if compose("up", "-d", "--build", "--force-recreate", "--wait", "verifier", env=env):
        print("The verifier did not become healthy; see `docker compose logs verifier`.")
        return 1

    agent = ["run", "--rm", "agent", "demo", "--state", "/state/demo.json", "--part"]
    results: dict[str, int] = {}
    try:
        results["part 1"] = compose(*agent, "1", env=env)
        if results["part 1"] == 0 or state_file.is_file():
            print(f"\nOperator (host): activating approved policy {V2_BUNDLE} for {PERSONA}.")
            activate(OPERATOR_DIR, PERSONA, V2_BUNDLE, POLICY_DIR)
            results["part 2"] = compose(*agent, "2", env=env)
    finally:
        activate(OPERATOR_DIR, PERSONA, None, POLICY_DIR)
        print("Operator: reset the active policy to the default.")

    print("\nWhere to look:")
    print(f"  verifier health:  http://127.0.0.1:{args.port}/healthz")
    print("  verifier logs:    docker compose logs verifier  (in workshops/100-verified-reply-lab)")
    print("  agent state:      workshops/100-verified-reply-lab/artifacts/agent-state/demo.json")
    print("  operator files:   workshops/100-verified-reply-lab/artifacts/operator/")
    print("  ledger:           named volume verified-reply-lab_ledger (/ledger/ledger.sqlite3)")
    print("  stop the stack:   uv run python scripts/docker_demo.py --down")
    for part, code in results.items():
        print(f"  {part}: {'PASS' if code == 0 else 'FAIL'}")
    ok = results.get("part 1") == 0 and results.get("part 2") == 0
    print("Docker demo: " + ("all expectations passed." if ok else "FAILED."))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
