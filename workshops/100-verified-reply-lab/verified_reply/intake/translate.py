"""Plain-language rule translators (research R10, FR-035, FR-040, FR-055).

A translator only proposes: its output is always checked by ``analysis.check`` and approved by
the owner. The offline default is the scripted translator, which answers fixed fixture prompts
and asks a question for anything else instead of guessing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

WORKSHOP = Path(__file__).resolve().parents[2]
SCRIPT_PATH = WORKSHOP / "fixtures" / "translator" / "scripted.json"
SCRIPTED = "scripted-translator"
REPHRASE = ("I can only translate the workshop's scripted requests. Please rephrase using one of "
            "them, or write the rule as intake-rule/1 JSON and run `vrl intake check`.")


class TranslatorUnavailable(RuntimeError):
    """The requested translator is not configured; owners can still write rule JSON (FR-055)."""


class Translator(Protocol):
    name: str

    def propose(self, owner: str, text: str) -> dict: ...


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip().casefold()


def _entries(raw: Any) -> list[dict]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("prompts", "entries", "scripts", "items"):
            if isinstance(raw.get(key), list):
                return raw[key]
    raise ValueError("translator script must be a list or have a 'prompts' list")


class ScriptedTranslator:
    """Exact-match (whitespace and case normalized) prompts from a committed fixture."""

    name = SCRIPTED

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else SCRIPT_PATH
        if not self.path.is_file():
            raise TranslatorUnavailable(
                f"scripted translator fixture not found: {self.path.name}; restore "
                "fixtures/translator/scripted.json or write the rule JSON directly")
        self.entries = _entries(json.loads(self.path.read_text(encoding="utf-8")))

    def _find(self, owner: str, text: str) -> dict | None:
        wanted = _normalize(text)
        fallback = None
        for entry in self.entries:
            prompt = entry.get("text", entry.get("prompt"))
            if prompt is None or _normalize(prompt) != wanted:
                continue
            if entry.get("owner") in (None, owner):
                if entry.get("owner") == owner:
                    return entry
                fallback = fallback or entry
        return fallback

    def propose(self, owner: str, text: str) -> dict:
        entry = self._find(owner, text)
        if entry is None:
            return {"owner": owner, "text": text, "rules": [], "questions": [REPHRASE],
                    "proposed_by": SCRIPTED, "scripted": True, "matched": False}
        response = entry.get("response", entry)
        questions = [str(q) for q in response.get("questions") or []]
        rules = [] if questions else [_stamp(r, text) for r in response.get("rules") or []]
        if not rules and not questions:
            questions = [REPHRASE]
        return {"owner": owner, "text": text, "rules": rules, "questions": questions,
                "interpretations": [str(i) for i in response.get("interpretations") or []],
                "proposed_by": SCRIPTED, "scripted": True, "matched": True,
                "script_id": entry.get("id")}


def _stamp(rule: dict, text: str) -> dict:
    out = dict(rule)
    out["proposed_by"] = SCRIPTED
    out.setdefault("source_text", text)
    return out


class ModelTranslator:
    """Opt-in hook for a model-backed translator (Hermes tool or local endpoint); not configured.

    A configured adapter must emit the same ``{"rules", "questions", "proposed_by"}`` shape with
    ``proposed_by = "model:<name>"``; its output is checked exactly like the scripted one.
    """

    def __init__(self, name: str):
        self.name = f"model:{name}"

    def propose(self, owner: str, text: str) -> dict:
        raise TranslatorUnavailable(
            f"translator {self.name!r} is not configured in this workshop; use "
            "--translator scripted, or write intake-rule/1 JSON and run `vrl intake check`")


def get_translator(name: str = "scripted") -> Translator:
    if name in ("scripted", SCRIPTED):
        return ScriptedTranslator()
    return ModelTranslator(name.removeprefix("model:"))
