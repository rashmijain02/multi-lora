# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Locate the lab checkout and the private runtime home without embedding machine paths."""

from __future__ import annotations

import os
import stat
from pathlib import Path

LAB_ROOT = Path(__file__).resolve().parents[1]
HOME_ENV = "REPLYOPS_HOME"
DEFAULT_CONFIG = LAB_ROOT / "config"


def replyops_home(configured: str | Path | None = None) -> Path:
    """Runtime state root: explicit value, ``REPLYOPS_HOME``, else the git-ignored
    ``artifacts/replyops`` folder of this workshop."""
    value = configured or os.environ.get(HOME_ENV)
    home = Path(value).expanduser() if value else LAB_ROOT / "artifacts" / "replyops"
    home.mkdir(parents=True, exist_ok=True)
    restrict_dir(home)
    return home.resolve()


def config_dir(configured: str | Path | None = None) -> Path:
    """Authorization config (``accounts.json``, ``operators.json``).

    There is deliberately no environment override: the operator commands always read the
    lab's ``config`` folder, and the registry pins the digest of the configuration it was
    first opened with (``registry.Workspace``), so pointing a command at another folder cannot
    swap the operator allowlist. ``configured`` is an explicit in-process parameter (tests).
    """
    return (Path(configured).expanduser() if configured else DEFAULT_CONFIG).resolve()


def shared_group(directory: Path) -> bool:
    """True when ``directory`` is set-group-ID on POSIX: a group-shared operator home.

    An administrator opts in by creating the home as a set-group-ID directory owned by a group
    that holds exactly the account's operator OS users and the Hermes service user (the Docker
    deployment does this; ``docs/090-prompt-evolution-lab/HERMES_DOCKER.md``). Linux propagates
    the bit to every subdirectory, so the mode follows the home itself, never an environment
    variable. Identity is unchanged: each operator is still their own OS account."""
    return os.name != "nt" and bool(directory.stat().st_mode & stat.S_ISGID)


def _set_mode(path: Path, mode: int) -> None:
    # Only chmod when needed, and only what this account owns: in a group-shared home another
    # operator may have created the file (with the same mode).
    info = path.stat()
    if stat.S_IMODE(info.st_mode) != mode and info.st_uid == os.geteuid():
        os.chmod(path, mode)


def restrict_dir(path: Path) -> None:
    """Owner-only directory (0700) where the OS supports POSIX modes; 2770 (owner and the
    operator group) inside a group-shared home (:func:`shared_group`).

    On Windows ``os.chmod`` only toggles the read-only flag, so private data relies on the
    user profile's default ACLs (documented limitation)."""
    if os.name != "nt":
        _set_mode(path, 0o2770 if shared_group(path) else 0o700)


def restrict_file(path: Path) -> None:
    """Owner-only file (0600) where the OS supports POSIX modes, 0660 when its directory is
    group-shared (see :func:`restrict_dir`)."""
    if os.name != "nt":
        _set_mode(path, 0o660 if shared_group(path.parent) else 0o600)


def shared_umask(home: Path) -> None:
    """In a group-shared home (:func:`shared_group`), let this process create files the other
    operators can read and write (umask 0007): SQLite journals, snapshot files and PersonaDesk
    release files are created with the process umask, not through :func:`restrict_file`.
    Nothing changes for an owner-only home or on Windows."""
    if shared_group(home):
        os.umask(0o007)


def restrict_sqlite(db: Path) -> None:
    """:func:`restrict_file` for an SQLite database and its WAL companions. SQLite creates
    them 0644 (minus the umask) and gives ``-wal``/``-shm`` the database's mode, so restricting
    the database right after it is created fixes all three."""
    for path in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        if path.exists():
            restrict_file(path)


def private_mkdir(path: Path, base: Path) -> None:
    """Create ``path`` (under ``base``) and restrict every directory created on the way."""
    base = base.resolve()
    missing = []
    current = path
    while current != base and not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
        restrict_dir(directory)


def safe_child(base: Path, *parts: str) -> Path:
    """Join ``parts`` under ``base`` and refuse anything that escapes it."""
    resolved = base.resolve()
    path = resolved.joinpath(*parts).resolve()
    if path != resolved and resolved not in path.parents:
        raise ValueError("Path escapes its allowed directory.")
    return path
