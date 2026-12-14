"""Unit tests for the Z3 rule analysis (contracts/intake-rules.md, "Checking")."""

from __future__ import annotations

import z3

from verified_reply.intake import analysis, rules

PROTECTIONS = rules.load_protections()


def ruleset(*rule_list: dict, domains=(("acme.example", False),)) -> dict:
    return {
        "schema": "intake-ruleset/1", "owner": "tester", "version": 1,
        "trusted": {"addresses": [], "domains": [
            {"domain": d, "include_subdomains": s} for d, s in domains]},
        "folders": ["Builds"], "rules": list(rule_list),
    }


def run(raw: dict, **kwargs) -> dict:
    proposal, unsupported = analysis.parse_lenient(raw)
    active = rules.parse_ruleset(ruleset())
    return analysis.check(proposal, owner="tester", mailbox=[], active=active,
                          protections=PROTECTIONS, unsupported=unsupported, **kwargs)


ACME_BILLING = {
    "rule_id": "acme-billing", "route": "drafting", "languages": ["en"],
    "condition": {"all": [
        {"sender.domain": {"is": "acme.example", "include_subdomains": False}},
        {"auth.result": {"is": "pass"}},
        {"subject.words": {"any_of": {"en": ["invoice"]}}}]},
}


def test_domain_leaf_respects_label_boundaries():
    enc = analysis.Encoder(rules.parse_ruleset(ruleset()))
    with_subs = enc.domain_is("acme.example", True)
    exact = enc.domain_is("acme.example", False)
    assert enc.solve(with_subs, enc.domain_eq("billing.acme.example")) is not None
    assert enc.solve(exact, enc.domain_eq("billing.acme.example")) is None
    for lookalike in ("acme.example.evil.example", "acme-example.example", "xacme.example"):
        assert enc.solve(with_subs, enc.domain_eq(lookalike)) is None


def test_contains_rule_gets_lookalike_counterexample_and_is_rejected():
    rule = {"rule_id": "contains-acme", "route": "drafting",
            "condition": {"sender.domain": {"contains": "acme"}}}
    report = run(ruleset(rule))
    found = [c for c in report["counterexamples"]
             if c["kind"] == "unexpected-match" and c["message"]]
    assert found and found[0]["message"]["sender"]["domain"] == "acme.example.evil.example"
    assert report["unsupported_operators"]
    assert report["decision"] == "reject"


def test_exact_rule_states_none_exists():
    report = run(ruleset(ACME_BILLING))
    broader = [c for c in report["counterexamples"] if c["kind"] == "unexpected-match"]
    assert broader and broader[0]["message"] is None
    assert broader[0]["note"].startswith("none exists")
    assert broader[0]["method"] == "proof"
    assert report["protected_leaks"] == []
    assert report["decision"] == "accept"


def test_substring_leaf_without_counterexample_is_not_claimed_absent():
    rule = {"rule_id": "acme-subdomains", "route": "drafting",
            "condition": {"sender.domain": {"ends_with": ".acme.example"}}}
    report = run(ruleset(rule, domains=(("acme.example", True),)))
    broader = [c for c in report["counterexamples"] if c["kind"] == "unexpected-match"][0]
    assert broader["method"] == "probe" and broader["message"] is None
    assert "none exists" not in broader["note"]
    assert "probe senders (not exhaustive)" in broader["note"]
    assert report["probe_only_rules"] == ["acme-subdomains"]
    assert report["decision"] == "reject"
    assert not any(". accept:" in reason for reason in report["reasons"])


def test_dead_rules_are_reported():
    never = {"rule_id": "never", "route": "human", "condition": {"all": [
        {"auth.result": {"is": "pass"}}, {"not": {"auth.result": {"is": "pass"}}}]}}
    list_draft = {"rule_id": "list-draft", "route": "drafting",
                  "condition": {"marker": {"present": "list"}}}
    report = run(ruleset(never, list_draft))
    notes = {d["rule_id"]: d["note"] for d in report["dead_rules"]}
    assert "can never match" in notes["never"]
    assert "can never reach drafting" in notes["list-draft"]


def test_conflict_reports_both_rules_and_the_winner():
    legal = {"rule_id": "legal-human", "route": "human", "languages": ["en"],
             "condition": {"subject.words": {"any_of": {"en": ["legal"]}}}}
    report = run(ruleset(ACME_BILLING, legal))
    conflict = report["conflicts"][0]
    assert set(conflict["rules"]) == {"acme-billing", "legal-human"}
    assert conflict["winner"] == "legal-human"
    assert conflict["message"]["sender"]["domain"] == "acme.example"


def test_protection_overlap_is_a_warning_not_a_leak():
    idp = {"rule_id": "idp", "route": "summary",
           "condition": {"sender.domain": {"is": "id.example", "include_subdomains": True}}}
    report = run(ruleset(idp))
    overlaps = {o["protection"]: o for o in report["protected_overlaps"]}
    reset = overlaps["builtin:password-reset"]
    assert reset["message"]["sender"]["domain"].endswith("id.example")
    assert "still kept from the AI by builtin:password-reset" in reset["note"]
    assert report["protected_leaks"] == []
    assert report["decision"] == "accept"


def test_protection_language_gap_is_a_real_leak():
    raw = ruleset({"rule_id": "acme", "route": "drafting", "condition": {
        "sender.domain": {"is": "acme.example", "include_subdomains": False}}})
    raw["protected"] = [{"id": "contracts", "owner": "tester", "languages": ["en", "de"],
                         "condition": {"subject.words": {"any_of": {"en": ["contract"],
                                                                     "de": ["Vertrag"]}}}},
                        {"id": "payroll", "owner": "tester", "languages": ["en", "fr"],
                         "condition": {"subject.words": {"any_of": {"en": ["payroll"]}}}}]
    report = run(raw)
    leaks = report["protected_leaks"]
    assert [leak["protection"] for leak in leaks] == ["protected:payroll"]
    assert leaks[0]["message"]["lang"] == "fr"
    assert "payroll" in leaks[0]["message"]["subject_words"]
    assert report["decision"] == "reject"


def test_solver_unknown_is_indeterminate_and_rejects():
    report = run(ruleset(ACME_BILLING), check_fn=lambda solver: z3.unknown)
    assert report["indeterminate"]
    assert report["decision"] == "reject"
    assert not any(". accept:" in reason for reason in report["reasons"])
