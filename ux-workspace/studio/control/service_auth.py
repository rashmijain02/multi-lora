"""Service-to-service token matrix for the Studio stack (contracts §9, analysis H3).

Every *callee* generates its own inbound tokens at first start, one per caller, into its own
secret volume::

    <callee>-secret/<caller>/inbound-token-<caller>     (directory 0700, file 0400)

The per-caller directory lets Compose mount exactly one caller's token into that caller
(``volume.subpath: <caller>``, read-only), so the file a caller sees is still
``.../inbound-token-<caller>`` as the contract names it. The callee tells callers apart by
token (constant-time compare) and allows each caller only its listed endpoints; anything else
is 403. ``CALLER_MOUNTS`` lists the callee tokens each caller may hold; the runner holds only
the broker's (slice C).

Stdlib only; shared by the runner, the control sidecar and (optionally) the other B services.
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")
SERVICE_TOKEN_HEADER = "X-Studio-Service-Token"

_RUN = r"/v1/runs/run-[0-9a-f]{12}"
_PRJ = r"/v1/projects/prj-[0-9a-f]{12}"
_SHA = r"[0-9a-f]{40}"
_EVL = r"/v1/checks/evl-[0-9a-f]{12}"
_LAU = r"/v1/live/authorizations/lau-[0-9a-f]{12}"
_PRP = r"/v1/proposals/prp-[0-9a-f]{12}"

# callee -> caller -> ((method, full-match path regex), ...). Slice B callees plus the broker
# (slice C); connector, mockdest and opencode are added with slices C/D.
SCOPES: dict[str, dict[str, tuple[tuple[str, str], ...]]] = {
    "runner": {
        "control": (
            ("GET", r"/v1/status"),
            ("GET", r"/v1/runs"),
            ("POST", r"/v1/runs"),
            ("GET", _RUN),
            ("POST", _RUN + r"/stop"),
            ("POST", _RUN + r"/retry"),
            ("POST", r"/v1/exercises/[a-z0-9]+(?:-[a-z0-9]+)*/reset"),
        ),
        "evaluator": (("GET", _RUN), ("POST", _RUN + r"/export")),
        "connector": (("GET", _RUN),),
    },
    "projects": {
        "control": (
            ("GET", r"/v1/status"),
            ("GET", r"/v1/starters"),
            ("GET", r"/v1/forge"),
            ("GET", r"/v1/projects"),
            ("POST", r"/v1/projects"),
            ("GET", _PRJ),
            ("POST", _PRJ + r"/revisions"),
            ("GET", _PRJ + r"/revisions/" + _SHA + r"/diff"),
            ("GET", _PRJ + r"/revisions/" + _SHA + r"/preview"),
            ("POST", _PRJ + r"/export"),
            ("POST", _PRJ + r"/delete-preview"),
            ("POST", _PRJ + r"/delete"),
            # Slice C, contracts §17: OpenCode proposals.
            ("POST", _PRJ + r"/proposals"),
            ("GET", _PRP),
            ("POST", _PRP + r"/keep"),
            ("POST", _PRP + r"/discard"),
        ),
        # Revision snapshot metadata (head, starter head) for the presentation check.
        "evaluator": (("GET", _PRJ + r"/revisions/" + _SHA), ("GET", r"/v1/starters/[a-z0-9-]+")),
        "connector": (("GET", _PRJ),),
    },
    # Matches the route list of evaluator/evaluator_service.py (CALLER_SCOPES).
    "evaluator": {
        "control": (
            ("GET", r"/v1/status"),
            ("POST", r"/v1/checks"),
            ("GET", r"/v1/checks"),
            ("GET", _EVL),
            ("GET", r"/v1/eligibility"),
        ),
        "projects": (("POST", r"/v1/subjects/prj-[0-9a-f]{12}/deleted"),),
        "connector": (
            ("GET", r"/v1/status"),
            ("GET", r"/v1/checks"),
            ("GET", _EVL),
            ("GET", r"/v1/eligibility"),
        ),
    },
    # Slice C (contracts §9, §17): the OpenCode supervisor; only the projects service calls it.
    "opencode": {
        "projects": (
            ("GET", r"/v1/status"),
            ("GET", _PRP),
            ("POST", _PRP + r"/start"),
            ("POST", _PRP + r"/stop"),
        ),
    },
    # Slice C: broker admin port :8783 (contracts §9, §16). The browser reaches only the control
    # rows through the sidecar; projects and runner get per-use tokens for their own agent only
    # (the broker also checks the authorization's agent per caller).
    "broker": {
        "control": (
            ("GET", r"/v1/status"),
            ("GET", r"/v1/live/status"),
            ("POST", r"/v1/live/authorizations"),
            ("GET", _LAU),
            ("POST", _LAU + r"/revoke"),
            ("GET", r"/v1/live/agents/(?:opencode|hermes)"),
            ("GET", r"/v1/live/uses/(?:run|prp)-[0-9a-f]{12}"),
        ),
        "projects": (
            ("GET", _LAU),
            ("POST", _LAU + r"/tokens"),
            ("GET", r"/v1/live/agents/opencode"),
            ("GET", r"/v1/live/uses/prp-[0-9a-f]{12}"),
            ("POST", r"/v1/live/uses/prp-[0-9a-f]{12}/end"),
        ),
        "runner": (
            ("GET", _LAU),
            ("POST", _LAU + r"/tokens"),
            ("GET", r"/v1/live/agents/hermes"),
            ("GET", r"/v1/live/uses/run-[0-9a-f]{12}"),
            ("POST", r"/v1/live/uses/run-[0-9a-f]{12}/end"),
        ),
    },
}

# caller -> callee tokens it mounts read-only (contracts §9 "Every service-to-service call").
CALLER_MOUNTS: dict[str, tuple[str, ...]] = {
    "control": ("runner", "projects", "evaluator", "broker", "connector"),
    "evaluator": ("runner", "projects"),
    "projects": ("evaluator", "forgejo", "opencode", "broker"),
    "runner": ("broker",),
    "connector": ("evaluator", "runner", "projects", "mockdest"),
}

_COMPILED = {
    callee: {caller: tuple((m, re.compile(p)) for m, p in rules)
             for caller, rules in callers.items()}
    for callee, callers in SCOPES.items()
}


def in_scope(callee: str, caller: str, method: str, path: str) -> bool:
    """True iff ``caller`` may call ``method path`` (path without query) on ``callee``."""
    if "/." in path or "//" in path:
        return False
    rules = _COMPILED.get(callee, {}).get(caller, ())
    return any(m == method and rx.fullmatch(path) for m, rx in rules)


def token_file(secret_dir: Path, caller: str) -> Path:
    return secret_dir / caller / f"inbound-token-{caller}"


def token_files(callee: str, secret_dir: Path) -> dict[str, Path]:
    return {caller: token_file(secret_dir, caller) for caller in SCOPES[callee]}


def read_token(path: Path | None) -> str | None:
    """The token in ``path`` if it is well-formed, else ``None`` (never raises)."""
    if path is None:
        return None
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if TOKEN_RE.match(value) else None


def write_token_once(path: Path, value: str | None = None) -> bool:
    """Create ``path`` (0400) with a new token unless it exists. True iff it was created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path.parent, 0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(value or secrets.token_urlsafe(32))
    return True


@dataclass(frozen=True)
class InboundTokens:
    """One callee's inbound tokens, keyed by caller."""

    callee: str
    files: dict[str, Path]

    def ensure(self) -> None:
        for path in self.files.values():
            write_token_once(path)

    def identify(self, supplied: str) -> str | None:
        """The caller whose token equals ``supplied`` (constant-time per caller), else None."""
        if not supplied:
            return None
        found = None
        for caller, path in self.files.items():
            expected = read_token(path)
            if expected and hmac.compare_digest(supplied.encode("utf-8"),
                                                expected.encode("utf-8")):
                found = caller
        return found

    def allowed(self, caller: str, method: str, path: str) -> bool:
        return in_scope(self.callee, caller, method, path)
