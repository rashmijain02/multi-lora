# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Prompt variants: named, versioned alternatives to a program's shipped prompt files.

The shipped files under ``prompts/`` (see :mod:`replyops.prompts`) are the **baseline** of
each program and are read-only here. A variant is an operator-authored set of the same files
(skills and references, by their ``prompts/``-relative paths), stored per account in the
runtime home and never in the repository::

    <home>/prompt-variants/<account_id>/<program>/<variant>/variant.json   (index)
    <home>/prompt-variants/<account_id>/<program>/<variant>/rev-0001.json  (immutable)

* **Create** copies the baseline (or another variant) and applies the given file texts;
  **update** writes a new revision from the presented ``base_revision`` (a stale revision is
  refused, never merged); **delete** retires the name. Revisions are never rewritten or
  removed, so every draft keeps pointing at the exact prompt bytes it ran with; a retired
  name is not reused.
* Every revision holds the program's full file set and is validated exactly like the shipped
  files (frontmatter rules, the code-owned field contract, the triage placeholders) before it
  is stored. Its digest is the SHA-256 of the stored bytes and is checked on every read.
* A draft with a variant (:func:`resolve`) reads the variant's files through
  :func:`replyops.prompts.using`; its job key and writer record name the variant and revision.

Variants change prompt text only: the reply contract, the output checks, the point-in-time
context, quarantine and review stay the same, and no dataset label or later message can enter a
prompt. Every write is authorized for the operator and audited without content.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .errors import ReplyOpsError
from .paths import safe_child
from .records import canonical_json, sha256_bytes

INDEX_SCHEMA = "replyops.prompt_variant/1"
REVISION_SCHEMA = "replyops.prompt_variant_revision/1"
ROOT = "prompt-variants"
BASELINE = "baseline"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
MAX_DESCRIPTION = 200
MAX_FILE_CHARS = 64 * 1024
LOCK_TIMEOUT = 10.0  # seconds to wait for another process's variant write
_WRITE_LOCK = threading.Lock()


class VariantRejected(ReplyOpsError):
    """A refused variant request; ``detail`` describes the prompt-file rule (never content
    from mail) and is safe to show to the operator."""

    def __init__(self, status: int, code: str, detail: str):
        super().__init__(code, detail)
        self.status, self.detail = status, detail


def _reject(status: int, code: str, detail: str) -> VariantRejected:
    return VariantRejected(status, code, detail)


def _programs() -> tuple[str, ...]:
    from .drafting import PROGRAMS

    return PROGRAMS


def _check_program(program: str) -> None:
    if program not in _programs():
        raise _reject(404, "PROGRAM_NOT_CONFIGURED", "No drafting program has that name.")


def _check_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name) or name == BASELINE:
        raise _reject(400, "VARIANT_INVALID_NAME",
                      "A variant name is 2-40 characters of a-z, 0-9 and '-', starts with a "
                      f"letter or digit, and is not '{BASELINE}'.")
    return name


def _check_description(value: Any) -> str:
    if value is None:
        return ""
    if (not isinstance(value, str) or len(value) > MAX_DESCRIPTION
            or any(ord(c) < 32 for c in value)):
        raise _reject(400, "VARIANT_INVALID_DESCRIPTION",
                      f"The description is one line of at most {MAX_DESCRIPTION} characters.")
    return value.strip()


# ---- storage --------------------------------------------------------------------------------
def program_dir(home: Path, account_id: str, program: str) -> Path:
    return safe_child(home, ROOT, account_id, program)


def _variant_dir(home: Path, account_id: str, program: str, name: str) -> Path:
    return safe_child(home, ROOT, account_id, program, name)


def _revision_file(revision: int) -> str:
    return f"rev-{revision:04d}.json"


def _load_index(home: Path, account_id: str, program: str, name: str) -> dict[str, Any] | None:
    path = _variant_dir(home, account_id, program, name) / "variant.json"
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise _reject(500, "VARIANT_UNREADABLE", "The variant index is unreadable.") from None
    if (not isinstance(index, dict) or index.get("schema") != INDEX_SCHEMA
            or index.get("program") != program or index.get("name") != name
            or index.get("account_id") != account_id):
        raise _reject(500, "VARIANT_UNREADABLE", "The variant index does not match its path.")
    return index


