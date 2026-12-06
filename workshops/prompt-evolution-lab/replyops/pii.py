# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Optional local PII detection with Presidio (lazy import, offline only).

Presidio is imported only when conversion runs, so the ``replyops`` package still loads in an
environment without it (for example the Hermes environment). Conversion refuses to run without
it (``PRESIDIO_UNAVAILABLE``): the detector is part of a mandatory gate, not a best effort.

Offline guarantees:

* the spaCy model (``en_core_web_sm``) must already be installed as a package; Presidio's own
  auto-download is never reached because availability is checked first;
* only the recognizers listed here are registered. Presidio's e-mail and URL recognizers are
  left out because they call ``tldextract``, which may fetch the public-suffix list over the
  network; the standard-library detectors in :mod:`replyops.validation` cover those instead.

Detection is heuristic. Presidio's own documentation warns that it cannot find all sensitive
information; a clean result is not proof of anonymity.
"""

from __future__ import annotations

import functools
from importlib import metadata
from typing import Any

from .errors import ReplyOpsError

MODEL = "en_core_web_sm"
# Spans that become protected strings when found in source text.
NAME_ENTITIES = ("PERSON", "LOCATION", "ORGANIZATION", "NRP")
# Entity types that fail a generated case outright wherever they appear.
HIGH_RISK_ENTITIES = ("CREDIT_CARD", "US_SSN", "IBAN_CODE", "IP_ADDRESS", "PHONE_NUMBER",
                      "CRYPTO")
MIN_SCORE = 0.4
# spaCy labels with no Presidio entity (numbers, products, events, ...): not used here.
IGNORED_SPACY_LABELS = ("CARDINAL", "ORDINAL", "QUANTITY", "PERCENT", "MONEY", "PRODUCT",
                        "LAW", "LANGUAGE", "WORK_OF_ART", "EVENT")


def backend_info() -> dict[str, Any]:
    """Versions of the detector stack (``None`` where not installed)."""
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
        return "presidio-analyzer or spaCy is not installed"
    if not spacy.util.is_package(MODEL):
        return f"the spaCy model {MODEL} is not installed (it is never downloaded at runtime)"
    return None


def require() -> None:
    reason = unavailable_reason()
    if reason is not None:
        raise ReplyOpsError("PRESIDIO_UNAVAILABLE",
                            "Conversion needs the local Presidio detector: " + reason + ".")


@functools.cache
def analyzer():
    require()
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
                             labels_to_ignore=IGNORED_SPACY_LABELS))
    nlp.load()
    registry = RecognizerRegistry(supported_languages=["en"])
    for recognizer in (SpacyRecognizer(supported_entities=list(NAME_ENTITIES)),
                       CreditCardRecognizer(), UsSsnRecognizer(), IbanRecognizer(),
                       IpRecognizer(), PhoneRecognizer(), CryptoRecognizer()):
        registry.add_recognizer(recognizer)
    return AnalyzerEngine(registry=registry, nlp_engine=nlp, supported_languages=["en"])


def detect(text: str) -> list[tuple[str, str]]:
    """``(entity_type, matched_text)`` pairs. Callers keep the text inside the boundary."""
    if not text.strip():
        return []
    results = analyzer().analyze(text, language="en",
                                 entities=[*NAME_ENTITIES, *HIGH_RISK_ENTITIES])
    return [(r.entity_type, text[r.start:r.end]) for r in results if r.score >= MIN_SCORE]


def high_risk_codes(texts: list[str]) -> dict[str, int]:
    """``{PII_<ENTITY>: count}`` for high-risk entities in generated text (no values)."""
    codes: dict[str, int] = {}
    for text in texts:
        for entity, _ in detect(text):
            if entity in HIGH_RISK_ENTITIES:
                code = f"PII_{entity}"
                codes[code] = codes.get(code, 0) + 1
    return codes


def source_entities(texts: list[str]) -> list[str]:
    """Every name-like or high-risk span in source text (protected strings)."""
    return [value for text in texts for _, value in detect(text)]
