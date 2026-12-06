"""Runner-container entrypoint (T-A39). Runs as ``studio-runner``; stdlib only.

1. Prepares the writable state layout (umask 022, ``artifacts/locks``, the ``run-exports``
   volume, and its own ``runner-secret`` volume at 0700).
2. Starts the runner service as its only child. The service creates the PersonaDesk schema, the
   run ledger and (once) one inbound token per caller (contracts §9, slice B):
   ``/run/studio/runner-secret/<caller>/inbound-token-<caller>``, mode 0400. On a slice-A
   volume set it first copies the old ``control-secret/service-token`` (mounted read-only) into
   ``runner-secret/control/`` so an upgraded stack keeps its control token. The
   ``secret-grant`` one-shot then lets each caller's group read only its own token.
   Nothing is seeded: a fresh volume holds zero jobs and zero runs until the learner runs one.
3. Holds one idle read connection to each SQLite database (WAL mode) for as long as the runner
   lives. SQLite deletes ``-wal``/``-shm`` when the last connection closes, and a reader on a
   read-only mount (the review sidecars, the acceptance harness) cannot recreate them, so
   without a holder those readers fail with "unable to open database file". The holder never
   writes and never keeps a transaction open, so checkpoints proceed normally.

It restarts nothing: when the runner exits, this process exits with the runner's code. SIGTERM
and SIGINT are forwarded to the runner.
"""

import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

PERSONADESK_STATE = Path("/var/lib/studio/personadesk-state")
PLAYGROUND_STATE = Path("/var/lib/studio/playground-state")
SECRET_DIR = Path(os.environ.get("STUDIO_RUNNER_SECRET_DIR") or "/run/studio/runner-secret")
EXPORTS_DIR = Path(os.environ.get("STUDIO_RUN_EXPORTS_DIR") or "/var/lib/studio/run-exports")
RUNNER = "/opt/studio/ux-workspace/studio/control/runner_service.py"
DATABASES = (Path(os.environ.get("STUDIO_PERSONADESK_DB", PERSONADESK_STATE / "pd-priya.db")),
             Path(os.environ.get("STUDIO_LEDGER_DB", PLAYGROUND_STATE / "ledger.sqlite3")))


def log(msg: str) -> None:
    print(f"runner-entrypoint: {msg}", flush=True)


def prepare() -> bool:
    os.umask(0o022)
    for path in (PERSONADESK_STATE / "artifacts" / "locks", PLAYGROUND_STATE):
        path.mkdir(parents=True, exist_ok=True)
    SECRET_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(SECRET_DIR, 0o700)
    for path in (PERSONADESK_STATE, PLAYGROUND_STATE, SECRET_DIR, EXPORTS_DIR):
        if not os.access(path, os.W_OK):
            log(f"{path} is not writable by uid {os.getuid()}")
            return False
    return True


def hold(path: Path) -> sqlite3.Connection | None:
    """Open an idle reader once the runner has created the database (WAL already set)."""
    if not path.is_file():
        return None
    try:
        # Read-write open (this container owns the directory) so SQLite can create -wal/-shm;
        # the holder only ever runs this one SELECT, in autocommit mode.
        conn = sqlite3.connect(str(path), timeout=5, isolation_level=None,
                               check_same_thread=False)
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            conn.close()  # the runner has not switched it to WAL yet; try again shortly
            return None
        return conn
    except sqlite3.Error:
        return None


def main() -> int:
    if not prepare():
        return 2
    child = subprocess.Popen([sys.executable, "-E", "-s", "-u", RUNNER])

    def forward(signum, _frame):
        if child.poll() is None:
            child.send_signal(signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    holders: dict[Path, sqlite3.Connection] = {}
    while child.poll() is None:
        for path in DATABASES:
            if path not in holders and (conn := hold(path)) is not None:
                holders[path] = conn
                log(f"holding a read connection to {path.name}")
        time.sleep(0.2 if len(holders) < len(DATABASES) else 1.0)
    for conn in holders.values():
        conn.close()
    log(f"runner exited (rc={child.returncode})")
    rc = child.returncode
    return 128 - rc if rc < 0 else rc


if __name__ == "__main__":
    sys.exit(main())