def _require(home: Path, account_id: str, program: str, name: str, *,
             allow_deleted: bool = False) -> dict[str, Any]:
    _check_program(program)
    _check_name(name)
    index = _load_index(home, account_id, program, name)
    if index is None:
        raise _reject(404, "VARIANT_NOT_FOUND", "No variant has that name.")
    if index.get("deleted_at") and not allow_deleted:
        raise _reject(410, "VARIANT_DELETED", "The variant was deleted; its revisions are "
                                              "kept for the drafts that used them.")
    return index


def load_revision(home: Path, account_id: str, program: str, name: str,
                  revision: int, *, index: dict[str, Any] | None = None) -> dict[str, str]:
    """The file texts of one stored revision, after checking its digest."""
    index = index or _require(home, account_id, program, name, allow_deleted=True)
    entry = next((r for r in index["revisions"] if r["revision"] == revision), None)
    if entry is None:
        raise _reject(404, "VARIANT_REVISION_NOT_FOUND", "No revision has that number.")
    path = _variant_dir(home, account_id, program, name) / _revision_file(revision)
    try:
        data = path.read_bytes()
    except OSError:
        raise _reject(500, "VARIANT_REVISION_MISSING", "The revision file is missing.") from None
    if sha256_bytes(data) != entry["digest"]:
        raise _reject(500, "VARIANT_REVISION_CHANGED",
                      "The revision file changed after it was stored.")
    document = json.loads(data)
    return dict(document["files"])


def _write_index(home: Path, directory: Path, index: dict[str, Any]) -> None:
    from .registry import atomic_write

    atomic_write(directory / "variant.json",
                 json.dumps(index, indent=2, ensure_ascii=False).encode("utf-8"), base=home)


def _store_revision(home: Path, directory: Path, program: str, name: str, revision: int,
                    files: dict[str, str], index: dict[str, Any] | None) -> str:
    """Write one revision file. Call with :func:`_locked` held. A file the index does not
    reference is an orphan of an interrupted write and is replaced; a referenced one is never
    rewritten (revisions are immutable)."""
    from .registry import atomic_write

    data = canonical_json({"schema": REVISION_SCHEMA, "program": program, "name": name,
                           "revision": revision, "files": files}).encode("utf-8")
    path = directory / _revision_file(revision)
    referenced = index is not None and any(r["revision"] == revision
                                           for r in index.get("revisions", []))
    if referenced:
        raise _reject(409, "VARIANT_STALE_REVISION", "That revision already exists.")
    atomic_write(path, data, base=home)
    return sha256_bytes(data)


@contextmanager
def _locked(home: Path, account_id: str, program: str) -> Iterator[None]:
    """Serialize variant writes of one program across threads and processes (the API server
    and the in-process CLI may write the same runtime home)."""
    from .paths import private_mkdir

    root = program_dir(home, account_id, program)
    with _WRITE_LOCK:
        private_mkdir(root, home)
        with open(root / ".lock", "a+b") as handle:
            _lock_file(handle)
            try:
                yield
            finally:
                _unlock_file(handle)


