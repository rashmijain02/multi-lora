"""Restricted renderer: turns a verified plan into text using only approved templates.

The renderer never interpolates email text, except a sanitized customer name in the
greeting. Every other value comes from a declared slot over a known host fact.
"""

from __future__ import annotations

import json
import re
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import Case, ReplyPlan, check_keys, digest, require_id

RENDERER_VERSION = "restricted-renderer/1"
TEMPLATES_SCHEMA = "reply-templates/1"
NAME_SLOT = "customer_name"
NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z .'-]{0,39}$")
FALLBACK_NAME = "there"
SLOT_FORMATS = frozenset({"usd_minor"})


class RenderError(ValueError):
    """Templates are invalid, or a plan cannot be rendered from trusted facts."""


@dataclass(frozen=True)
class Templates:
    id: str
    version: int
    persona: str
    digest: str
    greeting: str
    closing: str
    order: tuple[str, ...]
    clauses: dict[str, str]
    questions: dict[str, str]
    slots: dict[str, dict[str, Any]]


def _placeholders(text: Any, where: str) -> list[str]:
    if not isinstance(text, str) or not text.strip():
        raise RenderError(f"{where} must be a non-empty string.")
    names: list[str] = []
    try:
        parsed = list(string.Formatter().parse(text))
    except ValueError as exc:
        raise RenderError(f"{where} is not a valid template: {exc}") from exc
    for _literal, field_name, format_spec, conversion in parsed:
        if field_name is None:
            continue
        if format_spec or conversion or not field_name.isidentifier():
            raise RenderError(f"{where} may only use plain {{slot}} placeholders.")
        names.append(field_name)
    return names


def _string_map(raw: Any, where: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise RenderError(f"{where} must be an object.")
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise RenderError(f"{where} must map strings to strings.")
    return dict(raw)


def _parse_slots(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        raise RenderError("Templates.slots must be an object.")
    slots: dict[str, dict[str, Any]] = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not name.isidentifier() or name == NAME_SLOT:
            raise RenderError(f"Slot name {name!r} is invalid or reserved.")
        if not isinstance(spec, dict) or "fact" not in spec:
            raise RenderError(f"Slot {name!r} must be an object with a fact.")
        kinds = [k for k in ("format", "map") if k in spec]
        if len(kinds) != 1 or set(spec) != {"fact", kinds[0]}:
            raise RenderError(f"Slot {name!r} needs a fact and exactly one of format or map.")
        try:
            require_id(spec["fact"], f"slot {name} fact")
        except ValueError as exc:
            raise RenderError(str(exc)) from exc
        if kinds[0] == "format" and spec["format"] not in SLOT_FORMATS:
            raise RenderError(f"Slot {name!r} has unsupported format {spec['format']!r}.")
        if kinds[0] == "map":
            if not _string_map(spec["map"], f"Slot {name!r} map"):
                raise RenderError(f"Slot {name!r} map must not be empty.")
        slots[name] = dict(spec)
    return slots


def parse_templates(raw: Any) -> Templates:
    try:
        check_keys(raw, {"schema", "id", "version", "persona", "greeting", "closing", "order",
                         "clauses", "questions", "slots"}, set(), "Templates")
        if raw["schema"] != TEMPLATES_SCHEMA:
            raise RenderError(f"Templates.schema must be {TEMPLATES_SCHEMA!r}.")
        template_id = require_id(raw["id"], "templates id")
        persona = require_id(raw["persona"], "templates persona")
    except RenderError:
        raise
    except ValueError as exc:
        raise RenderError(str(exc)) from exc
    version = raw["version"]
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise RenderError("Templates.version must be a positive integer.")

    slots = _parse_slots(raw["slots"])
    if any(name != NAME_SLOT for name in _placeholders(raw["greeting"], "greeting")):
        raise RenderError(f"greeting may only use {{{NAME_SLOT}}}.")
    if _placeholders(raw["closing"], "closing"):
        raise RenderError("closing must not contain placeholders.")

    clauses = _string_map(raw["clauses"], "Templates.clauses")
    for claim, text in clauses.items():
        for name in _placeholders(text, f"clause {claim!r}"):
            if name not in slots:
                raise RenderError(f"clause {claim!r} uses undeclared slot {name!r}.")

    order = raw["order"]
    if not isinstance(order, list) or not all(isinstance(item, str) for item in order):
        raise RenderError("Templates.order must be a list of claim IDs.")
    if len(set(order)) != len(order) or set(order) != set(clauses):
        raise RenderError("Templates.order must list every clause exactly once.")

    questions = _string_map(raw["questions"], "Templates.questions")
    for fact, text in questions.items():
        if _placeholders(text, f"question {fact!r}"):
            raise RenderError(f"question {fact!r} must not contain placeholders.")

    return Templates(
        id=template_id,
        version=version,
        persona=persona,
        digest=digest(raw),
        greeting=raw["greeting"],
        closing=raw["closing"],
        order=tuple(order),
        clauses=clauses,
        questions=questions,
        slots=slots,
    )


def load_templates(path: Path) -> Templates:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RenderError(f"Cannot read templates: {exc}") from exc
    return parse_templates(raw)


def sanitize_name(name: str) -> str:
    candidate = name.strip() if isinstance(name, str) else ""
    return candidate if NAME_PATTERN.fullmatch(candidate) else FALLBACK_NAME


def _format_usd_minor(value: Any, case: Case, slot: str) -> str:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RenderError(f"Slot {slot!r} needs a non-negative integer amount.")
    if "currency" in case.facts and case.facts["currency"] != "USD":
        raise RenderError(f"Slot {slot!r} formats USD but the case currency is not USD.")
    return f"${value // 100:,}.{value % 100:02d}"


def _slot_value(templates: Templates, slot: str, case: Case) -> str:
    spec = templates.slots[slot]
    value = case.facts.get(spec["fact"])
    if value is None:
        raise RenderError(f"Slot {slot!r} needs unknown fact {spec['fact']!r}.")
    if "format" in spec:
        return _format_usd_minor(value, case, slot)
    if not isinstance(value, str) or value not in spec["map"]:
        raise RenderError(f"Slot {slot!r} has no approved text for this fact value.")
    return spec["map"][value]


def render(templates: Templates, plan: ReplyPlan, case: Case) -> str:
    if templates.persona != case.persona:
        raise RenderError("Templates belong to a different persona.")
    if plan.case_id != case.id:
        raise RenderError("Plan and case do not match.")
    missing = [claim for claim in plan.claims if claim not in templates.clauses]
    if missing:
        raise RenderError(f"No approved clause for claim(s): {', '.join(missing)}.")
    unknown_questions = [q for q in plan.questions if q not in templates.questions]
    if unknown_questions:
        raise RenderError(f"No approved question for fact(s): {', '.join(unknown_questions)}.")

    sentences = []
    for claim in templates.order:
        if claim not in plan.claims:
            continue
        text = templates.clauses[claim]
        names = {name for _, name, _, _ in string.Formatter().parse(text) if name}
        sentences.append(text.format(**{name: _slot_value(templates, name, case)
                                        for name in names}))

    parts = [templates.greeting.format(**{NAME_SLOT: sanitize_name(case.sender_name)})]
    if sentences:
        parts.append(" ".join(sentences))
    if plan.questions:
        parts.append("\n".join(f"{index}. {templates.questions[fact]}"
                               for index, fact in enumerate(plan.questions, start=1)))
    parts.append(templates.closing)
    return "\n\n".join(parts)
