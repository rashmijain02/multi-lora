# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Triage N prepared helpdesk tickets in production mode and compare the labels.

Drafts the first ``--limit`` threads (in time order) of a **real import** of the tickets
prepared by ``scripts/prepare_hf_tickets.py`` with the one-call baseline program
``--program triage_reply`` (:mod:`replyops.triage_reply`) through the normal production
drafting path (:func:`replyops.drafting.draft_reply`: same guards, unsent drafts awaiting
review, never learning material). Then, **after** the model calls, it compares each draft's
predicted ``priority`` and ``tag`` with the dataset's queue and priority from the adapter's
``labels.json``. The labels file is validated up front but is never passed to drafting, so no
label can reach a prompt.

Writes ``<out>.json`` (summary plus rows) and ``<out>.csv`` (rows): handles, message IDs of the
prepared tickets, enum labels, booleans and error codes only; no subject, body or reply text.
The default output is under the git-ignored ``artifacts/hf-helpdesk/``. Usage, from
``workshops/090-prompt-evolution-lab`` (``litellm/<model>`` needs the LiteLLM proxy and
``LITELLM_MASTER_KEY``; ``fake`` runs offline)::

    uv run python scripts/triage_tickets.py --profile ro-helpdesk \\
        --home artifacts/replyops-helpdesk --dataset <imported-dataset> \\
        --labels artifacts/hf-helpdesk/labels.json --limit 20 \\
        --program triage_reply --lm litellm/<model>

Re-running reuses each ticket's existing draft job (same program digest, LM and target), so a
second run reports the stored labels without new model calls; a failed job is retried.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from replyops import drafter, drafting, helpdesk, triage_reply  # noqa: E402
from replyops.errors import ReplyOpsError  # noqa: E402

REPORT_SCHEMA = "replyops.triage_tickets_report/1"
DEFAULT_OUT = LAB / "artifacts" / "hf-helpdesk" / "triage-report"
COLUMNS = ["n", "target_message_id", "job_id", "status", "error", "predicted_priority",
           "gold_priority", "priority_correct", "predicted_tag", "gold_tag", "tag_correct"]


def ticket_threads(snapshot: Any, limit: int) -> list[str]:
    """Thread IDs with an incoming message, ordered by their first message, first ``limit``."""
    first: dict[str, tuple[str, str]] = {}
    for record in snapshot.records:
        if record.direction == "outbound":
            continue
        key = (record.sent_at, record.message_id)
        if record.thread_id not in first or key < first[record.thread_id]:
            first[record.thread_id] = key
    return sorted(first, key=lambda t: first[t])[:limit]


def triage_tickets(ws: Any, store: Any, *, principal: str, account_id: str, dataset_id: str,
                   labels_raw: Any, limit: int, lm: Any,
                   program: str = triage_reply.PROGRAM_NAME) -> dict[str, Any]:
    if program != triage_reply.PROGRAM_NAME:
        raise ReplyOpsError("PROGRAM_NOT_CONFIGURED", "This runner drafts with triage_reply.")
    if limit < 1:
        raise ReplyOpsError("INVALID_REQUEST", "--limit must be at least 1.")
    labels = helpdesk.load_labels(labels_raw)  # validated now, compared only after drafting
    ws.authorize(principal, account_id, "draft", dataset_id)
    source = drafter.resolve_draft_source(ws, account_id, dataset_id)
    if source.input_class != "real":
        raise ReplyOpsError("PRODUCTION_INPUT_REQUIRED",
                            "This runner drafts a real import of the prepared tickets.")
    drafted: list[dict[str, Any]] = []
    for n, thread_id in enumerate(ticket_threads(source.snapshot, limit), start=1):
        try:
            receipt = drafting.draft_reply(ws, store, principal=principal,
                                           account_id=account_id, dataset_id=dataset_id,
                                           thread_id=thread_id, lm=lm, program=program)
        except ReplyOpsError as exc:
            drafted.append({"n": n, "thread_id": thread_id, "job_id": None,
                            "status": "failed", "error": exc.code})
            continue
        drafted.append({"n": n, "thread_id": thread_id, "job_id": receipt["job_id"],
                        "status": receipt["status"], "error": None})
    rows = []  # the comparison happens only here, after every model call
    for item in drafted:
        draft = store.latest_draft(item["job_id"]) if item["job_id"] else None
        writer = draft["writer"] if draft is not None else {}
        target = (writer.get("cutoff") or {}).get("target_message_id") or next(
            (m.message_id for m in reversed(source.snapshot.thread(item["thread_id"]))
             if m.direction != "outbound"), None)
        gold = labels.get(target) or {}
        gold_tag = triage_reply.TAG_FOR_QUEUE.get(gold.get("queue"))
        gold_priority = gold.get("priority")
        predicted_priority = writer.get("priority")
        tags = triage_reply.predicted_tags(writer)
        predicted_tag = ", ".join(tags) or None
        rows.append({
            "n": item["n"], "target_message_id": target, "job_id": item["job_id"],
            "status": item["status"], "error": item["error"],
            "predicted_priority": predicted_priority, "gold_priority": gold_priority,
            "priority_correct": None if gold_priority is None or predicted_priority is None
            else predicted_priority == gold_priority,
            "predicted_tag": predicted_tag, "gold_tag": gold_tag,
            "tag_correct": None if gold_tag is None or not tags
            else gold_tag in tags})  # the dataset queue is among the predicted tags

    def accuracy(key: str) -> float | None:
        marks = [r[key] for r in rows if r[key] is not None]
        return round(sum(marks) / len(marks), 4) if marks else None

    return {
        "schema": REPORT_SCHEMA, "dataset_id": dataset_id, "mode": source.mode,
        "program": {"id": triage_reply.PROGRAM_ID, "version": triage_reply.PROGRAM_VERSION,
                    "digest": triage_reply.program_digest(),
                    "prompt_file": triage_reply.prompt_file()},
        "lm": str(getattr(lm, "lm_id", None) or "custom"),
        "network": triage_reply.lm_network(lm),
        "counts": {"tickets": len(rows),
                   "drafted": sum(1 for r in rows if r["error"] is None),
                   "failed": dict(Counter(r["error"] for r in rows if r["error"])),
                   "compared": sum(1 for r in rows if r["tag_correct"] is not None)},
        "metrics": {"priority_accuracy": accuracy("priority_correct"),
                    "tag_accuracy": accuracy("tag_correct")},
        "rows": rows,
        "note": "Unsent drafts for operator review; nothing was sent. Labels are compared "
                "after drafting and never reach a prompt.",
    }


