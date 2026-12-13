import json

import pytest

from verified_reply.host import AuthError, NotFound, Principals, Refused, VerifierHost
from verified_reply.ledger import Ledger
from verified_reply.policy import PolicyStore, activate

PERSONA = "demo-support"
OTHER = "other-persona"
TOKEN = "demo-token-0123456789"
OTHER_TOKEN = "other-token-0123456789"
SRC = {"path": "policies/demo.md", "clause": 1, "text": "Demo clause."}


def bundle(version, limit):
    return {
        "schema": "policy-bundle/1", "id": "demo-support", "version": version,
        "persona": PERSONA, "approved_by": "test-owner", "approved_on": "2026-12-11",
        "sources": {"r-1": SRC},
        "facts": {"charge_kind": {"type": "enum", "values": ["duplicate", "other"]},
                  "amount_minor": {"type": "int", "min": 1, "max": 100000000},
                  "currency": {"type": "enum", "values": ["USD", "EUR"]}},
        "definitions": {"allowed": {"all": [{"eq": ["charge_kind", "duplicate"]},
                                            {"le": ["amount_minor", limit]}]}},
        "actions": {"recommend_refund": {"permitted_if": "allowed", "sources": ["r-1"]},
                    "ask_clarifying_question": {"always": True},
                    "process_refund": {"forbidden": True, "sources": ["r-1"]}},
        "claims": {"acknowledge_issue": {"always": True},
                   "refund_recommended": {"permitted_if": "allowed",
                                          "requires_actions": ["recommend_refund"]},
                   "refund_issued": {"forbidden": True}},
        "clarification_action": "ask_clarifying_question",
    }


TEMPLATES = {
    "schema": "reply-templates/1", "id": "demo-support", "version": 1, "persona": PERSONA,
    "greeting": "Hi {customer_name},", "closing": "Best regards,\nDemo",
    "order": ["acknowledge_issue", "refund_recommended"],
    "clauses": {"acknowledge_issue": "Thanks for writing.",
                "refund_recommended": "I recommended a refund of {amount}."},
    "questions": {"charge_kind": "Was this a duplicate charge?"},
    "slots": {"amount": {"fact": "amount_minor", "format": "usd_minor"}},
}


def case(case_id="demo-320", persona=PERSONA, amount=32000):
    return {
        "schema": "case/1", "id": case_id, "persona": persona, "account": "acct-1",
        "as_of": "2026-12-11T09:00:00Z",
        "email": {"from_name": "Jordan Blake", "from_address": "jordan@customer.example",
                  "subject": "Charged twice", "body": "Please refund."},
        "facts": {"charge_kind": "duplicate", "amount_minor": amount, "currency": "USD"},
        "provenance": {"amount_minor": "billing-ledger"},
    }


def plan(actions=("recommend_refund",), claims=("acknowledge_issue", "refund_recommended"),
         case_id="demo-320"):
    return {"schema": "reply-plan/1", "case_id": case_id, "actions": list(actions),
            "claims": list(claims), "questions": []}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def make_env(tmp_path):
    """A self-contained policy dir, case dir, operator dir and host (no workshop data)."""
    policy_dir, case_dir, operator_dir = (tmp_path / n for n in ("policies", "cases", "op"))
    write_json(policy_dir / "demo.v1.json", bundle(1, 50000))
    write_json(policy_dir / "demo.v2.json", bundle(2, 25000))
    write_json(policy_dir / "templates" / "demo.templates.json", TEMPLATES)
    write_json(policy_dir / "index.json", {"schema": "policy-index/1", "personas": {PERSONA: {
        "default": "demo.v1.json", "approved": ["demo.v1.json", "demo.v2.json"],
        "templates": "templates/demo.templates.json"}}})
    write_json(case_dir / "demo-320.json", case())
    write_json(case_dir / "other-1.json", case("other-1", OTHER))
    principals = Principals({Principals.hash_token(TOKEN): PERSONA,
                             Principals.hash_token(OTHER_TOKEN): OTHER})
    clock = Clock()
    host = VerifierHost(policy_store=PolicyStore(policy_dir, operator_dir), case_dir=case_dir,
                        principals=principals, ledger=Ledger(), clock=clock,
                        envelope_ttl_seconds=600)
    return host, clock, policy_dir, case_dir, operator_dir


@pytest.fixture
def env(tmp_path):
    return make_env(tmp_path)


