# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Locate the lab checkout and the private runtime home without embedding machine paths."""

from __future__ import annotations

import os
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


def restrict_dir(path: Path) -> None:
    """Owner-only directory (0700) where the OS supports POSIX modes.

    On Windows ``os.chmod`` only toggles the read-only flag, so private data relies on the
    user profile's default ACLs (documented limitation)."""
    if os.name != "nt":
        os.chmod(path, 0o700)


def restrict_file(path: Path) -> None:
    """Owner-only file (0600) where the OS supports POSIX modes (see :func:`restrict_dir`)."""
    if os.name != "nt":
        os.chmod(path, 0o600)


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
