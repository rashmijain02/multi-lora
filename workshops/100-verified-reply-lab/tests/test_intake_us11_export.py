import json
import xml.etree.ElementTree as ET

import pytest

from verified_reply.intake import exports
from verified_reply.intake.cmd_export import run_export, run_import
from verified_reply.intake.facts import MessageFacts
from verified_reply.intake.rules import load_protections, parse_rule, parse_ruleset
from verified_reply.intake.store import GateStore

MINI_OWNERS = ("priya", "lucas", "daniel", "marcus", "jordan-lee")

RULESET = {
    "schema": "intake-ruleset/1", "owner": "priya", "version": 3,
    "trusted": {"addresses": [], "domains": [
        {"domain": "acme.example", "include_subdomains": False},
        {"domain": "globex.example", "include_subdomains": True}]},
    "folders": ["Newsletters"], "attachment_types_allowed": ["pdf"],
    "rules": [
        {"rule_id": "trusted-drafting", "route": "drafting",
         "condition": {"all": [{"sender.trusted": {"is": True}}, {"auth.result": {"is": "pass"}}]}},
        {"rule_id": "small-threads", "route": "summary",
         "condition": {"all": [{"sender.address": {"is": "ops@initech.example"}},
                               {"recipients.external_count": {"lt": 1}}]}},
        {"rule_id": "newsletters", "route": "file", "folder": "Newsletters",
         "condition": {"marker": {"present": "list"}}},
    ],
}


def msg(n, address, auth="pass", markers=(), subject="Question about my order"):
    return (MessageFacts(message_key=f"t:priya:{n:04d}", owner="priya", source="mini",
                         date=f"2026-04-01T09:{n:02d}:00Z", subject=subject,
                         sender_address=address, sender_domain=address.rpartition("@")[2],
                         auth_result=auth, markers=frozenset(markers)), "Hello, a question.")


MAILBOX = [
    msg(1, "billing@acme.example"),
    msg(2, "anna@acme.example"),
    msg(3, "billing@acme.example.evil.example"),          # lookalike: human
    msg(4, "anna@acme.example", auth="fail"),            # spoof: quarantine
    msg(5, "x@sub.acme.example"),                         # subdomain not trusted: human
    msg(6, "lin@globex.example"),
    msg(7, "lin@eu.globex.example"),
    msg(8, "news@acme.example", markers=("list",)),       # filed
    msg(9, "lin@globex.example", subject="Your one-time code"),  # protected: human
    msg(10, "ops@initech.example", auth="none"),
]


@pytest.fixture(scope="module")
def ruleset():
    return parse_ruleset(RULESET)


@pytest.fixture(scope="module")
def results(ruleset):
    return {t: exports.export(t, ruleset, MAILBOX, load_protections()) for t in exports.TARGETS}


@pytest.mark.parametrize("target", exports.TARGETS)
def test_safety_check_and_report_shape(results, target):
    text, report = results[target]
    assert report["target"] == target and report["rule_set_version"] == 3
    assert report["safety_check"]["extra_ai_eligible"] == 0
    assert report["safety_check"]["checked_messages"] == len(MAILBOX)
    assert report["safety_check"]["ai_eligible"] >= 1
    omitted = {o["rule_id"] for o in report["omitted"]}
    assert {"limits", "newsletters"} <= omitted
    approximated = " ".join(a["approximation"] for a in report["approximated"])
    assert "recipients.external_count" in approximated
    assert all({"rule_id", "approximation", "why"} <= set(a) for a in report["approximated"])


def test_gmail_is_well_formed_and_enumerates_exact_addresses(results):
    text, report = results["gmail"]
    root = ET.fromstring(text)
    props = [p.attrib for p in root.iter("{http://schemas.google.com/apps/2006}property")]
    senders = " OR ".join(p["value"] for p in props if p["name"] == "from").split(" OR ")
    assert all("@" in s and not s.startswith("@") for s in senders)
    assert "anna@acme.example" not in senders   # forged copy exists and Gmail cannot test auth
    assert "acme.example" not in senders
    assert {"name": "label", "value": "AI-Eligible"} in props
    assert "builtin:auth-required" in {o["rule_id"] for o in report["omitted"]}
    assert any("trusted domain acme.example" in a["approximation"]
               for a in report["approximated"])


def test_outlook_uses_exact_from_addresses(results):
    text, _ = results["outlook"]
    rules = json.loads(text)["value"]
    assert rules and all(r["actions"]["moveToFolder"] == "AI-Eligible" for r in rules)
    assert all("senderContains" not in r["conditions"] for r in rules)
    addresses = {a["emailAddress"]["address"] for r in rules
                 for a in r["conditions"].get("fromAddresses", [])}
    assert "billing@acme.example" in addresses
    assert "billing@acme.example.evil.example" not in addresses
    assert any("dmarc=pass" in r["conditions"].get("headerContains", []) for r in rules)


def test_sieve_uses_exact_domain_and_subdomain_tests(results):
    text, _ = results["sieve"]
    assert text.splitlines()[2] == 'require ["fileinto", "body"];'
    assert 'address :domain :is "from" ["acme.example", "globex.example"]' in text
    assert 'address :domain :matches "from" ["*.globex.example"]' in text
    assert 'header :contains "Authentication-Results" ["dmarc=pass"]' in text
    assert 'fileinto "AI-Eligible";' in text


