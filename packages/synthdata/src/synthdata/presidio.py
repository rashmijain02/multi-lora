"""Optional Presidio detector (English model only, offline, lazily imported).

Mirrors ``workshops/090-prompt-evolution-lab/replyops/pii.py``: availability is checked before
anything is loaded, so Presidio's own model auto-download is never reached; only the listed
recognizers are registered. Presidio's e-mail and URL recognizers are left out because they call
``tldextract``, which may fetch the public-suffix list over the network; the standard-library
:class:`synthdata.detect.PatternDetector` covers those.

Only the English spaCy model is used. For text in other languages the detector returns nothing
and counts the skip in ``scope.stats["presidio_skipped_non_english"]``: callers must report that
coverage is English-only rather than imply otherwise.
"""

from __future__ import annotations

import functools
import re
from importlib import metadata
from typing import Any

from ._text import fold
from .detect import PRIORITY_PRESIDIO, Span, person_key, split_person

MODEL = "en_core_web_sm"
NAME_ENTITIES = ("PERSON", "LOCATION", "ORGANIZATION", "NRP")
HIGH_RISK_ENTITIES = ("CREDIT_CARD", "US_SSN", "IBAN_CODE", "IP_ADDRESS", "PHONE_NUMBER",
                      "CRYPTO")
MIN_SCORE = 0.4
IGNORED_SPACY_LABELS = ("CARDINAL", "ORDINAL", "QUANTITY", "PERCENT", "MONEY", "PRODUCT",
                        "LAW", "LANGUAGE", "WORK_OF_ART", "EVENT", "DATE", "TIME")
TYPE_MAP = {"PERSON": "PERSON", "LOCATION": "LOCATION", "ORGANIZATION": "ORG"}
# spaCy's small English model tags many business phrases ("Supervisory Board", subject lines)
# as ORGANIZATION, so organizations are left to the caller's dictionary by default.
DEFAULT_TYPES = ("PERSON", "LOCATION")
# Words the small English model often tags as names or organizations in business mail.
STOPWORDS = frozenset("""
iban bic swift vat ceo cfo cto coo hr it hse capex opex kpi faq pdf eta etd q1 q2 q3 q4 team
hello hi dear thanks regards best cheers fyi asap re fw fwd subject from to cc sent date
""".split())


