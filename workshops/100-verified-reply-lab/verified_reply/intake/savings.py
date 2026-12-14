"""Savings report: "send everything to the AI" versus "gate first" on the same messages.

Every figure is an estimate from message sizes (research R12): tokens per message are
``ceil(chars / chars_per_token[lang]) + overhead`` and costs use the illustrative price scenarios
in ``policies/intake/price-scenarios.v1.json``. No AI is called. Missed mail is counted only on
messages with a hand-written expectation (overlay, mini-mailbox, or the hand-labelled sample).
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

WORKSHOP = Path(__file__).resolve().parents[2]
PRICES = WORKSHOP / "policies" / "intake" / "price-scenarios.v1.json"
ADMITTED = ("drafting", "summary")
BREAKDOWNS = ("owner", "month", "lang", "org_kind", "route")
# Calibration adapters that can measure real token counts; none ships with the workshop.
CALIBRATION_ADAPTERS: dict[str, Any] = {}


class SavingsError(RuntimeError):
    """Missing prerequisite (exit 2); the message names the repair."""


def load_prices(path: Path | None = None) -> dict:
    data = json.loads((path or PRICES).read_text(encoding="utf-8"))
    if data.get("schema") != "price-scenarios/1" or not data.get("scenarios"):
        raise SavingsError(f"{path or PRICES} is not a price-scenarios/1 file")
    return data


def estimate_tokens(chars: int, lang: str, prices: dict) -> int:
    ratio = float(prices.get("chars_per_token", {}).get(lang, prices["default_chars_per_token"]))
    return math.ceil(max(chars, 0) / ratio) + int(prices["overhead_tokens_per_message"])


def _cost(tokens: int, scenarios: list[dict]) -> dict[str, float]:
    return {s["name"]: round(tokens / 1e6 * float(s["usd_per_million_input_tokens"]), 4)
            for s in scenarios}


def _bucket() -> dict:
    return {"messages": 0, "tokens_estimated": 0, "gate_first_messages": 0,
            "gate_first_tokens_estimated": 0}


def compute(
    items: Iterable[Mapping[str, Any]],
    routes: Mapping[str, str],
    expectations: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    tier: str,
    revision: str,
    attribution: str,
    prices: dict,
    scenario: str | None = None,
    rule_versions: Mapping[str, int] | None = None,
) -> dict:
    """Build the SavingsReport from fact dicts and each message's route.

    ``items`` are MessageFacts dicts; only received mail (``folder == "Inbox"``) is something an
    assistant would read, and duplicate copies (``duplicate_of``) are excluded so each message is
    counted exactly once under each policy.
    """
    scenarios = [s for s in prices["scenarios"] if scenario in (None, s["name"])]
    if not scenarios:
        names = ", ".join(s["name"] for s in prices["scenarios"])
        raise SavingsError(f"unknown price scenario {scenario!r}; choose one of {names}")
    expectations = expectations or {}
    seen: set[str] = set()
    excluded = {"duplicates": 0, "not_received": 0, "repeated_keys": 0}
    send = {"messages": 0, "tokens": 0}
    gate = {"messages": 0, "tokens": 0}
    breakdowns: dict[str, dict[str, dict]] = {name: {} for name in BREAKDOWNS}
    missing: list[str] = []
    missed: list[dict] = []
    leaks: list[dict] = []
    labelled = {"admit_expected": 0, "keep_expected": 0, "total": 0}
    by_lang_missed: dict[str, dict[str, int]] = {}
    for facts in items:
        key = facts["message_key"]
        if facts.get("folder") not in (None, "", "Inbox"):
            excluded["not_received"] += 1
            continue
        if facts.get("duplicate_of"):
            excluded["duplicates"] += 1
            continue
        if key in seen:
            excluded["repeated_keys"] += 1
            continue
        seen.add(key)
        route = routes.get(key)
        if route is None:
            missing.append(key)
            continue
        lang = facts.get("lang") or "en"
        tokens = estimate_tokens(int((facts.get("size") or {}).get("chars") or 0), lang, prices)
        admitted = route in ADMITTED
        send["messages"] += 1
        send["tokens"] += tokens
        if admitted:
            gate["messages"] += 1
            gate["tokens"] += tokens
        dims = {
            "owner": facts.get("owner") or "",
            "month": (facts.get("date") or "")[:7] or "unknown",
            "lang": lang,
            "org_kind": (facts.get("sender") or {}).get("org_kind") or "external-unknown",
            "route": route,
        }
        for name, value in dims.items():
            bucket = breakdowns[name].setdefault(value, _bucket())
            bucket["messages"] += 1
            bucket["tokens_estimated"] += tokens
            if admitted:
                bucket["gate_first_messages"] += 1
                bucket["gate_first_tokens_estimated"] += tokens
        expected = expectations.get(key)
        if expected is None:
            continue
        labelled["total"] += 1
        lang_row = by_lang_missed.setdefault(lang, {"admit_expected": 0, "missed": 0})
        if expected["route"] in ADMITTED:
            labelled["admit_expected"] += 1
            lang_row["admit_expected"] += 1
            if not admitted:
                lang_row["missed"] += 1
                missed.append({"message_key": key, "expected": expected["route"], "actual": route,
                               "source": expected.get("source", "")})
        else:
            labelled["keep_expected"] += 1
            if admitted:
                leaks.append({"message_key": key, "expected": expected["route"], "actual": route,
                              "source": expected.get("source", "")})
    if missing:
        raise SavingsError(
            f"{len(missing)} message(s) have no route yet (for example {missing[0]}); run "
            f"`uv run vrl intake route --tier {tier}` first"
        )

    def policy(row: dict) -> dict:
        return {"messages": row["messages"], "tokens_estimated": row["tokens"],
                "cost_by_scenario": _cost(row["tokens"], scenarios), "figures": "estimated"}

    avoided = {"messages": send["messages"] - gate["messages"],
               "tokens": send["tokens"] - gate["tokens"]}
    report = {
        "schema": "savings-report/1",
        "tier": tier,
        "revision": revision,
        "attribution": attribution,
        "rule_versions": dict(rule_versions or {}),
        "figures": "estimated",
        "method": {
            "formula": "tokens = ceil((len(subject) + len(body)) / chars_per_token[lang]) + "
                       "overhead_tokens; cost = tokens / 1e6 * price per million input tokens",
            "chars_per_token": prices["chars_per_token"],
            "overhead_tokens": prices["overhead_tokens_per_message"],
            "price_status": prices.get("status", "illustrative"),
            "price_note": prices.get("note", ""),
            "currency": prices.get("currency", "USD"),
            "price_scenarios": scenarios,
            "counted": "received mail (Inbox) per mailbox, duplicate copies excluded; "
                       "drafting and summary routes reach the AI",
        },
        "policies": {
            "send_everything": policy(send),
            "gate_first": policy(gate),
            "avoided": {**policy(avoided),
                        "share_messages": _share(avoided["messages"], send["messages"]),
                        "share_tokens": _share(avoided["tokens"], send["tokens"])},
        },
        "breakdowns": {f"by_{k}": dict(sorted(v.items())) for k, v in breakdowns.items()},
        "missed_mail": {
            "count": len(missed),
            "share": _share(len(missed), labelled["admit_expected"]),
            "labelled_denominator": labelled["admit_expected"],
            "expectations_total": labelled["total"],
            "by_lang": dict(sorted(by_lang_missed.items())),
            "messages": missed[:200],
            "note": "Only messages with a hand-written expected route are judged; all other "
                    "messages are unlabelled and never counted as correct or missed.",
        },
        "unexpected_admissions": {"count": len(leaks), "messages": leaks[:200]},
        "excluded": excluded,
        "unlabelled_messages": send["messages"] - labelled["total"],
        "measured": None,
    }
    report["reconciliation"] = reconcile(report)
    return report


def _share(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def reconcile(report: dict) -> dict:
    """Every message is counted once under each policy and every breakdown sums to the totals."""
    send = report["policies"]["send_everything"]
    gate = report["policies"]["gate_first"]
    avoided = report["policies"]["avoided"]
    problems = []
    for name, rows in report["breakdowns"].items():
        for field, total in (("messages", send["messages"]),
                             ("tokens_estimated", send["tokens_estimated"]),
                             ("gate_first_messages", gate["messages"]),
                             ("gate_first_tokens_estimated", gate["tokens_estimated"])):
            got = sum(r[field] for r in rows.values())
            if got != total:
                problems.append(f"{name}.{field} sums to {got}, expected {total}")
    if send["messages"] - gate["messages"] != avoided["messages"]:
        problems.append("avoided messages do not equal send-everything minus gate-first")
    if send["tokens_estimated"] - gate["tokens_estimated"] != avoided["tokens_estimated"]:
        problems.append("avoided tokens do not equal send-everything minus gate-first")
    admitted = sum(report["breakdowns"]["by_route"].get(r, {}).get("messages", 0)
                   for r in ADMITTED)
    if admitted != gate["messages"]:
        problems.append("gate-first messages do not equal drafting + summary routes")
    return {"ok": not problems, "problems": problems}


def calibrate(sample_size: int, *, approve_spend: bool, adapter: str | None = None) -> dict:
    """Opt-in measurement with a real model; refused unless approved and configured."""
    if not approve_spend:
        raise SavingsError("calibration sends messages to a paid model; add --approve-spend")
    name = adapter or os.environ.get("VRL_CALIBRATION_ADAPTER", "")
    if not name or name not in CALIBRATION_ADAPTERS:
        raise SavingsError(
            "calibration model adapter: not configured (no adapter ships with the workshop); "
            "the report stays estimated"
        )
    return CALIBRATION_ADAPTERS[name](sample_size)  # pragma: no cover - no adapter ships


def _fmt_cost(costs: dict[str, float], name: str) -> str:
    return f"{costs[name]:,.4f}" if name in costs else "n/a"


def to_markdown(report: dict) -> str:
    pol = report["policies"]
    names = [s["name"] for s in report["method"]["price_scenarios"]]
    cur = report["method"]["currency"]
    head = " | ".join(f"Cost, {n} scenario ({cur}, estimated)" for n in names)
    lines = [
        f"# Savings report: tier `{report['tier']}` (all figures estimated)",
        "",
        f"Revision `{report['revision']}`. {report['attribution']}",
        "",
        f"| Policy | Messages to AI | Estimated input tokens | {head} |",
        "|---|---:|---:|" + "---:|" * len(names),
    ]
    for label, key in (("Send everything", "send_everything"), ("Gate first", "gate_first"),
                       ("Avoided", "avoided")):
        row = pol[key]
        costs = " | ".join(_fmt_cost(row["cost_by_scenario"], n) for n in names)
        lines.append(f"| {label} | {row['messages']:,} | {row['tokens_estimated']:,} | {costs} |")
    mm = report["missed_mail"]
    lines += [
        "",
        f"Avoided share: {pol['avoided']['share_messages']:.1%} of messages, "
        f"{pol['avoided']['share_tokens']:.1%} of estimated input tokens.",
        "",
        "## Missed mail",
        "",
        f"{mm['count']} of {mm['labelled_denominator']} messages expected to be admitted were "
        f"kept from the AI (share {mm['share']:.1%}); {mm['expectations_total']} messages have a "
        f"hand-written expectation, {report['unlabelled_messages']:,} are unlabelled. "
        f"Unexpected admissions: {report['unexpected_admissions']['count']}.",
        "",
    ]
    for name, rows in report["breakdowns"].items():
        lines += [f"## Breakdown {name.removeprefix('by_')}", "",
                  "| Value | Messages | Tokens (est.) | Gate-first messages | "
                  "Gate-first tokens (est.) |", "|---|---:|---:|---:|---:|"]
        ordered = sorted(rows.items(), key=lambda kv: -kv[1]["messages"])
        for value, r in ordered[:25]:
            lines.append(f"| {value} | {r['messages']:,} | {r['tokens_estimated']:,} | "
                         f"{r['gate_first_messages']:,} | {r['gate_first_tokens_estimated']:,} |")
        if len(ordered) > 25:
            lines.append(f"| ({len(ordered) - 25} more in the JSON report) | | | | |")
        lines.append("")
    method = report["method"]
    lines += [
        "## Method and price assumption",
        "",
        f"- Formula: {method['formula']}.",
        f"- Characters per token: {method['chars_per_token']}; overhead "
        f"{method['overhead_tokens']} tokens per message.",
        f"- Prices are {method['price_status']}: {method['price_note']}",
    ]
    for s in method["price_scenarios"]:
        lines.append(f"  - `{s['name']}`: {s['usd_per_million_input_tokens']} {cur} per million "
                     f"input tokens ({s.get('description', '')})")
    lines += [
        f"- Counted: {method['counted']}. Excluded: {report['excluded']}.",
        "- Measured figures: none (no calibration run).",
        f"- Reconciliation: {'ok' if report['reconciliation']['ok'] else 'FAILED'}.",
        "",
    ]
    return "\n".join(lines)


def write_report(report: dict, reports_dir: Path) -> tuple[Path, Path]:
    reports_dir.mkdir(parents=True, exist_ok=True)
    jpath = reports_dir / "savings.json"
    mpath = reports_dir / "savings.md"
    jpath.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    mpath.write_text(to_markdown(report), encoding="utf-8")
    return jpath, mpath
