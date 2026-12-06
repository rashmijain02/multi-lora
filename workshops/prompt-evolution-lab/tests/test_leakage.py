# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 3 leakage gates in isolation: copying, protected strings, distinctiveness, abstraction
allowlist, and the optional Presidio detector (planted controls, codes only)."""

from __future__ import annotations

import json

import pytest
from phase3_fixtures import PLANTED_NAME, PLANTED_PHONE, PLANTED_PHRASE

from replyops import leakage, pii, synthesis
from replyops.errors import ReplyOpsError
from replyops.records import EmailMessage

needs_presidio = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")
VOCAB = synthesis.template_vocabulary()


def message(body: str, sender: str = "rowan.pike@harbor-supplies.test",
            subject: str = "Delivery window for order 88231") -> EmailMessage:
    return EmailMessage(
        account_id="a", source_id="imp-x", message_id="<s1@mailbox.replyops.test>",
        thread_id="<s1@mailbox.replyops.test>", in_reply_to=None, references=(),
        direction="inbound", from_addr=sender, to=("owner@mailbox.replyops.test",), cc=(),
        sent_at="2026-10-01T09:00:00+00:00", imported_at="2026-10-01T09:00:00+00:00",
        subject=subject, body_text=body, record_number=1).with_digest()


SOURCE = message(f"Hello,\n\nPlease note {PLANTED_PHRASE}. Call {PLANTED_PHONE}.\n\n"
                 f"Kind regards,\n{PLANTED_NAME}")


def index():
    return leakage.build_source_index([SOURCE], VOCAB)


def test_clean_template_text_passes():
    assert leakage.leakage_codes(["Thank you for your message. Order SYN-12345 is packed."],
                                 index()) == {}


def test_twelve_token_span_is_copying_but_eleven_is_not():
    words = PLANTED_PHRASE.split()
    twelve = " ".join(words[:12])
    eleven = " ".join(words[:11])
    assert "SOURCE_SPAN_COPIED" in leakage.leakage_codes([f"Remark: {twelve}."], index())
    codes = leakage.copying_codes([f"Remark: {eleven}."], [SOURCE.body_text])
    assert "SOURCE_SPAN_COPIED" not in codes


def test_shingle_jaccard_threshold_and_exact_duplicate():
    assert "EXACT_DUPLICATE" in leakage.copying_codes([SOURCE.body_text], [SOURCE.body_text])
    words = SOURCE.body_text.split()
    paraphrase = " ".join(words[: len(words) // 2 + 6])
    assert "SOURCE_SHINGLE_OVERLAP" in leakage.copying_codes([paraphrase], [SOURCE.body_text])
    assert leakage.copying_codes(["An unrelated sentence about the weather today."],
                                 [SOURCE.body_text]) == {}


@pytest.mark.parametrize("leak", [
    "Quinlan", "Okonkwo-Brightwater", "rowan", "harbor-supplies.test", "88231",
    "+44 (7911) 123-456",  # reformatted phone: digits still match
])
def test_planted_identifiers_are_protected(leak):
    codes = leakage.leakage_codes([f"Hello there, {leak} sends regards."], index())
    assert codes.get("PROTECTED_STRING_SURVIVED", 0) + codes.get("RARE_SOURCE_TOKEN", 0) >= 1


def test_rare_source_token_is_distinctive_but_template_words_are_not():
    assert "RARE_SOURCE_TOKEN" in leakage.leakage_codes(["The zephyrton team says hi."],
                                                        index())
    # "carrier" is in the source but also in the independently authored templates.
    rich = leakage.build_source_index([message("The carrier is busy.")], VOCAB)
    assert leakage.leakage_codes(["Checking with the carrier."], rich) == {}


def test_gate_results_are_codes_and_counts_only():
    codes = leakage.leakage_codes([f"{PLANTED_NAME} {PLANTED_PHRASE} {PLANTED_PHONE}"], index())
    dumped = json.dumps(codes)
    assert codes and all(isinstance(v, int) for v in codes.values())
    for secret in ("Quinlan", "heliotrope", "7911"):
        assert secret not in dumped


# ---- abstraction allowlist ------------------------------------------------------------------
def test_abstraction_returns_only_allowlisted_enums():
    spec, exclusion = synthesis.abstract_family([SOURCE])
    assert exclusion is None and synthesis.validate_spec(spec) == []
    dumped = json.dumps(spec).lower()
    for word in ("quinlan", "heliotrope", "zephyrton", "88231", "7911", "rowan", "harbor"):
        assert word not in dumped


@pytest.mark.parametrize("spec", [
    {"intent": "order_status", "actions": ["acknowledge"], "tone": "neutral",
     "prior_turns": 0, "length": "short", "missing_detail": False, "followup_after": False,
     "language": "en", "customer": "Quinlan"},                       # extra field
    {"intent": "Order for Quinlan", "actions": ["acknowledge"], "tone": "neutral",
     "prior_turns": 0, "length": "short", "missing_detail": False, "followup_after": False,
     "language": "en"},                                              # free-text value
    {"intent": "order_status", "actions": ["acknowledge", "call +44 7911"], "tone": "neutral",
     "prior_turns": 0, "length": "short", "missing_detail": False, "followup_after": False,
     "language": "en"},                                              # free-text action
    {"intent": "order_status", "actions": ["acknowledge"], "tone": "neutral",
     "prior_turns": 7, "length": "short", "missing_detail": 0, "followup_after": False,
     "language": "en"},                                              # out of range / type
])
def test_spec_validation_rejects_anything_outside_the_allowlist(spec):
    assert synthesis.validate_spec(spec)


def test_unsupported_language_and_unresolved_scenarios_are_excluded():
    german = message("Sehr geehrte Damen und Herren, können Sie mir bitte die Lieferzeit für "
                     "unsere Bestellung über die Größe nennen? Grüße aus Köln", subject="Frage")
    assert synthesis.abstract_family([german]) == (None, "UNSUPPORTED_LANGUAGE")
    vague = message("FYI, see below from the team.", subject="FYI")
    assert synthesis.abstract_family([vague]) == (None, "SCENARIO_UNRESOLVED")


# ---- Presidio --------------------------------------------------------------------------------
@needs_presidio
def test_presidio_detects_high_risk_entities_and_names():
    codes = pii.high_risk_codes([f"Card 4111 1111 1111 1111, call {PLANTED_PHONE}."])
    assert codes.get("PII_CREDIT_CARD") and codes.get("PII_PHONE_NUMBER")
    entities = pii.source_entities([f"Regards, {PLANTED_NAME} at Brightwater Logistics Ltd."])
    assert PLANTED_NAME in entities
    assert pii.high_risk_codes(["Call 555-0142 about order SYN-12345 (EUR 3,376)."]) == {}


def test_presidio_is_required_and_never_downloaded(monkeypatch):
    import spacy

    monkeypatch.setattr(spacy.util, "is_package", lambda name: False)
    pii.analyzer.cache_clear()
    try:
        with pytest.raises(ReplyOpsError) as err:
            pii.require()
        assert err.value.code == "PRESIDIO_UNAVAILABLE"
    finally:
        pii.analyzer.cache_clear()
