# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
# ReplyOps addition to PersonaDesk. Licensed under the MIT license in
# workshops/prompt-evolution-lab/LICENSE; it does not relicense the rest of this workshop.
"""Versioned schema migrations for the PersonaDesk job store.

The original store had no migration history: ``SCHEMA`` in ``store.py`` creates the version-0
tables idempotently, then :func:`migrate` applies each numbered step exactly once and records
it in ``schema_migrations``. Migrations run inside one ``BEGIN IMMEDIATE`` transaction each, so
concurrent openers serialize and a failed step leaves the previous version intact.

Version 1 makes a job's source explicit. Legacy jobs keep ``fixture_id`` and become
``source_type = 'fixture'``; ReplyOps jobs reference an approved synthetic snapshot through
``source_ref``/``source_digest`` with ``fixture_id`` NULL (no invented fixture IDs).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

SOURCE_FIXTURE = "fixture"
SOURCE_REPLYOPS_SNAPSHOT = "replyops_snapshot"
SOURCE_TYPES = (SOURCE_FIXTURE, SOURCE_REPLYOPS_SNAPSHOT)

_HISTORY = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""

_LEGACY_JOB_COLUMNS = (
    "job_id, source_key, principal, client_id, profile, fixture_id, task, release_id, status,"
    " hermes_session_id, error, attempts, created_at, updated_at"
)

_JOBS_V1 = f"""
CREATE TABLE jobs_v1 (
    job_id TEXT PRIMARY KEY,
    source_key TEXT NOT NULL UNIQUE,
    principal TEXT NOT NULL,
    client_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    fixture_id TEXT,
    task TEXT NOT NULL,
    release_id TEXT,
    status TEXT NOT NULL,
    hermes_session_id TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT '{SOURCE_FIXTURE}',
    source_ref TEXT,
    source_digest TEXT,
    CHECK (
        (source_type = '{SOURCE_FIXTURE}' AND fixture_id IS NOT NULL
         AND source_ref IS NULL AND source_digest IS NULL)
        OR (source_type = '{SOURCE_REPLYOPS_SNAPSHOT}' AND fixture_id IS NULL
            AND source_ref IS NOT NULL AND source_digest IS NOT NULL)
    )
)
"""


def _v1_job_source_reference(conn: sqlite3.Connection) -> None:
    conn.execute(_JOBS_V1)
    conn.execute(
        f"INSERT INTO jobs_v1 ({_LEGACY_JOB_COLUMNS}, source_type)"
        f" SELECT {_LEGACY_JOB_COLUMNS}, '{SOURCE_FIXTURE}' FROM jobs"
    )
    conn.execute("DROP TABLE jobs")
    conn.execute("ALTER TABLE jobs_v1 RENAME TO jobs")


MIGRATIONS: tuple[tuple[int, str, Callable[[sqlite3.Connection], None]], ...] = (
    (1, "jobs.source_type/source_ref/source_digest; fixture_id nullable for snapshot jobs",
     _v1_job_source_reference),
)
LATEST_VERSION = MIGRATIONS[-1][0]


def current_version(conn: sqlite3.Connection) -> int:
    conn.execute(_HISTORY)
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(row[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations in order and return the resulting schema version."""
    conn.commit()
    conn.execute(_HISTORY)
    conn.commit()
    for version, description, step in MIGRATIONS:
        if current_version(conn) >= version:
            continue
        # Table rebuilds need foreign keys off (Hermes's plugin_db turns them on); the pragma
        # cannot change inside a transaction, so it is set around it and always restored.
        foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if current_version(conn) < version:  # another opener may have won the race
                    step(conn)
                    problems = conn.execute("PRAGMA foreign_key_check").fetchall()
                    if problems:
                        raise sqlite3.IntegrityError(
                            f"migration {version} left {len(problems)} dangling references")
                    conn.execute(
                        "INSERT INTO schema_migrations (version, description, applied_at)"
                        " VALUES (?, ?, ?)",
                        (version, description,
                         datetime.now(UTC).isoformat(timespec="seconds")),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    return current_version(conn)
