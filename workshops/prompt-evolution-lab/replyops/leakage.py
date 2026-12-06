# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Source-leakage gates for converted synthetic data (SYNTHETIC_DATA.md section 5).

These run inside the private conversion boundary: they compare generated text with the source
records it was derived from and return reason codes and counts only, never the matched text.

* **Protected strings**: identifiers extracted from the source (addresses and their name
  parts, phone numbers, IDs with digits, URLs/hosts, sign-off names, mid-sentence proper nouns
  and, when Presidio is available, its PERSON/LOCATION/ORGANIZATION/NRP and high-risk spans).
  Any surviving one fails the case (``PROTECTED_STRING_SURVIVED``). Short identifiers are
  checked even when shorter than the copying span threshold.
* **Copying**: any shared normalized span of ``SPAN_TOKENS`` (12) tokens
  (``SOURCE_SPAN_COPIED``) or a 5-token-shingle Jaccard of at least ``JACCARD_LIMIT`` (0.30)
  against any source text (``SOURCE_SHINGLE_OVERLAP``); an exact normalized duplicate of a
  source text is always blocked (``EXACT_DUPLICATE``). Reviewed public boilerplate in
  :data:`BOILERPLATE_ALLOWLIST` is removed from source text first (empty by default).
* **Distinctiveness**: a source token that is neither common English/email vocabulary nor part
  of the original template vocabulary must not reappear (``RARE_SOURCE_TOKEN``).

Before any comparison, source and output text are put in one canonical form
(:func:`canonical_text`): NFKC (fullwidth and other compatibility forms), default-ignorable
characters removed (zero-width spaces and joiners, soft hyphens, variation selectors), accents
folded (NFKD without combining marks) and a small map of common Cyrillic/Greek homoglyphs
replaced by their Latin look-alikes. Tokens are then casefolded.

All of this is heuristic string matching, not an anonymity guarantee: a unique paraphrase (or
a homoglyph outside the small map) can evade it, which is why every converted case also needs
operator review and approval. Standard library only.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

from .records import EmailMessage
from .validation import INTL_PHONE, PHONE, URL, scan_text

SPAN_TOKENS = 12
SHINGLE_TOKENS = 5
JACCARD_LIMIT = 0.30
MIN_PROTECTED_CHARS = 3
# Reviewed public boilerplate that may appear in both source and output. Unique private text
# can never be added here; it is empty by default.
BOILERPLATE_ALLOWLIST: tuple[str, ...] = ()

TOKEN = re.compile(r"[a-z0-9]+")
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'-]*")
ID_WITH_DIGIT = re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z0-9-]*\d)[A-Za-z0-9][A-Za-z0-9-]{2,}"
                           r"(?![A-Za-z0-9])")
EMAIL = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9-][A-Za-z0-9.-]{0,252}")
HOST = re.compile(r"\b(?:www\.)?([a-z0-9-]{2,63}(?:\.[a-z0-9-]{2,63})+)\b", re.IGNORECASE)
CLOSING = re.compile(r"^\s*(?:thanks|thank you|cheers|regards|best|best regards|kind regards|"
                     r"many thanks|sincerely|warm regards|all the best)\b[ ,.!]*(.*)$",
                     re.IGNORECASE)
# A number written with optional separators ("+44 7911 123456", "415.555.2671").
NUMBER_RUN = re.compile(r"\+?\d[\d ().-]{5,40}\d")
SENTENCE_END = re.compile(r"[.!?:\n]\s*$")

# Common English function words and generic email vocabulary. A source token in this list (or
# in the generator's original template vocabulary) is not treated as distinctive.
COMMON_WORDS = frozenset("""
a about above after again against all also am an and any anyone anything are around as ask
asked at available back be because been before being below best between both but by can
cannot could day days did do does doing done down during each early either else end even
ever every few for from further get gets getting give given go going good got great had has
have having he hello her here hers herself hi him himself his how however i if in into is it
its itself just keep kind know last late later let like look looking made make many may me
might more most much must my myself need needed needs new next no nor not now of off ok okay
on once one only or other our ours ourselves out over own please quick re really regards
same see send sent she should since so some soon still such sure take than thank thanks that
the their theirs them themselves then there these they thing things this those though through
time to today tomorrow too under until up update us very via want was we week well were what
when where whether which while who whom why will with within would yes yesterday yet you your
yours yourself yourselves hey dear sincerely cheers morning afternoon evening noon tonight
monday tuesday wednesday thursday friday saturday sunday january february march april june
july august september october november december am pm
message email mail reply note thread subject attached attachment attach team customer client
order orders delivery deliver delivered window confirm confirmed confirmation status account
invoice invoices payment payments paid pay refund meeting meetings call schedule scheduled
question questions help issue issues problem problems request requested information details
detail document documents form forms copy please let know thanks again regards best kind
office week month year hour hours minute minutes number date dates price prices total
""".split())


