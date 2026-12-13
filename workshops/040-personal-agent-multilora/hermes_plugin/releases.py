"""Versioned persona releases: memory, skill, and adapter versions behind one pointer.

Manifests are immutable once written. Promotion needs a passing evaluation and an approver
who did not create the candidate. The active pointer keeps a stack of the releases that
were active before it; rollback pops that stack, so repeated rollbacks walk further back and
never re-activate a release that was rolled back. Re-activating one needs a new promotion.
Nothing here is model-callable.

ReplyOps additions (Phase 4; MIT-licensed under workshops/090-prompt-evolution-lab/LICENSE, they do
not relicense the rest of this file): the explicit ``dspy_program`` component kind, whose
promotion also needs an independent ReplyOps evaluation report bound to the component's
digest (``program_release_checks``); revocation, which takes a release out of the history
stack so no promotion or rollback can activate it again; and an append-only ``AUDIT.jsonl``
of promote/rollback/revoke actions. Memory/skills/adapter releases behave as before.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .evidence import content_hash
from .paths import safe_child
from .permissions import require_id


class ReleaseError(Exception):
    pass


COMPONENT_KINDS = ("memory", "skills", "adapter", "dspy_program")


def _dir(root: Path, client_id: str) -> Path:
    path = safe_child(root / "artifacts" / "releases", require_id(client_id, "client_id"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _canonical(manifest: dict[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k != "manifest_hash"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def _write_once(path: Path, text: str) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def _file_digest(root: Path, relative: str) -> str:
    path = safe_child(root, *Path(relative).parts)
    return content_hash(path.read_bytes())


def create_candidate(
    root: Path, *, client_id: str, created_by: str, components: dict[str, Any],
    evaluation_report: str, base: dict[str, str], policy_version: str,
) -> dict[str, Any]:
    """``components`` maps kind -> {"path": workshop-relative file, ...}; digests are added."""
    directory = _dir(root, client_id)
    resolved = {}
    for kind, item in components.items():
        if kind not in COMPONENT_KINDS:
            raise ReleaseError(f"Unknown component kind '{kind}'.")
        resolved[kind] = {**item, "sha": _file_digest(root, item["path"])}
        if kind == "dspy_program":
            from .program_release_checks import check_program_component

            check_program_component(resolved[kind])
    report = json.loads(safe_child(root, *Path(evaluation_report).parts).read_text("utf-8"))
    manifest = {
        "release_id": "rel-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")
                      + "-" + uuid.uuid4().hex[:6],
        "client_id": client_id,
        "created_by": created_by,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "parent_release": (active_release(root, client_id) or {}).get("release_id"),
        "components": resolved,
        "base": base,
        "policy_version": policy_version,
        "evaluation": {"report": evaluation_report,
                       "sha": _file_digest(root, evaluation_report),
                       "passed": bool(report.get("passed"))},
    }
    manifest["manifest_hash"] = content_hash(_canonical(manifest))
    _write_once(directory / f"{manifest['release_id']}.json", json.dumps(manifest, indent=2))
    return manifest


def load_release(root: Path, client_id: str, release_id: str) -> dict[str, Any]:
    path = safe_child(_dir(root, client_id), f"{require_id(release_id, 'release_id')}.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("manifest_hash") != content_hash(_canonical(manifest)):
        raise ReleaseError(f"Release {release_id} manifest hash mismatch (tampered?).")
    for kind, item in manifest["components"].items():
        if _file_digest(root, item["path"]) != item["sha"]:
            raise ReleaseError(f"Release {release_id} component '{kind}' checksum mismatch.")
    return manifest


def _pointer(root: Path, client_id: str) -> Path:
    return _dir(root, client_id) / "ACTIVE.json"


def _read_pointer(root: Path, client_id: str) -> dict[str, Any] | None:
    pointer = _pointer(root, client_id)
    if not pointer.is_file():
        return None
    data = json.loads(pointer.read_text(encoding="utf-8"))
    if "history" not in data:  # pointers written before the history stack existed
        data["history"] = [data["previous"]] if data.get("previous") else []
    return data


def active_release(root: Path, client_id: str) -> dict[str, Any] | None:
    data = _read_pointer(root, client_id)
    if data is None:
        return None
    manifest = load_release(root, client_id, data["release_id"])
    if manifest["manifest_hash"] != data["manifest_hash"]:
        raise ReleaseError("Active pointer does not match its manifest.")
    if is_revoked(root, client_id, data["release_id"]):
        raise ReleaseError("The active pointer names a revoked release.")
    history = data["history"]
    return {**manifest, "previous_active": history[-1] if history else None}


def _set_active(root: Path, client_id: str, manifest: dict[str, Any], history: list[str],
                **extra: Any) -> None:
    data = {
        "release_id": manifest["release_id"],
        "manifest_hash": manifest["manifest_hash"],
        "previous": history[-1] if history else None,
        "history": history,
        "changed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **extra,
    }
    tmp = _pointer(root, client_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, _pointer(root, client_id))


def promote(root: Path, client_id: str, release_id: str, approver: str) -> dict[str, Any]:
    manifest = load_release(root, client_id, release_id)
    if is_revoked(root, client_id, release_id):
        raise ReleaseError("The release was revoked; it cannot be promoted again.")
    if not manifest["evaluation"]["passed"]:
        raise ReleaseError("Evaluation did not pass; promotion refused.")
    if approver == manifest["created_by"]:
        raise ReleaseError("The candidate's creator cannot approve its own release.")
    if _file_digest(root, manifest["evaluation"]["report"]) != manifest["evaluation"]["sha"]:
        raise ReleaseError("Evaluation report changed after the candidate was created.")
    if "dspy_program" in manifest["components"]:
        from .program_release_checks import check_program_evaluation

        check_program_evaluation(root, manifest, approver)
    active_release(root, client_id)  # refuse to build on a tampered pointer
    pointer = _read_pointer(root, client_id)
    history = []
    if pointer is not None:
        history = list(pointer["history"])
        if pointer["release_id"] != release_id:  # re-promoting the active release adds no step
            history.append(pointer["release_id"])
    _set_active(root, client_id, manifest, history, approver=approver, action="promote")
    _audit(root, client_id, "promote", approver, release_id)
    return active_release(root, client_id)


def rollback(root: Path, client_id: str, approver: str) -> dict[str, Any]:
    current = active_release(root, client_id)
    pointer = _read_pointer(root, client_id)
    if current is None or pointer is None or not pointer["history"]:
        raise ReleaseError("No previous release to roll back to.")
    history = list(pointer["history"])
    while history and is_revoked(root, client_id, history[-1]):
        history.pop()  # a revoked release is never re-activated
    if not history:
        raise ReleaseError("No previous release to roll back to.")
    *history, target_id = history
    target = load_release(root, client_id, target_id)
    _set_active(root, client_id, target, history, approver=approver, action="rollback",
                rolled_back=current["release_id"])
    _audit(root, client_id, "rollback", approver, target_id, rolled_back=current["release_id"])
    return active_release(root, client_id)


def _revoked_path(root: Path, client_id: str, release_id: str) -> Path:
    return safe_child(_dir(root, client_id),
                      f"{require_id(release_id, 'release_id')}.revoked.json")


def is_revoked(root: Path, client_id: str, release_id: str) -> bool:
    return _revoked_path(root, client_id, release_id).is_file()


def revoke(root: Path, client_id: str, release_id: str, approver: str,
           reason: str = "revoked") -> dict[str, Any] | None:
    """Revoke a release (write-once marker). If it is active, the pointer falls back to the
    most recent non-revoked release in its history, or to no release (the baseline). Returns
    the release now active (``None`` for none)."""
    load_release(root, client_id, release_id)
    if not is_revoked(root, client_id, release_id):
        _write_once(_revoked_path(root, client_id, release_id), json.dumps({
            "release_id": release_id, "revoked_by": approver, "reason": reason,
            "revoked_at": datetime.now(UTC).isoformat(timespec="seconds")}, indent=2))
    pointer = _read_pointer(root, client_id)
    if pointer is not None and pointer["release_id"] == release_id:
        history = [r for r in pointer["history"] if not is_revoked(root, client_id, r)]
        if history:
            *history, target_id = history
            _set_active(root, client_id, load_release(root, client_id, target_id), history,
                        approver=approver, action="revoke", revoked=release_id)
        else:
            _pointer(root, client_id).unlink()
    _audit(root, client_id, "revoke", approver, release_id, reason=reason)
    return active_release(root, client_id)


def _audit(root: Path, client_id: str, action: str, approver: str, release_id: str,
           **extra: Any) -> None:
    """Append-only record of who changed the active release (promote/rollback/revoke)."""
    entry = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "action": action,
             "approver": approver, "release_id": release_id, **extra}
    with open(_dir(root, client_id) / "AUDIT.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def release_audit(root: Path, client_id: str) -> list[dict[str, Any]]:
    path = _dir(root, client_id) / "AUDIT.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def list_releases(root: Path, client_id: str) -> list[str]:
    return sorted(p.stem for p in _dir(root, client_id).glob("rel-*.json")
                  if not p.name.endswith(".revoked.json"))
