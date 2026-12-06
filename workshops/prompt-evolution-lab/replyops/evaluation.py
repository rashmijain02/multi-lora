# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Independent sealed-test evaluation of a frozen candidate program (Phase 4; PROPOSAL s.5, s.9).

The evaluator is a separate role: the operator who ran the optimization job may not evaluate
it (``EVALUATOR_NOT_INDEPENDENT``). This module never imports :mod:`replyops.optimizer`; what it
evaluates is the frozen candidate artifact named by a ``completed`` job row
(:mod:`replyops.learning_jobs`, :mod:`replyops.programs`), against the job's frozen base
program, on an approved **sealed-test** converted snapshot only.

Flow per run:

1. checks (consent, job completed, evaluator independence, sealed-test snapshot, split and
   lineage contamination, no family shared with the job's learning set);
2. a ``sealed_exposures`` row (``purpose = 'evaluation'``) and an audit entry are committed
   *before* the first sealed case reaches any LM; the run ends ``completed``,
   ``hindsight_leak`` or ``aborted``. ``holdout_fresh`` is true only if the snapshot had no
   earlier exposure (replay or evaluation);
3. for each case both programs run (order randomized with the seed, fresh offline LM each);
   the hidden reference is read only afterwards, prompts are checked for hindsight leaks, and
   both drafts are scored by the frozen rubric (:mod:`replyops.metric`). Failed runs stay in
   the denominators with a hard failure;
4. a paired bootstrap (10,000 seeded resamples of case-level score differences) gives the
   gain's 95% interval, and the decision rule of PROPOSAL.md section 9 is applied:
   **retain** only if the holdout is fresh, the scorer is the frozen rubric, no case newly
   fails a hard gate, the mean gain is > 0 and the interval's lower bound is > 0; otherwise
   **reject** (keep the baseline).

With the offline fake LM both programs produce the same placeholder, so the expected
decision is ``reject`` (no evidence of improvement). The report has handles, digests, codes
and numbers only.
"""

from __future__ import annotations

import json
import math
import random
import uuid
from typing import Any

from .errors import ReplyOpsError
from .learning_jobs import completed_job, ledger, require_learning_consent
from .records import canonical_json, digest_json
from .registry import Workspace, atomic_write, now

REPORT_SCHEMA = "replyops.evaluation_report/1"
RESAMPLES = 10000
DEFAULT_SEED = 17
ARMS = ("baseline", "candidate")
DECISION_RULE = (
    "retain only if the sealed holdout is fresh (no earlier exposure), the scorer is the frozen "
    "rubric, no case newly fails a hard gate, the paired mean gain is > 0 and the paired "
    "bootstrap 95% CI lower bound is > 0; otherwise reject and keep the baseline")
NOTE = ("Offline evaluation on fictional sealed-test cases. With the fake LM both programs "
        "produce the same placeholder text, so a reject means no evidence, not a measured "
        "regression; nothing here is evidence about real mail or draft quality. A personal-tier "
        "result is descriptive and needs owner confirmation (PROPOSAL.md section 9).")


def paired_bootstrap(diffs: list[float], *, resamples: int = RESAMPLES,
                     seed: int = DEFAULT_SEED) -> tuple[float, float, float]:
    """Mean of ``diffs`` and its percentile 95% interval from seeded paired resamples."""
    if not diffs:
        raise ReplyOpsError("NO_CASES", "No paired cases to compare.")
    n = len(diffs)
    rng = random.Random(seed)
    means = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) / n for _ in range(resamples))
    low = means[math.floor(0.025 * (resamples - 1))]
    high = means[math.ceil(0.975 * (resamples - 1))]
    return round(sum(diffs) / n, 6), round(low, 6), round(high, 6)


def decide(diffs: list[float], *, holdout_fresh: bool, new_critical: int, frozen_scorer: bool,
           resamples: int = RESAMPLES, seed: int = DEFAULT_SEED) -> dict[str, Any]:
    """Apply the PROPOSAL.md section 9 rule. Returns gain, interval, decision and reasons."""
    gain, low, high = paired_bootstrap(diffs, resamples=resamples, seed=seed)
    reasons = []
    if not holdout_fresh:
        reasons.append("HOLDOUT_NOT_FRESH")
    if not frozen_scorer:
        reasons.append("SCORER_NOT_FROZEN")
    if new_critical:
        reasons.append("NEW_CRITICAL_FAILURE")
    if gain <= 0:
        reasons.append("NO_GAIN")
    if low <= 0:
        reasons.append("CI_LOWER_BOUND_NOT_ABOVE_ZERO")
    return {"gain": gain, "ci95": [low, high], "resamples": resamples, "bootstrap_seed": seed,
            "decision": "reject" if reasons else "retain", "reasons": reasons,
            "decision_rule": DECISION_RULE}


def evaluate(ws: Workspace, *, principal: str, account_id: str, job_id: str, dataset_id: str,
             lm_factory: Any = None, scorer: Any = None, seed: int = DEFAULT_SEED,
             resamples: int = RESAMPLES) -> dict[str, Any]:
    """Evaluate a completed job's frozen candidate against its base program (see module)."""
    from . import dspy_program, programs
    from .conversion import load_snapshot_extra, snapshot_manifest
    from .drafter import resolve_snapshot, sealed_test_import
    from .replay import case_contamination

    ws.authorize(principal, account_id, "evaluate", job_id)

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "evaluate", job_id, "denied", code)
        return ReplyOpsError(code, message)

    require_learning_consent(ws, principal, account_id, "evaluate", job_id)
    try:
        job = completed_job(ws, account_id, job_id)
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    if principal == job["operator"]:
        raise deny("EVALUATOR_NOT_INDEPENDENT",
                   "The operator who ran the optimization job may not evaluate it.")
    try:
        candidate = programs.load_artifact(ws, account_id, job["candidate_digest"])
        baseline = programs.load_artifact(ws, account_id, job["base_program_digest"])
        if not sealed_test_import(ws, dataset_id):
            raise ReplyOpsError("NOT_SEALED_TEST", "Independent evaluation runs on an approved "
                                "sealed-test conversion only.")
        snapshot = resolve_snapshot(ws, account_id, dataset_id, allow_sealed=True)
        manifest = snapshot_manifest(ws, snapshot)
        cases = [json.loads(x) for x in load_snapshot_extra(
            ws, snapshot, "cases.jsonl", "cases_digest").decode("utf-8").splitlines() if x]
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    if not cases or any(c["split"] != "test" for c in cases):
        raise deny("NOT_SEALED_TEST", "The snapshot has no sealed test cases.")
    problem = case_contamination(ws, account_id, manifest, cases)
    if problem is not None:
        raise deny(*problem)
    learned = {m["family"] for m in json.loads(job["learning_set"])}
    if learned & {c["family"] for c in cases}:
        raise deny("SPLIT_CONTAMINATION", "A sealed case's family was in the learning set.")
    make_lm = lm_factory or dspy_program.FakeReplyLM
    probe = make_lm()
    if dspy_program.lm_network(probe) is not False:
        raise deny("NETWORK_LM_REFUSED", "Phase 4 evaluation runs with offline LMs only.")
    lm_id = getattr(probe, "lm_id", "custom")
    holdout_fresh = ws.conn.execute("SELECT 1 FROM sealed_exposures WHERE snapshot_id = ?",
                                    (snapshot.snapshot_id,)).fetchone() is None

    evaluation_id = "evl-" + uuid.uuid4().hex[:12]
    exposure_id = "exp-" + uuid.uuid4().hex[:12]
    ws.conn.execute(
        "INSERT INTO sealed_exposures (exposure_id, account_id, dataset_id, snapshot_id,"
        " operator, started_at, status, purpose, evaluation_id) VALUES (?, ?, ?, ?, ?, ?,"
        " 'started', 'evaluation', ?)",
        (exposure_id, account_id, dataset_id, snapshot.snapshot_id, principal, now(),
         evaluation_id))
    ledger(ws, account_id, evaluation_id, "student", "reservation", lm_id, 4 * len(cases))
    ledger(ws, account_id, evaluation_id, "evaluator", "reservation",
           "frozen-rubric" if scorer is None else "custom", 2 * len(cases))
    ws.conn.commit()  # recorded before any sealed case reaches an LM
    ws.audit(principal, account_id, "sealed_exposure", exposure_id, "started")
    try:
        report = _run(ws, principal=principal, account_id=account_id, job=job,
                      evaluation_id=evaluation_id, exposure_id=exposure_id, snapshot=snapshot,
                      manifest=manifest, cases=cases, arms={"baseline": baseline,
                                                            "candidate": candidate},
                      make_lm=make_lm, lm_id=lm_id, scorer=scorer, seed=seed,
                      resamples=resamples, holdout_fresh=holdout_fresh, dataset_id=dataset_id)
    except BaseException as exc:
        status = ("hindsight_leak" if isinstance(exc, ReplyOpsError)
                  and exc.code == "HINDSIGHT_LEAK" else "aborted")
        ws.conn.rollback()
        ws.conn.execute("UPDATE sealed_exposures SET status = ?, finished_at = ? WHERE"
                        " exposure_id = ? AND status = 'started'", (status, now(), exposure_id))
        ws.conn.commit()
        ws.audit(principal, account_id, "sealed_exposure", exposure_id, status)
        raise
    return {"ok": True, **report, "report_digest": digest_json(report)}


