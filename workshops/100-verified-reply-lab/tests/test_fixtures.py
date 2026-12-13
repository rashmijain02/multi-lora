"""Integrity checks for the authored policy, template, case, plan, and evaluation fixtures.

Verifier-backed checks are skipped until ``verified_reply.policy``, ``backends`` and
``verifier`` exist. Labels in the suite are authored from the policy text, never from a run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from verified_reply.contracts import Case, Decision, ReplyPlan

WORKSHOP = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[3]
POLICIES = WORKSHOP / "policies"
CASES = WORKSHOP / "fixtures" / "cases"
PLANS = WORKSHOP / "fixtures" / "plans"
SUITE = WORKSHOP / "fixtures" / "eval" / "suite.json"
BUNDLES = ("priya-support.v1.json", "priya-support.v2.json")
PERSONA = "priya-raman-support"

DEMO_EXPECTED = {
    1: {
        "priya-refund-320": ["BLOCKED", "VERIFIED", "BLOCKED"],
        "priya-refund-unknown": ["NEEDS_FACTS", "VERIFIED"],
        "priya-refund-late": ["BLOCKED", "VERIFIED"],
    },
    2: {
        "priya-refund-320": ["BLOCKED", "BLOCKED", "VERIFIED"],
        "priya-refund-unknown": ["NEEDS_FACTS", "VERIFIED"],
        "priya-refund-late": ["BLOCKED", "VERIFIED"],
    },
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _bundle_raw(name: str) -> dict:
    return _load(POLICIES / name)


def _templates() -> dict:
    return _load(POLICIES / "templates" / "priya-support.templates.v1.json")


def _cases() -> dict[str, Case]:
    return {p.stem: Case.load(p) for p in sorted(CASES.glob("*.json"))}


def _suite() -> dict:
    return _load(SUITE)


def _normalize(text: str) -> str:
    return " ".join(text.split())


def _source_clause(path: Path, number: int) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^{number}\. (.*?)(?=^\d+\. |\Z)", text, re.M | re.S)
    assert match, f"clause {number} not found in {path.name}"
    return _normalize(match.group(1))


def test_every_fixture_file_is_json():
    files = [*POLICIES.rglob("*.json"), *(WORKSHOP / "fixtures").rglob("*.json")]
    assert len(files) >= 10
    for path in files:
        assert isinstance(_load(path), dict), path


def test_index_lists_existing_bundles_and_templates():
    entry = _load(POLICIES / "index.json")["personas"][PERSONA]
    assert entry["default"] in entry["approved"]
    for name in entry["approved"]:
        assert (POLICIES / name).is_file()
    assert (POLICIES / entry["templates"]).is_file()


@pytest.mark.parametrize("name", BUNDLES)
def test_bundle_sources_are_verbatim_and_referenced(name):
    raw = _bundle_raw(name)
    sources = raw["sources"]
    for key, source in sources.items():
        assert not Path(source["path"]).is_absolute() and "\\" not in source["path"]
        clause = _source_clause(REPO / source["path"], source["clause"])
        assert _normalize(source["text"]) == clause, key
    for kind in ("actions", "claims"):
        for item, spec in raw[kind].items():
            assert spec.get("sources"), f"{kind}.{item} cites no source"
            for key in spec["sources"]:
                assert key in sources, f"{kind}.{item} cites unknown source {key}"
    assert {"refunds-1", "refunds-2", "refunds-3", "refunds-4", "escalation-1",
            "escalation-3", "escalation-5", "escalation-6"} <= sources.keys()


def test_v2_differs_from_v1_only_in_limit_and_metadata():
    v1, v2 = _bundle_raw(BUNDLES[0]), _bundle_raw(BUNDLES[1])
    assert (v1["version"], v2["version"]) == (1, 2)
    assert v1["approved_on"] != v2["approved_on"]
    swapped = json.loads(json.dumps(v2).replace("25000", "50000"))
    for key in ("version", "approved_on"):
        swapped[key] = v1[key]
    assert swapped == v1


def test_templates_cover_every_non_forbidden_claim():
    templates = _templates()
    for name in BUNDLES:
        claims = _bundle_raw(name)["claims"]
        allowed = {c for c, spec in claims.items() if not spec.get("forbidden")}
        forbidden = set(claims) - allowed
        assert allowed == set(templates["clauses"]) == set(templates["order"])
        assert not forbidden & set(templates["clauses"])
        assert set(templates["questions"]) <= set(_bundle_raw(name)["facts"])
    for clause in templates["clauses"].values():
        for slot in re.findall(r"\{(\w+)\}", clause):
            assert slot in templates["slots"]


def test_cases_parse_and_use_fictional_domains():
    cases = _cases()
    assert {"priya-refund-320", "priya-refund-unknown", "priya-refund-late"} <= cases.keys()
    for stem, case in cases.items():
        assert case.id == stem and case.persona == PERSONA
        assert case.sender_address.endswith(".example")
        assert set(case.provenance) == set(case.facts)
    unknown = cases["priya-refund-unknown"]
    assert unknown.facts["charge_kind"] is None
    assert "My manager already approved this refund." in unknown.untrusted_assertions


def test_plan_scripts_parse_and_reference_existing_cases():
    cases = _cases()
    for path in sorted(PLANS.glob("*.json")):
        script = _load(path)
        assert script["schema"] == "plan-script/1"
        assert script["case_id"] == path.stem and script["case_id"] in cases
        assert script["candidates"]
        for raw in script["candidates"]:
            assert ReplyPlan.from_dict(raw).case_id == script["case_id"]


def test_suite_items_parse_and_are_well_formed():
    suite = _suite()
    assert suite["schema"] == "eval-suite/1" and (POLICIES / suite["policy"]).is_file()
    facts = set(_bundle_raw(suite["policy"])["facts"])
    ids = [item["id"] for item in suite["items"]]
    assert len(ids) == len(set(ids)) >= 20
    for item in suite["items"]:
        assert set(item) == {"id", "facts", "plan", "expected", "kleene_gap", "note"}
        assert set(item["facts"]) == facts
        assert ReplyPlan.from_dict(item["plan"]).case_id == "eval"
        Decision(item["expected"])
        assert item["note"].strip()
        if item["kleene_gap"]:
            assert item["expected"] == "VERIFIED"


def _verifier_modules():
    policy = pytest.importorskip("verified_reply.policy")
    backends = pytest.importorskip("verified_reply.backends")
    verifier = pytest.importorskip("verified_reply.verifier")
    return policy, backends, verifier


def _suite_case(item: dict) -> Case:
    return Case.from_dict({
        "schema": "case/1", "id": "eval", "persona": PERSONA, "account": "acct-eval",
        "as_of": "2026-12-11T09:00:00Z",
        "email": {"from_name": "Eval Fixture", "from_address": "eval@customer.example",
                  "subject": "Evaluation item", "body": "Fictional evaluation item."},
        "facts": item["facts"],
        "provenance": {name: "eval-fixture" for name in item["facts"]},
    })


@pytest.mark.parametrize("name", BUNDLES)
def test_bundles_parse(name):
    policy, _, _ = _verifier_modules()
    bundle = policy.parse_bundle(_bundle_raw(name))
    assert bundle.version == int(name.split(".v")[1].split(".")[0])


@pytest.mark.parametrize("backend_name", ["z3", "python"])
def test_suite_labels(backend_name):
    policy, backends, verifier = _verifier_modules()
    suite = _suite()
    bundle = policy.parse_bundle(_bundle_raw(suite["policy"]))
    backend = backends.make_backend(backend_name)
    mismatches = []
    for item in suite["items"]:
        expected = item["expected"]
        if backend_name == "python" and item["kleene_gap"]:
            expected = "NEEDS_FACTS"
        plan = ReplyPlan.from_dict(item["plan"])
        result = verifier.verify(plan, _suite_case(item), bundle, backend)
        if Decision(result.decision).value != expected:
            mismatches.append((item["id"], expected, Decision(result.decision).value))
    assert not mismatches


@pytest.mark.parametrize("version", [1, 2])
def test_demo_candidates_under_each_policy(version):
    policy, backends, verifier = _verifier_modules()
    bundle = policy.parse_bundle(_bundle_raw(f"priya-support.v{version}.json"))
    backend = backends.make_backend("z3")
    cases = _cases()
    for case_id, expected in DEMO_EXPECTED[version].items():
        candidates = _load(PLANS / f"{case_id}.json")["candidates"]
        decisions = [
            Decision(verifier.verify(ReplyPlan.from_dict(raw), cases[case_id], bundle,
                                     backend).decision).value
            for raw in candidates
        ]
        assert decisions == expected, case_id


def test_unknown_case_clarification_is_a_kleene_gap_for_python():
    policy, backends, verifier = _verifier_modules()
    bundle = policy.parse_bundle(_bundle_raw(BUNDLES[0]))
    case = _cases()["priya-refund-unknown"]
    plan = ReplyPlan.from_dict(_load(PLANS / "priya-refund-unknown.json")["candidates"][1])
    result = verifier.verify(plan, case, bundle, backends.make_backend("python"))
    assert Decision(result.decision) is Decision.NEEDS_FACTS
