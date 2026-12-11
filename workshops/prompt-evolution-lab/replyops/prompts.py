# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Prompt skills: every prompt a drafting program sends lives in a file, not in code.

``prompts/programs.json`` maps each program to its prompt files under ``prompts/``:

* **skills** (``<name>/SKILL.md``): Hermes skill format, YAML frontmatter plus a Markdown body.
  The body is what the model receives (a DSPy predictor's instructions, or a one-message
  template). ``metadata.replyops`` names the program and component and, for DSPy predictors,
  the description of every input and output field, so field wording is prompt text too;
* **references** (``references/*.md``): plain Markdown inputs such as the reply policy.

Code owns only the contract: field names and types, strict output parsing and checks. The
loader validates that every skill matches that contract (``check_fields``) and fails closed
with ``PROMPT_CONFIG_INVALID`` / ``PROGRAM_PROMPT_MISSING``.

:func:`program_prompt_digest` covers the exact text (line endings normalized) of every file
of a program, so any prompt edit is a new prompt version: drafts record it and new draft jobs
are created instead of reusing older ones. Files are read on each call, never cached, so an
edit takes effect in the next run.

The frontmatter parser is standard-library only (the package must load inside Hermes) and
accepts the subset these files use: ``key: value`` scalars, double-quoted JSON strings,
``[a, b]`` inline lists, ``true``/``false``, and nested mappings indented by two spaces.

A **prompt variant** (:mod:`replyops.prompt_variants`) replaces some or all of a program's
files for one draft: :func:`using` installs its file texts as a context-local override, so
every read above (skills, references, digests) sees the variant, while ``programs.json`` and
the code-owned contract stay the shipped ones.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ReplyOpsError
from .paths import LAB_ROOT
from .records import digest_json, sha256_bytes

PROMPTS_DIR = LAB_ROOT / "prompts"
CONFIG_FILE = "programs.json"
CONFIG_SCHEMA = "replyops.prompt_config/1"
SKILL_FILE = "SKILL.md"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
MAX_DESCRIPTION = 60

# {relative path under prompts/: text} of the variant in use, or None for the shipped files
_OVERRIDE: ContextVar[Mapping[str, str] | None] = ContextVar("replyops_prompt_override",
                                                             default=None)


@contextmanager
def using(files: Mapping[str, str] | None) -> Iterator[None]:
    """Read ``files`` (relative path -> text) instead of the shipped files, in this context."""
    token = _OVERRIDE.set(dict(files) if files is not None else None)
    try:
        yield
    finally:
        _OVERRIDE.reset(token)


def _invalid(message: str) -> ReplyOpsError:
    return ReplyOpsError("PROMPT_CONFIG_INVALID", message)


# ---- frontmatter --------------------------------------------------------------------------
def _scalar(value: str) -> Any:
    if value.startswith('"'):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            raise _invalid("A quoted frontmatter value is not a valid string.") from None
        if not isinstance(parsed, str):
            raise _invalid("A quoted frontmatter value is not a string.")
        return parsed
    if value.startswith("["):
        if not value.endswith("]"):
            raise _invalid("An inline list must end with ']'.")
        inner = value[1:-1].strip()
        return [_scalar(item.strip()) for item in inner.split(",")] if inner else []
    if value in ("true", "false"):
        return value == "true"
    return value


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """``(frontmatter, body)`` of a SKILL.md (Hermes layout: ``---`` at byte 0)."""
    if not text.startswith("---\n"):
        raise _invalid("A skill file must start with '---' frontmatter.")
    end = text.find("\n---\n", 3)
    if end < 0:
        raise _invalid("The skill frontmatter is not closed with '---'.")
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw in text[4:end].split("\n"):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent % 2:
            raise _invalid("Frontmatter is indented by two spaces per level.")
        key, sep, value = raw.strip().partition(":")
        if not sep or not KEY_RE.match(key):
            raise _invalid("A frontmatter line is not 'key: value'.")
        while stack[-1][0] >= indent:
            stack.pop()
        parent = stack[-1][1]
        if key in parent:
            raise _invalid(f"Duplicate frontmatter key {key!r}.")
        value = value.strip()
        if value:
            parent[key] = _scalar(value)
        else:
            parent[key] = {}
            stack.append((indent, parent[key]))
    return root, text[end + 5:]


# ---- files ----------------------------------------------------------------------------------
def _read(relative: str) -> str:
    override = _OVERRIDE.get()
    if override is not None and relative != CONFIG_FILE and relative in override:
        return override[relative].lstrip("\ufeff").replace("\r\n", "\n")
    path = (PROMPTS_DIR / relative).resolve()
    if PROMPTS_DIR.resolve() not in path.parents:
        raise _invalid("A prompt path leaves the prompts folder.")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        raise ReplyOpsError("PROGRAM_PROMPT_MISSING",
                            f"The prompt file prompts/{relative} is missing.") from None
    return raw.lstrip("\ufeff").replace("\r\n", "\n")


def load_config() -> dict[str, Any]:
    try:
        config = json.loads(_read(CONFIG_FILE))
    except json.JSONDecodeError:
        raise _invalid("prompts/programs.json is not valid JSON.") from None
    if not isinstance(config, dict) or config.get("schema") != CONFIG_SCHEMA or not isinstance(
            config.get("programs"), dict):
        raise _invalid(f"prompts/programs.json must have schema {CONFIG_SCHEMA} and programs.")
    return config


def _program(name: str) -> dict[str, Any]:
    entry = load_config()["programs"].get(name)
    if not isinstance(entry, dict) or not isinstance(entry.get("skills"), dict):
        raise _invalid(f"prompts/programs.json has no program {name!r}.")
    return entry


@dataclass(frozen=True)
class PromptSkill:
    name: str
    file: str  # workshop-relative, e.g. "prompts/replyops-write-reply/SKILL.md"
    version: str
    meta: dict[str, Any]  # metadata.replyops
    body: str  # what the model receives (trimmed)
    sha256: str  # of the whole file (normalized line endings)
    frontmatter: dict[str, Any] = field(repr=False, default_factory=dict)


def skill(program: str, component: str) -> PromptSkill:
    """The SKILL.md of one program component, validated against its frontmatter rules."""
    entry = _program(program)
    relative = entry["skills"].get(component)
    if not isinstance(relative, str):
        raise _invalid(f"Program {program!r} has no skill for {component!r}.")
    text = _read(relative)
    front, body = parse_frontmatter(text)
    name, version = front.get("name"), front.get("version")
    description = front.get("description")
    if not isinstance(name, str) or not NAME_RE.match(name) or Path(relative).parent.name != name:
        raise _invalid(f"prompts/{relative}: name must match its folder.")
    if not isinstance(version, str) or not SEMVER_RE.match(version):
        raise _invalid(f"prompts/{relative}: version must be semver.")
    if (not isinstance(description, str) or len(description) > MAX_DESCRIPTION
            or not description.endswith(".")):
        raise _invalid(f"prompts/{relative}: description must be one sentence of at most "
                       f"{MAX_DESCRIPTION} characters ending with a period.")
    meta = (front.get("metadata") or {}).get("replyops")
    if not isinstance(meta, dict) or meta.get("program") != entry.get("program_id") or (
            meta.get("component") != component):
        raise _invalid(f"prompts/{relative}: metadata.replyops must name program "
                       f"{entry.get('program_id')!r} and component {component!r}.")
    body = body.strip()
    if not body:
        raise _invalid(f"prompts/{relative}: the skill body is empty.")
    return PromptSkill(name=name, file=f"prompts/{relative}", version=version, meta=meta,
                       body=body, sha256=sha256_bytes(text.encode("utf-8")), frontmatter=front)


def reference(program: str, name: str) -> str:
    """A plain Markdown reference input of a program (trimmed)."""
    relative = _program(program).get("references", {}).get(name)
    if not isinstance(relative, str):
        raise _invalid(f"Program {program!r} has no reference {name!r}.")
    text = _read(relative).strip()
    if not text:
        raise _invalid(f"prompts/{relative} is empty.")
    return text


def check_fields(found: PromptSkill, inputs: tuple[str, ...], outputs: tuple[str, ...]) -> dict:
    """Field descriptions from a predictor skill, which must name exactly the code's fields."""
    described = {}
    for kind, expected in (("inputs", inputs), ("outputs", outputs)):
        fields = found.meta.get(kind)
        if not isinstance(fields, dict) or list(fields) != list(expected) or not all(
                isinstance(v, str) for v in fields.values()):
            raise _invalid(f"{found.file}: metadata.replyops.{kind} must list exactly "
                           f"{', '.join(expected)} with string descriptions.")
        described.update(fields)
    return described


def program_files(program: str) -> list[str]:
    return [f"prompts/{p}" for p in program_relatives(program)]


def program_relatives(program: str) -> list[str]:
    """The program's prompt files, relative to ``prompts/`` (skills first, then references)."""
    entry = _program(program)
    return [*entry["skills"].values(), *entry.get("references", {}).values()]


def shipped_files(program: str) -> dict[str, str]:
    """The shipped text of every prompt file of ``program`` (any override ignored)."""
    with using(None):
        return {relative: _read(relative) for relative in program_relatives(program)}


def program_prompt_digest(program: str) -> str:
    """Digest of every prompt file of ``program`` (paths plus normalized bytes)."""
    entry = _program(program)
    files = {f"prompts/{p}": sha256_bytes(_read(p).encode("utf-8"))
             for p in [*entry["skills"].values(), *entry.get("references", {}).values()]}
    return digest_json({"program": entry.get("program_id"), "files": files})


def program_summary(program: str) -> dict[str, Any]:
    """The prompt files ``program`` sends, for clients that show what a run will use."""
    entry = _program(program)
    skills = []
    for component in entry["skills"]:
        found = skill(program, component)
        skills.append({"component": component, "name": found.name, "version": found.version,
                       "description": found.frontmatter.get("description"), "file": found.file,
                       "sha256": found.sha256, "body": found.body})
    references = [{"name": name, "file": f"prompts/{relative}",
                   "sha256": sha256_bytes(_read(relative).encode("utf-8")),
                   "body": reference(program, name)}
                  for name, relative in entry.get("references", {}).items()]
    return {"program_id": entry.get("program_id"), "prompt_digest": program_prompt_digest(program),
            "config": f"prompts/{CONFIG_FILE}", "skills": skills, "references": references}
