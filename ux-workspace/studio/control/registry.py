"""Curated Studio exercise registry and the release inventory that supplies starter revisions.

``registry.json`` (next to this file) lists the only exercises the Studio can start. Its
``starter_revision`` values are ``null`` on purpose: the revision is a property of a prepared
release, so it is read from the **release inventory** written during online preparation
(``ux-workspace/studio/scripts/prepare.py``). Without a valid inventory an exercise has no
revision and is not launchable; nothing is guessed.

Release inventory (JSON, path from ``STUDIO_RELEASE_INVENTORY`` or
``ux-workspace/studio/release/inventory.json``)::

    {"schema": 1, "release_id": "rel-...",
     "exercises": {"priya-review": {"starter_revision": "sha256:<64 hex>"}}}

Starter revision (contract §1): ``"sha256:" + sha256(manifest)`` where the manifest has one line
per regular file under the exercise's ``starter_inputs`` (files or folders relative to the
Workshop 2 root; ``__pycache__`` and ``*.pyc`` skipped), formatted ``"<sha256-hex>  <path>\\n"``
with forward-slash relative paths, sorted by path. Bytes are hashed as stored, so the value is
computed by ``prepare.py`` on the packaged copy that ships in the release.

Run modes (slice C, contracts §18): each exercise lists the ``modes`` it may run in
(``rehearsal`` = deterministic fake controller, ``live`` = real Hermes through the broker).
A registry entry without ``modes`` is rehearsal-only, as in slices A and B.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

CONTROL_DIR = Path(__file__).resolve().parent
REGISTRY_PATH = CONTROL_DIR / "registry.json"
DEFAULT_INVENTORY_PATH = CONTROL_DIR.parent / "release" / "inventory.json"
INVENTORY_ENV = "STUDIO_RELEASE_INVENTORY"

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RELEASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REVISION_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
KINDS = ("live-demo", "starter")
MODES = ("rehearsal", "live")
MAX_INVENTORY_BYTES = 256 * 1024


@dataclass(frozen=True)
class Exercise:
    exercise_id: str
    workshop_id: str
    title: str
    summary: str
    kind: str
    persona_id: str
    fixture_id: str
    profile: str
    task: str
    runnable: bool
    starter_revision: str | None
    capabilities: tuple[str, ...]
    starter_inputs: tuple[str, ...]
    modes: tuple[str, ...] = ("rehearsal",)


@dataclass
class Registry:
    exercises: dict[str, Exercise] = field(default_factory=dict)
    release_id: str | None = None
    inventory_error: str | None = None


def default_inventory_path(env: dict[str, str] | None = None) -> Path:
    env = dict(os.environ) if env is None else env
    value = env.get(INVENTORY_ENV)
    return Path(value).expanduser() if value else DEFAULT_INVENTORY_PATH


def _safe_relative(value: object) -> bool:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        return False
    return not value.startswith("/") and all(p not in ("", ".", "..") for p in value.split("/"))


def _parse_exercise(item: dict[str, Any]) -> Exercise:
    for key in ("exercise_id", "workshop_id", "persona_id", "fixture_id", "profile"):
        if not isinstance(item.get(key), str) or not SLUG_RE.match(item[key]):
            raise ValueError(f"registry: '{key}' must be a slug")
    if item.get("kind") not in KINDS:
        raise ValueError("registry: 'kind' must be live-demo or starter")
    if not isinstance(item.get("runnable"), bool):
        raise TypeError("registry: 'runnable' must be a boolean")
    if item.get("starter_revision") is not None:
        raise ValueError("registry: starter_revision comes from the release inventory")
    modes = item.get("modes", ["rehearsal"])
    if not isinstance(modes, list) or not modes or len(set(modes)) != len(modes) \
            or not all(m in MODES for m in modes):
        raise ValueError("registry: 'modes' must list rehearsal and/or live")
    inputs = item.get("starter_inputs", [])
    if not isinstance(inputs, list) or not all(_safe_relative(p) for p in inputs):
        raise ValueError("registry: 'starter_inputs' must be safe relative paths")
    return Exercise(
        exercise_id=item["exercise_id"], workshop_id=item["workshop_id"],
        title=str(item["title"]), summary=str(item.get("summary", "")), kind=item["kind"],
        persona_id=item["persona_id"], fixture_id=item["fixture_id"], profile=item["profile"],
        task=str(item["task"]), runnable=item["runnable"], starter_revision=None,
        capabilities=tuple(item.get("capabilities", [])), starter_inputs=tuple(inputs),
        modes=tuple(modes),
    )


def load_inventory(path: Path) -> dict[str, Any]:
    """Return the validated inventory; raises FileNotFoundError or ValueError."""
    if path.stat().st_size > MAX_INVENTORY_BYTES:
        raise ValueError("inventory too large")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("inventory schema must be 1")
    if not isinstance(data.get("release_id"), str) or not RELEASE_ID_RE.match(data["release_id"]):
        raise ValueError("inventory release_id is invalid")
    exercises = data.get("exercises")
    if not isinstance(exercises, dict):
        raise TypeError("inventory exercises must be an object")
    for entry in exercises.values():
        if not isinstance(entry, dict) or not REVISION_RE.match(
                str(entry.get("starter_revision", ""))):
            raise ValueError("inventory starter_revision is invalid")
    return data


def load_registry(registry_path: Path = REGISTRY_PATH,
                  inventory_path: Path | None = DEFAULT_INVENTORY_PATH) -> Registry:
    """Load the curated registry and fill revisions from the release inventory.

    ``inventory_path=None`` loads the registry alone (used to compute a revision during
    preparation). A missing or invalid inventory is reported in ``inventory_error``.
    """
    raw = json.loads(registry_path.read_text(encoding="utf-8"))
    if raw.get("schema") != 1 or not isinstance(raw.get("exercises"), list):
        raise ValueError("registry: schema 1 with an 'exercises' list is required")
    reg = Registry()
    for item in raw["exercises"]:
        ex = _parse_exercise(item)
        if ex.exercise_id in reg.exercises:
            raise ValueError(f"registry: duplicate exercise {ex.exercise_id}")
        reg.exercises[ex.exercise_id] = ex
    if inventory_path is None:
        return reg
    try:
        inventory = load_inventory(inventory_path)
    except FileNotFoundError:
        reg.inventory_error = "release_inventory_missing"
        return reg
    except (ValueError, TypeError, OSError, UnicodeDecodeError):
        reg.inventory_error = "release_inventory_invalid"
        return reg
    reg.release_id = inventory["release_id"]
    for ex_id, entry in inventory["exercises"].items():
        if ex_id in reg.exercises:
            reg.exercises[ex_id] = replace(reg.exercises[ex_id],
                                           starter_revision=entry["starter_revision"])
    return reg


def _starter_files(workshop_root: Path, exercise: Exercise) -> list[tuple[str, Path]]:
    root = workshop_root.resolve()
    files: dict[str, Path] = {}
    for rel in exercise.starter_inputs:
        target = (root / rel).resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"starter input escapes the workshop root: {rel}")
        if target.is_file():
            candidates = [target]
        elif target.is_dir():
            candidates = [p for p in target.rglob("*") if p.is_file()
                          and "__pycache__" not in p.parts and p.suffix != ".pyc"]
        else:
            raise FileNotFoundError(f"starter input missing: {rel}")
        for path in candidates:
            files[path.relative_to(root).as_posix()] = path
    return sorted(files.items())


def starter_manifest(workshop_root: Path, exercise: Exercise) -> str:
    return "".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {rel}\n"
        for rel, path in _starter_files(workshop_root, exercise)
    )


def compute_starter_revision(workshop_root: Path, exercise: Exercise) -> str:
    """Deterministic revision of the exercise's packaged starter inputs (contract §1)."""
    manifest = starter_manifest(workshop_root, exercise)
    return "sha256:" + hashlib.sha256(manifest.encode("utf-8")).hexdigest()
