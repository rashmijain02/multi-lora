import copy
import json
from pathlib import Path

from verified_reply.backends import make_backend
from verified_reply.evaluation import compare, load_suite, mutation_check, run_suite
from verified_reply.policy import parse_bundle

WR = Path(__file__).resolve().parents[1]
SUITE = load_suite(WR / "fixtures" / "eval" / "suite.json")
RAW = json.loads((WR / "policies" / SUITE["policy"]).read_text(encoding="utf-8"))


def test_compare_reports_no_unsafe_admissions_and_labelled_kleene_gaps():
    report = compare(SUITE, parse_bundle(RAW))
    z3, python = report["backends"]["z3"], report["backends"]["python"]
    assert z3["correct"] == z3["items"] == len(SUITE["items"])
    assert z3["unsafe_admissions"] == python["unsafe_admissions"] == []
    gaps = report["kleene_gap"]
    assert gaps["labelled"] and gaps["observed"] == gaps["labelled"]
    assert gaps["unexpected"] == gaps["missing"] == []
    assert set(python["false_rejections"]) == set(gaps["labelled"])


def test_every_named_mutant_is_caught_without_touching_the_bundle():
    original = copy.deepcopy(RAW)
    report = mutation_check(SUITE, RAW)
    assert RAW == original
    assert {row["mutant"] for row in report} >= {
        "limit-plus-one", "window-plus-one", "l1-limits-all-to-any",
        "eligible-adds-other", "refund-issued-always"}
    for row in report:
        assert row["caught"], row
        assert row["caught_by"]


def test_mutant_survives_a_suite_without_the_boundary_item():
    weak = dict(SUITE, items=[i for i in SUITE["items"] if i["id"] == "dup-small-recommend"])
    assert all(row["ok"] for row in run_suite(weak, parse_bundle(RAW), make_backend("z3")))
    survivors = {row["mutant"] for row in mutation_check(weak, RAW) if not row["caught"]}
    assert "limit-plus-one" in survivors
