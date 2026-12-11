"""Print the local logins for AetherWorks Studio (T-A39, T-B34). Stdlib only, offline.

Run from the repository root after ``docker compose ... up``:

    python ux-workspace/studio/scripts/show_login.py            # all three
    python ux-workspace/studio/scripts/show_login.py --forge    # only the Forgejo learner login
    python ux-workspace/studio/scripts/show_login.py --webui --ide

What it prints (each value was generated once, inside its own container, into its own volume):

  * Studio (WebUI) password, ``webui-state/webui-password.txt`` (review, user hermes-webui);
  * Forgejo learner password, ``forge-secret/learner-password`` (forgejo, UID 1000) plus the
    learner user name from ``forge-secret/learner-user``;
  * IDE (code-server) password, ``ide-state/password`` (ide, UID 1000).

Each value is read with ``docker compose exec`` in the container that owns it, as that
container's user, or, if that service is stopped, with a throw-away ``docker compose run
--no-deps`` of the same service (internal network only, never pulls). It is printed to this
terminal only; the script writes no file and passes the value to nothing else. Unknown
arguments are rejected. Exit 1 if any selected password is not available yet.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

STUDIO = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-f", str(STUDIO / "compose.yaml"), "-p", "aetherworks-studio"]
UP = "docker compose -f ux-workspace/studio/compose.yaml up -d --pull never --no-build"

# which -> (label, url)
LOGINS: dict[str, tuple[str, str]] = {
    "webui": ("Studio (WebUI)", "http://127.0.0.1:8787"),
    "forge": ("Forgejo", "http://127.0.0.1:8788"),
    "ide": ("IDE (code-server)", "http://127.0.0.1:8789"),
}
ORDER = ("webui", "forge", "ide")
# secret -> (service, container user, file inside that service)
FILES: dict[str, tuple[str, str, str]] = {
    "webui": ("review", "hermes-webui", "/var/lib/studio/webui-state/webui-password.txt"),
    "forge": ("forgejo", "1000", "/run/studio/forge-secret/learner-password"),
    "forge-user": ("forgejo", "1000", "/run/studio/forge-secret/learner-user"),
    "ide": ("ide", "1000", "/var/lib/studio/ide-state/password"),
}


def _cat(service: str, user: str, path: str) -> str:
    running = subprocess.run(COMPOSE + ["ps", "--status", "running", "-q", service],
                             capture_output=True, text=True, check=False).stdout.strip()
    if running:
        argv = COMPOSE + ["exec", "-T", "-u", user, service, "cat", path]
    else:
        argv = COMPOSE + ["run", "--rm", "--no-deps", "--pull", "never", "-T", "-u", user,
                          "--entrypoint", "cat", service, path]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def read_secret(which: str) -> str:
    """One value from ``FILES`` (empty string when it cannot be read)."""
    return _cat(*FILES[which])


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="show_login.py",
        description="Print the local Studio, Forgejo and IDE passwords (this terminal only).")
    ap.add_argument("--webui", action="store_true", help="Studio (WebUI) password")
    ap.add_argument("--forge", action="store_true", help="Forgejo learner user and password")
    ap.add_argument("--ide", action="store_true", help="IDE (code-server) password")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    chosen = [w for w in ORDER if getattr(args, w)] or list(ORDER)
    missing = []
    for which in chosen:
        label, url = LOGINS[which]
        password = read_secret(which)
        if not password:
            missing.append((label, FILES[which][0]))
            continue
        print(f"{label + ':':<20}{url}")
        if which == "forge":
            print(f"{'  User:':<20}{read_secret('forge-user') or 'learner'}")
        print(f"{'  Password:':<20}{password}")
    if "webui" in chosen and ("Studio (WebUI)", "review") not in missing:
        print("Then allow the sidecar proxy for Workshop Hub, PersonaDesk Workbench and "
              "AetherWorks Studio (Settings -> Extensions).")
    for label, service in missing:
        print(f"No {label} password found. Start the stack once so the {service} container "
              f"generates it:\n  {UP}", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
