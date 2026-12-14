"""Organization table: maps a sender domain to an organization kind, never from display names."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .facts import ORG_KINDS, WORKSHOP

DEFAULT_PATH = WORKSHOP / "policies" / "intake" / "organizations.json"
SCHEMA = "intake-organizations/1"
_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


class OrgsError(ValueError):
    """The organization table is invalid."""


def normalize_domain(domain: str | None) -> str | None:
    """Lower-cased ASCII domain without a trailing dot, or None if it can never be trusted.

    Non-ASCII and IDNA (``xn--``) labels are refused outright, so visually confusable
    lookalikes can never match an entry.
    """
    value = (domain or "").strip().lower()
    if value.endswith("."):
        value = value[:-1]
    if not value or not value.isascii():
        return None
    labels = value.split(".")
    if len(labels) < 2:
        return None
    for label in labels:
        if not _LABEL.match(label) or label.startswith("xn--"):
            return None
    return value


@dataclass(frozen=True)
class OrgEntry:
    domain: str
    kind: str
    name: str
    include_subdomains: bool


class Orgs:
    def __init__(self, entries: list[OrgEntry], attribution: str = "") -> None:
        self.entries = {entry.domain: entry for entry in entries}
        self.attribution = attribution

    def entry(self, domain: str | None) -> OrgEntry | None:
        value = normalize_domain(domain)
        if value is None:
            return None
        exact = self.entries.get(value)
        if exact is not None:
            return exact
        labels = value.split(".")
        for start in range(1, len(labels) - 1):
            parent = self.entries.get(".".join(labels[start:]))
            if parent is not None and parent.include_subdomains:
                return parent
        return None

    def kind(self, domain: str | None) -> str:
        found = self.entry(domain)
        return found.kind if found else "external-unknown"


def parse_orgs(raw: dict) -> Orgs:
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise OrgsError(f"organization table must have schema {SCHEMA}.")
    entries = []
    for item in raw.get("organizations", []):
        domain = normalize_domain(item.get("domain"))
        if domain is None or domain != item.get("domain"):
            raise OrgsError(f"organization domain {item.get('domain')!r} is not normalized ASCII.")
        kind = item.get("kind")
        if kind not in ORG_KINDS or kind == "external-unknown":
            raise OrgsError(f"organization {domain} has invalid kind {kind!r}.")
        entries.append(OrgEntry(domain, kind, str(item.get("name", "")),
                                bool(item.get("include_subdomains", False))))
    if len({entry.domain for entry in entries}) != len(entries):
        raise OrgsError("organization domains must be unique.")
    return Orgs(entries, str(raw.get("attribution", "")))


@lru_cache(maxsize=4)
def _load_cached(path: str) -> Orgs:
    return parse_orgs(json.loads(Path(path).read_text(encoding="utf-8")))


def load_orgs(path: str | Path | None = None) -> Orgs:
    return _load_cached(str(Path(path) if path else DEFAULT_PATH))
