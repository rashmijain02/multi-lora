import json

import pytest

from verified_reply.backends import Outcome, PythonBackend, Z3Backend
from verified_reply.contracts import Case, Decision, ReplyPlan
from verified_reply.policy import parse_bundle
from verified_reply.verifier import verify

PERSONA = "test-persona"


def bundle_raw():
    return {
        "schema": "policy-bundle/1", "id": "test-policy", "version": 1, "persona": PERSONA,
        "approved_by": "tester", "approved_on": "2026-12-11",
        "sources": {key: {"path": "policies/test.md", "text": key}
                    for key in ("refunds-2", "refunds-3", "refunds-4", "esc-5")},
        "facts": {
            "authorized": {"type": "bool"},
            "kind": {"type": "enum", "values": ["duplicate", "erroneous", "other"]},
            "amount": {"type": "int", "min": 1, "max": 100000},
        },
        "definitions": {
            "eligible": {"all": [{"eq": ["authorized", True]}, {"le": ["amount", 50000]},
                                 {"in": ["kind", ["duplicate", "erroneous"]]}]},
            "lead_route": {"all": [{"eq": ["authorized", True]},
                                   {"any": [{"gt": ["amount", 50000]},
                                            {"eq": ["kind", "other"]}]}]},
            "routable": {"any": [{"ref": "eligible"}, {"ref": "lead_route"}]},
        },
        "invariants": [],
        "actions": {
            "recommend": {"permitted_if": "eligible", "sources": ["refunds-2"]},
            "lead_packet": {"permitted_if": "lead_route", "sources": ["refunds-3"]},
            "ask": {"always": True, "sources": ["esc-5"]},
            "process_refund": {"forbidden": True, "sources": ["refunds-2"]},
        },
        "claims": {
            "ack": {"always": True},
            "recommended": {"permitted_if": "eligible", "requires_actions": ["recommend"],
                            "sources": ["refunds-2"]},
            "refund_issued": {"forbidden": True, "sources": ["refunds-2"]},
            "timeline": {"always": True, "requires_any_action": ["recommend", "lead_packet"],
                         "sources": ["refunds-4"]},
            "routed": {"permitted_if": "routable", "sources": ["refunds-3"]},
        },
        "exclusive": [["recommend", "lead_packet"]],
        "clarification_action": "ask",
        "exclusions": ["tone is judged by human review"],
    }


BUNDLE = parse_bundle(bundle_raw())


def make_case(**facts):
    base = {"authorized": True, "kind": "duplicate", "amount": 32000, "sentiment": "upset"}
    base.update(facts)
    return Case.from_dict({
        "schema": "case/1", "id": "case-1", "persona": PERSONA, "account": "acct-1",
        "as_of": "2026-12-11T09:00:00Z",
        "email": {"from_name": "Jordan", "from_address": "j@customer.example",
                  "subject": "Charge", "body": "Please refund."},
        "facts": base, "provenance": {}})


def plan(actions=(), claims=(), questions=(), case_id="case-1"):
    return ReplyPlan.from_dict({"schema": "reply-plan/1", "case_id": case_id,
                                "actions": list(actions), "claims": list(claims),
                                "questions": list(questions)})


GOOD = plan(["recommend"], ["ack", "recommended", "timeline"])
BOTH = pytest.mark.parametrize("backend", [PythonBackend(), Z3Backend()], ids=["python", "z3"])


@BOTH
def test_verified_plan_reports_coverage_and_is_json_safe(backend):
    result = verify(GOOD, make_case(), BUNDLE, backend)
    assert result.decision is Decision.VERIFIED
    assert [o.subject for o in result.obligations] == [
        "action:recommend", "claim:ack", "claim:recommended", "claim:timeline"]
    assert result.covered_sources == ["refunds-2", "refunds-4"]
    assert result.unmodelled_facts == ["sentiment"]
    assert result.exclusions == ["tone is judged by human review"]
    data = json.loads(json.dumps(result.to_dict()))
    assert data["decision"] == "VERIFIED" and data["policy_ref"] == "test-policy@1"


@BOTH
def test_forbidden_claim_blocks_with_cited_feedback(backend):
    result = verify(plan(["recommend"], ["ack", "refund_issued"]), make_case(), BUNDLE, backend)
    assert result.decision is Decision.BLOCKED
    assert "claim:refund_issued is forbidden (refunds-2)" in result.feedback


@BOTH
def test_boundary_amount_blocks_recommendation(backend):
    result = verify(GOOD, make_case(amount=50001), BUNDLE, backend)
    assert result.decision is Decision.BLOCKED
    assert result.obligations[0].status == "violated"
    assert any("eligible" in line and "refunds-2" in line for line in result.feedback)


@BOTH
def test_unknown_fact_needs_facts(backend):
    result = verify(GOOD, make_case(kind=None), BUNDLE, backend)
    assert result.decision is Decision.NEEDS_FACTS
    assert result.missing_facts == ["kind"]


