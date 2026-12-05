# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Point-in-time replay over approved converted synthetic data (PROPOSAL.md section 4).

For every selected case of an approved converted snapshot the runner:

1. builds the drafting context with :func:`replyops.context.build_context`: the case's target
   message plus earlier messages of the same synthetic thread only. Later messages (including
   a generated follow-up after the reference reply) are excluded; the reference reply itself
   is not in ``messages.jsonl`` at all but in a separate hidden file;
2. runs the Phase 2 DSPy program with a fresh offline fake LM per case;
3. only then reads the hidden reference reply, checks that neither it nor any message after the
   cutoff appears in any prompt the LM received (``FakeReplyLM.prompts``), and scores the
   draft against it.

Mode is ``historical_fidelity`` over fictional history: the policy/profile are the program's
fixed Phase 2 defaults (no later preference exists yet). Cases must belong to a family whose
split matches the source manifest, and no family may appear in another conversion of the same
source. Learning splits (train/validation) replay by default; the sealed test split replays
only with an explicit ``sealed_evaluation`` and the exposure is recorded.

The report holds handles, digests, counts and numbers only, never message or draft text. The
fake LM makes every score a pipeline check, not a quality measurement, and every result is
synthetic-only. No raw store is read: data comes from the approved snapshot only.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from typing import Any

from .context import build_context
from .conversion import load_snapshot_extra, snapshot_manifest
from .drafter import resolve_snapshot
from .errors import ReplyOpsError
from .leakage import tokens
from .records import EmailMessage, canonical_json, digest_json
from .registry import Workspace, atomic_write, now
from .splits import LEARNING_SPLITS, family_splits

REPORT_SCHEMA = "replyops.replay_report/1"
MODE = "historical_fidelity"
NOTE = ("Offline fake LM: drafts are deterministic placeholders, so scores are pipeline checks, "
        "not quality. All cases are fictional; nothing here is evidence about real mail.")


def token_f1(candidate: str, reference: str) -> float:
    a, b = tokens(candidate), tokens(reference)
    if not a or not b:
        return 0.0
    remaining: dict[str, int] = {}
    for t in b:
        remaining[t] = remaining.get(t, 0) + 1
    overlap = 0
    for t in a:
        if remaining.get(t, 0) > 0:
            overlap += 1
            remaining[t] -= 1
    if not overlap:
        return 0.0
    precision, recall = overlap / len(a), overlap / len(b)
    return round(2 * precision * recall / (precision + recall), 4)


def _leaks(prompts: list[str], hidden: list[EmailMessage]) -> list[str]:
    codes = []
    for message in hidden:
        body = message.body_text.strip()
        if any(message.message_id in p or (body and body in p) for p in prompts):
            codes.append("HIDDEN_TEXT_IN_PROMPT")
    return codes


