"""Print the local WebUI login for AetherWorks Studio (T-A39). Stdlib only, offline.

Run from the repository root after ``docker compose ... up``:

    python ux-workspace/studio/scripts/show_login.py

The password was generated once into the ``webui-state`` volume by the review container
(``webui-password.txt``, mode 0600, owner ``hermes-webui``). This script reads it with
``docker compose exec`` as that user (or, if the stack is stopped, with a throw-away
``docker compose run --no-deps`` on the internal-only network) and prints it to this terminal only. It
writes no file and passes the value to nothing else.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(STUDIO / "compose.yaml"), "-p", "aetherworks-studio"]
PASSWORD_PATH = "/var/lib/studio/webui-state/webui-password.txt"
URL = "http://127.0.0.1:8787"


def read_password() -> str:
    running = subprocess.run(COMPOSE + ["ps", "--status", "running", "-q", "review"],
                             capture_output=True, text=True, check=False).stdout.strip()
    if running:
        argv = COMPOSE + ["exec", "-T", "-u", "hermes-webui", "review", "cat", PASSWORD_PATH]
    else:
        argv = COMPOSE + ["run", "--rm", "--no-deps", "--pull", "never", "-T", "-u",
                          "hermes-webui", "--entrypoint", "cat", "review", PASSWORD_PATH]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def main() -> int:
    password = read_password()
    if not password:
        print("No WebUI password found. Start the stack once so the review container generates "
              "it:\n  docker compose -f ux-workspace/studio/compose.yaml up -d --pull never "
              "--no-build", file=sys.stderr)
        return 1
    print(f"AetherWorks Studio: {URL}")
    print(f"Password:           {password}")
    print("Then allow the sidecar proxy for Workshop Hub, PersonaDesk Workbench and "
          "AetherWorks Studio (Settings -> Extensions).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
