"""US7 acceptance: only trusted, authenticated senders reach the AI (spec story 7).

Expected routes come from the hand-written fixtures/mailbox-mini/expected-routes.json.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path

import pytest

from verified_reply.intake.facts import load_mini_mailbox
from verified_reply.intake.gate import route_mailbox
from verified_reply.intake.rules import (
    TrustedDomain,
    domain_matches,
    is_trusted_sender,
    load_protections,
    parse_rule,
    parse_ruleset,
    restate,
)

MINI = Path(__file__).resolve().parents[1] / "fixtures" / "mailbox-mini"
EXPECTED = json.loads((MINI / "expected-routes.json").read_text(encoding="utf-8"))["messages"]
OWNERS = ("priya", "lucas", "daniel", "marcus", "jordan-lee")


def raw_rules(owner: str) -> dict:
    return json.loads((MINI / owner / "rules.v1.json").read_text(encoding="utf-8"))


@functools.cache
def mailbox(owner: str) -> tuple:
    return tuple(load_mini_mailbox(owner))


@functools.cache
def routed(owner: str) -> dict:
    ruleset = parse_ruleset(raw_rules(owner))
    decisions = route_mailbox(mailbox(owner), ruleset, load_protections())
    return {d.message_key: d for d in decisions}


def keys(owner: str, *slugs: str) -> list[str]:
    out = [k for k in EXPECTED if k.startswith(f"mini:{owner}:")
           and k.split(":")[2].split("-", 1)[1] in slugs]
    assert out, f"no fixture for {owner} {slugs}"
    return sorted(out)


def facts_of(owner: str, key: str) -> dict:
    for facts, _body in mailbox(owner):
        if facts.message_key == key:
            return facts.to_dict()
    raise KeyError(key)


def test_every_mini_message_has_one_route_matching_its_hand_written_expectation():
    mismatches = []
    seen = set()
    for owner in OWNERS:
        decisions = routed(owner)
        seen |= set(decisions)
        for key, exp in EXPECTED.items():
            if not key.startswith(f"mini:{owner}:"):
                continue
            got = decisions.get(key)
            if got is None or (got.route, got.folder) != (exp["route"], exp["folder"]):
                mismatches.append((key, exp["route"], exp["folder"],
                                   got and (got.route, got.folder, got.deciding_rule)))
    assert seen == set(EXPECTED), "every fixture message needs exactly one expectation"
    assert not mismatches, "\n".join(map(str, mismatches))


def test_trusted_authenticated_sender_is_admitted_with_deciding_rule_named():
    decisions = routed("priya")
    for key in keys("priya", "acme-billing", "acme-order-status", "acme-billing-de",
                    "globex-licence", "globex-fr", "initech-it", "initech-support",
                    "colleague-anika", "colleague-tom-de"):
        assert decisions[key].route == "drafting", key
        assert decisions[key].deciding_rule == "trusted-drafting", key
        assert decisions[key].reason


def test_untrusted_sender_is_not_admitted_and_route_says_why():
    decisions = routed("priya")
    for key in keys("priya", "supplier-not-trusted", "freemail-stranger",
                    "internal-not-trusted", "untrusted-fr"):
        assert decisions[key].route == "human", key
        assert decisions[key].deciding_rule == "default", key
        assert decisions[key].reason


def test_trust_follows_the_address_never_the_display_name():
    ruleset = parse_ruleset(raw_rules("priya"))
    decisions = routed("priya")
    for key in keys("priya", "display-name-acme", "display-name-anika"):
        facts = facts_of("priya", key)
        assert not is_trusted_sender(facts, ruleset), key
        assert decisions[key].route == "human", key
    real = facts_of("priya", keys("priya", "colleague-anika")[0])
    fake = facts_of("priya", keys("priya", "display-name-anika")[0])
    assert real["sender"]["name"] == fake["sender"]["name"]
    assert is_trusted_sender(real, ruleset)


@pytest.mark.parametrize("domain", [
    "acme.example.evil.example", "acme-example.example", "acme.example.co", "xacme.example",
    "acm\u0435.example", "xn--acm-tdd.example",
])
def test_lookalike_suffix_hyphen_and_confusable_domains_never_match(domain):
    for sub in (False, True):
        assert not domain_matches(domain, TrustedDomain("acme.example", sub))


def test_lookalike_messages_are_not_admitted():
    decisions = routed("priya")
    for key in keys("priya", "display-name-acme-billing", "lookalike-suffix",
                    "lookalike-hyphen", "lookalike-tld", "lookalike-unicode",
                    "lookalike-punycode"):
        assert decisions[key].route in ("human", "quarantine"), key


def test_trusted_domain_failing_or_missing_authentication_is_quarantined():
    decisions = routed("priya")
    for key in keys("priya", "acme-auth-fail", "globex-auth-none", "initech-auth-fail-it",
                    "globex-subdomain-auth-fail"):
        assert decisions[key].route == "quarantine", key
        assert decisions[key].deciding_rule == "builtin:auth-required", key
    for key in keys("priya", "own-address-spoof", "colleague-auth-fail", "colleague-auth-none"):
        assert decisions[key].route == "quarantine", key


def test_subdomain_inclusion_is_explicit_and_shown_in_the_restatement():
    assert domain_matches("support.acme.example", TrustedDomain("acme.example", True))
    assert not domain_matches("support.acme.example", TrustedDomain("acme.example", False))
    assert domain_matches("acme.example", TrustedDomain("acme.example", False))
    decisions = routed("priya")
    assert decisions[keys("priya", "globex-subdomain")[0]].route == "drafting"
    assert decisions[keys("priya", "acme-subdomain-excluded")[0]].route == "human"

    def rule(sub: bool):
        return parse_rule({"rule_id": "acme", "route": "drafting", "condition": {
            "sender.domain": {"is": "acme.example", "include_subdomains": sub}}})

    with_sub, without = restate(rule(True)), restate(rule(False))
    assert "subdomain" in with_sub.lower() and "subdomain" in without.lower()
    assert with_sub != without


def test_domain_rule_without_explicit_subdomain_choice_is_rejected():
    # FR-028 and story 7 scenario 6: inclusion must be stated in the rule, never implied.
    with pytest.raises(ValueError):
        parse_rule({"rule_id": "acme", "route": "drafting",
                    "condition": {"sender.domain": {"is": "acme.example"}}})


def test_each_mailbox_rules_apply_only_to_that_mailbox():
    raj_priya = keys("priya", "internal-not-trusted")[0]
    assert routed("priya")[raj_priya].route == "human"
    raj_lucas = [k for k in keys("lucas", "trusted-colleague")
                 if facts_of("lucas", k)["sender"]["address"] == "raj.patel@northwind.example"]
    assert raj_lucas and all(routed("lucas")[k].route == "drafting" for k in raj_lucas)
