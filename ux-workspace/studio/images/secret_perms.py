"""One-shot permissions for the Studio secret volumes (contracts §9, T-B32/T-B32a). Stdlib only.

Runs as root, with no network, in two Compose one-shots that share this file:

    python -I secret_perms.py init  /secrets     # service "secret-init", before any callee
    python -I secret_perms.py grant /secrets     # service "secret-grant", after callees healthy

``/secrets/<volume>`` are the secret volumes. Every callee writes its own inbound tokens
(``<callee>-secret/<caller>/inbound-token-<caller>``, directory 0700, file 0400; see
``control/service_auth.py``) as its own UID, so a caller running under another UID could not
read them. These two steps fix that without the callee ever handing a token to anyone:

init
  * ``forge-secret`` root -> 1000:1000, 0700 (the rootless Forgejo writes it; the projects
    service, also UID 1000, reads it read-only);
  * each callee volume root -> the callee's UID, 0700 (a fresh named volume is root-owned);
  * each granted caller directory ``<callee>-secret/<caller>/`` is created (callee-owned, 0700)
    if it does not exist yet, so Compose can mount it as a ``volume.subpath`` into the caller
    before the callee has started. An existing directory is never touched, so a restart never
    revokes a grant.

grant (fails closed: a missing directory/token or a symlink is an error, nothing is printed
about the token itself)
  * ``<callee>-secret/<caller>/`` -> ``<callee uid>:<caller gid>`` 0750 and its
    ``inbound-token-<caller>`` -> ``<callee uid>:<caller gid>`` 0440. The callee keeps reading
    it as owner; the caller reads it through its primary group; nobody else can. The callee's
    ``write_token_once`` never rewrites an existing token, so the grant persists.

Granted pairs: slice B plus the slice-C broker (callers control, projects, runner) and
OpenCode supervisor (caller projects). Connector and mockdest (slice D) are not granted yet:
their directories stay callee-only until that slice adds them here.
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path

FORGE_SECRET = ("forge-secret", 1000, 1000)
# callee -> UID of the process that writes <callee>-secret (the volume root is <uid>:<uid> 0700;
# only the UID matters there). The OpenCode supervisor runs as 1001:1000 (group = projects).
CALLEES: dict[str, int] = {"runner": 10103, "projects": 1000, "evaluator": 10104,
                           "broker": 10106, "opencode": 1001}
# caller -> primary GID of the process that reads <callee>-secret/<caller>/ (review: studio-ctl).
CALLER_GIDS: dict[str, int] = {"control": 10103, "evaluator": 10104, "projects": 1000,
                               "runner": 10103}
# callee -> callers (contracts §9 "Every service-to-service call"): slice B plus the slice-C
# broker (admin port) and OpenCode supervisor.
GRANTS: dict[str, tuple[str, ...]] = {
    "runner": ("control", "evaluator"),
    "projects": ("control", "evaluator"),
    "evaluator": ("control", "projects"),
    "broker": ("control", "projects", "runner"),
    "opencode": ("projects",),
}

Chown = Callable[..., None]


class PermsError(RuntimeError):
    pass


def _log(msg: str) -> None:
    print(f"secret-perms: {msg}", flush=True)


def _set(path: Path, uid: int, gid: int, mode: int, chown: Chown) -> None:
    chown(str(path), uid, gid, follow_symlinks=False)
    os.chmod(path, mode)


def _real_dir(path: Path) -> None:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise PermsError(f"{path.parent.name}/{path.name} is a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise PermsError(f"{path.parent.name}/{path.name} is not a directory")


def init(root: Path, chown: Chown | None = None) -> None:
    chown = chown or os.chown
    name, uid, gid = FORGE_SECRET
    forge = root / name
    forge.mkdir(exist_ok=True)
    _real_dir(forge)
    _set(forge, uid, gid, 0o700, chown)
    for callee, uid in CALLEES.items():
        vol = root / f"{callee}-secret"
        vol.mkdir(exist_ok=True)
        _real_dir(vol)
        _set(vol, uid, uid, 0o700, chown)
        for caller in GRANTS[callee]:
            sub = vol / caller
            if os.path.lexists(sub):
                _real_dir(sub)
                continue
            sub.mkdir()
            _set(sub, uid, uid, 0o700, chown)
            _log(f"created {callee}-secret/{caller}/")
    _log("init done")


def grant(root: Path, chown: Chown | None = None) -> None:
    chown = chown or os.chown
    for callee, callers in GRANTS.items():
        uid = CALLEES[callee]
        for caller in callers:
            where = f"{callee}-secret/{caller}"
            sub = root / f"{callee}-secret" / caller
            token = sub / f"inbound-token-{caller}"
            if not os.path.lexists(sub) or not os.path.lexists(token):
                raise PermsError(f"{where}: token not generated yet (is {callee} healthy?)")
            _real_dir(sub)
            st = os.lstat(token)
            if stat.S_ISLNK(st.st_mode):
                raise PermsError(f"{where}: token is a symlink")
            if not stat.S_ISREG(st.st_mode):
                raise PermsError(f"{where}: token is not a regular file")
            gid = CALLER_GIDS[caller]
            _set(sub, uid, gid, 0o750, chown)
            _set(token, uid, gid, 0o440, chown)
            _log(f"granted {where} to gid {gid}")
    _log("grant done")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Studio secret-volume permissions (one-shot)")
    ap.add_argument("phase", choices=("init", "grant"))
    ap.add_argument("root", type=Path, help="directory holding the secret volumes")
    args = ap.parse_args(argv)
    try:
        (init if args.phase == "init" else grant)(args.root)
    except (PermsError, OSError) as exc:
        _log(f"FAILED: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
