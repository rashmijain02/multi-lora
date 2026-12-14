"""``vrl intake route|explain|evaluate|holds|release`` (contracts/cli.md)."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

from .facts import ADMITTED_ROUTES, MINI_MAILBOX, ROUTES, WORKSHOP
from .store import TIERS, GateStore, store_path

LIMIT_CHOICES = ("budget", "sender-rate", "domain-rate", "flood", "rule")


class CommandError(Exception):
    """Invalid input or missing prerequisite; the message names the repair (exit 2)."""


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def _open(args: argparse.Namespace, *, must_exist: bool = False) -> GateStore:
    path = Path(args.store) if args.store else store_path(args.tier)
    if must_exist and not path.is_file():
        repair = ("run `vrl intake route`" if args.tier == "mini"
                  else f"run `vrl mailbox build --tier {args.tier}` and `vrl intake route "
                       f"--tier {args.tier}`")
        raise CommandError(f"No gate store for tier {args.tier} at {_rel(path)}; {repair}.")
    return GateStore(path)


def _rel(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(WORKSHOP).as_posix()
    except ValueError:
        return Path(path).name


def _reports_dir(store: GateStore) -> Path:
    path = Path(store.path).parent / "reports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _provenance(tier: str) -> dict[str, Any]:
    from .orgs import load_orgs

    attribution = load_orgs().attribution
    if tier == "mini":
        try:
            revision = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"], cwd=WORKSHOP, capture_output=True,
                text=True, timeout=10, check=True).stdout.strip() or "working-tree"
        except (OSError, subprocess.SubprocessError):
            revision = "working-tree"
        return {"tier": tier, "revision": revision,
                "attribution": "Fictional mini-mailbox written for the workshop. "
                               "Organization table: " + attribution,
                "figures": {"routes": "deterministic", "auth": "fixture headers",
                            "counts": "deterministic"}}
    manifest = WORKSHOP / "artifacts" / "corpus" / tier / "manifest.json"
    revision = "unknown"
    if manifest.is_file():
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        revision = raw.get("revision", revision)
        attribution = raw.get("attribution", attribution)
    return {"tier": tier, "revision": revision, "attribution": attribution,
            "figures": {"routes": "deterministic", "auth": "simulated",
                        "counts": "deterministic"}}


def _protections():
    from .rules import DEFAULT_PROTECTIONS, RuleError, load_protections

    if not DEFAULT_PROTECTIONS.is_file():
        raise CommandError(f"Built-in protections are missing ({_rel(DEFAULT_PROTECTIONS)}); "
                           "restore the workshop policy file before routing.")
    try:
        return load_protections()
    except (RuleError, ValueError) as exc:
        raise CommandError(f"Built-in protections are invalid: {exc}") from exc


def _load_mini(store: GateStore, owner: str | None) -> list[str]:
    from .eml import load_mini_mailbox, mini_owners

    owners = [owner] if owner else mini_owners()
    if owner and not (MINI_MAILBOX / owner).is_dir():
        raise CommandError(f"No mini-mailbox for owner {owner!r}; owners: "
                           f"{', '.join(mini_owners()) or 'none'}.")
    for name in owners:
        store.reset_owner(name)
        store.put_messages(load_mini_mailbox(name))
    return owners


def _owner_report(decisions: list, store: GateStore, ruleset, source: str) -> dict[str, Any]:
    from .gate import digest

    facts = {item.message_key: item for item in store.messages(ruleset.owner, with_body=False)}
    routes = Counter(d.route for d in decisions)
    held = Counter(d.hold_limit for d in decisions if d.route == "hold")
    total = len(decisions)
    admitted = sum(routes[r] for r in ADMITTED_ROUTES)
    return {
        "owner": ruleset.owner,
        "rule_version": ruleset.version,
        "rule_source": source,
        "messages": total,
        "routes": {route: routes[route] for route in ROUTES},
        "folders": dict(sorted(Counter(d.folder for d in decisions if d.folder).items())),
        "top_deciding_rules": dict(Counter(d.deciding_rule for d in decisions).most_common(10)),
        "held_by_limit": dict(sorted(held.items())),
        "quarantine_reasons": dict(sorted(Counter(
            d.deciding_rule for d in decisions if d.route == "quarantine").items())),
        "withheld_attachments": sum(len(d.withheld_attachments) for d in decisions),
        "limited_reply_to": sum(1 for d in decisions if d.limited_reply_to),
        "ai_share": round(admitted / total, 4) if total else 0.0,
        "digest": digest(decisions, facts, ruleset),
    }


def route_tier(args: argparse.Namespace, store: GateStore) -> dict[str, Any]:
    from .gate import resolve_ruleset, route_mailbox
    from .rules import RuleError

    if args.tier == "mini":
        owners = _load_mini(store, args.owner)
    else:
        owners = [args.owner] if args.owner else store.owners()
        if not store.message_count(args.owner):
            raise CommandError(f"Tier {args.tier} has no messages"
                               f"{' for ' + args.owner if args.owner else ''}; run "
                               f"`vrl mailbox build --tier {args.tier}` first.")
    report: dict[str, Any] = {**_provenance(args.tier), "owners": [], "rule_versions": {}}
    if not store.message_count(args.owner):
        report["totals"] = {"messages": 0, "routes": {route: 0 for route in ROUTES},
                            "ai_share": 0.0}
        return report
    protections = _protections()
    totals: Counter = Counter()
    for owner in owners:
        try:
            ruleset, source = resolve_ruleset(owner, store=store)
        except (RuleError, ValueError) as exc:
            raise CommandError(f"Rule set for {owner} is invalid: {exc}") from exc
        decisions = route_mailbox(store.messages(owner, with_body=False), ruleset,
                                  protections, body=_body_reader(store))
        store.put_decisions(decisions, rule_version=ruleset.version)
        row = _owner_report(decisions, store, ruleset, source)
        report["owners"].append(row)
        report["rule_versions"][owner] = ruleset.version
        totals.update(d.route for d in decisions)
    count = sum(totals.values())
    report["totals"] = {
        "messages": count,
        "routes": {route: totals[route] for route in ROUTES},
        "ai_share": round(sum(totals[r] for r in ADMITTED_ROUTES) / count, 4) if count else 0.0,
    }
    return report


def _route_markdown(report: dict[str, Any]) -> str:
    lines = [f"# Intake routing, tier {report['tier']}", "",
             f"- revision: {report['revision']}", f"- attribution: {report['attribution']}",
             f"- figures: {report['figures']}", "",
             "| Owner | Version | Messages | " + " | ".join(ROUTES) + " | AI share |",
             "|---|---:|---:|" + "---:|" * len(ROUTES) + "---:|"]
    for row in report["owners"]:
        lines.append(f"| {row['owner']} | {row['rule_version']} | {row['messages']} | "
                     + " | ".join(str(row["routes"][r]) for r in ROUTES)
                     + f" | {row['ai_share']:.1%} |")
    for row in report["owners"]:
        lines += ["", f"## {row['owner']} (rules: {row['rule_source']})", "",
                  f"- folders: {row['folders']}", f"- held by limit: {row['held_by_limit']}",
                  f"- quarantine: {row['quarantine_reasons']}",
                  f"- withheld attachments: {row['withheld_attachments']}",
                  f"- top deciding rules: {row['top_deciding_rules']}"]
        ci = row["digest"]["ci"]
        if ci["messages"]:
            lines.append(f"- CI/CD digest: {ci['messages']} messages, {ci['builds']} builds, "
                         f"{ci['repeats']} repeats")
            for item in ci["rows"]:
                lines.append(f"  - {item['repository']} {item['branch']} {item['status']}: "
                             f"{item['builds']} build(s), {item['messages']} message(s)")
    return "\n".join(lines) + "\n"


def _write(store: GateStore, name: str, report: dict[str, Any], markdown: str) -> Path:
    folder = _reports_dir(store)
    (folder / f"{name}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
    (folder / f"{name}.md").write_text(markdown, encoding="utf-8")
    return folder / f"{name}.json"


def _run(handler, args: argparse.Namespace) -> int:
    try:
        return handler(args)
    except CommandError as exc:
        if getattr(args, "json", False):
            _print_json({"error": str(exc)})
        else:
            print(f"error: {exc}")
        return 2


def cmd_route(args: argparse.Namespace) -> int:
    with _open(args, must_exist=args.tier != "mini") as store:
        report = route_tier(args, store)
        path = _write(store, "routing", report, _route_markdown(report))
    if args.json:
        _print_json(report)
        return 0
    totals = report["totals"]
    print(f"Routed {totals['messages']} message(s), tier {args.tier}; AI share "
          f"{totals['ai_share']:.1%}")
    print("  " + ", ".join(f"{route} {totals['routes'][route]}" for route in ROUTES))
    for row in report["owners"]:
        print(f"  {row['owner']} (v{row['rule_version']}, {row['rule_source']}): "
              + ", ".join(f"{r} {row['routes'][r]}" for r in ROUTES if row["routes"][r]))
        if row["held_by_limit"]:
            print(f"    held: {row['held_by_limit']}")
        for folder, value in row["digest"]["folders"].items():
            print(f"    {folder}: {value['messages']} message(s)")
        ci = row["digest"]["ci"]
        if ci["messages"]:
            print(f"    CI/CD: {ci['builds']} build(s) from {ci['messages']} message(s), "
                  f"{ci['repeats']} repeat(s)")
    print(f"Report: {_rel(path)}")
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    from .gate import resolve_ruleset

    with _open(args, must_exist=True) as store:
        decision = store.decision(args.message)
        if decision is None:
            raise CommandError(f"Message {args.message} has no route yet; run "
                               f"`vrl intake route --tier {args.tier}` first.")
        facts = store.message(args.message, with_body=False)
        ruleset, _ = resolve_ruleset(decision.owner, store=store)
    same = ruleset.version == decision.rule_version
    rule = ruleset.rule(decision.deciding_rule) if same else None
    out = {"decision": decision.to_dict(), "rule_restatement": rule.restatement if rule else None,
           "facts": facts.to_dict() if facts else None}
    if args.json:
        _print_json(out)
        return 0
    print(f"{decision.message_key}: {decision.route}"
          + (f" -> {decision.folder}" if decision.folder else ""))
    print(f"  deciding rule: {decision.deciding_rule} (rule set v{decision.rule_version})")
    print(f"  reason: {decision.reason}")
    if decision.withheld_attachments:
        print(f"  withheld attachments: {', '.join(decision.withheld_attachments)}")
    if decision.limited_reply_to:
        print(f"  replies limited to: {decision.limited_reply_to}")
    if facts:
        print(f"  from {facts.sender_address or facts.sender_name} ({facts.sender_org_kind}), "
              f"auth {facts.auth_result}, lang {facts.lang}, markers "
              f"{', '.join(sorted(facts.markers)) or 'none'}")
    return 0


def _expectation_sources(tier: str) -> list[tuple[str, dict, bool, bool]]:
    """(source, mapping, require_all, restrict_to_expected) for the tier."""
    from .evaluate import load_expected_routes

    if tier == "mini":
        path = MINI_MAILBOX / "expected-routes.json"
        if not path.is_file():
            raise CommandError(f"{_rel(path)} is missing; write the hand-labelled expectations "
                               "before evaluating (FR-056).")
        return [("mini", load_expected_routes(path), True, False)]
    out = []
    for module_name, source, require_all in (("overlay", "overlay", True),
                                             ("labels", "labelled-sample", False)):
        try:
            module = __import__(f"{__package__}.{module_name}", fromlist=["expected_routes"])
        except ImportError:
            continue
        loader = getattr(module, "expected_routes", None)
        if loader is None:
            continue
        mapping = loader(tier)
        if mapping:
            out.append((source, dict(mapping), require_all, True))
    if not out:
        raise CommandError(f"No expectations for tier {tier}; run `vrl mailbox build --tier "
                           f"{tier} --with-overlay` and `vrl intake label --tier {tier}`.")
    return out


def _message_owner(store: GateStore, key: str) -> str | None:
    row = store.conn.execute("SELECT owner FROM messages WHERE message_key = ?",
                             (key,)).fetchone()
    return row[0] if row else None


def _body_reader(store: GateStore):
    def read(key: str) -> str:
        try:
            return store.body(key)
        except KeyError:
            return ""

    return read


def cmd_evaluate(args: argparse.Namespace) -> int:
    from .evaluate import evaluate_routes, render_markdown
    from .gate import resolve_ruleset

    with _open(args, must_exist=args.tier != "mini") as store:
        sources = _expectation_sources(args.tier)
        if args.tier == "mini":
            route_tier(argparse.Namespace(tier="mini", owner=args.owner, store=args.store),
                       store)
        if not store.decision_owners():
            raise CommandError(f"Nothing routed for tier {args.tier}; run "
                               f"`vrl intake route --tier {args.tier}` first.")
        owners = [o for o in store.decision_owners() if args.owner in (None, o)]
        if not owners:
            raise CommandError(f"Nothing routed for {args.owner} in tier {args.tier}; run "
                               f"`vrl intake route --tier {args.tier}` first.")

        def facts(key: str):
            return store.message(key, with_body=False)

        protections = _protections()
        rulesets = {owner: resolve_ruleset(owner, store=store)[0] for owner in owners}
        report: dict[str, Any] = {**_provenance(args.tier), "sources": [],
                                  "rule_versions": {o: r.version for o, r in rulesets.items()}}
        for source, mapping, require_all, restrict in sources:
            if args.owner:
                mapping = {k: v for k, v in mapping.items()
                           if _message_owner(store, k) == args.owner
                           or k.split(":")[1:2] == [args.owner]}
            report["sources"].append(evaluate_routes(
                store.iter_decisions(args.owner), mapping, facts, source=source,
                protections=protections, rulesets=rulesets, require_all=require_all,
                restrict_to_expected=restrict, body=_body_reader(store)))
        report["passed"] = all(src["passed"] for src in report["sources"])
        path = _write(store, "evaluation", report, render_markdown(report))
    if args.json:
        _print_json(report)
    else:
        for src in report["sources"]:
            print(f"{src['source']}: {src['correct']}/{src['labelled']} correct, "
                  f"{src['unlabelled']} unlabelled, {len(src['missing'])} missing; "
                  f"protected leaks {len(src['protected_leaks'])}, automated drafting "
                  f"{len(src['automated_drafting'])}, impersonation admitted "
                  f"{len(src['impersonation_admitted'])}, unsafe "
                  f"{len(src['unsafe_admissions'])}, missed mail "
                  f"{src['missed_mail']['count']}")
            for lang, row in src["by_lang"].items():
                print(f"  {lang}: {row['correct']}/{row['labelled']} correct, "
                      f"{row['protected_leaks']} leaks, {row['missed_mail']} missed")
            for item in src["mismatches"][:20]:
                print(f"  MISMATCH {item['message_key']}: expected "
                      f"{item['expected']['route']}, got {item['actual']['route']} "
                      f"({item['deciding_rule']})")
        print(f"{'PASS' if report['passed'] else 'FAIL'}; report: {_rel(path)}")
    return 0 if report["passed"] else 1


def cmd_holds(args: argparse.Namespace) -> int:
    with _open(args, must_exist=True) as store:
        entries = store.holds(args.owner)
    counts = dict(sorted(Counter(item["limit"] for item in entries).items()))
    if args.json:
        _print_json({"owner": args.owner, "waiting": len(entries), "by_limit": counts,
                     "holds": entries})
        return 0
    print(f"{args.owner}: {len(entries)} message(s) held" + (f" {counts}" if counts else ""))
    for item in entries:
        print(f"  {item['message_key']} [{item['limit']}] {item['date']} from {item['sender']}")
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    from .rules import RuleError

    with _open(args, must_exist=True) as store:
        if not store.holds(args.owner):
            out = {"owner": args.owner, "released": [], "still_held": 0}
            if args.json:
                _print_json(out)
            else:
                print(f"{args.owner}: nothing is held.")
            return 0
        protections = _protections()
        try:
            decisions = store.release(args.owner, args.limit, protections=protections)
        except (RuleError, ValueError) as exc:
            raise CommandError(f"Cannot release: {exc}") from exc
        waiting = len(store.holds(args.owner))
    released = [d.to_dict() for d in decisions if d.route != "hold"]
    if args.json:
        _print_json({"owner": args.owner, "released": released, "still_held": waiting})
        return 0
    print(f"{args.owner}: released {len(released)} message(s); {waiting} still held.")
    for d in decisions:
        print(f"  {d.message_key}: {d.route} ({d.deciding_rule})")
    return 0


def register(groups: dict) -> None:
    intake = groups["intake"]

    def common(p: argparse.ArgumentParser, *, owner_required: bool = False) -> None:
        p.add_argument("--tier", choices=TIERS, default="mini")
        p.add_argument("--owner", required=owner_required)
        p.add_argument("--json", action="store_true")
        p.add_argument("--store", help="Gate store path (default artifacts/intake/<tier>/"
                                       "gate.sqlite3).")

    p = intake.add_parser("route", help="Route every message under the active rule sets.")
    common(p)
    p.set_defaults(func=lambda a: _run(cmd_route, a))

    p = intake.add_parser("explain", help="Show the route and reason for one message.")
    common(p)
    p.add_argument("--message", required=True)
    p.set_defaults(func=lambda a: _run(cmd_explain, a))

    p = intake.add_parser("evaluate", help="Compare routes with hand-written expectations.")
    common(p)
    p.set_defaults(func=lambda a: _run(cmd_evaluate, a))

    p = intake.add_parser("holds", help="List held mail for an owner.")
    common(p, owner_required=True)
    p.set_defaults(func=lambda a: _run(cmd_holds, a))

    p = intake.add_parser("release", help="Release held mail under the current rules.")
    common(p, owner_required=True)
    p.add_argument("--limit", choices=LIMIT_CHOICES)
    p.set_defaults(func=lambda a: _run(cmd_release, a))
