import pytest
import z3

from verified_reply.backends import PythonBackend, Z3Backend, make_backend
from verified_reply.policy import parse_bundle


def make_bundle(invariants=()):
    return parse_bundle({
        "schema": "policy-bundle/1", "id": "test-policy", "version": 1,
        "persona": "test-persona", "approved_by": "tester", "approved_on": "2026-12-11",
        "sources": {},
        "facts": {
            "authorized": {"type": "bool"},
            "kind": {"type": "enum", "values": ["duplicate", "erroneous", "other"]},
            "amount": {"type": "int", "min": 1, "max": 100000},
        },
        "definitions": {
            "within_limit": {"le": ["amount", 50000]},
            "covers_amount": {"any": [{"le": ["amount", 50000]}, {"gt": ["amount", 50000]}]},
            "positive": {"ge": ["amount", 1]},
            "eligible": {"all": [{"eq": ["authorized", True]}, {"ref": "within_limit"},
                                 {"in": ["kind", ["duplicate", "erroneous"]]}]},
            "empty_all": {"all": []},
            "empty_any": {"any": []},
        },
        "invariants": [{"id": inv_id, "expr": expr} for inv_id, expr in invariants],
        "actions": {"ask": {"always": True}},
        "claims": {},
        "clarification_action": "ask",
    })


FACTS = {"authorized": True, "kind": "duplicate", "amount": 32000}
BOTH = pytest.mark.parametrize("backend", [PythonBackend(), Z3Backend()], ids=["python", "z3"])


def check(backend, expr, **overrides):
    return backend.open(make_bundle(), {**FACTS, **overrides}).check(expr)


@pytest.mark.parametrize("amount,status", [(50000, "holds"), (50001, "violated")])
@BOTH
def test_integer_boundary(backend, amount, status):
    assert check(backend, {"ref": "eligible"}, amount=amount).status == status


@BOTH
def test_forbidden_is_violated_and_always_holds(backend):
    assert check(backend, {"const": False}).status == "violated"
    assert check(backend, {"const": True}).status == "holds"


@BOTH
def test_undetermined_lists_missing_facts(backend):
    outcome = check(backend, {"ref": "eligible"}, kind=None, amount=None)
    assert outcome.status == "undetermined"
    assert outcome.missing_facts == ["amount", "kind"]


def test_z3_witness_is_a_violating_completion_with_enum_names():
    outcome = check(Z3Backend(), {"ref": "eligible"}, kind=None)
    assert outcome.witness["kind"] == "other"
    assert outcome.witness["amount"] == 32000


@BOTH
def test_known_violation_decides_despite_unknown_fact(backend):
    outcome = check(backend, {"ref": "eligible"}, kind=None, authorized=False)
    assert outcome.status == "violated"


@pytest.mark.parametrize("definition", ["covers_amount", "positive"])
def test_z3_proves_tautologies_over_unknowns_that_kleene_cannot(definition):
    expr = {"ref": definition}
    assert check(Z3Backend(), expr, amount=None).status == "holds"
    assert check(PythonBackend(), expr, amount=None).status == "undetermined"


@BOTH
def test_empty_connectives(backend):
    assert check(backend, {"ref": "empty_all"}).status == "holds"
    assert check(backend, {"ref": "empty_any"}).status == "violated"


@BOTH
def test_contradictory_invariant_is_a_conflict(backend):
    bundle = make_bundle([("cap", {"le": ["amount", 1000]})])
    state, labels = backend.open(bundle, FACTS).consistency()
    assert state == "conflict"
    assert {"invariant:cap", "fact:amount"} <= set(labels)


def test_z3_detects_invariant_conflict_over_unknowns():
    bundle = make_bundle([("low", {"le": ["amount", 10]}), ("high", {"ge": ["amount", 20]})])
    facts = {**FACTS, "amount": None}
    state, labels = Z3Backend().open(bundle, facts).consistency()
    assert state == "conflict" and {"invariant:low", "invariant:high"} <= set(labels)
    assert PythonBackend().open(bundle, facts).consistency() == ("consistent", [])


@pytest.mark.parametrize("bad", [{"amount": 0}, {"kind": "chargeback"}, {"authorized": "yes"},
                                 {"amount": True}])
@BOTH
def test_known_value_outside_domain_is_a_conflict(backend, bad):
    session = backend.open(make_bundle(), {**FACTS, **bad})
    (name,) = bad
    assert session.consistency() == ("conflict", [f"domain:{name}"])
    assert session.check({"const": True}).status == "indeterminate"


@pytest.mark.parametrize("unknown_on", [1, 2])
def test_z3_unknown_maps_to_indeterminate(unknown_on):
    session = Z3Backend().open(make_bundle(), {**FACTS, "kind": None})
    calls = []
    real_run = session._run

    def fake_run():
        calls.append(1)
        return z3.unknown if len(calls) == unknown_on else real_run()

    session._run = fake_run
    assert session.check({"ref": "eligible"}).status == "indeterminate"


def test_z3_consistency_unknown_is_indeterminate():
    session = Z3Backend().open(make_bundle(), FACTS)
    session._run = lambda: z3.unknown
    assert session.consistency()[0] == "indeterminate"


def test_z3_sessions_use_separate_contexts():
    backend = Z3Backend()
    first, second = backend.open(make_bundle(), FACTS), backend.open(make_bundle(), FACTS)
    assert first.ctx is not second.ctx


def test_make_backend():
    assert make_backend("z3", timeout_ms=50).timeout_ms == 50
    assert make_backend("python").name == "python"
    with pytest.raises(ValueError):
        make_backend("llm")
