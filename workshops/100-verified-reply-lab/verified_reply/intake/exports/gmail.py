"""Gmail filter export and import (``mailFilters.xml``, Atom with ``apps:property``).

Gmail filters cannot test domains exactly, authentication results, or list headers; see the
package docstring for how those are approximated or omitted. ``from`` lists addresses joined
with ``OR``; ``subject`` and ``hasTheWord`` hold ``OR`` term lists; ``doesNotHaveTheWord``
holds the exclusions; ``label`` names the AI-Eligible label and ``shouldArchive`` moves the
message out of the Inbox.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence

from . import AI_ELIGIBLE, Clause, WordTest

ATOM = "http://www.w3.org/2005/Atom"
APPS = "http://schemas.google.com/apps/2006"
TAG = "tag:verified-reply-lab,2026:filter:"
_DOCTYPE = re.compile(r"<!DOCTYPE|<!ENTITY", re.IGNORECASE)


def _quote(term: str) -> str:
    term = term.replace('"', "")
    return f'"{term}"' if re.search(r"\s|[()]", term) else term


def _or(terms: Sequence[str]) -> str:
    return " OR ".join(_quote(t) for t in terms)


def render(clauses: Sequence[Clause], *, owner: str, version: int) -> str:
    ET.register_namespace("", ATOM)
    ET.register_namespace("apps", APPS)
    feed = ET.Element(f"{{{ATOM}}}feed")
    ET.SubElement(feed, f"{{{ATOM}}}title").text = (
        f"Mail Filters (verified-reply-lab {owner} rules v{version})")
    for index, clause in enumerate(clauses, start=1):
        if not clause.senders and clause.anchored:
            continue
        entry = ET.SubElement(feed, f"{{{ATOM}}}entry")
        ET.SubElement(entry, f"{{{ATOM}}}category", term="filter")
        ET.SubElement(entry, f"{{{ATOM}}}title").text = "Mail Filter"
        ET.SubElement(entry, f"{{{ATOM}}}id").text = (
            f"{TAG}{clause.rule_id}:{clause.route}:{index}")
        ET.SubElement(entry, f"{{{ATOM}}}content")
        properties: list[tuple[str, str]] = []
        if clause.senders:
            properties.append(("from", _or(clause.senders)))
        subject = [w for w in clause.words if w.scope == "subject"]
        if subject:
            properties.append(("subject", " ".join(f"({_or(w.terms)})" for w in subject)))
        text = [w for w in clause.words if w.scope != "subject"]
        if text:
            properties.append(("hasTheWord", " ".join(f"({_or(w.terms)})" for w in text)))
        excluded = sorted({t for w in clause.exclude_words for t in w.terms})
        if excluded:
            properties.append(("doesNotHaveTheWord", _or(excluded)))
        properties.append(("label", clause.folder))
        if clause.folder == AI_ELIGIBLE:
            properties.append(("shouldArchive", "true"))
        for name, value in properties:
            ET.SubElement(entry, f"{{{APPS}}}property", name=name, value=value)
    ET.indent(feed)
    return "<?xml version='1.0' encoding='UTF-8'?>\n" + ET.tostring(feed, encoding="unicode") + "\n"


def _split_or(value: str) -> list[str]:
    value = value.strip()
    if value.startswith("(") and value.endswith(")"):
        value = value[1:-1]
    terms = re.findall(r'"([^"]*)"|(\S+)', value)
    return [a or b for a, b in terms if (a or b) and (a or b).upper() != "OR"]


def _groups(value: str) -> list[list[str]]:
    groups = re.findall(r"\(([^()]*)\)", value)
    return [_split_or(g) for g in groups] if groups else [_split_or(value)]


def parse(text: str) -> list[Clause]:
    if _DOCTYPE.search(text):
        raise ValueError("Gmail filter files must not contain DOCTYPE or ENTITY declarations.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Not a Gmail mailFilters.xml file: {exc}") from None
    if root.tag != f"{{{ATOM}}}feed":
        raise ValueError("Not a Gmail mailFilters.xml file: the root must be an Atom feed.")
    clauses: list[Clause] = []
    for index, entry in enumerate(root.findall(f"{{{ATOM}}}entry"), start=1):
        props: dict[str, str] = {}
        for prop in entry.findall(f"{{{APPS}}}property"):
            props[prop.get("name", "")] = prop.get("value", "")
        ident = (entry.findtext(f"{{{ATOM}}}id") or "").strip()
        rule_id, route = f"import-gmail-{index}", "summary"
        if ident.startswith(TAG):
            parts = ident[len(TAG):].split(":")
            if len(parts) >= 2:
                rule_id, route = parts[0], parts[1]
        label = props.get("label")
        if not label:
            continue
        clause = Clause(rule_id=rule_id, route=route, folder=label)
        for term in _split_or(props.get("from", "")):
            if "@" in term and not term.startswith("@"):
                clause.senders.append(term.lower())
            else:
                clause.sender_contains.append(term.lower())
        clause.anchored = clause.has_anchor()
        for group in _groups(props.get("subject", "")) if props.get("subject") else []:
            clause.words.append(WordTest("subject", tuple(group)))
        for group in _groups(props.get("hasTheWord", "")) if props.get("hasTheWord") else []:
            clause.words.append(WordTest("text", tuple(group)))
        if props.get("doesNotHaveTheWord"):
            clause.exclude_words.append(
                WordTest("text", tuple(_split_or(props["doesNotHaveTheWord"]))))
        clauses.append(clause)
    return clauses
