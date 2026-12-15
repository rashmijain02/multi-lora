"""Leakage gates: reason codes and counts only, never the matched text.

Reimplements the gates of Workshop 9 (``workshops/090-prompt-evolution-lab/replyops/leakage.py``,
``docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md`` section 5) as a domain-free library:

* **Protected strings** (``PROTECTED_STRING_SURVIVED``): every original value in an
  :class:`~synthdata.entities.EntityMap` (people also by each name part of at least
  ``MIN_PROTECTED_CHARS`` characters, e-mail addresses also by their local-part pieces), plus an
  independent pattern scan of the sources (phone and account numbers compared as digit strings,
  e-mail addresses, hosts, bank and company identifiers, reference numbers, sign-off names).
  Words in :data:`COMMON_WORDS` or the caller's ``vocabulary`` are never protected on their own.
* **Copying** (optional): a shared normalized span of ``SPAN_TOKENS`` (12) tokens
  (``SOURCE_SPAN_COPIED``), a 5-token-shingle Jaccard of at least ``JACCARD_LIMIT`` (0.30)
  (``SOURCE_SHINGLE_OVERLAP``), or an exact normalized duplicate (``EXACT_DUPLICATE``).
  Scrubbing keeps prose by design, so callers that scrub (rather than synthesize) leave this off.
* **Rare tokens** (optional): a distinctive source token reappearing (``RARE_SOURCE_TOKEN``).

Comparison happens after :func:`synthdata._text.canonical_text` (NFKC, ignorables removed,
accents and common homoglyphs folded). This is heuristic string matching, not an anonymity
guarantee. High-risk Presidio checks live in :func:`synthdata.presidio.high_risk_codes`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ._text import COMMON_WORDS, canonical_text, tokens
from .detect import PatternDetector, signoff_names, split_person

SPAN_TOKENS = 12
SHINGLE_TOKENS = 5
JACCARD_LIMIT = 0.30
MIN_PROTECTED_CHARS = 3
MIN_PROTECTED_DIGITS = 7
NUMBER_RUN = re.compile(r"\+?\d[\d ().\-/]{5,40}\d")
PART_TYPES = ("PERSON", "ADDRESS")
# Single-word values of these types are names: compared in their original case (see SourceIndex).
WORD_TYPES = ("PERSON", "LOCATION", "ORG", "ADDRESS")
CASED = re.compile(r"[A-Za-z0-9]+")
DIGIT_TYPES = ("PHONE", "IBAN", "VAT_ID", "REGISTER_ID", "ID")

# COMMON_WORDS (the Workshop 9 list) lives in _text so detectors can use it too.


def _shingles(seq: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(seq[i:i + n]) for i in range(len(seq) - n + 1)}


@dataclass
class SourceIndex:
    """Normalized source material, held in memory only and never persisted or reported.

    ``protected_words`` holds single-word names (and name parts) in their original case. With
    ``case_sensitive_words`` (the default) they count only when they reappear capitalized as in
    the source, because scrubbing keeps prose and a name part such as "Rose" or a sign-off such
    as "Internal" is an ordinary word in lower case. Set it to False for Workshop 9's casefolded
    behaviour (``replyops/leakage.py``), which suits fully synthesized text.
    """

    protected_phrases: dict[str, str] = field(default_factory=dict)
    protected_words: dict[str, str] = field(default_factory=dict)
    protected_digits: dict[str, str] = field(default_factory=dict)
    exact: set[str] = field(default_factory=set)
    spans: set[tuple[str, ...]] = field(default_factory=set)
    shingle_sets: list[set[tuple[str, ...]]] = field(default_factory=list)
    rare_tokens: set[str] = field(default_factory=set)
    vocabulary: frozenset[str] = frozenset()
    case_sensitive_words: bool = True

    @property
    def counts(self) -> dict[str, int]:
        return {"protected_strings": len(self.protected_phrases) + len(self.protected_words)
                + len(self.protected_digits), "rare_tokens": len(self.rare_tokens),
                "source_texts": len(self.shingle_sets)}

    def _word(self, word: str, type_: str) -> None:
        folded = word.casefold()
        if (len(folded) < MIN_PROTECTED_CHARS or folded in COMMON_WORDS
                or folded in self.vocabulary or word.isdigit()):
            return
        if self.case_sensitive_words and word[:1].isupper():
            self.protected_words.setdefault(word, type_)
        else:
            self.protected_phrases.setdefault(folded, type_)

    def protect(self, type_: str, value: str, *, parts: bool = False) -> None:
        value = canonical_text(value or "")
        words = tokens(value)
        if not words:
            return
        digits = re.sub(r"\D", "", value)
        if len(digits) >= MIN_PROTECTED_DIGITS and type_ in (*DIGIT_TYPES, "OTHER"):
            self.protected_digits.setdefault(digits, type_)
            national = re.match(r"\s*\+\d{1,3}[\s.\-/]*(.*)", value)
            if type_ == "PHONE" and national:
                rest = re.sub(r"\D", "", national.group(1))
                if len(rest) >= MIN_PROTECTED_DIGITS:
                    # The same number written nationally (0471 ... for +49 471 ...).
                    self.protected_digits.setdefault(rest, type_)
        cased = CASED.findall(value)
        if len(words) == 1:
            word = words[0]
            if len(word) < MIN_PROTECTED_CHARS and not any(c.isdigit() for c in word):
                return
            if word in COMMON_WORDS or word in self.vocabulary:
                return
            if type_ in WORD_TYPES and word.isdigit():
                return
            if type_ in WORD_TYPES and cased and not any(c.isdigit() for c in word):
                self._word(cased[0], type_)
                return
        self.protected_phrases.setdefault(" ".join(words), type_)
        if parts and len(words) > 1:
            for word in cased:
                self._word(word, type_)


@dataclass
class LeakageResult:
    codes: dict[str, int] = field(default_factory=dict)
    by_type: dict[str, int] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.codes


def build_index(
    sources: Iterable[str],
    *,
    entity_map: Any = None,
    extra_protected: Iterable[tuple[str, str]] = (),
    scan_patterns: bool = True,
    vocabulary: frozenset[str] = frozenset(),
    rare_tokens: bool = False,
    case_sensitive_words: bool = True,
) -> SourceIndex:
    """Index the source texts (and an EntityMap's originals) for :func:`check`."""
    index = SourceIndex(vocabulary=vocabulary, case_sensitive_words=case_sensitive_words)
    sources = [canonical_text(s or "") for s in sources]
    if entity_map is not None:
        for entity in entity_map.entities.values():
            for original in entity.originals:
                index.protect(entity.type, original, parts=entity.type in PART_TYPES)
                if entity.type == "EMAIL":
                    local = original.split("@", 1)[0]
                    for piece in re.split(r"[._+'-]", local):
                        index.protect("EMAIL", piece)
            if entity.type == "PERSON":
                index.protect("PERSON", f"{entity.first} {entity.last}", parts=True)
        for first, last in getattr(entity_map, "people", {}).values():
            index.protect("PERSON", f"{first} {last}", parts=True)
    for type_, value in extra_protected:
        index.protect(type_, value, parts=type_ in PART_TYPES)
    detector = PatternDetector(("EMAIL", "URL", "DOMAIN", "PHONE", "IBAN", "BIC", "VAT_ID",
                                "REGISTER_ID", "ID"))
    for text in sources:
        seq = " ".join(tokens(text)).split()
        if seq:
            index.exact.add(" ".join(seq))
            index.spans |= _shingles(seq, SPAN_TOKENS)
            index.shingle_sets.append(_shingles(seq, SHINGLE_TOKENS))
        if scan_patterns:
            for span in detector.find(text):
                index.protect(span.type, span.text)
                if span.type == "EMAIL":
                    for piece in re.split(r"[._+'-]", span.text.split("@", 1)[0]):
                        index.protect("EMAIL", piece)
            for _, _, name in signoff_names(text):
                first, last = split_person(name) if (" " in name or "," in name) else (name, "")
                index.protect("PERSON", f"{first} {last}", parts=True)
        if rare_tokens:
            for word in tokens(text):
                if len(word) >= 4 and word not in COMMON_WORDS and word not in vocabulary:
                    index.rare_tokens.add(word)
    return index


def check(outputs: Iterable[str], index: SourceIndex, *, copying: bool = False,
          rare: bool = False, ignore: Iterable[str] = ()) -> LeakageResult:
    """Gate generated or scrubbed text against the source index.

    ``ignore`` lists strings known to be fictional (for example the fake values that were
    inserted); protected phrases that only occur inside them are not counted.
    """
    result = LeakageResult()
    ignored = [" ".join(tokens(v)) for v in ignore if v]
    ignored_raw = [re.compile(re.escape(canonical_text(v)), re.IGNORECASE)
                   for v in ignore if v and len(v) >= MIN_PROTECTED_CHARS]

    def hit(code: str, type_: str | None = None) -> None:
        result.codes[code] = result.codes.get(code, 0) + 1
        if type_:
            result.by_type[type_] = result.by_type.get(type_, 0) + 1

    for text in outputs:
        text = canonical_text(text or "")
        normalized = " ".join(tokens(text))
        seq = normalized.split()
        if not seq:
            continue
        padded = f" {normalized} "
        masked = padded
        for value in ignored:
            if value:
                masked = masked.replace(f" {value} ", " \x00 ")
        if index.protected_words:
            cased = text
            for rx in ignored_raw:
                cased = rx.sub(" ", cased)
            words = set(CASED.findall(cased))
            for word, type_ in index.protected_words.items():
                if word in words or word.upper() in words:
                    hit("PROTECTED_STRING_SURVIVED", type_)
        if copying:
            if normalized in index.exact:
                hit("EXACT_DUPLICATE")
            if _shingles(seq, SPAN_TOKENS) & index.spans:
                hit("SOURCE_SPAN_COPIED")
            mine = _shingles(seq, SHINGLE_TOKENS)
            if mine and any(len(mine & other) / len(mine | other) >= JACCARD_LIMIT
                            for other in index.shingle_sets if other):
                hit("SOURCE_SHINGLE_OVERLAP")
        for phrase, type_ in index.protected_phrases.items():
            if f" {phrase} " in masked:
                hit("PROTECTED_STRING_SURVIVED", type_)
        for run in NUMBER_RUN.finditer(text):
            digits = re.sub(r"\D", "", run.group(0))
            for value, type_ in index.protected_digits.items():
                if value in digits:
                    hit("PROTECTED_STRING_SURVIVED", type_)
                    break
        if rare:
            for word in set(seq):
                if word in index.rare_tokens:
                    hit("RARE_SOURCE_TOKEN")
    return result
