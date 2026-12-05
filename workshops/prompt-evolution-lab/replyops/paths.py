# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Locate the lab checkout and the private runtime home without embedding machine paths."""

from __future__ import annotations

import os
from pathlib import Path

LAB_ROOT = Path(__file__).resolve().parents[1]
HOME_ENV = "REPLYOPS_HOME"
CONFIG_ENV = "REPLYOPS_CONFIG_DIR"


def replyops_home(configured: str | Path | None = None) -> Path:
    """Runtime state root: explicit value, ``REPLYOPS_HOME``, else the git-ignored
    ``artifacts/replyops`` folder of this workshop."""
    value = configured or os.environ.get(HOME_ENV)
    home = Path(value).expanduser() if value else LAB_ROOT / "artifacts" / "replyops"
    home.mkdir(parents=True, exist_ok=True)
    return home.resolve()


def config_dir(configured: str | Path | None = None) -> Path:
    value = configured or os.environ.get(CONFIG_ENV)
    return (Path(value).expanduser() if value else LAB_ROOT / "config").resolve()


def safe_child(base: Path, *parts: str) -> Path:
    """Join ``parts`` under ``base`` and refuse anything that escapes it."""
    resolved = base.resolve()
    path = resolved.joinpath(*parts).resolve()
    if path != resolved and resolved not in path.parents:
        raise ValueError("Path escapes its allowed directory.")
    return path
