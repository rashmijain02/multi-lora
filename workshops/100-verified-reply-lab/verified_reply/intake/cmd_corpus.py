"""`vrl corpus fetch|status`, `vrl mailbox build|owners|export`, `vrl intake savings|label`."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from . import corpus, labels, mailboxes, savings

TIERS = ("mini", *corpus.TIERS)
WORKSHOP = Path(__file__).resolve().parents[2]


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _fail(exc: Exception) -> int:
    print(f"error: {exc}")
    return 2


def _rel(path: str | Path) -> str:
    try:
        return Path(path).resolve().relative_to(WORKSHOP).as_posix()
    except ValueError:
        return str(path)


# --------------------------------------------------------------------------------- corpus

def cmd_fetch(args: argparse.Namespace) -> int:
    try:
        manifest = corpus.fetch(args.tier, approve=args.approve_download)
    except corpus.CorpusError as exc:
        return _fail(exc)
    if args.json:
        _print_json(manifest)
    else:
        print(f"manifest: {_rel(corpus.manifest_path(args.tier))}")
        print(f"attribution: {manifest['attribution']}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    rows = corpus.status(args.tier if args.tier != "mini" else None)
    if args.json:
        _print_json(rows)
        return 0
    for row in rows:
        state = "fetched" if row["fetched"] else "not fetched"
        print(f"{row['tier']:>5}  {state:<11}  {row['dataset']} @ {row['revision']}")
        for f in row.get("files", []) if row["fetched"] else []:
            print(f"         {f['path']}  {f['bytes']:,} bytes  sha256 {f['sha256']}")
        if row["fetched"]:
            print(f"         {row['attribution']}")
    return 0


# -------------------------------------------------------------------------------- mailbox

def _mini_build(args: argparse.Namespace) -> int:
    from .eml import load_mini_mailbox
    from .store import open_store

    items = load_mini_mailbox()
    store = open_store("mini")
    stored = store.put_messages(items)
    summary = {"tier": "mini", "messages": len(items), "stored": stored,
               "owners": sorted({f.owner for f, _ in items})}
    _print_json(summary) if args.json else print(
        f"mini: {len(items)} messages for owners {', '.join(summary['owners'])}")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    if args.tier == "mini":
        return _mini_build(args)
    try:
        info = mailboxes.build(args.tier, with_overlay=args.with_overlay,
                               out=(lambda _m: None) if args.json else print)
    except (corpus.CorpusError, mailboxes.MailboxError) as exc:
        return _fail(exc)
    if args.json:
        _print_json({k: v for k, v in info.items() if k != "persons"})
        return 0
    for role, pid in info["story_roles"].items():
        print(f"  story role {role:<10} -> {pid or 'unmapped'}")
    if info["unmapped_story_roles"]:
        print(f"  unmapped story roles: {', '.join(info['unmapped_story_roles'])}")
    print(f"  internal people without a parsable role: {len(info['unparsed_internal_roles'])}")
    if info["overlay"]:
        print(f"  overlay: {info['overlay']['count']} messages injected "
              f"({', '.join(info['overlay']['templates'])})")
    print(f"  timings: {info['timings_seconds']}")
    return 0


def cmd_owners(args: argparse.Namespace) -> int:
    if args.tier == "mini":
        from .eml import mini_owners

        owners = mini_owners()
        _print_json(owners) if args.json else print("\n".join(owners))
        return 0
    try:
        info = mailboxes.load_mailboxes(args.tier)
    except mailboxes.MailboxError as exc:
        return _fail(exc)
    persons = info["persons"]
    if args.json:
        _print_json({"tier": args.tier, "story_roles": info["story_roles"],
                     "unmapped_story_roles": info["unmapped_story_roles"], "persons": persons})
        return 0
    print(f"{'owner':<34} {'story':<10} {'role':<28} {'department':<36} {'inbox':>6} {'sent':>5}"
          "  active window")
    shown = persons if args.all else [p for p in persons if p["org_kind"] == "internal"][:40]
    for p in shown:
        print(f"{p['person_id'][:34]:<34} {p.get('story_role') or '':<10} {p['role'][:28]:<28} "
              f"{p['department'][:36]:<36} {p['inbox']:>6} {p['sent']:>5}  "
              f"{p['active_from'][:10]}..{p['active_to'][:10]}")
    if not args.all and len(shown) < len(persons):
        print(f"({len(persons) - len(shown)} more owners; use --all or --json)")
    if info["unmapped_story_roles"]:
        print(f"unmapped story roles: {', '.join(info['unmapped_story_roles'])}")
    print(f"internal people without a parsable role: {len(info['unparsed_internal_roles'])}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    if args.tier == "mini":
        return _fail(mailboxes.MailboxError(
            "the mini-mailbox is already .eml files under fixtures/mailbox-mini/"))
    try:
        result = mailboxes.export(args.tier, args.owner, fmt=args.format)
    except (corpus.CorpusError, mailboxes.MailboxError) as exc:
        return _fail(exc)
    result["path"] = _rel(result["path"])
    if args.json:
        _print_json(result)
    else:
        print(f"exported {result['owner']} ({result.get('story_role') or 'no story role'}) to "
              f"{result['path']} as {result['format']}: {result['folders']}")
    return 0


# --------------------------------------------------------------------------------- intake

def _expectations(tier: str) -> dict[str, dict]:
    from . import overlay

    found: dict[str, dict] = {}
    if tier == "mini":
        path = WORKSHOP / "fixtures" / "mailbox-mini" / "expected-routes.json"
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            for key, exp in raw.get("messages", {}).items():
                found[key] = {**exp, "source": "mini"}
        return found
    found.update(overlay.expectations(tier))
    found.update(labels.expectations(tier))
    return found


def _tier_meta(tier: str) -> tuple[str, str]:
    if tier == "mini":
        return "repository commit", "Fictional mini-mailbox written for this workshop."
    info = mailboxes.load_mailboxes(tier)
    return info["revision"], info["attribution"]


def run_savings(tier: str, *, scenario: str | None = None, store: Any = None) -> dict:
    if store is None:
        from .store import open_store

        store = open_store(tier)
    revision, attribution = _tier_meta(tier)
    routes: dict[str, str] = {}
    versions: dict[str, int] = {}
    for decision in store.decisions():
        routes[decision.message_key] = decision.route
        versions[decision.owner] = decision.rule_version
    items = (f.to_dict() for f in store.messages(with_body=False))
    return savings.compute(items, routes, _expectations(tier), tier=tier, revision=revision,
                           attribution=attribution, prices=savings.load_prices(),
                           scenario=scenario, rule_versions=versions)


def cmd_savings(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    try:
        if args.calibrate is not None:
            savings.calibrate(args.calibrate, approve_spend=args.approve_spend)
        report = run_savings(args.tier, scenario=args.price_scenario)
    except (savings.SavingsError, mailboxes.MailboxError, corpus.CorpusError) as exc:
        return _fail(exc)
    report["elapsed_seconds"] = round(time.perf_counter() - started, 2)
    out_dir = mailboxes.tier_state_dir(args.tier) / "reports"
    jpath, mpath = savings.write_report(report, out_dir)
    if args.json:
        _print_json(report)
    else:
        print(savings.to_markdown(report).split("\n## Breakdown")[0])
        print(f"reports: {_rel(jpath)}, {_rel(mpath)} ({report['elapsed_seconds']} s)")
    if not report["reconciliation"]["ok"]:
        print("totals do not reconcile: " + "; ".join(report["reconciliation"]["problems"]))
        return 1
    return 0


def cmd_label(args: argparse.Namespace) -> int:
    from .store import open_store

    if args.tier == "mini":
        return _fail(labels.LabelError("the mini-mailbox is already labelled by hand"))
    try:
        info = mailboxes.load_mailboxes(args.tier)
    except mailboxes.MailboxError as exc:
        return _fail(exc)
    owners = [pid for pid in info["story_roles"].values() if pid]
    if not owners:
        return _fail(labels.LabelError("no mapped owners to sample from"))
    store = open_store(args.tier)
    facts = {}
    for owner in owners:
        for f in store.messages(owner):
            facts[f.message_key] = f
    sample = labels.draw_sample((f.to_dict() for f in facts.values()), owners, size=args.size,
                                seed=args.seed)
    if args.sample_only or not args.labelled_by:
        sample_path = mailboxes.tier_state_dir(args.tier) / "label-sample.json"
        sample_path.write_text(json.dumps({"tier": args.tier, "revision": info["revision"],
                                           **sample}, indent=2) + "\n", encoding="utf-8")
        print(f"sample of {len(sample['message_keys'])} messages from {sample['population']:,} "
              f"in {len(sample['strata'])} strata (seed {sample['seed']}) written to "
              f"{_rel(sample_path)}")
        if not args.labelled_by:
            print("to label, run `uv run vrl intake label --tier "
                  f"{args.tier} --as \"Your Name\"` (a human must choose every route)")
        return 0

    def fetch(key: str):
        return facts[key].to_dict(), store.body(key)

    try:
        result = labels.label_session(args.tier, sample, fetch, labelled_by=args.labelled_by,
                                      revision=info["revision"], attribution=info["attribution"],
                                      ai_assisted=args.ai_assisted, limit=args.limit)
    except labels.LabelError as exc:
        return _fail(exc)
    result["path"] = _rel(result["path"])
    _print_json(result) if args.json else print(
        f"labelled {result['labelled_now']} now, {result['labelled_total']} of "
        f"{result['sample_size']} in total; saved to {result['path']}")
    return 0


def register(groups: dict) -> None:
    p = groups["corpus"].add_parser("fetch", help="Download a pinned corpus tier (opt-in).")
    p.add_argument("--tier", choices=list(corpus.TIERS), required=True)
    p.add_argument("--approve-download", action="store_true",
                   help="Owner approval for the network download (required).")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_fetch)

    p = groups["corpus"].add_parser("status", help="Show fetched tiers, revisions, and hashes.")
    p.add_argument("--tier", choices=TIERS)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status, tier=None)

    p = groups["mailbox"].add_parser("build", help="Build per-person mailboxes for a tier.")
    p.add_argument("--tier", choices=TIERS, default="mini")
    p.add_argument("--with-overlay", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_build)

    p = groups["mailbox"].add_parser("owners", help="List mailbox owners and story roles.")
    p.add_argument("--tier", choices=TIERS, default="mini")
    p.add_argument("--all", action="store_true", help="Include external and all internal owners.")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_owners)

    p = groups["mailbox"].add_parser("export", help="Write one owner's mailbox as files.")
    p.add_argument("--tier", choices=TIERS, default="mini")
    p.add_argument("--owner", required=True, help="Person id, address, or mapped story role.")
    p.add_argument("--format", choices=("eml", "mbox"), default="eml")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_export)

    p = groups["intake"].add_parser("savings", help="Send-everything vs gate-first estimate.")
    p.add_argument("--tier", choices=TIERS, default="mini")
    p.add_argument("--price-scenario")
    p.add_argument("--calibrate", type=int, metavar="N",
                   help="Opt-in: measure real token counts on N messages with a model.")
    p.add_argument("--approve-spend", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_savings)

    p = groups["intake"].add_parser("label", help="Human labelling of the stratified sample.")
    p.add_argument("--tier", choices=TIERS, default="10k")
    p.add_argument("--as", dest="labelled_by", default="", help="The human labeller's name.")
    p.add_argument("--size", type=int, default=labels.DEFAULT_SIZE)
    p.add_argument("--seed", type=int, default=labels.DEFAULT_SEED)
    p.add_argument("--limit", type=int, help="Stop after this many labels.")
    p.add_argument("--ai-assisted", action="store_true",
                   help="Record that an AI suggestion was shown (the human still decides).")
    p.add_argument("--sample-only", action="store_true",
                   help="Write the drawn sample to artifacts and stop.")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_label)
