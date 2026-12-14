"""`vrl intake export|import`: mail-client filters (contracts/cli.md, research R11)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from . import exports

WORKSHOP = Path(__file__).resolve().parents[2]
TIERS = ("mini", "1k", "10k", "100k", "1m")
EXTENSIONS = {"gmail": "mailFilters.xml", "outlook": "messageRules.json", "sieve": "sieve"}
MINI_ATTRIBUTION = ("Fictional mini-mailbox written for this workshop (fixtures/mailbox-mini); "
                    "no real people or mail.")


def _emit(args: argparse.Namespace, payload: Any, text: str) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        print(text)


def _fail(args: argparse.Namespace, code: int, message: str) -> int:
    _emit(args, {"ok": False, "error": message}, f"error: {message}")
    return code


def _store(tier: str) -> Any:
    from .store import open_store

    return open_store(tier)


def load_messages(tier: str, owner: str, store: Any | None = None) -> list[tuple[Any, str]]:
    """(facts, body) pairs for one owner: the committed mini-mailbox or a built tier."""
    if tier == "mini":
        from .facts import load_mini_mailbox

        items = load_mini_mailbox(owner)
        pairs = [item if isinstance(item, tuple) else (item, getattr(item, "body", ""))
                 for item in items]
        if not pairs:
            raise FileNotFoundError(f"no mini-mailbox messages for owner {owner!r}")
        return pairs
    store = store if store is not None else _store(tier)
    pairs = [(facts, store.body(facts.message_key)) for facts in store.messages(owner)]
    if not pairs:
        raise FileNotFoundError(f"no messages for {owner} in tier {tier}; run "
                                f"`vrl mailbox build --tier {tier}` first")
    return pairs


def provenance(tier: str) -> dict:
    if tier == "mini":
        return {"tier": "mini", "revision": "repository commit", "attribution": MINI_ATTRIBUTION}
    manifest = WORKSHOP / "artifacts" / "corpus" / tier / "manifest.json"
    info = {"tier": tier, "revision": None, "attribution": None}
    if manifest.is_file():
        try:
            raw = json.loads(manifest.read_text(encoding="utf-8"))
        except ValueError:
            raw = {}
        info["revision"] = raw.get("revision")
        info["attribution"] = raw.get("attribution")
    return info


def _markdown(report: dict) -> str:
    check = report["safety_check"]
    lines = [
        f"# Filter export: {report['owner']} to {report['target']}",
        "",
        f"Tier {report['tier']} (revision {report['revision']}); rule set version "
        f"{report['rule_set_version']}; folder `{report['folder']}`. Live import: "
        f"{report['live_import']}.",
        "",
        f"Attribution: {report['attribution']}",
        "",
        f"**Safety check ({check['label']}):** {check['extra_ai_eligible']} extra AI-Eligible "
        f"messages out of {check['checked_messages']} checked; {check['ai_eligible']} filed "
        f"AI-Eligible, {check['gate_admitted']} admitted by the gate, "
        f"{check['missed_ai_eligible']} admitted by the gate but not filed (stricter).",
        "",
        f"Semantics: {report['semantics']}",
        "",
        "## Exact",
        "",
        *([f"- `{rid}`" for rid in report["exact"]] or ["- none"]),
        "",
        "## Approximated (stricter)",
        "",
        "| Rule | Approximation | Why |",
        "|---|---|---|",
        *[f"| `{a['rule_id']}` | {a['approximation']} | {a['why']} |"
          for a in report["approximated"]],
        "",
        "## Omitted",
        "",
        "| Rule | Why |",
        "|---|---|",
        *[f"| `{o['rule_id']}` | {o['why']} |" for o in report["omitted"]],
        "",
    ]
    return "\n".join(lines)


def run_export(tier: str, owner: str, target: str, *, store: Any | None = None,
               out_dir: Path | None = None) -> dict:
    from .gate import resolve_ruleset
    from .rules import load_protections

    store = store if store is not None else _store(tier)
    ruleset, _ = resolve_ruleset(owner, store=store)
    messages = load_messages(tier, owner, store)
    text, report = exports.export(target, ruleset, messages, load_protections())
    out_dir = out_dir or WORKSHOP / "artifacts" / "intake" / tier / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    file = out_dir / f"{owner}.{EXTENSIONS[target]}"
    file.write_text(text, encoding="utf-8")
    report = {**provenance(tier), **report, "file": _relative(file)}
    json_file = out_dir / f"{owner}.{target}.report.json"
    md_file = out_dir / f"{owner}.{target}.report.md"
    report["report_files"] = [_relative(json_file), _relative(md_file)]
    json_file.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    md_file.write_text(_markdown(report), encoding="utf-8")
    return report


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(WORKSHOP).as_posix()
    except ValueError:
        return str(path)


def cmd_export(args: argparse.Namespace) -> int:
    try:
        report = run_export(args.tier, args.owner, args.target,
                            out_dir=Path(args.out_dir) if args.out_dir else None)
    except (FileNotFoundError, ValueError) as exc:
        return _fail(args, 2, str(exc))
    check = report["safety_check"]
    lines = [
        f"Exported {args.owner} rules v{report['rule_set_version']} to {args.target}: "
        f"{report['file']}",
        f"Exact: {', '.join(report['exact']) or 'none'}",
        f"Approximated (stricter): {len(report['approximated'])}; omitted: "
        f"{len(report['omitted'])} (see {report['report_files'][1]})",
        f"Safety check (simulated {args.target} matching on {check['checked_messages']} "
        f"messages): extra_ai_eligible {check['extra_ai_eligible']}; filed AI-Eligible "
        f"{check['ai_eligible']} of {check['gate_admitted']} gate-admitted.",
        "Live import into the mail client is unverified.",
    ]
    _emit(args, report, "\n".join(lines))
    return 0 if check["extra_ai_eligible"] == 0 else 1


def _export_report_for(file: Path, owner: str, target: str) -> dict | None:
    """The export report written next to ``file`` by ``vrl intake export``, if any."""
    candidate = file.parent / f"{owner}.{target}.report.json"
    if not candidate.is_file():
        return None
    try:
        report = json.loads(candidate.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if not isinstance(report, dict) or Path(str(report.get("file", ""))).name != file.name:
        return None
    return report


def _empty_note(file: Path, owner: str, target: str, notes: list[str]) -> str:
    report = _export_report_for(file, owner, target)
    note = "the file contains no filters"
    if report is not None:
        omitted = [o for o in report.get("omitted", [])
                   if isinstance(o, dict) and not str(o.get("rule_id", "")).startswith("builtin:")
                   and o.get("rule_id") != "limits"]
        if omitted:
            reasons = "; ".join(f"{o['rule_id']}: {o.get('why', '')}" for o in omitted)
            note += f"; {len(omitted)} rules were omitted at export: {reasons}"
    if notes:
        note += "; filters that could not be imported: " + " ".join(notes)
    return note


def run_import(tier: str, owner: str, target: str, file: Path, *,
               store: Any | None = None, out_dir: Path | None = None) -> dict:
    from .rules import RuleError, load_protections, parse_rule, restate
    from .ruleset_versions import RuleVersions

    if not file.is_file():
        raise FileNotFoundError(f"file not found: {file}")
    clauses = exports.parse(target, file.read_text(encoding="utf-8"))
    proposed, notes = exports.clauses_to_rules(target, clauses)
    if not proposed:
        return {"owner": owner, "target": target, "source_file": str(file), "rules": [],
                "restatements": [], "notes": [_empty_note(file, owner, target, notes)],
                "rules_file": None, "report_file": None, "decision": "empty", "reasons": [],
                "check": None}
    restatements = []
    for raw in proposed:
        try:
            restatements.append({"rule_id": raw["rule_id"],
                                 "restatement": restate(parse_rule(raw))})
        except RuleError as exc:
            restatements.append({"rule_id": raw["rule_id"], "restatement": f"invalid: {exc}"})
    store = store if store is not None else _store(tier)
    mailbox = [facts for facts, _ in load_messages(tier, owner, store)]
    report = RuleVersions(store).check(owner, proposed, mailbox=mailbox,
                                       protections=load_protections())
    out_dir = out_dir or WORKSHOP / "artifacts" / "intake" / tier / "imports"
    out_dir.mkdir(parents=True, exist_ok=True)
    rules_file = out_dir / f"{owner}.{target}.rules.json"
    rules_file.write_text(json.dumps(proposed, indent=2, ensure_ascii=False) + "\n",
                          encoding="utf-8")
    report_file = out_dir / f"{owner}.{target}.check.json"
    report_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"owner": owner, "target": target, "source_file": str(file),
            "rules": proposed, "restatements": restatements, "notes": notes,
            "rules_file": _relative(rules_file), "report_file": _relative(report_file),
            "decision": report.get("decision"), "reasons": report.get("reasons", []),
            "check": report}


def cmd_import(args: argparse.Namespace) -> int:
    try:
        result = run_import(args.tier, args.owner, args.target, Path(args.file))
    except (FileNotFoundError, ValueError) as exc:
        return _fail(args, 2, str(exc))
    if result["decision"] == "empty":
        _emit(args, result, f"Imported nothing from {args.target} file {args.file}: "
                            f"{result['notes'][0]}. Nothing was proposed or changed.")
        return 0
    lines = [f"Imported {len(result['rules'])} proposed rule(s) from {args.target} file "
             f"{args.file}; nothing is active until approved."]
    lines += [f"- {r['rule_id']}: {r['restatement']}" for r in result["restatements"]]
    lines += [f"Note: {n}" for n in result["notes"]]
    lines.append(f"Check decision: {result['decision']}")
    lines += [f"  {i}. {reason}" for i, reason in enumerate(result["reasons"], start=1)]
    lines.append(f"Rules: {result['rules_file']}; report: {result['report_file']}")
    if result["decision"] == "accept":
        lines.append(f"Next: vrl intake approve --owner {args.owner} --report "
                     f"{result['report_file']} --as NAME")
    _emit(args, result, "\n".join(lines))
    return 0 if result["decision"] == "accept" else 1


def register(groups: dict) -> None:
    intake = groups["intake"]

    p = intake.add_parser("export", help="Write mail-client filters for the active rules.")
    p.add_argument("--owner", required=True)
    p.add_argument("--target", required=True, choices=exports.TARGETS)
    p.add_argument("--tier", default="mini", choices=TIERS)
    p.add_argument("--out-dir", help="default artifacts/intake/<tier>/exports")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_export)

    p = intake.add_parser("import", help="Turn an existing filter file into checked proposals.")
    p.add_argument("--owner", required=True)
    p.add_argument("--target", required=True, choices=exports.TARGETS)
    p.add_argument("--file", required=True)
    p.add_argument("--tier", default="mini", choices=TIERS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_import)
