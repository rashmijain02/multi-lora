# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Manual smoke test: draft one thread of the bundled fictional demo fixture with a LiteLLM model.

This makes real network calls to the LiteLLM proxy (two chat completions: plan, then write), so
it is never part of the test suite. It needs ``LITELLM_MASTER_KEY`` in the environment and a
running proxy at ``REPLYOPS_LITELLM_BASE`` (default ``http://127.0.0.1:4000``). Everything else
is isolated: a throwaway ReplyOps home and PersonaDesk ledger in a temporary folder, removed on
exit, with the demo's own config. Only the pinned fictional fixtures are read, imported like a
real export (production mode), so this exercises exactly the path a real mailbox takes.
Nothing is sent. Run from the repository root::

    cd workshops/090-prompt-evolution-lab
    uv run python scripts/smoke_litellm.py --lm litellm/claude-sonnet-5.5

It prints the draft receipt, then the unsent draft (subject, body, evidence, uncertainties).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
DEFAULT_THREAD = "<demo-001@mailbox.replyops.test>"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--lm", default="litellm/claude-sonnet-5.5",
                        help="Drafting LM, e.g. litellm/claude-haiku-5.5")
    parser.add_argument("--thread", default=DEFAULT_THREAD,
                        help="Thread root Message-ID in the demo fixture")
    args = parser.parse_args()

    from hermes_plugin.store import open_store

    from replyops import demo, drafting, dspy_program, identity, service
    from replyops.errors import ReplyOpsError
    from replyops.mapping import FieldMapping
    from replyops.registry import Workspace

    export = demo.load_fixture(LAB / "fixtures" / demo.EXPORT)
    mapping = FieldMapping.from_dict(json.loads(demo.load_fixture(
        LAB / "fixtures" / demo.MAPPING)))
    owner = identity.os_principal()
    try:
        lm = dspy_program.production_lm(args.lm)  # fails before any I/O without the key
    except ReplyOpsError as exc:
        print(json.dumps({"ok": False, "error": exc.code, "message": str(exc)}, indent=2))
        return 2

    with tempfile.TemporaryDirectory(prefix="replyops-smoke-") as tmp:
        home = Path(tmp) / "home"
        config = Path(tmp) / "config"
        config.mkdir(parents=True)
        for name, document in demo.demo_config(owner).items():
            (config / f"{name}.json").write_text(json.dumps(document, indent=2),
                                                 encoding="utf-8")
        ws = Workspace.open(home, config)
        store = open_store(home / "state" / f"{demo.PROFILE}.db")
        try:
            imported = service.import_file(ws, principal=owner, account_id=demo.ACCOUNT,
                                           data=export, mapping=mapping)
            receipt = drafting.draft_reply(ws, store, principal=owner,
                                           account_id=demo.ACCOUNT,
                                           dataset_id=imported["dataset_id"],
                                           thread_id=args.thread, lm=lm)
            draft = store.latest_draft(receipt["job_id"])
        except ReplyOpsError as exc:
            print(json.dumps({"ok": False, "error": exc.code, "message": str(exc),
                              "details": exc.details}, indent=2, default=str))
            return 2
        finally:
            store.conn.close()
            ws.close()
    print("== receipt ==")
    print(json.dumps(receipt, indent=2, default=str))
    print("== unsent draft (for review; nothing was sent) ==")
    print(json.dumps({"subject": draft["writer"].get("subject"), "body": draft["body"],
                      "evidence": [e["context_id"] for e in draft["evidence"]],
                      "uncertainties": draft["uncertainties"],
                      "plan": draft["writer"].get("plan")}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