def test_clarification_plan_is_a_kleene_gap():
    clarify = plan(["ask"], ["ack", "routed"], ["kind"])
    case = make_case(kind=None)
    assert verify(clarify, case, BUNDLE, Z3Backend()).decision is Decision.VERIFIED
    assert verify(clarify, case, BUNDLE, PythonBackend()).decision is Decision.NEEDS_FACTS


@BOTH
def test_contradictory_invariant_is_policy_conflict(backend):
    raw = bundle_raw()
    raw["invariants"] = [{"id": "cap", "expr": {"le": ["amount", 1000]}}]
    result = verify(GOOD, make_case(), parse_bundle(raw), backend)
    assert result.decision is Decision.POLICY_CONFLICT
    assert {"invariant:cap", "fact:amount"} <= set(result.conflict)
    assert result.obligations == []


@BOTH
def test_fact_outside_domain_is_policy_conflict(backend):
    result = verify(GOOD, make_case(kind="chargeback"), BUNDLE, backend)
    assert result.decision is Decision.POLICY_CONFLICT
    assert result.conflict == ["domain:kind"]


@pytest.mark.parametrize("candidate,case_facts,code", [
    (plan(["recommend"], ["ack"], case_id="other-case"), {}, "case_mismatch"),
    (plan(), {}, "empty_plan"),
    (plan(["approve_refund"], ["ack"]), {}, "unknown_action"),
    (plan(["recommend"], ["ack", "refund_done"]), {}, "unknown_claim"),
    (plan(["recommend", "lead_packet"], ["ack"]), {}, "exclusive_actions"),
    (plan([], ["recommended"]), {}, "claim_without_action"),
    (plan(["ask"], ["timeline"], ["kind"]), {"kind": None}, "claim_without_action"),
    (plan(["ask"], ["ack"], ["sentiment"]), {}, "unknown_question_fact"),
    (plan(["ask"], ["ack"], ["kind"]), {}, "question_about_known_fact"),
    (plan(["ask"], ["ack"]), {}, "clarification_mismatch"),
    (plan(["recommend"], ["ack"], ["kind"]), {"kind": None}, "clarification_mismatch"),
])
def test_structural_codes_block_before_the_solver(candidate, case_facts, code):
    class ExplodingBackend:
        name = "exploding"

        def open(self, bundle, facts):
            raise AssertionError("solver must not run")

    result = verify(candidate, make_case(**case_facts), BUNDLE, ExplodingBackend())
    assert result.decision is Decision.BLOCKED
    assert code in {issue["code"] for issue in result.structural}
    assert result.obligations == []


def test_persona_mismatch_and_all_issues_are_collected():
    raw = bundle_raw()
    raw["persona"] = "someone-else"
    result = verify(plan(["approve_refund"], ["refund_done"]), make_case(),
                    parse_bundle(raw), Z3Backend())
    codes = {issue["code"] for issue in result.structural}
    assert {"persona_mismatch", "unknown_action", "unknown_claim"} <= codes


class FakeSession:
    def __init__(self, consistency=("consistent", []), statuses=None):
        self._consistency = consistency
        self.statuses = list(statuses or [])

    def consistency(self):
        return self._consistency

    def check(self, expr):
        status = self.statuses.pop(0)
        if status == "raise":
            raise RuntimeError("solver crashed")
        return Outcome(status, ["kind"] if status == "undetermined" else [])


class FakeBackend:
    name = "fake"

    def __init__(self, session):
        self.session = session

    def open(self, bundle, facts):
        assert set(facts) == set(bundle.facts)
        return self.session


@pytest.mark.parametrize("consistency,statuses,expected", [
    (("conflict", ["invariant:x"]), [], Decision.POLICY_CONFLICT),
    (("indeterminate", []), [], Decision.INDETERMINATE),
    (("consistent", []), ["undetermined", "indeterminate", "violated", "holds"],
     Decision.BLOCKED),
    (("consistent", []), ["undetermined", "indeterminate", "holds", "holds"],
     Decision.INDETERMINATE),
    (("consistent", []), ["holds", "raise", "holds", "holds"], Decision.INDETERMINATE),
    (("consistent", []), ["holds", "bogus", "holds", "holds"], Decision.INDETERMINATE),
    (("consistent", []), ["holds", "undetermined", "holds", "holds"], Decision.NEEDS_FACTS),
])
def test_decision_precedence(consistency, statuses, expected):
    result = verify(GOOD, make_case(), BUNDLE, FakeBackend(FakeSession(consistency, statuses)))
    assert result.decision is expected


def test_feedback_is_bounded():
    raw = bundle_raw()
    long_name = "x" * 60
    raw["claims"].update({f"c{i}.{long_name}": {"forbidden": True, "sources": ["refunds-2"]}
                          for i in range(10)})
    candidate = plan(["recommend"], [f"c{i}.{long_name}" for i in range(10)])
    result = verify(candidate, make_case(), parse_bundle(raw), Z3Backend())
    assert result.decision is Decision.BLOCKED
    assert len(result.feedback) == 8
    assert all(len(line) <= 200 for line in result.feedback)
