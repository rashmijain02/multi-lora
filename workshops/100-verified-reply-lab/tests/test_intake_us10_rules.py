"""US10 acceptance: plain-language rules become precise, checked rules before they take effect.

Drives the `vrl intake propose|check|approve|rollback` commands on the mini mailbox, with the
scripted translator fixture, against a temporary gate store.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from verified_reply.cli import main
from verified_reply.intake import analysis, cmd_rules, gate, rules
from verified_reply.intake.facts import load_mini_mailbox
from verified_reply.intake.ruleset_versions import load_baseline
from verified_reply.intake.store import GateStore

ACME = "Let the AI draft replies to Acme billing questions"
ANYTHING_ACME = "Let the AI draft replies to anything containing acme"
CUSTOMERS = ("Let the AI draft replies to customers at acme, globex and initech, but only for "
             "billing questions, and never for anything marked urgent legal.")
IDP = "Let the AI read everything from our identity provider"
AMBIGUOUS = "Let the AI answer my important customers"


@pytest.fixture
def store_path(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "gate.sqlite3"
    monkeypatch.setattr(cmd_rules, "_store", lambda tier: GateStore(path))
    return path


def vrl(capsys, *argv: str) -> tuple[int, dict]:
    code = main(["intake", *argv, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def propose(capsys, tmp_path, owner: str, text: str) -> Path:
    out = tmp_path / f"{owner}-proposal.json"
    code, payload = vrl(capsys, "propose", "--owner", owner, "--text", text, "--out", str(out))
    assert code == 0 and payload["rules"]
    return out


def check(capsys, tmp_path, owner: str, rules_file: Path) -> tuple[int, dict, Path]:
    report_path = tmp_path / f"{owner}-{rules_file.stem}-report.json"
    code, report = vrl(capsys, "check", "--owner", owner, "--rules", str(rules_file),
                       "--report-out", str(report_path))
    return code, report, report_path


def write(tmp_path: Path, name: str, payload) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def active_version(store_path: Path, owner: str) -> int:
    return gate.resolve_ruleset(owner, GateStore(store_path))[0].version


def test_s1_proposal_is_restated_and_changes_nothing(capsys, tmp_path, store_path):
    code, payload = vrl(capsys, "propose", "--owner", "priya", "--text", ACME)
    assert code == 0
    assert payload["proposed_by"] == "scripted-translator" and payload["scripted"]
    assert payload["interpretations"]
    assert all(r["proposed_by"] == "scripted-translator" for r in payload["rules"])
    assert "acme.example" in payload["restatements"][0]["restatement"]
    assert active_version(store_path, "priya") == 1


def test_s2_s3_check_shows_preview_and_counterexamples(capsys, tmp_path, store_path):
    code, report, _ = check(capsys, tmp_path, "priya", propose(capsys, tmp_path, "priya", ACME))
    assert code == 0 and report["decision"] == "accept"
    preview = report["preview"]
    total = sum(preview[name]["count"] for name in ("newly_admitted", "newly_excluded",
                                                    "unchanged"))
    assert total == len(load_mini_mailbox("priya"))
    assert any("acme.example" in line for line in report["restatement"])
    shown = [c for c in report["counterexamples"] if c["message"]]
    assert {c["message"]["sender"]["domain"] for c in shown} >= {
        "billing.acme.example", "acme.example.evil.example"}
    assert report["protected_leaks"] == []


def test_s3_contains_rule_shows_lookalike_counterexample(capsys, tmp_path, store_path):
    rule = {"schema": "intake-rule/1", "rule_id": "contains-acme", "route": "drafting",
            "condition": {"all": [{"sender.domain": {"contains": "acme"}},
                                  {"auth.result": {"is": "pass"}}]},
            "examples": [{"message_key": "mini:priya:0022-lookalike-hyphen", "must": "no-match"}]}
    code, report, _ = check(capsys, tmp_path, "priya", write(tmp_path, "contains.json", rule))
    assert code == 1 and report["decision"] == "reject"
    unexpected = [c["message"]["sender"]["address"] for c in report["counterexamples"]
                  if c["kind"] == "unexpected-match" and c["message"]]
    assert any(a.endswith("@acme.example.evil.example") for a in unexpected)
    assert [f["message_key"] for f in report["example_failures"]] == [
        "mini:priya:0022-lookalike-hyphen"]


def test_s4_example_disagreement_rejects(capsys, tmp_path, store_path):
    code, report, _ = check(capsys, tmp_path, "priya",
                            propose(capsys, tmp_path, "priya", ANYTHING_ACME))
    assert code == 1 and report["decision"] == "reject"
    failure = report["example_failures"][0]
    assert failure["message_key"] == "mini:priya:0020-display-name-acme-billing"
    assert failure["actual"] == "match" and failure["must"] == "no-match"
    assert any("example disagreement" in reason for reason in report["reasons"])


def test_s5_conflicts_and_dead_rules_are_reported(capsys, tmp_path, store_path):
    code, report, _ = check(capsys, tmp_path, "priya",
                            propose(capsys, tmp_path, "priya", CUSTOMERS))
    pairs = [set(c["rules"]) for c in report["conflicts"]]
    assert {"customer-billing", "customer-urgent-legal"} in pairs
    dead = {"schema": "intake-rule/1", "rule_id": "never", "route": "human",
            "condition": {"all": [{"auth.result": {"is": "pass"}},
                                  {"auth.result": {"is": "fail"}}]}}
    _, report, _ = check(capsys, tmp_path, "priya", write(tmp_path, "dead.json", dead))
    assert [d["rule_id"] for d in report["dead_rules"]] == ["never"]


def test_s6_approve_then_rollback_changes_routing(capsys, tmp_path, store_path):
    rule = {"schema": "intake-rule/1", "rule_id": "acme-invoices-human", "route": "human",
            "languages": ["en"],
            "condition": {"all": [
                {"sender.domain": {"is": "acme.example", "include_subdomains": False}},
                {"subject.words": {"any_of": {"en": ["invoice"]}}}]},
            "examples": [{"message_key": "mini:priya:0001-acme-billing", "must": "match"}]}
    code, report, report_path = check(capsys, tmp_path, "priya",
                                      write(tmp_path, "human.json", rule))
    assert code == 0, report["reasons"]
    assert report["preview"]["newly_excluded"]["count"] >= 1

    def route_0001() -> str:
        ruleset = gate.resolve_ruleset("priya", GateStore(store_path))[0]
        messages = [m for m in load_mini_mailbox("priya")
                    if m[0].message_key == "mini:priya:0001-acme-billing"]
        return gate.route_message(messages[0][0], ruleset, rules.load_protections(),
                                  body=messages[0][1]).route

    assert route_0001() == "drafting"
    code, approved = vrl(capsys, "approve", "--owner", "priya", "--report", str(report_path),
                         "--as", "Priya")
    assert code == 0 and approved["version"] == 2
    assert route_0001() == "human"
    code, rolled = vrl(capsys, "rollback", "--owner", "priya", "--to", "1")
    assert code == 0 and rolled["version"] == 1
    assert route_0001() == "drafting"
    kinds = [a["kind"] for a in rolled["history"]["activations"]]
    assert kinds == ["approve", "rollback"]
    assert [v["version"] for v in rolled["history"]["versions"]] == [1, 2]


def test_s6_approval_refused_for_rejecting_or_edited_reports(capsys, tmp_path, store_path):
    _, report, report_path = check(capsys, tmp_path, "priya",
                                   propose(capsys, tmp_path, "priya", ANYTHING_ACME))
    code, payload = vrl(capsys, "approve", "--owner", "priya", "--report", str(report_path),
                        "--as", "Priya")
    assert code == 1 and "rejects" in payload["error"]
    report.pop("report_path")
    report["decision"] = "accept"
    edited = write(tmp_path, "edited.json", report)
    code, payload = vrl(capsys, "approve", "--owner", "priya", "--report", str(edited),
                        "--as", "Priya")
    assert code == 1 and "edited" in payload["error"]
    assert active_version(store_path, "priya") == 1


def test_s7_ambiguous_request_asks_a_question(capsys, tmp_path, store_path):
    code, payload = vrl(capsys, "propose", "--owner", "priya", "--text", AMBIGUOUS)
    assert code == 0 and payload["rules"] == [] and payload["questions"]
    code, payload = vrl(capsys, "propose", "--owner", "priya", "--text", "Do something clever")
    assert payload["rules"] == [] and payload["questions"]


def test_story9_identity_provider_rule_rejected_as_targeting_protected_mail(capsys, tmp_path,
                                                                           store_path):
    code, report, _ = check(capsys, tmp_path, "lucas", propose(capsys, tmp_path, "lucas", IDP))
    assert code == 1 and report["decision"] == "reject"
    target = report["targets_protected_mail"][0]
    assert target["rule_id"] == "identity-provider-summary" and target["share"] >= 0.5
    assert "builtin:password-reset" in target["protections"]
    assert any("mini:lucas:0065-idp-password-reset" == e["message_key"]
               for e in target["mailbox_examples"])
    assert any("targets protected mail" in reason and "%" in reason
               for reason in report["reasons"])


@pytest.mark.parametrize("owner", ["priya", "lucas", "daniel", "marcus", "jordan-lee"])
def test_baseline_rules_check_as_accept(owner):
    baseline = rules.parse_ruleset(load_baseline(owner))
    report = analysis.check(baseline, owner=owner, mailbox=load_mini_mailbox(owner),
                            active=rules.empty_ruleset(owner),
                            protections=rules.load_protections())
    assert report["decision"] == "accept", report["reasons"]
    assert report["protected_overlaps"]
    assert all("still kept from the AI by" in o["note"] for o in report["protected_overlaps"])


def test_model_translator_is_not_configured(capsys, store_path):
    code, payload = vrl(capsys, "propose", "--owner", "priya", "--text", ACME,
                        "--translator", "local-llm")
    assert code == 2 and "not configured" in payload["error"]
