import copy
import json

import pytest

from verified_reply.contracts import digest
from verified_reply.policy import PolicyError, PolicyStore, activate, parse_bundle

PERSONA = "test-persona"


def bundle_dict(version=1, limit=50000):
    return {
        "schema": "policy-bundle/1", "id": "test-policy", "version": version, "persona": PERSONA,
        "approved_by": "tester", "approved_on": "2026-12-11",
        "sources": {"s-1": {"path": "policies/test.md", "clause": 1, "text": "Clause."}},
        "facts": {
            "authorized": {"type": "bool"},
            "kind": {"type": "enum", "values": ["duplicate", "other"]},
            "amount": {"type": "int", "min": 1, "max": 100000},
        },
        "definitions": {
            "small": {"le": ["amount", limit]},
            "allowed": {"all": [{"eq": ["authorized", True]}, {"ref": "small"},
                                {"in": ["kind", ["duplicate"]]}]},
        },
        "invariants": [],
        "actions": {
            "recommend": {"permitted_if": "allowed", "sources": ["s-1"]},
            "ask": {"always": True},
        },
        "claims": {"recommended": {"permitted_if": "allowed", "requires_actions": ["recommend"]}},
        "exclusive": [],
        "clarification_action": "ask",
        "exclusions": ["tone is not formalized"],
    }


def mutate(path, value):
    raw = bundle_dict()
    target = raw
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return raw


def test_parse_valid_bundle_exposes_digest_and_references():
    raw = bundle_dict()
    bundle = parse_bundle(raw)
    assert bundle.digest == digest(raw)
    assert bundle.ref == "test-policy@1"
    assert bundle.referenced_facts({"ref": "allowed"}) == {"authorized", "amount", "kind"}
    assert bundle.obligation_expr(bundle.claims["recommended"]) == {"ref": "allowed"}
    assert bundle.obligation_expr(bundle.actions["ask"]) == {"const": True}


@pytest.mark.parametrize("raw", [
    mutate(["surprise"], 1),
    mutate(["facts", "amount", "unit"], "usd"),
    mutate(["actions", "ask", "approved"], True),
    mutate(["definitions", "small"], {"le": ["amount", 5], "ge": ["amount", 1]}),
], ids=["top-level", "fact", "item", "multi-operator"])
def test_parse_rejects_unknown_keys(raw):
    with pytest.raises(PolicyError):
        parse_bundle(raw)


@pytest.mark.parametrize("expr", [
    {"eq": ["kind", "refund"]},           # not an enum value
    {"eq": ["authorized", 1]},            # int for bool
    {"eq": ["amount", True]},             # bool for int
    {"eq": ["amount", 0]},                # outside [min, max]
    {"le": ["amount", "500"]},            # string bound
    {"in": ["kind", []]},
    {"eq": ["missing_fact", 1]},
], ids=["enum", "bool", "int-bool", "range", "bound", "empty-in", "fact"])
def test_parse_rejects_ill_typed_literals(expr):
    with pytest.raises(PolicyError):
        parse_bundle(mutate(["definitions", "small"], expr))


def test_parse_rejects_comparison_on_enum():
    with pytest.raises(PolicyError, match="int facts"):
        parse_bundle(mutate(["definitions", "small"], {"gt": ["kind", 1]}))


def test_parse_rejects_cyclic_definitions():
    raw = bundle_dict()
    raw["definitions"]["small"] = {"not": {"ref": "allowed"}}
    with pytest.raises(PolicyError, match="cyclic"):
        parse_bundle(raw)


@pytest.mark.parametrize("path,value", [
    (["actions", "recommend"], {"permitted_if": "allowed", "forbidden": True}),
    (["actions", "recommend"], {"sources": ["s-1"]}),
    (["actions", "recommend"], {"permitted_if": "no_such_definition"}),
    (["actions", "recommend"], {"forbidden": False}),
    (["actions", "recommend"], {"always": True, "sources": ["missing"]}),
    (["claims", "recommended"], {"always": True, "requires_any_action": ["undeclared"]}),
    (["clarification_action"], "undeclared"),
    (["exclusive"], [["recommend", "undeclared"]]),
])
def test_parse_rejects_bad_item_specs(path, value):
    with pytest.raises(PolicyError):
        parse_bundle(mutate(path, value))


@pytest.fixture
def store_dirs(tmp_path):
    policy_dir, operator_dir = tmp_path / "policies", tmp_path / "operator"
    policy_dir.mkdir()
    (policy_dir / "test.v1.json").write_text(json.dumps(bundle_dict(1)), encoding="utf-8")
    (policy_dir / "test.v2.json").write_text(json.dumps(bundle_dict(2, 25000)), encoding="utf-8")
    (policy_dir / "test.v3.json").write_text(json.dumps(bundle_dict(3)), encoding="utf-8")
    index = {"schema": "policy-index/1", "personas": {PERSONA: {
        "default": "test.v1.json", "approved": ["test.v1.json", "test.v2.json"],
        "templates": "templates/test.templates.json"}}}
    (policy_dir / "index.json").write_text(json.dumps(index), encoding="utf-8")
    return policy_dir, operator_dir


def test_store_uses_default_then_activated_bundle_then_reset(store_dirs):
    policy_dir, operator_dir = store_dirs
    store = PolicyStore(policy_dir, operator_dir)
    assert store.active_bundle(PERSONA).version == 1
    activate(operator_dir, PERSONA, "test.v2.json", policy_dir)
    assert store.active_bundle(PERSONA).version == 2
    activate(operator_dir, PERSONA, None, policy_dir)
    assert not (operator_dir / "active-policy.json").exists()
    assert store.active_bundle(PERSONA).version == 1


def test_activate_refuses_unapproved_bundle(store_dirs):
    policy_dir, operator_dir = store_dirs
    with pytest.raises(PolicyError):
        activate(operator_dir, PERSONA, "test.v3.json", policy_dir)
    assert not (operator_dir / "active-policy.json").exists()


@pytest.mark.parametrize("override", [
    json.dumps({PERSONA: "test.v3.json"}),
    json.dumps({PERSONA: "../test.v1.json"}),
    "not json",
])
def test_store_fails_closed_on_unapproved_or_malformed_override(store_dirs, override):
    policy_dir, operator_dir = store_dirs
    operator_dir.mkdir()
    (operator_dir / "active-policy.json").write_text(override, encoding="utf-8")
    with pytest.raises(PolicyError):
        PolicyStore(policy_dir, operator_dir).active_bundle(PERSONA)


def test_store_rejects_unknown_persona_and_escaping_templates(store_dirs):
    policy_dir, _ = store_dirs
    store = PolicyStore(policy_dir)
    with pytest.raises(PolicyError):
        store.active_bundle("someone-else")
    assert store.templates_path(PERSONA) == (policy_dir / "templates/test.templates.json").resolve()
    index = json.loads((policy_dir / "index.json").read_text(encoding="utf-8"))
    index["personas"][PERSONA]["templates"] = "../outside.json"
    (policy_dir / "index.json").write_text(json.dumps(index), encoding="utf-8")
    with pytest.raises(PolicyError):
        store.templates_path(PERSONA)


def test_store_sees_bundle_edits(store_dirs):
    policy_dir, _ = store_dirs
    store = PolicyStore(policy_dir)
    first = store.active_bundle(PERSONA).digest
    raw = copy.deepcopy(bundle_dict())
    raw["exclusions"].append("new exclusion line")
    (policy_dir / "test.v1.json").write_text(json.dumps(raw, indent=1), encoding="utf-8")
    assert store.active_bundle(PERSONA).digest != first