def _run(ws: Workspace, *, principal: str, account_id: str, job: dict[str, Any],
         evaluation_id: str, exposure_id: str, snapshot: Any, manifest: dict[str, Any],
         cases: list[dict[str, Any]], arms: dict[str, dict[str, Any]], make_lm: Any,
         lm_id: str, scorer: Any, seed: int, resamples: int, holdout_fresh: bool,
         dataset_id: str) -> dict[str, Any]:
    from datetime import datetime

    from . import dspy_program, metric
    from .context import build_context
    from .conversion import load_snapshot_extra
    from .records import EmailMessage
    from .replay import hidden_leaks

    score_fn = scorer or (lambda arm, **kw: metric.score_draft(**kw))
    rng = random.Random(seed)
    references: dict[str, EmailMessage] | None = None
    rows, lm_calls = [], 0
    for case in sorted(cases, key=lambda c: c["case_id"]):
        context = build_context(snapshot, case["thread_id"], case["target_message_id"])
        if context.cutoff != case["cutoff"]:
            raise ReplyOpsError("CUTOFF_VIOLATION", "The evaluation context does not match.")
        order = list(ARMS)
        rng.shuffle(order)  # interleaved, randomized presentation
        outputs: dict[str, Any] = {}
        prompts: list[str] = []
        for arm in order:
            lm = make_lm()
            try:
                outputs[arm] = dspy_program.run_program(
                    context, lm, instructions=arms[arm]["instructions"])
            except ReplyOpsError as exc:
                outputs[arm] = exc.code
            prompts += list(getattr(lm, "prompts", []))
            lm_calls += len(getattr(lm, "history", []))
        if references is None:  # hidden references are read only after drafting
            references = {r["reference_id"]: EmailMessage.from_dict(r["message"]) for r in (
                json.loads(x) for x in load_snapshot_extra(
                    ws, snapshot, "references.jsonl", "references_digest"
                ).decode("utf-8").splitlines() if x)}
        reference = references[case["reference_id"]]
        cutoff = datetime.fromisoformat(case["cutoff"])
        later = [m for m in snapshot.thread(case["thread_id"])
                 if m.message_id != case["target_message_id"]
                 and datetime.fromisoformat(m.sent_at) >= cutoff]
        if hidden_leaks(prompts, [reference, *later]):
            raise ReplyOpsError("HINDSIGHT_LEAK", "Hidden reference or later text reached a "
                                "prompt during evaluation.")
        scored = {}
        for arm in ARMS:
            out = outputs[arm]
            if isinstance(out, str):
                scored[arm] = metric.failure("INVALID_OUTPUT").as_dict()
            else:
                scored[arm] = score_fn(arm, body=out.body, context_text=context.render(),
                                       case=case, reference_text=reference.body_text).as_dict()
        rows.append({"case_id": case["case_id"], "family": case["family"], "order": order,
                     **scored, "diff": round(scored["candidate"]["score"]
                                             - scored["baseline"]["score"], 6)})
    new_critical = sum(1 for r in rows if r["candidate"]["hard_failures"]
                       and not r["baseline"]["hard_failures"])
    result = decide([r["diff"] for r in rows], holdout_fresh=holdout_fresh,
                    new_critical=new_critical, frozen_scorer=scorer is None,
                    resamples=resamples, seed=seed)
    report = {
        "schema": REPORT_SCHEMA, "evaluation_id": evaluation_id, "job_id": job["job_id"],
        "evaluator": principal, "optimizer_operator": job["operator"],
        "candidate": {"program_digest": job["candidate_digest"]},
        "baseline": {"program_digest": job["base_program_digest"],
                     "release_id": job["base_release_id"]},
        "sealed": {"dataset_id": dataset_id, "snapshot_id": snapshot.snapshot_id,
                   "snapshot_digest": snapshot.snapshot_digest,
                   "conversion_id": manifest["conversion_id"]},
        "exposure_id": exposure_id, "holdout_fresh": holdout_fresh,
        "scorer": metric.RUBRIC_ID if scorer is None else "custom",
        "weights": metric.WEIGHTS, "lm": lm_id, "network": False,
        "counts": {"cases": len(rows), "attempted": len(rows),
                   "baseline_hard_failures": sum(1 for r in rows
                                                 if r["baseline"]["hard_failures"]),
                   "candidate_hard_failures": sum(1 for r in rows
                                                  if r["candidate"]["hard_failures"]),
                   "new_critical_failures": new_critical,
                   "wins": sum(1 for r in rows if r["diff"] > 0),
                   "losses": sum(1 for r in rows if r["diff"] < 0),
                   "ties": sum(1 for r in rows if r["diff"] == 0)},
        "metrics": {f"{arm}_mean": round(sum(r[arm]["score"] for r in rows) / len(rows), 6)
                    for arm in ARMS},
        **result, "passed": result["decision"] == "retain", "cases": rows,
        "ran_at": now(), "note": NOTE,
    }
    data = canonical_json(report).encode("utf-8")
    atomic_write(ws.evaluation_report_path(account_id, evaluation_id), data, base=ws.home)
    ws.conn.execute(
        "INSERT INTO evaluations (evaluation_id, account_id, job_id, evaluator, dataset_id,"
        " snapshot_id, exposure_id, candidate_digest, baseline_digest, decision, report_digest,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (evaluation_id, account_id, job["job_id"], principal, dataset_id, snapshot.snapshot_id,
         exposure_id, job["candidate_digest"], job["base_program_digest"], report["decision"],
         digest_json(report), report["ran_at"]))
    ws.conn.execute("UPDATE sealed_exposures SET status = 'completed', finished_at = ? WHERE"
                    " exposure_id = ?", (now(), exposure_id))
    ledger(ws, account_id, evaluation_id, "student", "usage", lm_id, lm_calls)
    ledger(ws, account_id, evaluation_id, "evaluator", "usage",
           "frozen-rubric" if scorer is None else "custom", 2 * len(rows))
    ws.conn.commit()
    ws.audit(principal, account_id, "sealed_exposure", exposure_id, "completed")
    ws.audit(principal, account_id, "evaluate", evaluation_id, report["decision"])
    return report


def evaluation_row(ws: Workspace, account_id: str, evaluation_id: str) -> dict[str, Any]:
    """An evaluation whose stored report still matches the digest recorded at evaluation."""
    row = ws.conn.execute("SELECT * FROM evaluations WHERE evaluation_id = ? AND account_id = ?",
                          (evaluation_id, account_id)).fetchone()
    if row is None:
        raise ReplyOpsError("UNKNOWN_HANDLE", "No such evaluation for this account.")
    try:
        report = json.loads(ws.evaluation_report_path(account_id, evaluation_id).read_bytes())
    except (OSError, ValueError):
        raise ReplyOpsError("EVALUATION_REPORT_CHANGED", "The evaluation report is missing or "
                            "unreadable.") from None
    if digest_json(report) != row["report_digest"]:
        raise ReplyOpsError("EVALUATION_REPORT_CHANGED",
                            "The evaluation report changed after the evaluation.")
    return {**dict(row), "report": report}
