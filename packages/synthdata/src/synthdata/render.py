"""Rendering detected entities as typed placeholders or as consistent fake values.

Fake values are deterministic: each entity's Faker instance is seeded from
``seed + scope_key + entity key``, so the same scope always yields byte-identical output, and
an entity keeps one fake value wherever it appears. Fake domains use the reserved ``.example``
TLD (RFC 2606). Workshop 9 (``replyops/synthesis.py``) never fakes bank details; here a fake
IBAN keeps the original country code but has check digits ``00`` (never valid under mod-97) and
the bank code ``TEST``, so it is visibly fictional.
"""

from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from ._text import fold
from .detect import Span
from .entities import Entity, EntityMap

LOCALES = {"en": "en_GB", "de": "de_DE", "fr": "fr_FR", "it": "it_IT"}
DEFAULT_LOCALE = "en_GB"


class SynthdataError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def default_locale(lang: str | None) -> str:
    return LOCALES.get((lang or "")[:2].lower(), DEFAULT_LOCALE)


@dataclass(frozen=True)
class Replacement:
    start: int
    end: int
    type: str
    placeholder: str
    entity_key: str


@dataclass
class Rendered:
    text: str
    replacements: list[Replacement] = field(default_factory=list)


def _apply(text: str, spans: list[Span], emap: EntityMap,
           value: Callable[[Entity, Span], str]) -> Rendered:
    out: list[str] = []
    reps: list[Replacement] = []
    pos = 0
    size = 0
    for span in sorted(spans, key=lambda s: s.start):
        entity = emap.get(span.key)
        if entity is None or span.start < pos:
            continue
        chunk = text[pos:span.start]
        out.append(chunk)
        size += len(chunk)
        new = value(entity, span)
        out.append(new)
        reps.append(Replacement(size, size + len(new), entity.type, entity.placeholder,
                                entity.key))
        size += len(new)
        pos = span.end
    out.append(text[pos:])
    return Rendered("".join(out), reps)


def placeholders(text: str, spans: list[Span], entity_map: EntityMap) -> Rendered:
    """Replace each span by its entity's typed placeholder (``{PERSON_1}``, ``{EMAIL_2}``...)."""
    return _apply(text, spans, entity_map, lambda e, s: e.placeholder)


_FAKERS: dict[str, object] = {}
_LOCK = threading.Lock()


def faker_available() -> bool:
    try:
        import faker  # noqa: F401
    except ImportError:
        return False
    return True


def _faker(locale: str):
    try:
        from faker import Faker
    except ImportError:
        raise SynthdataError("FAKER_UNAVAILABLE",
                             "fake values need the 'fake' extra (faker)") from None
    if locale not in _FAKERS:
        _FAKERS[locale] = Faker(locale)
    return _FAKERS[locale]


def _seed(*parts: str) -> int:
    return int.from_bytes(hashlib.sha256("\x1f".join(parts).encode("utf-8")).digest()[:8], "big")


