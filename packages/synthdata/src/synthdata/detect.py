"""Entity detection: dictionary, pattern (standard library), and optional Presidio detectors.

Detectors return :class:`Span` objects; :func:`detect` merges them over a sequence of texts that
share one scope (for example an email thread), so the same entity keeps the same identity across
messages. Overlapping spans are resolved by priority (dictionary > pattern > Presidio), then by
length.

The approach follows Workshop 9 (``workshops/090-prompt-evolution-lab``; see
``docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md``): exact knowledge first, standard-library
detectors for e-mail addresses and URLs (Presidio's own e-mail/URL recognizers are never used
because ``tldextract`` may reach the network), and Presidio only as an offline, English-only
addition. Detection is heuristic; a clean result is not proof of anonymity.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from ._text import COMMON_WORDS, fold

ENTITY_TYPES = ("PERSON", "EMAIL", "PHONE", "ORG", "DOMAIN", "URL", "IBAN", "BIC", "VAT_ID",
                "REGISTER_ID", "ADDRESS", "LOCATION", "ID")
PRIORITY_DICTIONARY = 30
PRIORITY_PATTERN = 20
PRIORITY_PRESIDIO = 10


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    type: str
    text: str
    detector: str
    key: str
    priority: int = 0
    form: str = ""
    attrs: tuple[tuple[str, Any], ...] = ()

    def attr(self, name: str, default: Any = None) -> Any:
        return dict(self.attrs).get(name, default)


@dataclass(frozen=True)
class DictEntry:
    """A known value. ``canonical_id`` groups aliases into one entity; ``owner`` links an
    ``EMAIL`` (or ``DOMAIN``) entry to the ``PERSON`` (or ``ORG``) entry with that id."""

    type: str
    value: str
    aliases: tuple[str, ...] = ()
    canonical_id: str | None = None
    owner: str | None = None


class Scope(Protocol):
    """What detectors may read and record while scanning one scope (an EntityMap)."""

    name_parts: dict[str, str]
    stats: Any

    def note_participant(self, key: str, first: str, last: str) -> None: ...


class Detector(Protocol):
    name: str

    def find(self, text: str, *, lang: str | None, scope: Scope) -> list[Span]: ...


# ------------------------------------------------------------------------------ helpers

WORD = re.compile(r"[^\W_](?:[\w'\u2019-]*[^\W_])?|[,&]")
EMAIL = re.compile(r"(?<![\w.%+'-])[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
                   r"\.[A-Za-z]{2,24}(?![\w-])")
URL = re.compile(r"\b(?:https?|ftp)://[^\s<>\"')\]]+", re.IGNORECASE)
TLDS = ("com|net|org|de|fr|it|eu|io|co|uk|ch|at|nl|be|es|lu|pl|se|dk|no|info|biz|example|"
        "test|invalid|local")
HOST = re.compile(r"(?<![\w@./:-])(?:www\.)?[a-z0-9](?:[a-z0-9-]{0,62})(?:\.[a-z0-9-]{1,63})*"
                  rf"\.(?:{TLDS})(?![\w-])", re.IGNORECASE)


def split_person(value: str) -> tuple[str, str]:
    """(first, last) from ``"Last, First"`` or ``"First Last"``."""
    value = " ".join(value.split())
    if "," in value:
        last, first = (p.strip() for p in value.split(",", 1))
        return first, last
    parts = value.split(" ")
    return parts[0], " ".join(parts[1:])


def _toks(text: str) -> list[tuple[str, int, int]]:
    folded = fold(text)
    return [(m.group(0), m.start(), m.end()) for m in WORD.finditer(folded)]


_GAP = re.compile(r"[ \t\u00a0]*")


def _joined(text: str, toks: list[tuple[str, int, int]], i: int, n: int) -> bool:
    """True if tokens i..i+n-1 sit on one line separated only by spaces (no other symbols)."""
    return all(_GAP.fullmatch(text[toks[j][2]:toks[j + 1][1]]) for j in range(i, i + n - 1))


def person_key(first: str, last: str) -> str:
    return "PERSON:" + " ".join(t for t, _, _ in _toks(f"{first} {last}"))


def resolve(spans: Iterable[Span]) -> list[Span]:
    """Non-overlapping spans: highest priority first, then the longest, then the earliest."""
    chosen: list[Span] = []
    for span in sorted(spans, key=lambda s: (-s.priority, -(s.end - s.start), s.start)):
        if all(span.end <= c.start or span.start >= c.end for c in chosen):
            chosen.append(span)
    return sorted(chosen, key=lambda s: s.start)


# ------------------------------------------------------------------------------ dictionary

class DictionaryDetector:
    """Exact matches of known values, folded for case and diacritics.

    ``PERSON`` values are matched as ``"Last, First"`` and ``"First Last"``; once a person is
    seen in the scope (by name, or by an ``EMAIL`` entry whose ``owner`` is that person), their
    first and last name alone (at least ``min_part`` characters, capitalized in the text) also
    match, which covers greetings and first-name sign-offs. ``EMAIL`` and ``DOMAIN`` entries are
    matched as whole addresses and host names.
    """

    name = "dictionary"

    def __init__(self, entries: Iterable[DictEntry], *, min_part: int = 3,
                 compose_names: bool = True) -> None:
        self.min_part = min_part
        self.compose_names = compose_names
        self.phrases: dict[tuple[str, ...], tuple[DictEntry, str, str, str]] = {}
        self.addresses: dict[str, DictEntry] = {}
        self.hosts: dict[str, DictEntry] = {}
        self.people: dict[str, tuple[str, str]] = {}
        # Different spellings of one person ("Xenia Frank", "Frank, Xenia") under different ids
        # resolve to the first id seen for that name, so names and e-mail owners agree.
        self.primary: dict[str, str] = {}
        self._by_name: dict[str, str] = {}
        self.first_names: set[str] = set()
        self.last_names: set[str] = set()
        for entry in entries:
            self.add(entry)
        self.maxn = max((len(k) for k in self.phrases), default=1)

    def _key(self, entry: DictEntry, first: str = "", last: str = "") -> str:
        if entry.canonical_id:
            cid = self.primary.get(entry.canonical_id, entry.canonical_id) \
                if entry.type == "PERSON" else entry.canonical_id
            return f"{entry.type}:{cid}"
        if entry.type == "PERSON":
            return person_key(first, last)
        return f"{entry.type}:" + " ".join(t for t, _, _ in _toks(entry.value))

    def add(self, entry: DictEntry) -> None:
        if entry.type == "EMAIL":
            for value in (entry.value, *entry.aliases):
                self.addresses.setdefault(value.strip().lower(), entry)
            return
        if entry.type == "DOMAIN":
            for value in (entry.value, *entry.aliases):
                self.hosts.setdefault(value.strip().lower().removeprefix("www."), entry)
            return
        if entry.type == "PERSON":
            first, last = split_person(entry.value)
            if entry.canonical_id:
                primary = self._by_name.setdefault(person_key(first, last), entry.canonical_id)
                self.primary.setdefault(entry.canonical_id, primary)
                self.people.setdefault(primary, (first, last))
            for part, bucket in ((first, self.first_names), (last, self.last_names)):
                words = [t for t, _, _ in _toks(part)]
                if len(words) == 1 and len(words[0]) >= self.min_part and words[0].isalpha():
                    bucket.add(words[0])
            forms = []
            if first and last:
                forms += [("last_first", f"{last}, {first}"), ("first_last", f"{first} {last}")]
            forms += [("alias", a) for a in entry.aliases]
            for form, text in forms:
                key = tuple(t for t, _, _ in _toks(text))
                if len(key) >= 2:
                    self.phrases.setdefault(key, (entry, form, first, last))
            return
        for value in (entry.value, *entry.aliases):
            key = tuple(t for t, _, _ in _toks(value))
            if key:
                self.phrases.setdefault(key, (entry, "value", "", ""))

    def _span(self, text: str, start: int, end: int, entry: DictEntry, key: str,
              form: str = "", attrs: tuple = ()) -> Span:
        return Span(start, end, entry.type, text[start:end], self.name, key,
                    PRIORITY_DICTIONARY + (5 if entry.type in ("EMAIL", "DOMAIN") else 0), form,
                    attrs)

    def _composed(self, text: str, toks: list, i: int) -> tuple[int, str, str, str] | None:
        """A known first name next to a known last name (both capitalized), in either order
        (``First Last`` or ``Last, First``): a person the dictionary lists under another
        combination, for example a board member named in a footer."""
        def cap(j: int) -> bool:
            return text[toks[j][1]].isupper()

        if i + 1 < len(toks) and _joined(text, toks, i, 2) and cap(i) and cap(i + 1):
            a, b = toks[i][0], toks[i + 1][0]
            if a in self.first_names and b in self.last_names:
                return 2, text[toks[i][1]:toks[i][2]], text[toks[i + 1][1]:toks[i + 1][2]], \
                    "first_last"
        if (i + 2 < len(toks) and toks[i + 1][0] == "," and _joined(text, toks, i, 3)
                and cap(i) and cap(i + 2)):
            a, b = toks[i][0], toks[i + 2][0]
            if a in self.last_names and b in self.first_names:
                return 3, text[toks[i + 2][1]:toks[i + 2][2]], text[toks[i][1]:toks[i][2]], \
                    "last_first"
        return None

    def _org_attr(self, domain: str) -> tuple:
        """``(("org", "ORG:<id>"),)`` when a DOMAIN entry for ``domain`` names its organization."""
        entry = self.hosts.get(domain)
        return (("org", f"ORG:{entry.owner}"),) if entry is not None and entry.owner else ()

    def find(self, text: str, *, lang: str | None = None, scope: Scope | None = None
             ) -> list[Span]:
        out: list[Span] = []
        for m in EMAIL.finditer(text):
            entry = self.addresses.get(m.group(0).lower())
            if entry is None:
                continue
            domain = m.group(0).rsplit("@", 1)[1].lower()
            attrs: tuple = (("domain", domain),) + self._org_attr(domain)
            if entry.owner:
                owner = self.primary.get(entry.owner, entry.owner)
                attrs += (("owner", f"PERSON:{owner}"),)
                if scope is not None and owner in self.people:
                    scope.note_participant(f"PERSON:{owner}", *self.people[owner])
            out.append(self._span(text, m.start(), m.end(), entry,
                                  "EMAIL:" + m.group(0).lower(), attrs=attrs))
        for m in HOST.finditer(text):
            host = m.group(0).lower().removeprefix("www.")
            entry = self.hosts.get(host)
            if entry is not None:
                out.append(self._span(text, m.start(), m.end(), entry, "DOMAIN:" + host,
                                      attrs=(("domain", host),) + self._org_attr(host)))
        toks = _toks(text)
        used = [False] * len(toks)
        i = 0
        while i < len(toks):
            for n in range(min(self.maxn, len(toks) - i), 0, -1):
                key = tuple(t for t, _, _ in toks[i:i + n])
                hit = self.phrases.get(key)
                if hit is None or key[0] in ",&" or key[-1] in ",&":
                    continue
                if not _joined(text, toks, i, n):
                    continue
                entry, form, first, last = hit
                if n == 1 and not text[toks[i][1]].isupper():
                    continue
                pkey = self._key(entry, first, last)
                attrs = (("first", first), ("last", last)) if entry.type == "PERSON" else ()
                if entry.type == "PERSON" and scope is not None:
                    scope.note_participant(pkey, first, last)
                out.append(self._span(text, toks[i][1], toks[i + n - 1][2], entry, pkey, form,
                                      attrs))
                for j in range(i, i + n):
                    used[j] = True
                i += n
                break
            else:
                composed = self._composed(text, toks, i) if self.compose_names else None
                if composed is None:
                    i += 1
                    continue
                n, first, last, form = composed
                pkey = person_key(first, last)
                if scope is not None:
                    scope.note_participant(pkey, first, last)
                out.append(Span(toks[i][1], toks[i + n - 1][2], "PERSON",
                                text[toks[i][1]:toks[i + n - 1][2]], self.name, pkey,
                                PRIORITY_DICTIONARY - 4, form,
                                (("first", first), ("last", last), ("composed", True))))
                for j in range(i, i + n):
                    used[j] = True
                i += n
        parts = dict(getattr(scope, "loc_parts", {}) or {}) if scope is not None else {}
        if scope is not None:
            parts.update(scope.name_parts)
        if parts:
            for j, (tok, start, end) in enumerate(toks):
                if used[j] or len(tok) < self.min_part:
                    continue
                if not text[start].isupper() and tok in COMMON_WORDS:
                    continue
                pkey = parts.get(tok)
                if pkey is None:
                    continue
                type_ = pkey.split(":", 1)[0]
                out.append(Span(start, end, type_, text[start:end], self.name, pkey,
                                PRIORITY_DICTIONARY - 2, "part"))
        return out


# ------------------------------------------------------------------------------ patterns

PHONE_INTL = re.compile(r"(?<![\w+])\+\d{1,3}(?:[ .\-/]?\(?\d+\)?){1,7}")
PHONE_NATIONAL = re.compile(r"(?<![\w/.,:+-])\(?0\d{2,5}\)?[ /.-]\d{2,}(?:[ .-]\d{1,6}){0,3}"
                            r"(?![\w]|[.,]\d)")
IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?"
                  r"(?![A-Za-z0-9])")
BIC = re.compile(r"\b(?:BIC|SWIFT)(?:[ -]?(?:code|Code|CODE))?\s*[:.]?\s*"
                 r"([A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\b")
VAT_ID = re.compile(r"\b(?:ATU\d{8}|BE0?\d{9}|DE\d{9}|ES[A-Z0-9]\d{7}[A-Z0-9]|FR[A-HJ-NP-Z0-9]{2}"
                    r"\d{9}|IT\d{11}|LU\d{8}|NL\d{9}B\d{2}|GB\d{9}(?:\d{3})?|PL\d{10}|DK\d{8}|"
                    r"SE\d{12}|CHE[-\s]?\d{3}\.?\d{3}\.?\d{3})\b")
REGISTER_ID = re.compile(r"\b(?:HR[AB]\s?\d{2,6}(?:\s?[A-Z]{1,2}\b)?|RCS\s+[A-Z][\w-]+\s+[AB]?\s?"
                         r"\d{3}\s?\d{3}\s?\d{3}|REA\s+[A-Z]{2}[-\s]?\d{4,7})")
_STREET_WORDS = (r"stra(?:ss|ß)e|str\.|weg|allee|platz|ring|damm|gasse|ufer|kai|chaussee|"
                 r"street|st\.|road|rd\.|avenue|ave\.|lane|drive|way|close|square")
STREET = re.compile(
    rf"\b(?:(?:Am|An der|An dem|Auf der|Auf dem|Im|In der|Zum|Zur)\s+)?[A-ZÄÖÜ][\w.'-]*"
    rf"(?:{_STREET_WORDS})\s+\d{{1,4}}[a-z]?\b"
    rf"|\b[A-ZÄÖÜ][\w'-]+\s+(?:{_STREET_WORDS})\s+\d{{1,4}}[a-z]?\b"
    rf"|\b\d{{1,4}}[a-z]?,?\s+(?:[A-Z][\w'-]+\s){{1,3}}(?:Street|Road|Avenue|Lane|Drive|Way)\b"
    r"|\b\d{1,4}(?:\s?(?:bis|ter))?,?\s+(?:rue|avenue|boulevard|place|chemin|allée|quai)\s+"
    r"(?:(?:de|du|des|la|le|l')\s?)*[A-ZÉ][\w'-]+"
    r"|\b(?:Via|Viale|Piazza|Corso|Largo|Vicolo)\s+(?:[A-Z][\w'-]+\s){1,3}\d{1,4}[a-z]?\b",
    re.UNICODE)
POSTCODE_CITY = re.compile(r"\b(?:[DFI]-)?\d{5}\s+[A-ZÄÖÜ][a-zäöüßéèàù]+(?:[\s-][A-ZÄÖÜ]"
                           r"[a-zäöüßéèàù]+)?\b")
ID_PREFIXED = re.compile(
    r"(?i:\b(?:invoice|inv|rechnung|rg|facture|fattura|order|po|bestellung|auftrag|commande|"
    r"ordine|ticket|case|fall|vorgang|dossier|pratica|ref|referenz|r[ée]f[ée]rence|riferimento|"
    r"nr|no|n°|nº)\.?)\s*[:#]?\s*(?=[A-Z0-9/-]*\d)([A-Z0-9][A-Z0-9/_-]{2,})")
ID_CODE = re.compile(r"\b[A-Z]{2,6}[-_/]\d{2,}(?:[-_/][A-Z0-9]+)*\b")
ID_MIXED = re.compile(r"(?<![\w-])(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*\d)[A-Z0-9]{6,}(?![\w-])")
CLOSINGS = re.compile(
    r"^\s*(?:best|kind|warm|many)?\s*(?:regards|wishes|cheers|thanks|thank you|sincerely|"
    r"mit freundlichen gr(?:u|ü|ue)(?:ss|ß)en|viele gr(?:u|ü|ue)(?:ss|ß)e|beste gr(?:u|ü|ue)"
    r"(?:ss|ß)e|gr(?:u|ü|ue)(?:ss|ß)|lg|cordialement|bien (?:à|a) vous|bonne journ(?:é|e)e|"
    r"salutations|bisous|cordiali saluti|saluti|distinti saluti|un saluto|grazie|ciao)"
    r"[ ,.!]*(.*)$", re.IGNORECASE)
_NAME_LINE = re.compile(r"^[A-ZÄÖÜÉ][\w'.-]+(?:,?\s+[A-ZÄÖÜÉ][\w'.-]+){0,3}$")
TITLED = re.compile(r"\b(?:Dr|Prof|Mr|Mrs|Ms|Herr|Frau|Mme|Mlle|Dott|Dott\.ssa|Sig|Sig\.ra|Ing)"
                    r"\.?[ \t]+((?:Dr\.?[ \t]+)?[A-ZÄÖÜÉ][\w'-]+(?:[ \t]+[A-ZÄÖÜÉ][\w'-]+)?)")


def iban_valid(value: str) -> bool:
    """ISO 13616 mod-97 check."""
    raw = value.replace(" ", "").upper()
    if len(raw) < 15 or not raw[:2].isalpha():
        return False
    moved = raw[4:] + raw[:4]
    digits = "".join(str(int(c, 36)) for c in moved)
    return int(digits) % 97 == 1


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def signoff_names(text: str) -> list[tuple[int, int, str]]:
    """``(start, end, name)`` for names on or right after a closing line."""
    out = []
    offset = 0
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        m = CLOSINGS.match(line.rstrip("\r\n"))
        if m:
            tail = m.group(1).strip()
            if tail and _NAME_LINE.match(tail):
                s = offset + line.index(tail)
                out.append((s, s + len(tail), tail))
            elif not tail:
                nxt = next(((j, ln) for j, ln in enumerate(lines[i + 1:i + 3], i + 1)
                            if ln.strip()), None)
                if nxt and _NAME_LINE.match(nxt[1].strip()):
                    pos = offset + sum(len(x) for x in lines[i:nxt[0]])
                    name = nxt[1].strip()
                    s = pos + nxt[1].index(name)
                    out.append((s, s + len(name), name))
        offset += len(line)
    return out


class PatternDetector:
    """Standard-library detectors for contact details, bank and company identifiers, addresses,
    reference numbers, and sign-off names. Dates and amounts are deliberately not matched."""

    name = "pattern"
    RULES = ("EMAIL", "URL", "DOMAIN", "PHONE", "IBAN", "BIC", "VAT_ID", "REGISTER_ID",
             "ADDRESS", "ID", "SIGNOFF", "TITLED")

    def __init__(self, rules: Sequence[str] = RULES) -> None:
        self.rules = set(rules)

    def _span(self, text: str, start: int, end: int, type_: str, key: str, sub: int,
              form: str = "", attrs: tuple = ()) -> Span:
        return Span(start, end, type_, text[start:end], self.name, key, PRIORITY_PATTERN + sub,
                    form, attrs)

    def find(self, text: str, *, lang: str | None = None, scope: Scope | None = None
             ) -> list[Span]:
        out: list[Span] = []
        r = self.rules
        if "EMAIL" in r:
            for m in EMAIL.finditer(text):
                v = m.group(0).lower()
                out.append(self._span(text, m.start(), m.end(), "EMAIL", "EMAIL:" + v, 7,
                                      attrs=(("domain", v.rsplit("@", 1)[1]),)))
        if "URL" in r:
            for m in URL.finditer(text):
                v = m.group(0).rstrip(".,;:!?")
                host = re.sub(r"^[a-z]+://", "", v, flags=re.I).split("/")[0].split(":")[0]
                out.append(self._span(text, m.start(), m.start() + len(v), "URL",
                                      "URL:" + v.lower(), 6,
                                      attrs=(("domain", host.lower().removeprefix("www.")),)))
        if "DOMAIN" in r:
            for m in HOST.finditer(text):
                v = m.group(0).lower().removeprefix("www.")
                out.append(self._span(text, m.start(), m.end(), "DOMAIN", "DOMAIN:" + v, 4,
                                      attrs=(("domain", v),)))
        if "PHONE" in r:
            for rx in (PHONE_INTL, PHONE_NATIONAL):
                for m in rx.finditer(text):
                    v = m.group(0).rstrip(" .-/")
                    d = _digits(v)
                    if 7 <= len(d) <= 15:
                        out.append(self._span(text, m.start(), m.start() + len(v), "PHONE",
                                              "PHONE:" + d, 6))
        if "IBAN" in r:
            for m in IBAN.finditer(text):
                v = m.group(0)
                if not any(c.isdigit() for c in v[4:]) or len(v.replace(" ", "")) < 15:
                    continue
                key = v.replace(" ", "").upper()
                out.append(self._span(text, m.start(), m.end(), "IBAN", "IBAN:" + key, 9,
                                      attrs=(("valid", iban_valid(v)),)))
        if "BIC" in r:
            for m in BIC.finditer(text):
                out.append(self._span(text, m.start(1), m.end(1), "BIC", "BIC:" + m.group(1), 8))
        if "VAT_ID" in r:
            for m in VAT_ID.finditer(text):
                key = re.sub(r"[\s.-]", "", m.group(0))
                out.append(self._span(text, m.start(), m.end(), "VAT_ID", "VAT_ID:" + key, 8))
        if "REGISTER_ID" in r:
            for m in REGISTER_ID.finditer(text):
                key = re.sub(r"\s", "", m.group(0)).upper()
                out.append(self._span(text, m.start(), m.end(), "REGISTER_ID",
                                      "REGISTER_ID:" + key, 8))
        if "ADDRESS" in r:
            for rx, form in ((STREET, "street"), (POSTCODE_CITY, "postcode_city")):
                for m in rx.finditer(text):
                    key = "ADDRESS:" + " ".join(t for t, _, _ in _toks(m.group(0)))
                    out.append(self._span(text, m.start(), m.end(), "ADDRESS", key, 5, form))
        if "ID" in r:
            for m in ID_PREFIXED.finditer(text):
                out.append(self._span(text, m.start(1), m.end(1), "ID", "ID:" + m.group(1).upper(),
                                      3))
            for rx in (ID_CODE, ID_MIXED):
                for m in rx.finditer(text):
                    out.append(self._span(text, m.start(), m.end(), "ID", "ID:" + m.group(0), 3))
        if "SIGNOFF" in r:
            for s, e, name in signoff_names(text):
                first, last = split_person(name) if (" " in name or "," in name) else (name, "")
                out.append(self._span(text, s, e, "PERSON", person_key(first, last), 1, "signoff",
                                      (("first", first), ("last", last))))
        if "TITLED" in r:
            for m in TITLED.finditer(text):
                name = re.sub(r"^Dr\.?\s+", "", m.group(1))
                first, last = split_person(name) if " " in name else ("", name)
                s = m.start(1) + m.group(1).index(name)
                out.append(self._span(text, s, s + len(name), "PERSON", person_key(first, last),
                                      2, "first_last" if first else "titled",
                                      (("first", first), ("last", last))))
        return out


# ------------------------------------------------------------------------------ detect()

@dataclass
class Detection:
    entity_map: Any
    spans: list[list[Span]] = field(default_factory=list)


def detect(texts: Sequence[str], detectors: Sequence[Detector], *, scope_key: str = "",
           langs: Sequence[str | None] | None = None, entity_map: Any = None,
           propagate: bool = True) -> Detection:
    """Detect entities in ``texts`` (one scope) and register them in an EntityMap.

    With ``propagate`` (default), every exact occurrence of a value found anywhere in the scope
    is replaced in all ``texts`` of this call, not only where a detector fired."""
    from .entities import EntityMap

    emap = entity_map if entity_map is not None else EntityMap(scope_key)
    result = Detection(emap)

    def size() -> int:
        return len(emap.name_parts) + len(getattr(emap, "loc_parts", {}))

    for i, text in enumerate(texts):
        lang = langs[i] if langs is not None else None
        text = text or ""
        before = size()
        found: list[Span] = []
        for detector in detectors:
            found += detector.find(text, lang=lang, scope=emap)
        chosen = resolve(found)
        for span in chosen:
            emap.register(span, lang)
        if size() != before:
            # People or places first seen in this text: link their bare names here too.
            extra = [s for d in detectors if isinstance(d, DictionaryDetector)
                     for s in d.find(text, lang=lang, scope=emap) if s.form == "part"
                     and all(s.end <= c.start or s.start >= c.end for c in chosen)]
            for span in resolve(extra):
                emap.register(span, lang)
                chosen.append(span)
            chosen.sort(key=lambda s: s.start)
        result.spans.append(chosen)
    if propagate:
        _propagate(texts, langs, emap, result)
    return result


def _propagate(texts: Sequence[str], langs: Sequence[str | None] | None, emap: Any,
               result: Detection) -> None:
    """Replace every other exact occurrence of a value already found in the scope.

    A detector may tag a value in one message and miss it in another (Presidio is context
    dependent; a pattern may see a name only after a closing line). Once a value is known to be
    an entity of the scope, all its exact, word-bounded occurrences belong to that entity.
    """
    values: dict[str, Any] = {}
    for entity in emap.entities.values():
        for original in entity.originals:
            if (len(original) >= 3 and "\n" not in original and re.search(r"\w", original)
                    and original not in values):
                values[original] = entity
    if not values:
        return
    rx = re.compile(r"(?<![\w@.-])(?:" + "|".join(
        re.escape(v) for v in sorted(values, key=len, reverse=True)) + r")(?![\w@-])")
    for i, text in enumerate(texts):
        text = text or ""
        chosen = result.spans[i]
        extra = []
        for m in rx.finditer(text):
            if any(not (m.end() <= c.start or m.start() >= c.end) for c in chosen):
                continue
            entity = values[m.group(0)]
            value = m.group(0)
            form = ("last_first" if "," in value else "part" if (
                entity.type == "PERSON" and " " not in value) else "first_last")
            if entity.type != "PERSON":
                form = ""
            extra.append(Span(m.start(), m.end(), entity.type, value, "propagate", entity.key,
                              0, form))
        if extra:
            lang = langs[i] if langs is not None else None
            for span in extra:
                emap.register(span, lang)
            result.spans[i] = sorted(chosen + extra, key=lambda s: s.start)