# Common Cyrillic and Greek letters that look like Latin ones (not the full Unicode
# confusables table; see the module docstring).
CONFUSABLES = str.maketrans({
    "\u0430": "a", "\u0432": "b", "\u0435": "e", "\u0456": "i", "\u0458": "j",
    "\u043a": "k", "\u043c": "m", "\u043d": "h", "\u043e": "o", "\u0440": "p",
    "\u0441": "c", "\u0442": "t", "\u0443": "y", "\u0445": "x", "\u0455": "s",
    "\u04bb": "h", "\u0501": "d", "\u051b": "q", "\u051d": "w",
    "\u0410": "A", "\u0412": "B", "\u0415": "E", "\u0406": "I", "\u0408": "J",
    "\u041a": "K", "\u041c": "M", "\u041d": "H", "\u041e": "O", "\u0420": "P",
    "\u0421": "C", "\u0422": "T", "\u0423": "Y", "\u0425": "X", "\u0405": "S",
    "\u03b1": "a", "\u03b2": "b", "\u03b5": "e", "\u03b9": "i", "\u03ba": "k",
    "\u03bd": "v", "\u03bf": "o", "\u03c1": "p", "\u03c4": "t", "\u03c5": "u",
    "\u03c7": "x", "\u0391": "A", "\u0392": "B", "\u0395": "E", "\u0396": "Z",
    "\u0397": "H", "\u0399": "I", "\u039a": "K", "\u039c": "M", "\u039d": "N",
    "\u039f": "O", "\u03a1": "P", "\u03a4": "T", "\u03a5": "Y", "\u03a7": "X",
})
# Default-ignorable code points that are not format characters (category Cf is dropped too).
_IGNORABLE_RANGES = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
                     (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0),
                     (0xE0000, 0xE0FFF))


def _ignorable(char: str) -> bool:
    if unicodedata.category(char) == "Cf":
        return True
    point = ord(char)
    return any(low <= point <= high for low, high in _IGNORABLE_RANGES)


def canonical_text(text: str) -> str:
    """The comparison form of a text (case preserved): NFKC, default-ignorable characters
    removed, accents folded, common Cyrillic/Greek homoglyphs mapped to Latin."""
    if text.isascii():
        return text
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c) and not _ignorable(c))
    return unicodedata.normalize("NFKC", text.translate(CONFUSABLES))


def tokens(text: str) -> list[str]:
    return TOKEN.findall(canonical_text(text).casefold())


def _shingles(seq: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(seq[i:i + n]) for i in range(len(seq) - n + 1)}


def _strip_boilerplate(text: str) -> str:
    out = " ".join(tokens(text))
    for phrase in BOILERPLATE_ALLOWLIST:
        normalized = " ".join(tokens(phrase))
        if normalized:
            out = out.replace(normalized, " ")
    return out


@dataclass
class SourceIndex:
    """Everything the gates need from the source, built inside the conversion boundary.

    Holds normalized source material in memory only; it is never persisted or reported.
    """

    texts: list[list[str]] = field(default_factory=list)
    spans: set[tuple[str, ...]] = field(default_factory=set)
    shingle_sets: list[set[tuple[str, ...]]] = field(default_factory=list)
    exact: set[str] = field(default_factory=set)
    protected_phrases: set[str] = field(default_factory=set)
    protected_digits: set[str] = field(default_factory=set)
    rare_tokens: set[str] = field(default_factory=set)
    entity_count: int = 0

    @property
    def counts(self) -> dict[str, int]:
        return {"source_texts": len(self.texts), "protected_strings":
                len(self.protected_phrases) + len(self.protected_digits),
                "rare_tokens": len(self.rare_tokens), "nlp_entities": self.entity_count}


def _add_protected(index: SourceIndex, value: str, vocabulary: frozenset[str]) -> None:
    value = canonical_text(value)
    words = tokens(value)
    if not words:
        return
    digits = re.sub(r"\D", "", value)
    if len(digits) >= 7:  # phone-like / account-like numbers: compare digit strings too
        index.protected_digits.add(digits)
    phrase = " ".join(words)
    if len(words) == 1:
        word = words[0]
        if len(word) < MIN_PROTECTED_CHARS and not any(c.isdigit() for c in word):
            return
        if word in COMMON_WORDS or word in vocabulary:
            return
    index.protected_phrases.add(phrase)
    if len(words) > 1:  # each distinctive part of a multi-word name is protected on its own
        for word in words:
            if (len(word) >= MIN_PROTECTED_CHARS and word not in COMMON_WORDS
                    and word not in vocabulary):
                index.protected_phrases.add(word)


def _proper_nouns(text: str) -> Iterable[str]:
    """Capitalized words that do not start a sentence or line (a crude proper-noun cue)."""
    for match in WORD.finditer(text):
        word = match.group(0)
        if not word[0].isupper() or match.start() == 0:
            continue
        before = text[:match.start()]
        if SENTENCE_END.search(before) or before.endswith("\n"):
            continue
        yield word


