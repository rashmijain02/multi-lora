# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The operator principal, derived from the operating system, never from the environment.

``getpass.getuser()`` returns ``LOGNAME``/``USER``/``LNAME``/``USERNAME`` when any is set, so a
caller could act as another operator by exporting a variable. :func:`os_principal` ignores
every environment variable:

* Windows: ``os.getlogin()`` (``GetUserNameW``: the user of the process token);
* POSIX: the name of the effective UID from the password database.

This only stops *environment* spoofing. One OS user who runs both commands is still one
person acting as whatever operators ``operators.json`` lists for that user; genuine four-eyes
approval needs a separate credential per operator (planned before any real-data phase).

Tests replace the provider with :func:`use_principal_provider` (an explicit seam); there is
no environment override.
"""

from __future__ import annotations

import os
from collections.abc import Callable


def _os_user() -> str:
    if os.name == "nt":
        return os.getlogin()
    import pwd  # POSIX only

    return pwd.getpwuid(os.geteuid()).pw_name


_provider: Callable[[], str] = _os_user


def os_principal() -> str:
    name = _provider()
    if not isinstance(name, str) or not name:
        raise RuntimeError("Could not determine the operating-system user.")
    return name


def use_principal_provider(provider: Callable[[], str] | None) -> None:
    """Test seam: install ``provider`` (``None`` restores the OS-derived default)."""
    global _provider
    _provider = provider or _os_user
