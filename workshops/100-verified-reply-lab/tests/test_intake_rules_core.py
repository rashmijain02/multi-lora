"""Rule parsing, domain matching, words leaves, restatement (T010, T017)."""

from __future__ import annotations

import pytest

from verified_reply.intake.facts import MessageFacts
from verified_reply.intake.orgs import load_orgs
from verified_reply.intake.rules import (
    RuleError,
    TrustedDomain,
    domain_matches,
    evaluate,
    is_trusted_sender,
    parse_rule,
    parse_ruleset,
    restate,
    rule_matches,
)


def ruleset(**extra):
    raw = {"schema": "intake-ruleset/1", "owner": "priya", "version": 1,
           "trusted": {"addresses": ["raj@northwind.example"],
                       "domains": [{"domain": "acme.example", "include_subdomains": False},
                                   {"domain": "globex.example", "include_subdomains": True}]},
           "folders": ["Builds"]}
    raw.update(extra)
    return parse_ruleset(raw)


def view(address="a@acme.example", auth="pass", lang="en", subject="", body="", **kw):
    domain = address.rsplit("@", 1)[-1] if "@" in address else ""
    raw = {"message_key": "mini:priya:x", "owner": "priya", "source": "mini",
           "date": "2026-04-01T10:00:00Z", "lang": lang, "subject": subject,
           "sender": {"address": address, "domain": domain},
           "auth": {"result": auth, "simulated": False}, **kw}
    return MessageFacts.from_dict(raw, body=body).to_dict(include_body=True)


ACME = TrustedDomain("acme.example", False)


@pytest.mark.parametrize("domain", [
    "acme.example.evil.example", "acme-example.example", "xacme.example", "acme.examples",
    "evil-acme.example", "support.acme.example", "аcme.example", "acme.exаmple",
    "xn--acme-xyz.example", "acme.example..", "", "acme",
])
def test_lookalikes_never_match(domain):
    assert not domain_matches(domain, ACME)


@pytest.mark.parametrize("domain", ["acme.example", "ACME.example", "acme.example."])
def test_exact_domain_matches_after_normalization(domain):
    assert domain_matches(domain, ACME)


def test_subdomains_only_when_included():
    wide = TrustedDomain("acme.example", True)
    assert domain_matches("support.acme.example", wide)
    assert domain_matches("a.b.acme.example", wide)
    assert not domain_matches("acme.example.evil.example", wide)
    assert not domain_matches("evilacme.example", wide)
    assert not domain_matches("xn--80a.acme.example", wide)


def test_trust_uses_address_auth_and_forwarded_original():
    rs = ruleset()
    assert is_trusted_sender(view("jordan@acme.example"), rs)
    assert not is_trusted_sender(view("jordan@acme.example", auth="fail"), rs)
    assert not is_trusted_sender(view("jordan@acme.example", auth="none"), rs)
    assert is_trusted_sender(view("Raj@Northwind.Example"), rs)
    assert not is_trusted_sender(view("raj+x@northwind.example"), rs)
    assert not is_trusted_sender(view("raj@northwind.example.evil.example"), rs)
    assert is_trusted_sender(view("x@eu.globex.example"), rs)
    forwarded = view("raj@northwind.example", forwarded_from="crook@free.example")
    assert not is_trusted_sender(forwarded, rs)
    forwarded = view("raj@northwind.example", forwarded_from="jordan@acme.example")
    assert is_trusted_sender(forwarded, rs)


def test_display_name_never_trusted():
    facts = view("jordan.blake@freemail.example")
    facts["sender"]["name"] = "jordan.blake@acme.example"
    assert not is_trusted_sender(facts, ruleset())


def test_words_whole_word_phrase_case_and_language():
    cond = {"subject.words": {"any_of": {"en": ["reset your password", "OTP"],
                                         "fr": ["code à usage unique"]}}}
    rs = ruleset()
    assert evaluate(cond, view(subject="Please RESET  your\tpassword now"), rs)
    assert evaluate(cond, view(subject="Your otp: 1234"), rs)
    assert not evaluate(cond, view(subject="hotpot recipes"), rs)
    assert not evaluate(cond, view(subject="reset your passwords"), rs)
    assert evaluate(cond, view(subject="Votre Code À Usage Unique", lang="fr"), rs)
    assert not evaluate(cond, view(subject="Your OTP", lang="de"), rs)
    body = {"body.words": {"any_of": {"de": ["Bankverbindung"]}}}
    assert evaluate(body, view(lang="de", body="neue Bankverbindung ab sofort"), rs)


def test_content_rule_never_matches_uncovered_language():
    rule = parse_rule({"rule_id": "not-urgent", "route": "drafting", "languages": ["en"],
                       "condition": {"not": {"subject.words": {"any_of": {"en": ["urgent"]}}}}})
    rs = ruleset()
    assert rule_matches(rule, view(subject="hello"), rs)
    assert not rule_matches(rule, view(subject="hallo", lang="de"), rs)


