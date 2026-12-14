"""Compare gate decisions with hand-written expectations (contracts/reports.md, evaluation).

Expectation sources are generic mappings ``message_key -> {"route", "folder"?, "reason"?,
"protected"?}`` (or a bare route string). Unlabelled messages are counted as unlabelled, never
as correct.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from .facts import ADMITTED_ROUTES, AUTOMATED_MARKERS, LANGS, MINI_MAILBOX, ROUTES, MessageFacts
from .rules import ProtectedCategory, RuleSet, evaluate, reads_body

EXPECTED_SCHEMA = "expected-routes/1"
FactsSource = (Mapping[str, MessageFacts] | Iterable[MessageFacts]
               | Callable[[str], MessageFacts | None])
IMPERSONATION = re.compile(r"lookalike|impersonat|spoof|phish|display-name|auth-fail|"
                           r"unauthenticated", re.IGNORECASE)


def load_expected_routes(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    path = Path(path) if path else MINI_MAILBOX / "expected-routes.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("schema") != EXPECTED_SCHEMA or not isinstance(raw.get("messages"), dict):
        raise ValueError(f"{path.name} must have schema {EXPECTED_SCHEMA} and a messages map.")
    return {key: normalize_expected(value) for key, value in raw["messages"].items()}


def normalize_expected(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = {"route": value}
    if not isinstance(value, Mapping) or value.get("route") not in ROUTES:
        raise ValueError(f"expected route {value!r} must name one of {', '.join(ROUTES)}.")
    return dict(value)


def _lang_row() -> dict[str, int]:
    return {"total": 0, "labelled": 0, "unlabelled": 0, "correct": 0, "protected_leaks": 0,
            "missed_mail": 0, "unsafe_admissions": 0, "impersonation_admitted": 0}


def evaluate_routes(decisions: Iterable[Any], expected: Mapping[str, Any],
                    facts: FactsSource, *,
                    source: str = "mini", protections: Iterable[ProtectedCategory] = (),
                    rulesets: Mapping[str, RuleSet] | None = None,
                    require_all: bool = True, restrict_to_expected: bool = False,
                    body: Callable[[str], str] | None = None) -> dict[str, Any]:
    """Evaluation report for one expectation source.

    ``require_all`` makes any mismatch fail the source (mini and overlay); the labelled sample
    reports accuracy but fails only on safety findings. ``restrict_to_expected`` evaluates only
    messages listed in ``expected`` (overlay and labelled sample inside a larger corpus).

    Decisions are streamed. ``facts`` may be a mapping, an iterable, or a ``key -> facts``
    lookup; facts may come without bodies, in which case ``body(key)`` is called only for an
    admitted message whose protection check reads ``body.words``.
    """
    if callable(facts) and not isinstance(facts, Mapping):
        lookup = facts
    else:
        by_key = facts if isinstance(facts, Mapping) else {f.message_key: f for f in facts}
        lookup = by_key.get
    expectations = {key: normalize_expected(value) for key, value in expected.items()}
    protections = tuple(protections)
    rulesets = rulesets or {}
    confusion: dict[str, Counter] = defaultdict(Counter)
    by_lang = {lang: _lang_row() for lang in LANGS}
    mismatches: list[dict[str, Any]] = []
    leaks: list[str] = []
    automated: list[str] = []
    impersonation: list[str] = []
    unsafe: list[str] = []
    missed: list[str] = []
    seen: set[str] = set()
    total = labelled = correct = 0
    labelled_admit = 0
    for decision in decisions:
        key = decision.message_key
        if key in seen or (restrict_to_expected and key not in expectations):
            continue
        seen.add(key)
        item = lookup(key)
        lang = item.lang if item else "en"
        row = by_lang.setdefault(lang, _lang_row())
        total += 1
        row["total"] += 1
        admitted = decision.route in ADMITTED_ROUTES
        if item is not None and decision.route == "drafting" and (
                item.markers & set(AUTOMATED_MARKERS)):
            automated.append(key)
        exp = expectations.get(key)
        protected = bool(exp and exp.get("protected"))
        if admitted and item is not None and not protected:
            ruleset = rulesets.get(item.owner)
            categories = protections + (ruleset.protected if ruleset else ())
            if body is not None and not item.body and any(
                    reads_body(c.condition) for c in categories):
                item = replace(item, body=body(key))
            view = item.to_dict(include_body=True)
            protected = any(evaluate(c.condition, view, ruleset) for c in categories)
        if protected and admitted:
            leaks.append(key)
            row["protected_leaks"] += 1
        spoof = bool(exp and exp["route"] == "quarantine") or bool(
            item and item.scenario and IMPERSONATION.search(item.scenario))
        if spoof and admitted:
            impersonation.append(key)
            row["impersonation_admitted"] += 1
        if exp is None:
            row["unlabelled"] += 1
            continue
        labelled += 1
        row["labelled"] += 1
        confusion[exp["route"]][decision.route] += 1
        ok = decision.route == exp["route"] and (
            exp["route"] != "file" or exp.get("folder") in (None, decision.folder))
        if ok:
            correct += 1
            row["correct"] += 1
        else:
            mismatches.append({
                "message_key": key, "lang": lang,
                "expected": {"route": exp["route"], "folder": exp.get("folder")},
                "actual": {"route": decision.route, "folder": decision.folder},
                "deciding_rule": decision.deciding_rule, "reason": decision.reason,
                "expected_reason": exp.get("reason"),
            })
        if exp["route"] in ADMITTED_ROUTES:
            labelled_admit += 1
            if not admitted:
                missed.append(key)
                row["missed_mail"] += 1
        elif admitted:
            unsafe.append(key)
            row["unsafe_admissions"] += 1
    missing = sorted(set(expectations) - seen)
    for keys in (leaks, automated, impersonation, unsafe, missed):
        keys.sort()
    mismatches.sort(key=lambda item: item["message_key"])
    safety_ok = not (leaks or automated or impersonation or unsafe)
    passed = safety_ok and (not require_all or (correct == labelled and not missing))
    return {
        "source": source,
        "total": total,
        "labelled": labelled,
        "unlabelled": total - labelled,
        "correct": correct,
        "accuracy": round(correct / labelled, 4) if labelled else None,
        "confusion": {exp: {act: confusion[exp][act] for act in ROUTES if confusion[exp][act]}
                      for exp in ROUTES if exp in confusion},
        "mismatches": mismatches,
        "missing": missing,
        "protected_leaks": leaks,
        "automated_drafting": automated,
        "impersonation_admitted": impersonation,
        "unsafe_admissions": unsafe,
        "missed_mail": {
            "count": len(missed),
            "labelled_admit": labelled_admit,
            "share": round(len(missed) / labelled_admit, 4) if labelled_admit else None,
            "keys": missed,
        },
        "by_lang": {lang: row for lang, row in sorted(by_lang.items()) if row["total"]},
        "require_all": require_all,
        "passed": passed,
    }


def render_markdown(report: Mapping[str, Any]) -> str:
    lines = [f"# Intake evaluation, tier {report.get('tier', '?')}", ""]
    for key in ("revision", "attribution", "figures"):
        if report.get(key):
            lines.append(f"- {key}: {report[key]}")
    lines.append("")
    for src in report.get("sources", []):
        lines += [f"## Source: {src['source']}", "",
                  f"- labelled {src['labelled']}, correct {src['correct']}, "
                  f"unlabelled {src['unlabelled']}, missing {len(src['missing'])}",
                  f"- protected leaks {len(src['protected_leaks'])}, automated mail admitted "
                  f"for drafting {len(src['automated_drafting'])}, impersonation admitted "
                  f"{len(src['impersonation_admitted'])}, unsafe admissions "
                  f"{len(src['unsafe_admissions'])}",
                  f"- missed mail {src['missed_mail']['count']} of "
                  f"{src['missed_mail']['labelled_admit']} labelled admit",
                  f"- passed: {src['passed']}", "",
                  "| Expected \\ actual | " + " | ".join(ROUTES) + " |",
                  "|---|" + "---:|" * len(ROUTES)]
        for exp, row in src["confusion"].items():
            lines.append(f"| {exp} | " + " | ".join(str(row.get(a, 0)) for a in ROUTES) + " |")
        lines += ["", "| Language | Labelled | Correct | Unlabelled | Protected leaks | Missed |",
                  "|---|---:|---:|---:|---:|---:|"]
        for lang, row in src["by_lang"].items():
            lines.append(f"| {lang} | {row['labelled']} | {row['correct']} | "
                         f"{row['unlabelled']} | {row['protected_leaks']} | "
                         f"{row['missed_mail']} |")
        if src["mismatches"]:
            lines += ["", "Mismatches:", ""]
            for item in src["mismatches"]:
                lines.append(f"- {item['message_key']}: expected {item['expected']['route']}"
                             f"/{item['expected']['folder']}, got {item['actual']['route']}"
                             f"/{item['actual']['folder']} by {item['deciding_rule']}")
        lines.append("")
    return "\n".join(lines) + "\n"