def _signoff_names(text: str) -> Iterable[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for i, line in enumerate(lines):
        match = CLOSING.match(line)
        if not match:
            continue
        tail = match.group(1).strip()
        if tail:
            yield tail
        if i + 1 < len(lines) and len(lines[i + 1].split()) <= 4:
            yield lines[i + 1]


def _index_text(index: SourceIndex, text: str, vocabulary: frozenset[str]) -> None:
    text = canonical_text(text)
    normalized = _strip_boilerplate(text)
    seq = normalized.split()
    if seq:
        index.texts.append(seq)
        index.exact.add(normalized)
        index.spans |= _shingles(seq, SPAN_TOKENS)
        index.shingle_sets.append(_shingles(seq, SHINGLE_TOKENS))
    for match in (*PHONE.finditer(text), *INTL_PHONE.finditer(text)):
        _add_protected(index, match.group(0), vocabulary)
    for match in (*ID_WITH_DIGIT.finditer(text), *EMAIL.finditer(text)):
        _add_protected(index, match.group(0), vocabulary)
    for match in (*URL.finditer(text), *HOST.finditer(text)):
        _add_protected(index, match.group(1), vocabulary)
    for name in (*_signoff_names(text), *_proper_nouns(text)):
        _add_protected(index, name, vocabulary)
    for word in tokens(text):
        if len(word) >= 4 and word not in COMMON_WORDS and word not in vocabulary:
            index.rare_tokens.add(word)


def build_source_index(sources: list[EmailMessage], vocabulary: frozenset[str],
                       nlp_entities: Iterable[str] = ()) -> SourceIndex:
    """Index source records for the gates. ``nlp_entities`` are extra protected spans
    (Presidio results), supplied by the caller so this module stays standard-library only."""
    index = SourceIndex()
    for record in sources:
        for address in (record.from_addr, *record.to, *record.cc):
            _add_protected(index, address, vocabulary)
            local = address.split("@", 1)[0]
            for part in re.split(r"[._+'-]", local):
                _add_protected(index, part, vocabulary)
        for text in (record.subject, record.body_text):
            _index_text(index, text, vocabulary)
    for entity in nlp_entities:
        index.entity_count += 1
        _add_protected(index, entity, vocabulary)
    return index


def build_text_index(texts: list[str], vocabulary: frozenset[str],
                     nlp_entities: Iterable[str] = ()) -> SourceIndex:
    """The same index over free text (for example a quarantined correction)."""
    index = SourceIndex()
    for text in texts:
        _index_text(index, text, vocabulary)
    for entity in nlp_entities:
        index.entity_count += 1
        _add_protected(index, entity, vocabulary)
    return index


def _contains_phrase(haystack: str, phrase: str) -> bool:
    return f" {phrase} " in haystack


def leakage_codes(texts: list[str], index: SourceIndex) -> dict[str, int]:
    """Gate one generated case (all of its text fields). Returns ``{code: count}``."""
    codes: dict[str, int] = {}

    def hit(code: str) -> None:
        codes[code] = codes.get(code, 0) + 1

    for text in texts:
        text = canonical_text(text)
        normalized = " ".join(tokens(text))
        seq = normalized.split()
        if not seq:
            continue
        padded = f" {normalized} "
        if normalized in index.exact:
            hit("EXACT_DUPLICATE")
        if _shingles(seq, SPAN_TOKENS) & index.spans:
            hit("SOURCE_SPAN_COPIED")
        mine = _shingles(seq, SHINGLE_TOKENS)
        if mine and any(len(mine & other) / len(mine | other) >= JACCARD_LIMIT
                        for other in index.shingle_sets if other):
            hit("SOURCE_SHINGLE_OVERLAP")
        for phrase in index.protected_phrases:
            if _contains_phrase(padded, phrase):
                hit("PROTECTED_STRING_SURVIVED")
        for run in NUMBER_RUN.finditer(text):
            digits = re.sub(r"\D", "", run.group(0))
            if any(value in digits for value in index.protected_digits):
                hit("PROTECTED_STRING_SURVIVED")
        for word in set(seq):
            if word in index.rare_tokens:
                hit("RARE_SOURCE_TOKEN")
    return codes


def identifier_codes(texts: list[str]) -> dict[str, int]:
    """The Phase 1 identifier/secret detectors over every generated text field."""
    codes: dict[str, int] = {}
    for text in texts:
        for code in scan_text(text):
            codes[code] = codes.get(code, 0) + 1
    return codes


def copying_codes(texts: list[str], sources: list[str]) -> dict[str, int]:
    """Copying-only gate (used for explicit synthetic declarations and corrections)."""
    index = SourceIndex()
    for text in sources:
        normalized = _strip_boilerplate(text)
        seq = normalized.split()
        if seq:
            index.exact.add(normalized)
            index.spans |= _shingles(seq, SPAN_TOKENS)
            index.shingle_sets.append(_shingles(seq, SHINGLE_TOKENS))
    found = leakage_codes(texts, index)
    return {k: v for k, v in found.items()
            if k in ("EXACT_DUPLICATE", "SOURCE_SPAN_COPIED", "SOURCE_SHINGLE_OVERLAP")}