def write_report(report: dict[str, Any], out: Path) -> tuple[Path, Path]:
    out.parent.mkdir(parents=True, exist_ok=True)
    json_path, csv_path = out.with_suffix(".json"), out.with_suffix(".csv")
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in report["rows"]:
        writer.writerow({k: "" if row[k] is None else row[k] for k in COLUMNS})
    csv_path.write_text(buffer.getvalue(), encoding="utf-8", newline="")
    return json_path, csv_path


def main(argv: list[str] | None = None) -> int:
    from replyops import identity
    from replyops.accounts import require_id
    from replyops.demo import config_for_home
    from replyops.paths import replyops_home
    from replyops.registry import Workspace

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", required=True, help="Account profile (as in hermes -p)")
    parser.add_argument("--home", help="Runtime home (default: REPLYOPS_HOME or artifacts/)")
    parser.add_argument("--state-db", help="Job ledger SQLite (default: <home>/state/<profile>.db)")
    parser.add_argument("--dataset", required=True, help="Real import of the prepared tickets")
    parser.add_argument("--labels", type=Path, required=True,
                        help="labels.json from scripts/prepare_hf_tickets.py")
    parser.add_argument("--limit", type=int, default=20, help="Number of tickets (default 20)")
    parser.add_argument("--program", choices=[triage_reply.PROGRAM_NAME],
                        default=triage_reply.PROGRAM_NAME)
    parser.add_argument("--lm", default="fake", help="'fake' (offline) or 'litellm/<model>'")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help="Report path without suffix; writes .json and .csv "
                             "(default artifacts/hf-helpdesk/triage-report)")
    args = parser.parse_args(argv)
    profile = require_id(args.profile, "profile")
    try:
        labels_raw = json.loads(args.labels.read_text(encoding="utf-8-sig"))
        home = replyops_home(args.home)
        ws = Workspace.open(home, config_for_home(home))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__}), file=sys.stderr)
        return 2
    except ReplyOpsError as exc:
        print(json.dumps(exc.as_dict()), file=sys.stderr)
        return 2
    store = None
    try:
        from hermes_plugin.store import open_store  # PersonaDesk's ledger (path dependency)

        store = open_store(Path(args.state_db) if args.state_db
                           else home / "state" / f"{profile}.db")
        account = ws.accounts.for_profile(profile)
        report = triage_tickets(ws, store, principal=identity.os_principal(),
                                account_id=account.account_id, dataset_id=args.dataset,
                                labels_raw=labels_raw, limit=args.limit,
                                lm=triage_reply.resolve_lm(args.lm), program=args.program)
    except ReplyOpsError as exc:
        print(json.dumps(exc.as_dict()), file=sys.stderr)
        return 2
    finally:
        ws.close()
        if store is not None:
            store.conn.close()
    json_path, csv_path = write_report(report, args.out)
    print(json.dumps({"ok": True, "counts": report["counts"], "metrics": report["metrics"],
                      "lm": report["lm"], "network": report["network"],
                      "report": [json_path.name, csv_path.name]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
