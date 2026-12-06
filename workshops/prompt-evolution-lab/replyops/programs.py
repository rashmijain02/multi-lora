# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Frozen DSPy program artifacts and the active released program (Phase 4).

A program artifact is the instruction text of the two predictors (``plan``, ``write``) plus
lineage metadata: digests and handles, never source or generated message text. It is stored
once under ``<home>/programs/<account>/prog-<digest>.json`` as canonical JSON, so its SHA-256 is
its digest. The shipped instructions are the **baseline** artifact.

Released programs live in PersonaDesk's release registry (``hermes_plugin.releases``) under
``<home>/artifacts/releases/<account>/`` as an explicit ``dspy_program`` component kind (not a
skill). :func:`active_program` resolves what the drafter runs:

* no active release: the baseline (the job records ``program_release: null``);
* an active release: its artifact after the manifest, component checksum and artifact digest
  are verified. An incompatible artifact (another program ID or base version) or one whose
  learning lineage includes a revoked snapshot stops drafting (``RELEASE_INCOMPATIBLE`` /
  ``RELEASE_SUSPENDED``); it never silently falls back to another program.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .errors import ReplyOpsError
from .records import canonical_json, digest_json, sha256_bytes
from .registry import Workspace, atomic_write

ARTIFACT_SCHEMA = "replyops.program_artifact/1"
COMPONENT_KIND = "dspy_program"


def make_artifact(instructions: dict[str, str], *, parent_digest: str | None = None,
                  learning_component: str | None = None,
                  lineage: dict[str, Any] | None = None) -> dict[str, Any]:
    from . import dspy_program

    return {"schema": ARTIFACT_SCHEMA, "program_id": dspy_program.PROGRAM_ID,
            "base_version": dspy_program.PROGRAM_VERSION,
            "instructions": {k: instructions[k] for k in dspy_program.PREDICTORS},
            "parent_digest": parent_digest, "learning_component": learning_component,
            "lineage": lineage or {}}


def baseline_artifact() -> dict[str, Any]:
    from . import dspy_program

    return make_artifact(dspy_program.baseline_instructions())


def artifact_digest(artifact: dict[str, Any]) -> str:
    return digest_json(artifact)


def relative_path(account_id: str, digest: str) -> str:
    """The artifact path relative to the runtime home (what a release manifest records)."""
    return f"programs/{account_id}/prog-{digest}.json"


def save_artifact(ws: Workspace, account_id: str, artifact: dict[str, Any]) -> str:
    """Write the artifact once (content-addressed) and return its digest."""
    digest = artifact_digest(artifact)
    path = ws.program_path(account_id, digest)
    if not path.is_file():
        atomic_write(path, canonical_json(artifact).encode("utf-8"), base=ws.home)
    return digest


def load_artifact(ws: Workspace, account_id: str, digest: str) -> dict[str, Any]:
    """A stored artifact whose bytes still hash to ``digest`` (fails closed otherwise)."""
    try:
        data = ws.program_path(account_id, digest).read_bytes()
    except (OSError, ValueError):
        raise ReplyOpsError("PROGRAM_ARTIFACT_MISSING",
                            "The program artifact is missing.") from None
    if sha256_bytes(data) != digest:
        raise ReplyOpsError("PROGRAM_ARTIFACT_CHANGED",
                            "The program artifact changed after it was frozen.")
    artifact = json.loads(data)
    check_compatible(artifact)
    return artifact


def check_compatible(artifact: dict[str, Any]) -> None:
    from . import dspy_program

    if (artifact.get("schema") != ARTIFACT_SCHEMA
            or artifact.get("program_id") != dspy_program.PROGRAM_ID
            or artifact.get("base_version") != dspy_program.PROGRAM_VERSION):
        raise ReplyOpsError("RELEASE_INCOMPATIBLE",
                            "The program artifact does not match this drafting program; "
                            "drafting stops instead of loading it.")


def release_root(ws: Workspace):
    """PersonaDesk release registry root for this runtime home."""
    return ws.home


@dataclass(frozen=True)
class ActiveProgram:
    artifact: dict[str, Any]
    digest: str
    release_id: str | None

    @property
    def meta(self) -> dict[str, Any]:
        return {"program_digest": self.digest, "program_release": self.release_id}


def active_program(ws: Workspace, account_id: str) -> ActiveProgram:
    """What the drafter runs for this account (see the module docstring)."""
    from hermes_plugin import releases

    try:
        manifest = releases.active_release(release_root(ws), account_id)
    except releases.ReleaseError:
        raise ReplyOpsError("RELEASE_INTEGRITY_FAILED",
                            "The active release failed its integrity check; drafting stops "
                            "until an operator rolls back or revokes it.") from None
    if manifest is None:
        artifact = baseline_artifact()
        return ActiveProgram(artifact, artifact_digest(artifact), None)
    component = manifest["components"].get(COMPONENT_KIND)
    if component is None:
        raise ReplyOpsError("RELEASE_INCOMPATIBLE",
                            "The active release has no DSPy program component.")
    digest = component["program_digest"]
    artifact = load_artifact(ws, account_id, digest)
    revoked = [s for s in artifact["lineage"].get("snapshot_ids", [])
               if ws.conn.execute("SELECT 1 FROM revoked_snapshots WHERE snapshot_id = ?",
                                  (s,)).fetchone()]
    if revoked:
        raise ReplyOpsError("RELEASE_SUSPENDED",
                            "The active release was learned from data that has since been "
                            "purged or withdrawn; drafting stops until an operator rolls back "
                            "or revokes it.")
    return ActiveProgram(artifact, digest, manifest["release_id"])