def rendered(host, backend=None):
    result = host.verify(TOKEN, plan(), backend)
    assert result["decision"] == "VERIFIED"
    return result, host.render(TOKEN, result["verification_id"])


@pytest.mark.parametrize("backend", ["z3", "python"])
def test_verify_render_check_round_trip(env, backend):
    host = env[0]
    result, out = rendered(host, backend)
    assert out["draft"].startswith("Hi Jordan Blake,") and "$320.00" in out["draft"]
    envelope = out["envelope"]
    assert envelope["verification_id"] == result["verification_id"]
    assert envelope["policy_digest"] == result["policy_digest"]
    assert envelope["verifier"]["backend"] == backend
    assert out["scope"] == envelope["scope"]
    assert host.check(TOKEN, out["envelope_id"], out["draft"]) == {
        "valid": True, "reasons": [], "envelope_id": out["envelope_id"]}


def test_tampered_draft_and_wrong_operation_are_reported(env):
    host = env[0]
    _, out = rendered(host)
    report = host.check(TOKEN, out["envelope_id"], out["draft"] + " Refund issued.", "send")
    assert report["valid"] is False
    assert report["reasons"] == ["draft_modified", "operation_mismatch"]


def test_other_persona_cannot_see_case_render_or_check(env):
    host = env[0]
    result, out = rendered(host)
    with pytest.raises(NotFound):
        host.render(OTHER_TOKEN, result["verification_id"])
    with pytest.raises(NotFound):
        host.check(OTHER_TOKEN, out["envelope_id"], out["draft"])
    with pytest.raises(NotFound):
        host.case_view(OTHER_TOKEN, "demo-320")
    with pytest.raises(NotFound):
        host.verify(OTHER_TOKEN, plan())


def test_policy_activation_invalidates_envelope_and_old_verification(env):
    host, _, policy_dir, _, operator_dir = env
    result, out = rendered(host)
    activate(operator_dir, PERSONA, "demo.v2.json", policy_dir)
    assert host.check(TOKEN, out["envelope_id"], out["draft"])["reasons"] == ["policy_changed"]
    with pytest.raises(Refused):
        host.render(TOKEN, result["verification_id"])
    assert host.verify(TOKEN, plan())["decision"] == "BLOCKED"


def test_case_change_reports_evidence_changed(env):
    host, _, _, case_dir, _ = env
    result, out = rendered(host)
    write_json(case_dir / "demo-320.json", case(amount=31000))
    assert host.check(TOKEN, out["envelope_id"], out["draft"])["reasons"] == ["evidence_changed"]
    with pytest.raises(Refused):
        host.render(TOKEN, result["verification_id"])


def test_templates_change_is_reported(env):
    host, _, policy_dir, _, _ = env
    _, out = rendered(host)
    changed = {**TEMPLATES, "closing": "Thanks,\nDemo"}
    write_json(policy_dir / "templates" / "demo.templates.json", changed)
    assert host.check(TOKEN, out["envelope_id"], out["draft"])["reasons"] == [
        "templates_changed"]


def test_envelope_expires(env):
    host, clock = env[0], env[1]
    _, out = rendered(host)
    clock.now += 599
    assert host.check(TOKEN, out["envelope_id"], out["draft"])["valid"] is True
    clock.now += 1
    assert host.check(TOKEN, out["envelope_id"], out["draft"])["reasons"] == ["expired"]


def test_blocked_verification_cannot_be_rendered(env):
    host = env[0]
    result = host.verify(TOKEN, plan(("process_refund",), ("acknowledge_issue", "refund_issued")))
    assert result["decision"] == "BLOCKED"
    with pytest.raises(Refused):
        host.render(TOKEN, result["verification_id"])


def test_bad_tokens_and_inputs_are_rejected(env):
    host = env[0]
    for token in (None, "", "not-a-token"):
        with pytest.raises(AuthError):
            host.verify(token, plan())
    with pytest.raises(ValueError):
        host.verify(TOKEN, plan(), backend="cvc5")
    with pytest.raises(ValueError):
        host.case_view(TOKEN, "../other-1")
    with pytest.raises(ValueError):
        host.verify(TOKEN, {**plan(), "approved": True})


def test_principals_file_round_trip(tmp_path):
    path = tmp_path / "principals.json"
    Principals.write_file(path, {Principals.hash_token(TOKEN): PERSONA})
    assert Principals.from_file(path).persona_for(TOKEN) == PERSONA
    assert TOKEN not in path.read_text(encoding="utf-8")
