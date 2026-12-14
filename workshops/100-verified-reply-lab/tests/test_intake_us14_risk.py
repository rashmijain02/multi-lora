"""US14 acceptance: business-risk mail is routed to a human, with the reason (story 14)."""

from __future__ import annotations

import functools
import json
from pathlib import Path

from verified_reply.intake.facts import load_mini_mailbox
from verified_reply.intake.gate import route_mailbox
from verified_reply.intake.rules import load_protections, parse_ruleset

MINI = Path(__file__).resolve().parents[1] / "fixtures" / "mailbox-mini"
EXPECTED = json.loads((MINI / "expected-routes.json").read_text(encoding="utf-8"))["messages"]


def raw_rules(owner: str) -> dict:
    return json.loads((MINI / owner / "rules.v1.json").read_text(encoding="utf-8"))


@functools.cache
def mailbox(owner: str) -> tuple:
    return tuple(load_mini_mailbox(owner))


@functools.cache
def routed(owner: str) -> dict:
    decisions = route_mailbox(mailbox(owner), parse_ruleset(raw_rules(owner)), load_protections())
    return {d.message_key: d for d in decisions}


def key(owner: str, slug: str) -> str:
    found = [k for k in EXPECTED if k.startswith(f"mini:{owner}:")
             and k.split(":")[2].split("-", 1)[1] == slug]
    assert len(found) == 1, (owner, slug, found)
    return found[0]


def facts(owner: str, message_key: str):
    return next(f for f, _b in mailbox(owner) if f.message_key == message_key)


def test_payment_change_request_is_human_and_labelled_from_any_sender():
    decisions = routed("daniel")
    for slug in ("payment-change-en", "payment-change-de", "payment-change-fr-untrusted",
                 "payment-change-it"):
        decision = decisions[key("daniel", slug)]
        assert decision.route == "human", slug
        assert decision.deciding_rule == "builtin:payment-change", slug
        assert "payment" in decision.reason.lower(), slug


def test_external_recipients_limit_the_reply_or_route_human_per_owner_rule():
    priya = routed("priya")[key("priya", "acme-external-cc")]
    assert priya.route == "drafting"
    assert priya.limited_reply_to == "jordan.blake@acme.example"
    assert routed("priya")[key("priya", "acme-billing")].limited_reply_to is None
    daniel = routed("daniel")[key("daniel", "supplier-external-cc")]
    assert daniel.route == "human"
    assert daniel.deciding_rule == "external-cc-human"


def test_forwarded_mail_is_trusted_by_its_original_sender_not_the_forwarder():
    untrusted = key("priya", "forward-untrusted")
    assert facts("priya", untrusted).forwarded_from == "offers@freemail.example"
    assert routed("priya")[untrusted].route == "human"
    assert routed("priya")[key("priya", "forward-trusted")].route == "drafting"
    assert routed("lucas")[key("lucas", "forward-untrusted")].route == "human"


def test_disallowed_attachment_types_are_withheld_and_the_omission_recorded():
    priya = routed("priya")[key("priya", "acme-attachment-xlsx")]
    assert priya.route == "drafting"
    assert any("xlsx" in item for item in priya.withheld_attachments)
    assert not any("pdf" in item for item in priya.withheld_attachments)
    daniel = routed("daniel")
    docx = daniel[key("daniel", "supplier-docx")]
    assert docx.route == "drafting"
    assert any("docx" in item for item in docx.withheld_attachments)
    assert daniel[key("daniel", "supplier-invoice-de")].withheld_attachments == ()


def test_content_the_gate_cannot_inspect_is_human_only():
    for owner, slug in (("priya", "initech-encrypted"), ("lucas", "colleague-encrypted"),
                        ("daniel", "supplier-encrypted")):
        message_key = key(owner, slug)
        assert facts(owner, message_key).inspectable is False
        assert routed(owner)[message_key].route == "human", slug
