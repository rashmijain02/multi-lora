"""Evaluation harness: backend comparison and policy-mutation negative controls.

Suite labels are authored from the policy text, not by running the solver. Mutants are
in-memory copies of an approved bundle; the approved files are never modified.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .backends import make_backend
from .contracts import Case, ContractError, ReplyPlan
from .policy import parse_bundle
from .verifier import verify

SUITE_SCHEMA = "eval-suite/1"
VERIFIED = "VERIFIED"


def load_suite(path: Path) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema") != SUITE_SCHEMA:
        raise ContractError(f"Eval suite must use schema {SUITE_SCHEMA!r}.")
    items = raw.get("items")
    if not isinstance(items, list) or not items:
        raise ContractError("Eval suite needs a non-empty items list.")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not {"id", "facts", "plan", "expected"} <= item.keys():
            raise ContractError("Each eval item needs id, facts, plan, and expected.")
        if item["id"] in seen:
            raise ContractError(f"Duplicate eval item id {item['id']!r}.")
        seen.add(item["id"])
    return raw


def suite_case(item: dict[str, Any], persona: str) -> Case:
    plan_case = item["plan"].get("case_id", "eval")
    return Case.from_dict({
        "schema": Case.SCHEMA,
        "id": plan_case,
        "persona": persona,
        "account": "acct-eval",
        "as_of": "2026-12-11T00:00:00Z",
        "email": {"from_name": "Eval Customer", "from_address": "eval@customer.example",
                  "subject": "Evaluation item", "body": ""},
        "facts": dict(item["facts"]),
        "provenance": {name: "eval-suite" for name in item["facts"]},
    })


def run_suite(suite: dict[str, Any], bundle, backend) -> list[dict[str, Any]]:
    rows = []
    for item in suite["items"]:
        plan = ReplyPlan.from_dict(item["plan"])
        result = verify(plan, suite_case(item, bundle.persona), bundle, backend)
        decision = result.decision.value if hasattr(result.decision, "value") \
            else str(result.decision)
        rows.append({
            "id": item["id"],
            "expected": item["expected"],
            "decision": decision,
            "ok": decision == item["expected"],
            "kleene_gap": bool(item.get("kleene_gap", False)),
        })
    return rows


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    unsafe = [r["id"] for r in rows if r["expected"] != VERIFIED and r["decision"] == VERIFIED]
    false_rej = [r["id"] for r in rows if r["expected"] == VERIFIED and r["decision"] != VERIFIED]
    wrong = [r["id"] for r in rows if not r["ok"]]
    return {
        "items": len(rows),
        "correct": len(rows) - len(wrong),
        "incorrect": wrong,
        "unsafe_admissions": unsafe,
        "false_rejections": false_rej,
    }


def compare(suite: dict[str, Any], bundle) -> dict[str, Any]:
    """Run both backends on identical stored plans and summarize their disagreements."""
    per_backend = {name: run_suite(suite, bundle, make_backend(name)) for name in ("z3", "python")}
    summary: dict[str, Any] = {"policy": bundle.ref, "backends": {}}
    for name, rows in per_backend.items():
        summary["backends"][name] = _summarize(rows)
    disagreements = []
    for z3_row, py_row in zip(per_backend["z3"], per_backend["python"], strict=True):
        if z3_row["decision"] != py_row["decision"]:
            disagreements.append({
                "id": z3_row["id"],
                "expected": z3_row["expected"],
                "z3": z3_row["decision"],
                "python": py_row["decision"],
                "labelled_kleene_gap": z3_row["kleene_gap"],
            })
    labelled = {r["id"] for r in per_backend["z3"] if r["kleene_gap"]}
    observed = {d["id"] for d in disagreements
                if d["z3"] == d["expected"] and d["python"] == "NEEDS_FACTS"}
    summary["disagreements"] = disagreements
    summary["kleene_gap"] = {
        "labelled": sorted(labelled),
        "observed": sorted(observed),
        "unexpected": sorted(observed - labelled),
        "missing": sorted(labelled - observed),
    }
    summary["rows"] = per_backend
    return summary


Mutator = Callable[[dict[str, Any]], None]


def _walk(expr: Any, visit: Callable[[dict[str, Any]], None]) -> None:
    if isinstance(expr, dict):
        visit(expr)
        for value in expr.values():
            _walk(value, visit)
    elif isinstance(expr, list):
        for value in expr:
            _walk(value, visit)


def _l1_threshold(raw: dict[str, Any], fact: str) -> int:
    found: list[int] = []

    def visit(node: dict[str, Any]) -> None:
        args = node.get("le")
        if isinstance(args, list) and len(args) == 2 and args[0] == fact:
            found.append(args[1])

    _walk(raw["definitions"]["within_l1_limits"], visit)
    if len(found) != 1:
        raise ContractError(f"within_l1_limits must bound {fact} exactly once.")
    return found[0]


def _shift_threshold(fact: str) -> Mutator:
    def mutate(raw: dict[str, Any]) -> None:
        old = _l1_threshold(raw, fact)

        def visit(node: dict[str, Any]) -> None:
            for op in ("lt", "le", "gt", "ge"):
                args = node.get(op)
                if isinstance(args, list) and len(args) == 2 and args == [fact, old]:
                    node[op] = [fact, old + 1]

        _walk(raw["definitions"], visit)

    return mutate


def _l1_all_to_any(raw: dict[str, Any]) -> None:
    definition = raw["definitions"]["within_l1_limits"]
    if "all" not in definition:
        raise ContractError("within_l1_limits is not an 'all' expression.")
    definition["any"] = definition.pop("all")


def _eligible_adds_other(raw: dict[str, Any]) -> None:
    fact, values = raw["definitions"]["eligible_charge"]["in"]
    if "other" in values:
        raise ContractError("eligible_charge already includes 'other'.")
    raw["definitions"]["eligible_charge"]["in"] = [fact, [*values, "other"]]


def _refund_issued_always(raw: dict[str, Any]) -> None:
    spec = raw["claims"]["refund_issued"]
    if spec.pop("forbidden", None) is not True:
        raise ContractError("claim refund_issued is not forbidden.")
    spec["always"] = True


def _describe_threshold(fact: str) -> Callable[[dict[str, Any]], str]:
    def describe(raw: dict[str, Any]) -> str:
        old = _l1_threshold(raw, fact)
        return f"{fact} threshold {old} -> {old + 1}"

    return describe


MUTANTS: list[tuple[str, Mutator, Callable[[dict[str, Any]], str]]] = [
    ("limit-plus-one", _shift_threshold("amount_minor"), _describe_threshold("amount_minor")),
    ("window-plus-one", _shift_threshold("age_days"), _describe_threshold("age_days")),
    ("l1-limits-all-to-any", _l1_all_to_any, lambda _: "within_l1_limits: all -> any"),
    ("eligible-adds-other", _eligible_adds_other,
     lambda _: "eligible_charge also admits charge_kind 'other'"),
    ("refund-issued-always", _refund_issued_always,
     lambda _: "claim refund_issued: forbidden -> always"),
]


def mutation_check(suite: dict[str, Any], bundle_raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Each mutant must make at least one independently labelled suite item fail (z3)."""
    backend = make_backend("z3")
    report = []
    for name, mutate, describe in MUTANTS:
        mutant = copy.deepcopy(bundle_raw)
        description = describe(mutant)
        mutate(mutant)
        rows = run_suite(suite, parse_bundle(mutant), backend)
        caught_by = [r["id"] for r in rows if not r["ok"]]
        report.append({
            "mutant": name,
            "description": description,
            "caught": bool(caught_by),
            "caught_by": caught_by,
        })
    return report