def backend_info() -> dict[str, Any]:
    info: dict[str, Any] = {"backend": "presidio"}
    for name in ("presidio-analyzer", "spacy", "en-core-web-sm"):
        try:
            info[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            info[name] = None
    return info


def unavailable_reason() -> str | None:
    """``None`` if Presidio and the pinned spaCy model can be used offline."""
    try:
        import presidio_analyzer  # noqa: F401
        import spacy
    except ImportError:
        return "presidio-analyzer or spaCy is not installed (install the 'presidio' extra)"
    if not spacy.util.is_package(MODEL):
        return f"the spaCy model {MODEL} is not installed (it is never downloaded at runtime)"
    return None


def available() -> bool:
    return unavailable_reason() is None


@functools.cache
def analyzer():
    reason = unavailable_reason()
    if reason is not None:
        from .render import SynthdataError

        raise SynthdataError("PRESIDIO_UNAVAILABLE", reason)
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NerModelConfiguration, SpacyNlpEngine
    from presidio_analyzer.predefined_recognizers import (
        CreditCardRecognizer,
        CryptoRecognizer,
        IbanRecognizer,
        IpRecognizer,
        PhoneRecognizer,
        SpacyRecognizer,
        UsSsnRecognizer,
    )

    nlp = SpacyNlpEngine(models=[{"lang_code": "en", "model_name": MODEL}],
                         ner_model_configuration=NerModelConfiguration(
                             labels_to_ignore=list(IGNORED_SPACY_LABELS)))
    nlp.load()
    registry = RecognizerRegistry(supported_languages=["en"])
    for recognizer in (SpacyRecognizer(supported_entities=list(NAME_ENTITIES)),
                       CreditCardRecognizer(), UsSsnRecognizer(), IbanRecognizer(),
                       IpRecognizer(), PhoneRecognizer(), CryptoRecognizer()):
        registry.add_recognizer(recognizer)
    return AnalyzerEngine(registry=registry, nlp_engine=nlp, supported_languages=["en"])


def analyze(text: str, entities: tuple[str, ...]) -> list[tuple[str, int, int, float]]:
    if not text.strip():
        return []
    return [(r.entity_type, r.start, r.end, r.score)
            for r in analyzer().analyze(text, language="en", entities=list(entities))
            if r.score >= MIN_SCORE]


def _plausible(value: str, type_: str) -> bool:
    words = fold(value).split()
    if not words or not re.search(r"[^\W\d_]", value) or len(value.strip()) < 3:
        return False
    if all(w.strip(".,&") in STOPWORDS for w in words):
        return False
    if type_ in ("ORG", "LOCATION") and value.isupper() and len(value) <= 6:
        return False
    return not re.fullmatch(r"[\d\W]+", value)


class PresidioDetector:
    """PERSON, LOCATION, and ORGANIZATION spans from Presidio's spaCy recognizer (English)."""

    name = "presidio"

    def __init__(self, lang: str = "en", *, types: tuple[str, ...] = DEFAULT_TYPES) -> None:
        if lang != "en":
            raise ValueError("only the English model is supported")
        self.lang = lang
        self.types = tuple(t for t in TYPE_MAP if TYPE_MAP[t] in types or t in types)

    @staticmethod
    def available() -> bool:
        return available()

    @staticmethod
    def unavailable_reason() -> str | None:
        return unavailable_reason()

    def find(self, text: str, *, lang: str | None = None, scope: Any = None) -> list[Span]:
        if lang not in (None, "en"):
            if scope is not None:
                scope.stats["presidio_skipped_non_english"] += 1
            return []
        out = []
        for entity, start, end, score in analyze(text, self.types):
            type_ = TYPE_MAP[entity]
            value = text[start:end].strip()
            start = text.index(value, start) if value else start
            end = start + len(value)
            if not _plausible(value, type_):
                continue
            if type_ == "PERSON":
                first, last = split_person(value)
                key = (scope.name_parts.get(fold(value)) if scope is not None and " " not in
                       value else None) or person_key(first, last)
                attrs: tuple = (("first", first), ("last", last))
                form = "last_first" if "," in value else ("part" if " " not in value
                                                          else "first_last")
                if form == "part" and key == person_key(first, last):
                    form = "signoff"
            else:
                key = f"{type_}:" + " ".join(fold(value).split())
                attrs, form = (), ""
            out.append(Span(start, end, type_, value, self.name, key, PRIORITY_PRESIDIO, form,
                            attrs + (("score", round(score, 2)),)))
        return out


def high_risk_codes(texts: list[str], *, ignore: frozenset[str] | set[str] = frozenset()
                    ) -> dict[str, int]:
    """``{PII_<ENTITY>: count}`` for high-risk Presidio entities (values never returned).

    ``ignore`` holds strings known to be fictional (for example generated fake values); a hit
    inside one of them is not counted.
    """
    codes: dict[str, int] = {}
    for text in texts:
        for entity, start, end, _ in analyze(text, HIGH_RISK_ENTITIES):
            value = text[start:end]
            if any(value in v or v in value for v in ignore if v):
                continue
            code = f"PII_{entity}"
            codes[code] = codes.get(code, 0) + 1
    return codes


def source_entities(texts: list[str]) -> list[str]:
    """Name-like and high-risk spans in source text (extra protected strings for leakage)."""
    out = []
    for text in texts:
        for _, start, end, _ in analyze(text, (*NAME_ENTITIES, *HIGH_RISK_ENTITIES)):
            out.append(text[start:end])
    return out
