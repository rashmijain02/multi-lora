"""Entrypoint wrapper: run one service and keep its SQLite WAL index alive. Stdlib only.

    python -I sqlite_holder.py --db /var/lib/studio/evaluation-state/evaluations.sqlite3 \
        -- python -I -u /opt/studio/ux-workspace/studio/evaluator/evaluator_service.py

Same reason as images/runner_entrypoint.py (slice A): SQLite deletes ``-wal``/``-shm`` when the
last connection closes, and a reader on a read-only mount (the acceptance harness, contract
"Acceptance read access") cannot recreate them, so it fails with "unable to open database file".
A service that opens a short connection per request (the evaluator ledger) therefore needs one
idle reader that lives as long as the service. The holder opens the database only after the
service created it in WAL mode, runs a single ``SELECT`` in autocommit mode, never writes and
never keeps a transaction open, so checkpoints proceed normally.

The service is the only child; signals are forwarded; this process exits with the child's code
and restarts nothing.
"""

from __future__ import annotations

import argparse
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path


def log(msg: str) -> None:
    print(f"sqlite-holder: {msg}", flush=True)


def hold(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    try:
        conn = sqlite3.connect(str(path), timeout=5, isolation_level=None,
                               check_same_thread=False)
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            conn.close()  # not switched to WAL yet; try again shortly
            return None
        return conn
    except sqlite3.Error:
        return None


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", action="append", type=Path, required=True,
                    help="database to hold open (repeatable)")
    ap.add_argument("command", nargs=argparse.REMAINDER, help="-- service argv")
    args = ap.parse_args(argv)
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if not args.command:
        ap.error("missing service command after --")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    child = subprocess.Popen(args.command)

    def forward(signum, _frame):
        if child.poll() is None:
            child.send_signal(signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    holders: dict[Path, sqlite3.Connection] = {}
    while child.poll() is None:
        for path in args.db:
            if path not in holders and (conn := hold(path)) is not None:
                holders[path] = conn
                log(f"holding a read connection to {path.name}")
        time.sleep(0.2 if len(holders) < len(args.db) else 1.0)
    for conn in holders.values():
        conn.close()
    rc = child.returncode
    log(f"service exited (rc={rc})")
    return 128 - rc if rc < 0 else rc


if __name__ == "__main__":
    sys.exit(main())
