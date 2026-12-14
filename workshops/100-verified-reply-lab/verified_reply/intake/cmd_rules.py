"""`vrl intake propose|check|approve|rollback` (contracts/cli.md, "Rules")."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import analysis, rules
from .ruleset_versions import ApprovalRefused, MissingBaseline, RuleVersions
from .translate import TranslatorUnavailable, get_translator

WORKSHOP = Path(__file__).resolve().parents[2]
TIERS = ("mini", "1k", "10k", "100k", "1m")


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


def _mailbox(tier: str, owner: str, store: Any) -> list:
    if tier == "mini":
        from .facts import load_mini_mailbox

        return list(load_mini_mailbox(owner))
    messages = list(store.messages(owner))
    if not messages:
        raise FileNotFoundError(f"no messages for {owner} in tier {tier}; run "
                                f"`vrl mailbox build --tier {tier}` first")
    return messages


def _read_json(path: str) -> Any:
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(f"file not found: {path}")
    return json.loads(file.read_text(encoding="utf-8"))


def cmd_propose(args: argparse.Namespace) -> int:
    try:
        proposal = get_translator(args.translator).propose(args.owner, args.text)
    except TranslatorUnavailable as exc:
        return _fail(args, 2, str(exc))
    lines = [f"Proposed by {proposal['proposed_by']} (scripted: "
             f"{'yes' if proposal.get('scripted') else 'no'}). Nothing changes until you check "
             "and approve."]
    restatements = []
    for raw in proposal["rules"]:
        try:
            text = rules.restate(rules.parse_rule(raw))
        except (rules.RuleError, KeyError, TypeError, ValueError) as exc:
            text = f"(does not parse: {exc})"
        restatements.append({"rule_id": raw.get("rule_id"), "restatement": text})
        lines.append(f"Rule {raw.get('rule_id')} -> {raw.get('route')}: {text}")
    for question in proposal["questions"]:
        lines.append(f"Question: {question}")
    proposal = {**proposal, "restatements": restatements}
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(proposal, indent=2, ensure_ascii=False), encoding="utf-8")
        lines.append(f"Wrote {args.out}; next: vrl intake check --owner {args.owner} "
                     f"--rules {args.out}")
    _emit(args, proposal, "\n".join(lines))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    try:
        raw = _read_json(args.rules)
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        return _fail(args, 2, f"{exc}; pass a rules JSON file with --rules")
    try:
        store = _store(args.tier)
        mailbox = _mailbox(args.tier, args.owner, store)
        versions = RuleVersions(store)
        report = versions.check(args.owner, raw, mailbox=mailbox,
                                protections=rules.load_protections(),
                                timeout_ms=args.timeout_ms)
    except (FileNotFoundError, ApprovalRefused, MissingBaseline) as exc:
        return _fail(args, 2, str(exc))
    if args.report_out:
        out = Path(args.report_out)
    else:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        out = WORKSHOP / "artifacts" / "intake" / args.tier / "reports" / \
            f"{args.owner}-rule-check-{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    text = analysis.summary(report) + f"\nReport: {out}"
    if report["decision"] == "accept":
        text += f"\nNext: vrl intake approve --owner {args.owner} --report {out} --as NAME"
    _emit(args, {**report, "report_path": str(out)}, text)
    return 0 if report["decision"] == "accept" else 1


def cmd_approve(args: argparse.Namespace) -> int:
    try:
        report = _read_json(args.report)
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        return _fail(args, 2, f"{exc}; run `vrl intake check --report-out FILE` first")
    report.pop("report_path", None)
    versions = RuleVersions(_store(args.tier))
    try:
        ruleset = versions.approve(args.owner, report, args.approved_by)
    except ApprovalRefused as exc:
        return _fail(args, 1, f"approval refused: {exc}")
    history = versions.history(args.owner)
    _emit(args, {"ok": True, "owner": args.owner, "version": ruleset.version,
                 "approved_by": args.approved_by, "history": history},
          f"Approved {args.owner} rule set version {ruleset.version} as {args.approved_by}; "
          f"routing now follows version {ruleset.version}.")
    return 0


def cmd_rollback(args: argparse.Namespace) -> int:
    versions = RuleVersions(_store(args.tier))
    try:
        ruleset = versions.rollback(args.owner, args.to, actor=args.actor)
    except ApprovalRefused as exc:
        return _fail(args, 2, str(exc))
    history = versions.history(args.owner)
    listed = ", ".join(str(v["version"]) for v in history["versions"])
    _emit(args, {"ok": True, "owner": args.owner, "version": ruleset.version,
                 "history": history},
          f"Rolled back {args.owner} to version {args.to}; routing follows it now. "
          f"Approved versions: {listed}.")
    return 0


def register(groups: dict) -> None:
    intake = groups["intake"]

    def common(p: argparse.ArgumentParser, tier: bool = True) -> None:
        p.add_argument("--owner", required=True)
        p.add_argument("--json", action="store_true")
        if tier:
            p.add_argument("--tier", default="mini", choices=TIERS)

    p = intake.add_parser("propose", help="Plain language -> proposed rules or questions.")
    common(p, tier=False)
    p.add_argument("--text", required=True)
    p.add_argument("--translator", default="scripted")
    p.add_argument("--out", help="Write the proposal JSON here for `vrl intake check`.")
    p.set_defaults(func=cmd_propose)

    p = intake.add_parser("check", help="Check proposed rules and write a RuleCheckReport.")
    common(p)
    p.add_argument("--rules", required=True)
    p.add_argument("--report-out")
    p.add_argument("--timeout-ms", type=int, default=analysis.DEFAULT_TIMEOUT_MS)
    p.set_defaults(func=cmd_check)

    p = intake.add_parser("approve", help="Activate a checked proposal as a new version.")
    common(p)
    p.add_argument("--report", required=True)
    p.add_argument("--as", dest="approved_by", required=True)
    p.set_defaults(func=cmd_approve)

    p = intake.add_parser("rollback", help="Re-activate an earlier approved version.")
    common(p)
    p.add_argument("--to", type=int, required=True)
    p.add_argument("--as", dest="actor", default="owner")
    p.set_defaults(func=cmd_rollback)
