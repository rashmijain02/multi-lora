"""Scope-consistent entity registry: numbering, originals, detectors, and name/e-mail links."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from ._text import fold
from .detect import Span, person_key

# Mailbox words that make a first.last-looking address a role account, not a person.
ROLE_WORDS = frozenset("""
info office team support service services contact admin sales hr legal compliance finance
accounts billing invoice invoices helpdesk desk mail noreply reply news press marketing it
security operations ops jobs careers hello booking orders purchasing procurement payroll
""".split())


@dataclass
class Entity:
    key: str
    type: str
    index: int
    lang: str | None = None
    first: str = ""
    last: str = ""
    domain: str = ""
    link: str | None = None
    originals: Counter = field(default_factory=Counter)
    detectors: set[str] = field(default_factory=set)
    attrs: dict[str, Any] = field(default_factory=dict)

    @property
    def placeholder(self) -> str:
        return "{" + f"{self.type}_{self.index}" + "}"

    @property
    def occurrences(self) -> int:
        return sum(self.originals.values())


class EntityMap:
    """All entities of one scope (for example one conversation).

    The same key always maps to the same entity, so it gets the same placeholder index and the
    same fake value wherever it appears. Indices are numbered per type in order of first
    appearance. ``name_parts`` maps folded first/last names of people seen in the scope to their
    key (first person registered wins), which lets detectors link a bare first name to a person.
    """

    def __init__(self, scope_key: str = "", *, min_part: int = 3) -> None:
        self.scope_key = scope_key
        self.min_part = min_part
        self.entities: dict[str, Entity] = {}
        self.name_parts: dict[str, str] = {}
        self.loc_parts: dict[str, str] = {}
        self.domain_orgs: dict[str, str] = {}
        self.people: dict[str, tuple[str, str]] = {}
        self.stats: Counter = Counter()
        self._counters: Counter = Counter()

    def note_participant(self, key: str, first: str, last: str) -> None:
        if key not in self.people:
            self.people[key] = (first, last)
        for part in (first, last):
            for word in fold(part).replace(",", " ").split():
                if len(word) >= self.min_part:
                    self.name_parts.setdefault(word, key)

    def register(self, span: Span, lang: str | None = None) -> Entity:
        entity = self.entities.get(span.key)
        if entity is None:
            self._counters[span.type] += 1
            entity = Entity(span.key, span.type, self._counters[span.type], lang)
            self.entities[span.key] = entity
        if span.type == "PERSON":
            first, last = span.attr("first"), span.attr("last")
            if first and not entity.first:
                entity.first, entity.last = first, last or ""
            elif not entity.first and span.key in self.people:
                entity.first, entity.last = self.people[span.key]
            if entity.first or entity.last:
                self.note_participant(span.key, entity.first, entity.last)
        domain = span.attr("domain")
        if domain and span.attr("org"):
            self.domain_orgs.setdefault(domain, span.attr("org"))
        if span.type == "ADDRESS" and span.form == "postcode_city":
            for word in fold(span.text).split()[1:]:
                if len(word) >= 4 and word.isalpha():
                    self.loc_parts.setdefault(word, "LOCATION:" + word)
        if domain and not entity.domain:
            entity.domain = domain
        owner = span.attr("owner")
        if owner and not entity.link:
            entity.link = owner
        if span.type == "EMAIL" and not entity.link:
            pieces = re.split(r"[._-]", span.text.split("@", 1)[0])
            if (len(pieces) == 2 and all(len(p) >= self.min_part and p.isalpha() for p in pieces)
                    and not {p.lower() for p in pieces} & ROLE_WORDS):
                # first.last@: the address names its owner (linked so the fake address matches
                # the fake name, and the bare first name is recognized in the scope).
                first, last = (p.capitalize() for p in pieces)
                entity.link = person_key(first, last)
                self.note_participant(entity.link, first, last)
        for name, value in span.attrs:
            if name not in ("first", "last", "domain", "owner", "org"):
                entity.attrs.setdefault(name, value)
        entity.originals[span.text] += 1
        entity.detectors.add(span.detector)
        return entity

    def get(self, key: str) -> Entity | None:
        return self.entities.get(key)

    def counts_by_type(self) -> dict[str, int]:
        return dict(sorted(Counter(e.type for e in self.entities.values()).items()))

    def table(self, *, include_originals: bool = False, fakes: dict[str, str] | None = None
              ) -> list[dict]:
        """Entity table. Originals are included only on request (local review surfaces)."""
        rows = []
        for e in self.entities.values():
            row = {"type": e.type, "placeholder": e.placeholder, "occurrences": e.occurrences,
                   "detectors": sorted(e.detectors)}
            if fakes is not None:
                row["fake"] = fakes.get(e.key)
            if include_originals:
                row["originals"] = sorted(e.originals)
            rows.append(row)
        return rows