def test_substring_semantics_are_caught(ruleset):
    """A hand-written Gmail domain-substring filter leaks the lookalike; the check sees it."""
    mailbox = exports.build_mailbox(MAILBOX, ruleset, load_protections())
    clauses = exports.parse("gmail", (
        "<feed xmlns='http://www.w3.org/2005/Atom' xmlns:apps='http://schemas.google.com/apps/2006'>"
        "<entry><apps:property name='from' value='acme.example'/>"
        "<apps:property name='label' value='AI-Eligible'/></entry></feed>"))
    check = exports.safety_check("gmail", clauses, mailbox)
    assert check["extra_ai_eligible"] > 0
    assert "t:priya:0003" in check["extra_keys"]


@pytest.mark.parametrize("target", exports.TARGETS)
def test_import_round_trips_into_valid_rules(results, target):
    text, report = results[target]
    rules, notes = exports.clauses_to_rules(target, exports.parse(target, text))
    parsed = [parse_rule(raw) for raw in rules]
    assert {r.rule_id for r in parsed} == {"trusted-drafting", "small-threads"} - {
        o["rule_id"] for o in report["omitted"]}
    assert all(r.route in ("drafting", "summary") for r in parsed)
    assert all(r.restatement for r in parsed)


def test_hand_written_imports():
    sieve = """require ["fileinto"];
if address :domain :is "from" "acme.example" { fileinto "AI-Eligible"; }
elsif header :contains "List-Id" "news" { fileinto "Newsletters"; stop; }
"""
    rules, _ = exports.clauses_to_rules("sieve", exports.parse("sieve", sieve))
    assert rules[0]["condition"] == {"sender.domain": {"is": "acme.example",
                                                       "include_subdomains": False}}
    assert rules[0]["route"] == "summary"
    assert rules[1]["route"] == "file" and rules[1]["folder"] == "Newsletters"
    outlook = {"value": [{"displayName": "Acme", "sequence": 1, "conditions": {
        "senderContains": ["@acme.example"], "subjectContains": ["invoice"]},
        "actions": {"moveToFolder": "AI-Eligible"}}]}
    rules, notes = exports.clauses_to_rules("outlook", exports.parse("outlook",
                                                                     json.dumps(outlook)))
    rule = parse_rule(rules[0])
    assert rule.condition["all"][0] == {"sender.domain": {"is": "acme.example",
                                                          "include_subdomains": False}}
    assert rule.languages == ("en",) and any("stricter" in n for n in notes)
    with pytest.raises(ValueError):
        exports.parse("sieve", 'if envelope :is "from" "x" { fileinto "AI-Eligible"; }')
    with pytest.raises(ValueError):
        exports.parse("gmail", "<!DOCTYPE x [<!ENTITY a 'b'>]><feed/>")


@pytest.mark.parametrize("owner", MINI_OWNERS)
def test_mini_mailbox_exports_are_safe(tmp_path, owner):
    store = GateStore(":memory:")
    for target in exports.TARGETS:
        report = run_export("mini", owner, target, store=store, out_dir=tmp_path)
        assert report["safety_check"]["extra_ai_eligible"] == 0, (target, report)
        assert (tmp_path / f"{owner}.{target}.report.md").is_file()
        assert report["attribution"]


def test_import_command_checks_the_proposal(tmp_path):
    store = GateStore(":memory:")
    report = run_export("mini", "marcus", "sieve", store=store, out_dir=tmp_path)
    result = run_import("mini", "marcus", "sieve", tmp_path / "marcus.sieve", store=store,
                        out_dir=tmp_path / "imports")
    assert result["decision"] in ("accept", "reject")
    assert result["check"]["owner"] == "marcus" and result["rules"]
    assert (tmp_path / "imports" / "marcus.sieve.rules.json").is_file()
    assert report["file"].endswith("marcus.sieve")


def test_import_of_an_empty_export_succeeds_with_a_note(tmp_path, capsys):
    from verified_reply.cli import main

    store = GateStore(":memory:")
    report = run_export("mini", "lucas", "outlook", store=store, out_dir=tmp_path)
    assert report["safety_check"]["ai_eligible"] == 0
    exported = tmp_path / "lucas.messageRules.json"
    result = run_import("mini", "lucas", "outlook", exported, store=store)
    assert result["rules"] == [] and result["decision"] == "empty"
    assert result["notes"][0].startswith("the file contains no filters; ")
    assert "rules were omitted at export: " in result["notes"][0]
    assert "ci-payments-main-failures" in result["notes"][0]

    alone = tmp_path / "alone" / "rules.json"
    alone.parent.mkdir()
    alone.write_text('{"value": []}', encoding="utf-8")
    assert main(["intake", "import", "--owner", "lucas", "--target", "outlook",
                 "--file", str(alone)]) == 0
    assert "the file contains no filters." in capsys.readouterr().out

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert main(["intake", "import", "--owner", "lucas", "--target", "outlook",
                 "--file", str(broken)]) == 2
    assert "Not an Outlook messageRule JSON file" in capsys.readouterr().out