def _lock_file(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise _reject(503, "VARIANT_BUSY", "Another write to this program's "
                                                       "variants is in progress; retry.") from None
                time.sleep(0.05)
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_file(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# ---- validation -----------------------------------------------------------------------------
def _normalize(text: str) -> str:
    return text.lstrip("\ufeff").replace("\r\n", "\n")


def _apply_files(program: str, base: dict[str, str], changes: Any) -> dict[str, str]:
    from . import prompts

    if changes is None:
        return dict(base)
    if not isinstance(changes, dict):
        raise _reject(400, "INVALID_REQUEST", "files must map prompt file paths to text.")
    known = prompts.program_relatives(program)
    merged = dict(base)
    for relative, text in changes.items():
        if relative not in known:
            raise _reject(400, "VARIANT_UNKNOWN_FILE",
                          f"{relative!r} is not a prompt file of {program}; use one of: "
                          + ", ".join(known) + ".")
        if not isinstance(text, str):
            raise _reject(400, "INVALID_REQUEST", f"{relative}: the file text must be a string.")
        if len(text) > MAX_FILE_CHARS:
            raise _reject(413, "VARIANT_FILE_TOO_LARGE",
                          f"{relative}: at most {MAX_FILE_CHARS} characters.")
        merged[relative] = _normalize(text)
    return merged


def validate(program: str, files: dict[str, str]) -> dict[str, Any]:
    """Check ``files`` exactly as the shipped files are checked; return the program summary."""
    from . import prompts

    try:
        with prompts.using(files):
            summary = prompts.program_summary(program)
            if program == "triage_reply":
                from . import triage_reply

                triage_reply.prompt_template()
            else:
                from . import dspy_program

                dspy_program.validate_prompts()
    except VariantRejected:
        raise
    except ReplyOpsError as exc:
        status = 503 if exc.code == "DSPY_UNAVAILABLE" else 422
        raise _reject(status, exc.code, str(exc)) from None
    return summary


# ---- views ----------------------------------------------------------------------------------
def _changed(program: str, files: dict[str, str]) -> list[str]:
    from . import prompts

    shipped = prompts.shipped_files(program)
    return [relative for relative in prompts.program_relatives(program)
            if files.get(relative) != shipped.get(relative)]


def _summary(index: dict[str, Any]) -> dict[str, Any]:
    current = index["revisions"][-1]
    return {"program": index["program"], "name": index["name"],
            "description": index.get("description", ""),
            "revision": index["current_revision"], "digest": current["digest"],
            "changed_files": current.get("changed_files", []),
            "created_at": index["created_at"], "created_by": index["created_by"],
            "updated_at": current["created_at"], "updated_by": current["created_by"],
            "deleted_at": index.get("deleted_at"), "revisions": len(index["revisions"])}


def list_variants(home: Path, account_id: str, program: str, *,
                  include_deleted: bool = False) -> list[dict[str, Any]]:
    _check_program(program)
    root = program_dir(home, account_id, program)
    if not root.is_dir():
        return []
    out = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or not NAME_RE.match(child.name) or child.name == BASELINE:
            continue
        index = _load_index(home, account_id, program, child.name)
        if index is None or (index.get("deleted_at") and not include_deleted):
            continue
        out.append(_summary(index))
    return out


def detail(home: Path, account_id: str, program: str, name: str,
           revision: int | None = None) -> dict[str, Any]:
    """One variant (its current revision, or ``revision``): files and the program summary."""
    from . import prompts

    index = _require(home, account_id, program, name, allow_deleted=revision is not None)
    number = index["current_revision"] if revision is None else revision
    files = load_revision(home, account_id, program, name, number, index=index)
    with prompts.using(files):
        summary = prompts.program_summary(program)
    return {**_summary(index), "shown_revision": number,
            "history": [{k: r.get(k) for k in ("revision", "digest", "created_at",
                                               "created_by", "based_on", "changed_files")}
                        for r in index["revisions"]],
            "prompts": summary, "files": files}


def resolve(home: Path, account_id: str, program: str, name: str
            ) -> tuple[dict[str, str], dict[str, Any]]:
    """The files and the reference (name, revision, digest) a draft with ``name`` uses."""
    index = _require(home, account_id, program, name)
    number = index["current_revision"]
    files = load_revision(home, account_id, program, name, number, index=index)
    return files, {"name": name, "revision": number,
                   "digest": index["revisions"][-1]["digest"]}


# ---- writes (authorized and audited) ----------------------------------------------------
def _audit(ws: Any, principal: str, account_id: str, action: str, subject: str,
           outcome: str, code: str | None = None) -> None:
    ws.audit(principal, account_id, action, subject, outcome, code)


def _guarded(ws: Any, principal: str, account_id: str, action: str, subject: str, fn):
    ws.authorize(principal, account_id, action, subject)
    try:
        try:
            result = fn()
        except OSError:  # disk full, a locked file: audited, never a traceback
            raise _reject(503, "VARIANT_WRITE_FAILED",
                          "The variant could not be stored; retry.") from None
    except ReplyOpsError as exc:
        _audit(ws, principal, account_id, action, subject, "denied", exc.code)
        raise
    _audit(ws, principal, account_id, action, f"{subject}@{result['revision']}",
           result.get("outcome", "ok"))
    return result


def create(ws: Any, *, principal: str, account_id: str, program: str,
           body: Any) -> dict[str, Any]:
    """Create a variant from the baseline (default) or from another variant (``from``)."""
    from .registry import now

    _check_program(program)
    if not isinstance(body, dict) or set(body) - {"name", "description", "from", "files"}:
        raise _reject(400, "UNKNOWN_FIELD", "Allowed fields: name, description, from, files.")
    name = _check_name(body.get("name"))
    subject = f"{program}/{name}"

    def run() -> dict[str, Any]:
        from . import prompts

        description = _check_description(body.get("description"))
        source = body.get("from", BASELINE)
        if source == BASELINE:
            base, based_on = prompts.shipped_files(program), {"name": BASELINE}
        else:
            source = _check_name(source)
            base, ref = resolve(ws.home, account_id, program, source)
            based_on = {"name": source, "revision": ref["revision"]}
        files = _apply_files(program, base, body.get("files"))
        validate(program, files)
        with _locked(ws.home, account_id, program):
            if _load_index(ws.home, account_id, program, name) is not None:
                raise _reject(409, "VARIANT_EXISTS", "A variant (or a deleted one) already "
                                                     "has that name.")
            directory = _variant_dir(ws.home, account_id, program, name)
            digest = _store_revision(ws.home, directory, program, name, 1, files, None)
            at = now()
            index = {"schema": INDEX_SCHEMA, "account_id": account_id, "program": program,
                     "name": name, "description": description, "created_at": at,
                     "created_by": principal, "current_revision": 1, "deleted_at": None,
                     "deleted_by": None,
                     "revisions": [{"revision": 1, "digest": digest, "created_at": at,
                                    "created_by": principal, "based_on": based_on,
                                    "changed_files": _changed(program, files)}]}
            _write_index(ws.home, directory, index)
        return {**_summary(index), "outcome": "created"}

    return _guarded(ws, principal, account_id, "prompt_variant_create", subject, run)


def update(ws: Any, *, principal: str, account_id: str, program: str, name: str,
           body: Any) -> dict[str, Any]:
    """A new immutable revision from ``base_revision`` (must be the current one)."""
    from .registry import now

    _check_program(program)
    _check_name(name)
    if not isinstance(body, dict) or set(body) - {"base_revision", "description", "files"}:
        raise _reject(400, "UNKNOWN_FIELD", "Allowed fields: base_revision, description, files.")
    subject = f"{program}/{name}"

    def run() -> dict[str, Any]:
        base_revision = body.get("base_revision")
        if isinstance(base_revision, bool) or not isinstance(base_revision, int):
            raise _reject(400, "INVALID_REQUEST", "base_revision (the revision you edited) is "
                                                  "required.")
        with _locked(ws.home, account_id, program):
            index = _require(ws.home, account_id, program, name)
            if base_revision != index["current_revision"]:
                raise _reject(409, "VARIANT_STALE_REVISION",
                              f"The variant is at revision {index['current_revision']}; reload "
                              "it and apply your change again.")
            base = load_revision(ws.home, account_id, program, name, base_revision, index=index)
            files = _apply_files(program, base, body.get("files"))
            description = (_check_description(body["description"]) if "description" in body
                           else index.get("description", ""))
            if files == base and description == index.get("description", ""):
                raise _reject(400, "VARIANT_UNCHANGED", "Nothing changed.")
            validate(program, files)
            directory = _variant_dir(ws.home, account_id, program, name)
            revision = base_revision + 1
            digest = (index["revisions"][-1]["digest"] if files == base
                      else _store_revision(ws.home, directory, program, name, revision, files,
                                            index))
            if files == base:  # a description-only change keeps the prompt revision
                index["description"] = description
                _write_index(ws.home, directory, index)
                return {**_summary(index), "outcome": "described"}
            index["description"] = description
            index["current_revision"] = revision
            index["revisions"].append({"revision": revision, "digest": digest,
                                       "created_at": now(), "created_by": principal,
                                       "based_on": {"name": name, "revision": base_revision},
                                       "changed_files": _changed(program, files)})
            _write_index(ws.home, directory, index)
        return {**_summary(index), "outcome": "updated"}

    return _guarded(ws, principal, account_id, "prompt_variant_update", subject, run)


def delete(ws: Any, *, principal: str, account_id: str, program: str,
           name: str) -> dict[str, Any]:
    """Retire the variant: it leaves the lists and cannot run; its revisions are kept."""
    from .registry import now

    _check_program(program)
    _check_name(name)
    subject = f"{program}/{name}"

    def run() -> dict[str, Any]:
        with _locked(ws.home, account_id, program):
            index = _require(ws.home, account_id, program, name)
            index["deleted_at"], index["deleted_by"] = now(), principal
            _write_index(ws.home, _variant_dir(ws.home, account_id, program, name), index)
        return {**_summary(index), "outcome": "deleted"}

    return _guarded(ws, principal, account_id, "prompt_variant_delete", subject, run)