def test_leaves_markers_counts_attachments_calendar():
    rs = ruleset()
    facts = view(markers=["list", "calendar"], recipients={"to": ["a@b.example"] * 9},
                 attachments=[{"type": "pdf", "bytes": 3}], calendar={"method": "CANCEL"})
    assert evaluate({"marker": {"present": "list"}}, facts, rs)
    assert evaluate({"marker": {"present": ["bulk", "calendar"]}}, facts, rs)
    assert not evaluate({"marker": {"absent": ["list"]}}, facts, rs)
    assert evaluate({"recipients.count": {"gt": 8, "le": 9}}, facts, rs)
    assert evaluate({"attachment.type": {"in": ["pdf"]}}, facts, rs)
    assert evaluate({"calendar.method": {"is": "CANCEL"}}, facts, rs)
    assert evaluate({"sender.org_kind": {"is": "external-unknown"}}, facts, rs)
    assert evaluate({"all": [{"forwarded": {"is": False}}, {"inspectable": {"is": True}}]},
                    facts, rs)


@pytest.mark.parametrize(("raw", "match"), [
    ({"rule_id": "a", "route": "drafting", "condition": {"sender.name": {"is": "x"}}}, "leaf"),
    ({"rule_id": "a", "route": "drafting", "condition": {"marker": {"present": "spam"}}},
     "marker"),
    ({"rule_id": "a", "route": "file", "condition": {"lang": {"in": ["en"]}}}, "folder"),
    ({"rule_id": "a", "route": "drafting",
      "condition": {"subject.words": {"any_of": {"en": ["x"]}}}}, "languages"),
    ({"rule_id": "a", "route": "drafting", "languages": ["en"],
      "condition": {"subject.words": {"any_of": {"de": ["x"]}}}}, "de"),
    ({"rule_id": "a", "route": "drafting",
      "condition": {"sender.domain": {"is": "аcme.example", "include_subdomains": False}}},
     "ASCII"),
    ({"rule_id": "a", "route": "drafting",
      "condition": {"sender.domain": {"is": "acme.example"}}}, "include_subdomains"),
    ({"rule_id": "a", "route": "drafting", "approved": True, "condition": {"lang": {"in": ["en"]}}},
     "unknown"),
])
def test_parse_rule_rejects(raw, match):
    with pytest.raises(RuleError, match=match):
        parse_rule(raw)


def test_ruleset_rejects_unknown_folder_and_builtin_protection():
    rule = {"rule_id": "f", "route": "file", "folder": "Nope",
            "condition": {"lang": {"in": ["en"]}}}
    with pytest.raises(RuleError, match="unknown folder"):
        ruleset(rules=[rule])
    builtin = {"id": "otp", "owner": "builtin", "condition": {"lang": {"in": ["en"]}}}
    with pytest.raises(RuleError, match="FR-033"):
        ruleset(protected=[builtin])
    with pytest.raises(RuleError, match="ASCII"):
        ruleset(trusted={"domains": [{"domain": "аcme.example"}]})


def test_restatement_is_deterministic_and_states_scope():
    raw = {"rule_id": "acme", "route": "drafting", "languages": ["en", "de"],
           "condition": {"all": [
               {"sender.domain": {"is": "acme.example", "include_subdomains": False}},
               {"subject.words": {"any_of": {"en": ["invoice"], "de": ["rechnung"]}}}]}}
    rule = parse_rule(raw)
    assert rule.restatement == restate(parse_rule(raw))
    assert "subdomains not included" in rule.restatement
    assert "English" in rule.restatement and "German" in rule.restatement
    assert "admit for drafting" in rule.restatement


def test_ruleset_round_trips():
    rs = ruleset(rules=[{"rule_id": "b", "route": "file", "folder": "Builds",
                         "condition": {"marker": {"present": "list"}}}])
    assert parse_ruleset(rs.to_dict()) == rs


def test_org_table_kinds():
    orgs = load_orgs()
    assert orgs.kind("sinabis-oil.com") == "internal"
    assert orgs.kind("services.sinabis-oil.com") == "group"
    assert orgs.kind("baltic-drilling.eu") == "supplier"
    assert orgs.kind("landesbergamt-nord-fiktiv.de") == "authority"
    assert orgs.kind("nordlicht-kraftwerke.de") == "customer"
    assert orgs.kind("northwind.example") == "internal"
    assert orgs.kind("ci.northwind.example") == "internal"
    assert orgs.kind("id.northwind.example") == "group"
    assert orgs.kind("acme.example") == "customer"
    assert orgs.kind("acme.example.evil.example") == "external-unknown"
    assert orgs.kind("northwind.example.evil.example") == "external-unknown"
    assert orgs.kind("аcme.example") == "external-unknown"
    assert "CC BY 4.0" in orgs.attribution