def replay(ws: Workspace, *, principal: str, account_id: str, dataset_id: str,
           split: str | None = None, sealed_evaluation: bool = False,
           lm_factory: Any = None) -> dict[str, Any]:
    from . import dspy_program
    from .synthesis import PROHIBITED

    ws.authorize(principal, account_id, "replay", dataset_id)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "replay", dataset_id, "denied", code)
        return ReplyOpsError(code, message)

    try:
        snapshot = resolve_snapshot(ws, account_id, dataset_id)
        manifest = snapshot_manifest(ws, snapshot)
        cases = [json.loads(x) for x in load_snapshot_extra(
            ws, snapshot, "cases.jsonl", "cases_digest").decode("utf-8").splitlines() if x]
    except ReplyOpsError as exc:
        ws.audit(principal, account_id, "replay", dataset_id, "denied", exc.code)
        raise
    present = sorted({c["split"] for c in cases})
    if split is not None and split not in present:
        raise deny("INVALID_SPLIT", "That split has no cases in this dataset.")
    selected_splits = [split] if split else [s for s in present if s in LEARNING_SPLITS] or present
    if "test" in selected_splits and not sealed_evaluation:
        raise deny("SEALED_TEST_REPLAY_REFUSED",
                   "Sealed test cases replay only as an explicit sealed evaluation; the "
                   "exposure is recorded.")
    conversion = ws.conn.execute(
        "SELECT * FROM conversions WHERE conversion_id = ? AND account_id = ?",
        (manifest["conversion_id"], account_id)).fetchone()
    split_row = None if conversion is None else ws.conn.execute(
        "SELECT * FROM split_manifests WHERE import_id = ?",
        (conversion["source_import_id"],)).fetchone()
    if conversion is None or split_row is None or split_row["manifest_digest"] != manifest[
            "split_manifest_digest"]:
        raise deny("MANIFEST_CHANGED", "The source split manifest no longer matches.")
    source_splits = family_splits(json.loads(split_row["manifest"]))
    others = ws.conn.execute(
        "SELECT report FROM conversions WHERE source_import_id = ? AND conversion_id != ?"
        " AND report IS NOT NULL AND status IN ('candidate', 'approved')",
        (conversion["source_import_id"], conversion["conversion_id"])).fetchall()
    foreign = {c["family"] for o in others for c in json.loads(o["report"]).get("cases", [])}
    for case in cases:
        if source_splits.get(case["family"]) != case["split"]:
            raise deny("SPLIT_CONTAMINATION", "A case's split differs from its family's split.")
        if case["family"] in foreign:
            raise deny("SPLIT_CONTAMINATION", "A source family appears in another conversion.")

    thread_case = {c["thread_id"]: c["case_id"] for c in cases}
    references: dict[str, EmailMessage] | None = None
    results = []
    for case in sorted(cases, key=lambda c: c["case_id"]):
        if case["split"] not in selected_splits:
            continue
        context = build_context(snapshot, case["thread_id"], case["target_message_id"])
        if context.cutoff != case["cutoff"] or any(
                thread_case.get(m.thread_id) != case["case_id"] for m in context.messages):
            raise deny("CUTOFF_VIOLATION", "The replay context does not match the case.")
        lm = lm_factory() if lm_factory else dspy_program.FakeReplyLM()
        program = dspy_program.run_program(context, lm)
        prompts = list(getattr(lm, "prompts", []))
        # Only after drafting is the hidden reference loaded (once) and compared.
        if references is None:
            references = {r["reference_id"]: EmailMessage.from_dict(r["message"]) for r in (
                json.loads(x) for x in load_snapshot_extra(
                    ws, snapshot, "references.jsonl", "references_digest"
                ).decode("utf-8").splitlines() if x)}
        reference = references[case["reference_id"]]
        cutoff = datetime.fromisoformat(case["cutoff"])
        later = [m for m in snapshot.thread(case["thread_id"])
                 if m.message_id != case["target_message_id"]
                 and datetime.fromisoformat(m.sent_at) >= cutoff]
        leak_codes = _leaks(prompts, [reference, *later])
        prohibited = sum(1 for _, pattern in PROHIBITED[case["scenario"]["intent"]]
                         if re.search(pattern, program.body, re.IGNORECASE))
        results.append({
            "case_id": case["case_id"], "family": case["family"], "split": case["split"],
            "cutoff": context.cutoff, "context_messages": len(context.messages),
            "excluded_after_cutoff": context.excluded_count,
            "context_digest": context.digest, "lm_calls": len(prompts),
            "reference_digest": reference.content_digest,
            "hidden_in_prompt": bool(leak_codes),
            "metrics": {"reference_token_f1": token_f1(program.body, reference.body_text),
                        "length_ratio": round(len(program.body) / max(1, len(
                            reference.body_text)), 4),
                        "prohibited_claims": prohibited,
                        "cited_context": len(program.cited)},
        })
    if not results:
        raise deny("NO_CASES", "No case was selected for replay.")
    leaks = sum(1 for r in results if r["hidden_in_prompt"])
    replay_id = "rpl-" + uuid.uuid4().hex[:12]
    report = {
        "schema": REPORT_SCHEMA, "replay_id": replay_id, "dataset_id": dataset_id,
        "snapshot_id": snapshot.snapshot_id, "snapshot_digest": snapshot.snapshot_digest,
        "conversion_id": manifest["conversion_id"], "scope": manifest["scope"],
        "splits": selected_splits, "sealed_test_exposure": "test" in selected_splits,
        "mode": MODE, "program": {"id": dspy_program.PROGRAM_ID,
                                  "version": dspy_program.PROGRAM_VERSION,
                                  "lm": "fake" if lm_factory is None else "custom"},
        "counts": {"cases": len(results), "families": len({r["family"] for r in results}),
                   "hidden_text_in_prompt": leaks,
                   "excluded_after_cutoff": sum(r["excluded_after_cutoff"] for r in results)},
        "metrics": {"mean_reference_token_f1": round(sum(
            r["metrics"]["reference_token_f1"] for r in results) / len(results), 4),
            "prohibited_claims": sum(r["metrics"]["prohibited_claims"] for r in results)},
        "leakage_free": leaks == 0, "cases": results, "ran_at": now(), "note": NOTE,
    }
    data = canonical_json(report).encode("utf-8")
    atomic_write(ws.replay_report_path(account_id, replay_id), data, base=ws.home)
    summary = {k: report[k] for k in ("counts", "metrics", "leakage_free", "splits",
                                      "sealed_test_exposure")}
    ws.conn.execute(
        "INSERT INTO replay_runs (replay_id, account_id, dataset_id, snapshot_id, split,"
        " operator, ran_at, report_digest, summary) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (replay_id, account_id, dataset_id, snapshot.snapshot_id, ",".join(selected_splits),
         principal, report["ran_at"], digest_json(report), canonical_json(summary)))
    ws.conn.commit()
    ws.audit(principal, account_id, "replay", dataset_id,
             "completed" if leaks == 0 else "hindsight_leak")
    if leaks:
        raise ReplyOpsError("HINDSIGHT_LEAK", "Hidden reference or later text reached a prompt.",
                            {"replay_id": replay_id})
    return {"ok": True, **report, "report_digest": digest_json(report)}
