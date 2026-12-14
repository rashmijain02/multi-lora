"""`vrl intake log` (what the AI saw, FR-053) and `vrl intake deliver` (in-process agent pull)."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from typing import Any

from .accesslog import AccessLog, IntakeDelivery

TIERS = ("mini", "1k", "10k", "100k", "1m")
NOT_SEEN = ("file", "hold", "quarantine", "human")


def _emit(args: argparse.Namespace, payload: Any, text: str) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        print(text)


def _fail(args: argparse.Namespace, code: int, message: str) -> int:
    _emit(args, {"ok": False, "error": message}, f"error: {message}")
    return code


def _open(tier: str) -> Any:
    from .store import open_store, store_path

    if not store_path(tier).is_file():
        raise FileNotFoundError(f"no gate store for tier {tier}; run "
                                f"`vrl intake route --tier {tier}` first")
    return open_store(tier)


def cmd_log(args: argparse.Namespace) -> int:
    try:
        store = _open(args.tier)
    except FileNotFoundError as exc:
        return _fail(args, 2, str(exc))
    log = AccessLog(store)
    entries = log.entries(args.owner, args.start, args.end)
    routes = Counter(d.route for d in store.decisions(args.owner))
    chain_ok = log.verify_chain()
    payload = {
        "owner": args.owner, "tier": args.tier, "from": args.start, "to": args.end,
        "entries": entries, "chain_valid": chain_ok,
        "never_seen_by_ai": {route: routes.get(route, 0) for route in NOT_SEEN},
        "admitted_not_yet_delivered": IntakeDelivery(store).pending(args.owner),
        "note": "Identifiers, routes, rules, and reasons only; message bodies are never logged.",
    }
    lines = [f"What the AI saw for {args.owner} ({args.start or 'start'} to {args.end or 'now'}, "
             f"tier {args.tier}): {len(entries)} message(s)."]
    for entry in entries:
        lines.append(f"  #{entry['seq']} {entry['delivered_at']} {entry['message_key']} "
                     f"{entry['route']} by {entry['deciding_rule']} v{entry['rule_version']}")
    seen = ", ".join(f"{route} {count}" for route, count in payload["never_seen_by_ai"].items())
    lines.append(f"Never shown to the AI (current routes): {seen}.")
    lines.append(f"Admitted but not delivered yet: {payload['admitted_not_yet_delivered']}.")
    lines.append(f"Hash chain: {'valid' if chain_ok else 'BROKEN (the log was altered)'}.")
    _emit(args, payload, "\n".join(lines))
    return 0 if chain_ok else 1


def cmd_deliver(args: argparse.Namespace) -> int:
    try:
        store = _open(args.tier)
    except FileNotFoundError as exc:
        return _fail(args, 2, str(exc))
    delivery = IntakeDelivery(store)
    delivered = []
    for _ in range(args.count):
        payload = delivery.next(args.owner)
        if payload is None:
            break
        delivered.append({key: payload[key] for key in
                          ("message_key", "route", "deciding_rule", "rule_version",
                           "withheld_attachments", "log_seq")})
    lines = [f"Delivered {len(delivered)} admitted message(s) for {args.owner} through the "
             "host-side gate (in-process; the same path as GET /v1/intake/next)."]
    lines += [f"  {d['message_key']} {d['route']} by {d['deciding_rule']} "
              f"v{d['rule_version']}" for d in delivered]
    lines.append(f"Next: vrl intake log --owner {args.owner}")
    _emit(args, {"owner": args.owner, "delivered": delivered}, "\n".join(lines))
    return 0


def register(groups: dict) -> None:
    intake = groups["intake"]

    p = intake.add_parser("log", help="List what the AI saw (no bodies) and verify the log.")
    p.add_argument("--owner", required=True)
    p.add_argument("--from", dest="start", help="YYYY-MM-DD or ISO time (delivery time)")
    p.add_argument("--to", dest="end", help="YYYY-MM-DD (whole day) or ISO time")
    p.add_argument("--tier", default="mini", choices=TIERS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_log)

    p = intake.add_parser("deliver", help="Simulate the agent pulling admitted mail (logged).")
    p.add_argument("--owner", required=True)
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--tier", default="mini", choices=TIERS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_deliver)
