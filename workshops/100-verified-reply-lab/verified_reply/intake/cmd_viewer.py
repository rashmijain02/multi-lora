"""`vrl corpus view`: local, read-only side-by-side viewer of corpus rows and our conversion."""

from __future__ import annotations

import argparse
import webbrowser
from pathlib import Path

from . import viewer
from .corpus import CorpusError
from .mailboxes import MailboxError


def cmd_view(args: argparse.Namespace) -> int:
    tier = args.tier or viewer.default_tier()
    try:
        server = viewer.make_server(None, args.port, args.host)
    except viewer.ViewerError as exc:
        print(f"error: {exc}")
        return 2
    try:
        try:
            view = viewer.Viewer(tier, rebuild=args.rebuild_index)
        except (viewer.ViewerError, CorpusError, MailboxError) as exc:
            print(f"error: {exc}")
            return 2
        server.viewer = view
        url = f"http://{viewer.HOST}:{server.server_address[1]}/"
        print(f"viewer index ready in {view.index_seconds} s ({view.total:,} rows, tier {tier})")
        print(f"serving read-only on {url} (Ctrl+C to stop)")
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("stopped")
        view.close()
        return 0
    finally:
        server.server_close()


def cmd_pairs(args: argparse.Namespace) -> int:
    import time

    from . import trainpairs

    tier = args.tier or viewer.default_tier()
    started = time.perf_counter()
    try:
        view = viewer.Viewer(tier)
    except (viewer.ViewerError, CorpusError, MailboxError) as exc:
        print(f"error: {exc}")
        return 2
    view.rg_cache = 32
    try:
        out = Path(args.out) if args.out else None
        if args.scrub != "none":
            from . import privacy

            if not privacy.status()["available"]:
                print(f"error: {privacy.INSTALL_HINT}")
                return 2
        manifest = trainpairs.export(view, owner=args.owner, lang=args.lang, limit=args.limit,
                                     out_path=out, scrub=args.scrub)
    finally:
        view.close()
    counts = manifest["counts"]
    print(f"reply pairs, tier {tier} (gate-curated; corpus text is LLM-generated, gate "
          "authentication simulated)")
    print(f"  inbox items examined: {counts['inbox_items_examined']:,}")
    for route, n in sorted(manifest["inbox_by_gate_route"].items(), key=lambda x: -x[1]):
        print(f"    gate route {route}: {n:,}")
    remaining = counts["inbox_items_examined"]
    for code in ("gate_not_drafting", "no_owner_reply", "empty", "target_in_conversation",
                 "pii_leak", "scrubbed_empty", "scrubbed_target_in_conversation", "duplicate"):
        n = manifest["exclusions_by_code"].get(code, 0)
        if not n and code.startswith(("pii", "scrubbed")):
            continue
        remaining -= n
        print(f"  - {code}: {n:,}  -> {remaining:,} left")
    if manifest.get("privacy"):
        priv = manifest["privacy"]
        print(f"  scrub {manifest['scrub']}: entities {priv['entities_by_type']}")
        print(f"  leakage exclusions: {priv['excluded_by_leak_code'] or 'none'}")
        presidio = priv["presidio"]
        state = "available (English only)" if presidio["available"] else presidio["reason"]
        print(f"  presidio: {state}")
    print(f"  pairs written: {counts['pairs']:,} ({manifest['pairs_by_language']})")
    print(f"  {manifest['jsonl']} sha256 {manifest['jsonl_sha256']}")
    print(f"  manifest: {manifest['manifest_path']}")
    print(f"  time: {time.perf_counter() - started:.1f} s")
    return 0


def register(groups: dict) -> None:
    p = groups["corpus"].add_parser(
        "pairs", help="Export gate-curated reply-training pairs (Workshop 2 JSONL).")
    p.add_argument("--tier", choices=viewer.VIEW_TIERS, default=None,
                   help="Corpus tier (default 1m when fetched, otherwise 10k).")
    p.add_argument("--owner", default=None, help="Only this mailbox owner's received mail.")
    p.add_argument("--lang", default=None, help="Only messages in this language.")
    p.add_argument("--limit", type=int, default=None, help="Stop after N pairs.")
    p.add_argument("--out", default=None,
                   help="Output JSONL (default artifacts/training/<tier>/reply-pairs.jsonl).")
    p.add_argument("--scrub", choices=("none", "placeholders", "fake"), default="none",
                   help="Scrub PII with the shared synthdata library (needs the privacy extra); "
                        "writes reply-pairs.<mode>.jsonl and drops pairs that fail the leak gate.")
    p.set_defaults(func=cmd_pairs)
    p = groups["corpus"].add_parser(
        "view", help="Open a local, read-only side-by-side viewer of the corpus and our output.")
    p.add_argument("--tier", choices=viewer.VIEW_TIERS, default=None,
                   help="Corpus tier (default 1m when fetched, otherwise 10k).")
    p.add_argument("--port", type=int, default=viewer.DEFAULT_PORT,
                   help=f"Loopback port (default {viewer.DEFAULT_PORT}); refused if not free.")
    p.add_argument("--host", choices=(viewer.HOST,), default=viewer.HOST,
                   help="Fixed to 127.0.0.1; the viewer never listens on other addresses.")
    p.add_argument("--rebuild-index", action="store_true",
                   help="Discard and rebuild the cached row index under artifacts/viewer/.")
    p.add_argument("--no-browser", action="store_true", help="Do not open a browser.")
    p.set_defaults(func=cmd_view)
