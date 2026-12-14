"""US9 acceptance: sensitive mail is protected by rules no user rule can weaken (story 9)."""

from __future__ import annotations

import copy
import functools
import json
from dataclasses import replace
from pathlib import Path

import pytest

from verified_reply.intake import analysis
from verified_reply.intake.facts import load_mini_mailbox
from verified_reply.intake.gate import route_mailbox, route_message
from verified_reply.intake.rules import RuleError, load_protections, parse_rule, parse_ruleset

WORKSHOP = Path(__file__).resolve().parents[1]
MINI = WORKSHOP / "fixtures" / "mailbox-mini"
EXPECTED = json.loads((MINI / "expected-routes.json").read_text(encoding="utf-8"))["messages"]
OWNERS = ("priya", "lucas", "daniel", "marcus", "jordan-lee")
BUILTIN = ("otp", "password-reset", "security-alert", "bank-alert", "payment-change")
OWNER_PROTECTED = {"daniel": "payroll", "marcus": "legal-privilege", "jordan-lee": "hr-case"}


def raw_rules(owner: str) -> dict:
    return json.loads((MINI / owner / "rules.v1.json").read_text(encoding="utf-8"))


@functools.cache
def mailbox(owner: str) -> tuple:
    return tuple(load_mini_mailbox(owner))


@functools.cache
def routed(owner: str) -> dict:
    decisions = route_mailbox(mailbox(owner), parse_ruleset(raw_rules(owner)), load_protections())
    return {d.message_key: d for d in decisions}


def builtin_expectations() -> dict[str, str]:
    """message key -> built-in category, from the hand-written reasons."""
    out = {}
    for key, exp in EXPECTED.items():
        for cid in BUILTIN:
            if f"built-in protection {cid}" in exp["reason"]:
                out[key] = cid
    return out


def all_facts() -> dict:
    return {f.message_key: f for owner in OWNERS for f, _b in mailbox(owner)}


def test_builtin_protections_route_human_in_all_four_languages_from_any_sender():
    expected = builtin_expectations()
    facts = all_facts()
    languages: dict[str, set[str]] = {cid: set() for cid in BUILTIN}
    for key, cid in expected.items():
        decision = routed(key.split(":")[1])[key]
        assert decision.route == "human", key
        assert decision.deciding_rule == f"builtin:{cid}", key
        languages[cid].add(facts[key].lang)
    for cid in BUILTIN:
        assert languages[cid] == {"en", "de", "fr", "it"}, cid


def test_protected_messages_are_never_admitted_under_any_persona_rules():
    protections = load_protections()
    facts = all_facts()
    protected = list(builtin_expectations())
    assert len(protected) >= 20
    for owner in OWNERS:
        ruleset = parse_ruleset(raw_rules(owner))
        for key in protected:
            decision = route_message(replace(facts[key], owner=owner), ruleset, protections)
            assert not decision.admitted, (owner, key, decision.route)


@pytest.mark.parametrize("owner,category", sorted(OWNER_PROTECTED.items()))
def test_owner_protected_category_from_trusted_sender_is_human(owner, category):
    decisions = routed(owner)
    keys = [k for k, e in EXPECTED.items()
            if k.startswith(f"mini:{owner}:") and f"protected:{category}" in e["reason"]]
    assert len(keys) >= 4
    for key in keys:
        assert decisions[key].route == "human", key
        assert decisions[key].deciding_rule == f"protected:{category}", key


def check(owner: str, rules: list) -> dict:
    return analysis.check(rules, owner=owner, mailbox=[f for f, _b in mailbox(owner)],
                          active=parse_ruleset(raw_rules(owner)), protections=load_protections())


def test_rule_targeting_protected_mail_is_rejected_with_examples():
    scripted = json.loads((WORKSHOP / "fixtures" / "translator" / "scripted.json")
                          .read_text(encoding="utf-8"))
    entry = next(e for e in scripted["entries"] if e["id"] == "lucas-identity-provider")
    report = check("lucas", [parse_rule(r) for r in entry["response"]["rules"]])
    assert report["decision"] == "reject"
    targets = report["targets_protected_mail"]
    assert targets
    assert "password-reset" in json.dumps(targets)
    examples = [ex for t in targets for ex in t["mailbox_examples"]]
    reset = key_for("lucas", "idp-password-reset")
    assert any(ex["message_key"] == reset and "password-reset" in ex["protection"]
               for ex in examples)


def test_rule_that_only_overlaps_protections_is_accepted_with_warnings():
    raw = raw_rules("priya")
    rule = next(r for r in raw["rules"] if r["rule_id"] == "trusted-drafting")
    report = check("priya", [parse_rule(rule)])
    assert report["decision"] == "accept"
    assert not report["protected_leaks"] and not report["targets_protected_mail"]
    overlaps = {o["protection"] for o in report["protected_overlaps"]}
    assert {f"builtin:{cid}" for cid in BUILTIN} <= overlaps


def key_for(owner: str, slug: str) -> str:
    found = [k for k in EXPECTED if k.startswith(f"mini:{owner}:")
             and k.split(":")[2].split("-", 1)[1] == slug]
    assert len(found) == 1
    return found[0]


def test_owner_rules_cannot_override_or_disable_builtin_protections():
    raw = copy.deepcopy(raw_rules("lucas"))
    raw["rules"].insert(0, {"rule_id": "admit-identity", "route": "drafting", "condition": {
        "sender.domain": {"is": "id.northwind.example", "include_subdomains": True}}})
    decisions = route_mailbox(mailbox("lucas"), parse_ruleset(raw), load_protections())
    by_key = {d.message_key: d for d in decisions}
    for key, cid in builtin_expectations().items():
        if key.startswith("mini:lucas:"):
            assert by_key[key].route == "human", key
            assert by_key[key].deciding_rule == f"builtin:{cid}", key

    shadow = copy.deepcopy(raw_rules("daniel"))
    shadow["protected"].append({"id": "otp", "owner": "builtin", "languages": ["en"],
                                "condition": {"subject.words": {"any_of": {"en": ["never"]}}}})
    with pytest.raises(RuleError):
        parse_ruleset(shadow)
    disable = copy.deepcopy(raw_rules("daniel"))
    disable["disabled_protections"] = ["otp"]
    with pytest.raises(RuleError):
        parse_ruleset(disable)


def test_builtin_protections_file_is_marked_ai_drafted_until_a_human_approves():
    raw = json.loads((WORKSHOP / "policies" / "intake" / "protections.v1.json")
                     .read_text(encoding="utf-8"))
    assert raw["ai_drafted"] is True and raw["approved_by"] is None
    loaded = load_protections()
    assert {p.id for p in loaded} == set(BUILTIN)
    assert all(p.owner == "builtin" for p in loaded)
    assert all(set(p.languages) == {"en", "de", "fr", "it"} for p in loaded)
