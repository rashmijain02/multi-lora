"""Container healthcheck: ``python -I healthcheck.py ARG [ARG ...]``. Stdlib only.

Each ARG is a port or an absolute file path. Exit 0 only if ``GET http://127.0.0.1:<port>/health``
answers 200 for every port and every listed file exists. Used by the Compose healthchecks of
``runner`` (8780 plus the PersonaDesk ``-shm`` file that read-only readers need) and ``review``
(8787, 8766, 8765, 8767).
"""

import os
import sys
import urllib.request


def ok(arg: str) -> bool:
    if arg.startswith("/"):
        return os.path.exists(arg)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(arg)}/health", timeout=3) as resp:
            return resp.status == 200
    except (OSError, ValueError):
        return False


sys.exit(0 if sys.argv[1:] and all(ok(a) for a in sys.argv[1:]) else 1)