def _slug(text: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-") or "x"


def email_local(first: str, last: str) -> str:
    """The local part of a fake e-mail address for a fake person (``first.last``)."""
    return f"{_slug(first)}.{_slug(last)}".replace("-", "")


def linkage_mismatches(entity_map: EntityMap, renderer: FakeRenderer) -> list[str]:
    """Keys of EMAIL entities whose fake address does not match the person they belong to.

    Two failures are checked: the address is linked to a person key while the same person
    (same normalized name) appears in the scope under another key (a split identity, so the
    name and the address would get different fake people), and the fake local part is not
    derived from the linked person's fake name. Should always be empty.
    """
    from .detect import person_key

    by_name: dict[str, set[str]] = {}
    for e in entity_map.entities.values():
        if e.type == "PERSON" and (e.first or e.last):
            by_name.setdefault(person_key(e.first, e.last), set()).add(e.key)
    bad = []
    for e in entity_map.entities.values():
        if e.type != "EMAIL" or not e.link:
            continue
        first, last = entity_map.people.get(e.link, ("", ""))
        shown = by_name.get(person_key(first, last), set()) if (first or last) else set()
        span = Span(0, 0, "EMAIL", next(iter(e.originals), ""), "", e.key)
        local = renderer.value(e, span).split("@", 1)[0]
        if shown - {e.link} or local != email_local(*renderer.person(e.link, e.lang)):
            bad.append(e.key)
    return bad


class FakeRenderer:
    """Deterministic fake values for the entities of one EntityMap."""

    def __init__(self, entity_map: EntityMap, *, seed: str = "",
                 locale_for: Callable[[str | None], str] = default_locale) -> None:
        self.emap = entity_map
        self.seed = seed
        self.locale_for = locale_for
        self._people: dict[str, tuple[str, str]] = {}
        self._values: dict[str, str] = {}
        self._orgs: dict[str, str] = {}
        self._domains: dict[str, str] = {}
        self._avoid = {w for e in entity_map.entities.values() if e.type == "PERSON"
                       for w in fold(f"{e.first} {e.last}").replace(",", " ").split()}
        self._avoid |= {w for first, last in entity_map.people.values()
                        for w in fold(f"{first} {last}").replace(",", " ").split()}

    def _gen(self, key: str, locale: str, fn: Callable, salt: str = ""):
        with _LOCK:
            fk = _faker(locale)
            fk.seed_instance(_seed(self.seed, self.emap.scope_key, key, salt))
            return fn(fk)

    def person(self, key: str, lang: str | None) -> tuple[str, str]:
        if key not in self._people:
            entity = self.emap.get(key)
            locale = self.locale_for(entity.lang if entity else lang)
            for attempt in range(10):
                first, last = self._gen(key, locale, lambda f: (f.first_name(), f.last_name()),
                                        str(attempt))
                words = set(fold(f"{first} {last}").split())
                if not words & self._avoid:
                    break
            self._people[key] = (first, last)
        return self._people[key]

    def org_name(self, key: str) -> str:
        """One fake company name per organization key (shared by ORG values and domains)."""
        if key not in self._orgs:
            entity = self.emap.get(key)
            self._orgs[key] = self._gen(key, self.locale_for(entity.lang if entity else None),
                                        lambda f: f.company())
        return self._orgs[key]

    def domain(self, domain: str) -> str:
        if domain in self._domains:
            return self._domains[domain]
        org = self.emap.domain_orgs.get(domain)
        if org:
            base = _slug(self.org_name(org))[:40].strip("-")
            fake, n = f"{base}.example", 2
            while fake in self._domains.values():
                fake, n = f"{base}-{n}.example", n + 1
        else:
            word = self._gen("DOMAIN:" + domain, DEFAULT_LOCALE, lambda f: f.word())
            tag = hashlib.sha256(f"{self.seed}|{self.emap.scope_key}|{domain}".encode()
                                 ).hexdigest()
            fake = f"{_slug(word)}-{tag[:4]}.example"
        self._domains[domain] = fake
        return fake

    def _digits(self, key: str, original: str, keep_prefix: int = 0) -> str:
        h = hashlib.sha256(f"{self.seed}|{self.emap.scope_key}|{key}".encode()).hexdigest()
        stream = iter(str(int(h, 16)))
        out, seen = [], 0
        for ch in original:
            if ch.isdigit():
                seen += 1
                out.append(ch if seen <= keep_prefix else next(stream, "0"))
            else:
                out.append(ch)
        return "".join(out)

    def value(self, entity: Entity, span: Span) -> str:
        t = entity.type
        if t == "PERSON":
            first, last = self.person(entity.key, entity.lang)
            form = span.form
            text = span.text
            if form == "last_first" or ("," in text and form != "part"):
                return f"{last}, {first}"
            if form == "part":
                return last if fold(text) in fold(entity.last).replace(",", " ").split() \
                    else first
            if form == "signoff" and " " not in text.strip():
                return first
            if form == "titled":
                return last
            return f"{first} {last}"
        if entity.key in self._values:
            return self._values[entity.key]
        locale = self.locale_for(entity.lang)
        orig = next(iter(entity.originals), span.text)
        if t == "EMAIL":
            dom = self.domain(entity.domain or "mail.example")
            if entity.link:
                local = email_local(*self.person(entity.link, entity.lang))
            else:
                local = _slug(self._gen(entity.key, locale, lambda f: f.user_name()))
            v = f"{local}@{dom}"
        elif t == "DOMAIN":
            v = self.domain(entity.domain or orig.lower())
        elif t == "URL":
            v = f"https://{self.domain(entity.domain or 'site')}/"
        elif t == "ORG":
            v = self.org_name(entity.key)
        elif t == "PHONE":
            keep = len(re.match(r"\+?\d{1,3}", orig).group(0).lstrip("+")) if \
                orig.startswith("+") else 1
            v = self._digits(entity.key, orig, keep_prefix=keep)
        elif t == "IBAN":
            raw = re.sub(r"\s", "", orig)
            body = self._digits(entity.key, re.sub(r"[A-Z]", "0", raw[8:]))
            fake = raw[:2] + "00TEST" + body
            v = " ".join(fake[i:i + 4] for i in range(0, len(fake), 4)) if " " in orig else fake
        elif t == "BIC":
            v = "TEST" + orig[4:6] + "XX" + ("XXX" if len(orig) == 11 else "")
        elif t == "VAT_ID":
            prefix = re.match(r"[A-Z]+", orig).group(0) if re.match(r"[A-Z]+", orig) else ""
            v = prefix + self._digits(entity.key, re.sub(r"\D", "9", orig[len(prefix):]))
        elif t in ("REGISTER_ID", "ID"):
            v = self._digits(entity.key, orig)
        elif t == "ADDRESS":
            if span.form == "postcode_city":
                v = self._gen(entity.key, locale, lambda f: f"{f.postcode()} {f.city()}")
            else:
                v = self._gen(entity.key, locale, lambda f: f.street_address())
        elif t == "LOCATION":
            v = self._gen(entity.key, locale, lambda f: f.city())
        else:
            v = entity.placeholder
        v = re.sub(r"\s*\n\s*", ", ", v.strip())
        self._values[entity.key] = v
        return v

    def fakes(self) -> dict[str, str]:
        """One representative fake value per entity key (for entity tables)."""
        out = {}
        for e in self.emap.entities.values():
            span = Span(0, 0, e.type, next(iter(e.originals), ""), "", e.key,
                        form="first_last" if e.type == "PERSON" else "")
            out[e.key] = self.value(e, span)
        return out


def fake(text: str, spans: list[Span], entity_map: EntityMap, *, seed: str = "",
         locale_for: Callable[[str | None], str] = default_locale,
         renderer: FakeRenderer | None = None) -> Rendered:
    """Replace each span by a consistent, deterministic fake value."""
    r = renderer or FakeRenderer(entity_map, seed=seed, locale_for=locale_for)
    return _apply(text, spans, entity_map, r.value)
