# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Bounded, durable GEPA optimization of the writer instructions (Phase 4; PROPOSAL.md s.7).

``optimize`` runs **dspy.GEPA** (DSPy 3.5.0, ``gepa`` 0.1.4 from the lock file) entirely
offline:

* **One learning component.** Only the ``write`` predictor's instructions may change: a
  component selector always returns ``["write"]``, merge is off, the fake reflection proposer
  refuses any other component, and the result is rejected (``ONE_COMPONENT_VIOLATION``) if the
  planner's instructions differ from the base program's afterwards.
* **Learning material only through the read paths.** Train/validation cases come from
  :func:`replyops.conversion.learning_examples` (the same selection as ``learning_cases``:
  approved, non-withdrawn development conversions), themes from
  :func:`replyops.corrections.synthetic_feedback`. Nothing here resolves a sealed-test snapshot,
  a raw import or the private store; tests spy on that.
* **Offline LMs.** The program LM is the deterministic fake LM (any injected LM must declare
  ``network = False``); reflection is a deterministic fake proposer (``instruction_proposer``
  of ``dspy.GEPA``, so no reflection LM is constructed) that appends one edit from a fixed,
  seeded set. The run proves the machinery and its gates only: the fake LM ignores
  instructions, so no quality change can be or is claimed.
* **Explicit budget.** ``max_metric_calls`` caps program rollouts (GEPA's own budget and a
  hard gate in front of every rollout, so program LM calls never exceed twice the cap),
  ``max_reflection_calls`` caps proposals, ``max_seconds`` is a wall-clock deadline. A GEPA
  stop callback ends the run before a further iteration could cross a cap; if a gate ever
  refuses a rollout or the deadline passes, the job is ``incomplete`` (never promotable).
* **Durable job.** The job row (seed, budget, learning-set digest, base program digest) and
  worst-case cost reservations are committed before the first LM call. A run ends
  ``completed``, ``incomplete``, ``failed`` or ``aborted``; a process that dies leaves
  ``running``, which is marked ``aborted`` once its deadline (plus a grace period) passes.
  Only ``completed`` jobs can be evaluated or released. Native GEPA resume is not used
  (``log_dir`` is unset): a new run is a new job.
* **Consent.** The account must have ``learning_consent: true`` in the pinned config.
"""

from __future__ import annotations

import contextlib
import difflib
import logging
import random
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .errors import ReplyOpsError
from .learning_jobs import (
    _ACTIVE,
    job_row,
    ledger,
    reap_stale_jobs,
    require_learning_consent,
)
from .records import canonical_json, digest_json
from .registry import Workspace, now

OPTIMIZER = {"id": "dspy.GEPA", "dspy": "3.5.0", "candidate_selection": "pareto",
             "use_merge": False, "component_selector": "write-only"}
COMPONENT = "write"
DEFAULT_SEED = 17
MINIBATCH = 3
FAKE_REFLECTION_ID = "fake-reflection/1"
# PROPOSAL.md section 7: smoke (default) and personal-pilot ceilings.
SMOKE = {"max_metric_calls": 100, "max_reflection_calls": 3, "max_seconds": 900}
CEILING = {"max_metric_calls": 1000, "max_reflection_calls": 20, "max_seconds": 10800}
# The fixed edit set of the fake reflection proposer: (theme, sentence). Generic instruction
# text written for ReplyOps; it contains no source or generated data.
EDITS = (
    ("STYLE", "Open with a greeting and close with a sign-off that match the sender's tone."),
    ("TASK", "If the request lacks a detail you need, ask one specific clarifying question."),
    ("TASK", "Acknowledge the request in the first sentence and say what happens next."),
    ("GROUNDING", "Never confirm dates, payments, refunds or attachments that the cited "
                  "evidence does not support; say they are unconfirmed."),
    ("CLARITY", "Keep the reply short and do not repeat the incoming message."),
)
FEEDBACK_THEMES = {"tone": "STYLE", "formatting": "CLARITY", "missing_answer": "TASK",
                   "unsafe_commitment": "GROUNDING", "factual_correction": "GROUNDING"}
CODE_THEMES = {"STYLE_MISMATCH": "STYLE", "INCOMPLETE_RESPONSE": "TASK",
               "UNSUPPORTED_FACT": "GROUNDING", "CLARITY": "CLARITY"}


@dataclass(frozen=True)
class Budget:
    max_metric_calls: int
    max_reflection_calls: int
    max_seconds: int
    reflection_minibatch_size: int = MINIBATCH

    def as_dict(self) -> dict[str, int]:
        return {"max_metric_calls": self.max_metric_calls,
                "max_reflection_calls": self.max_reflection_calls,
                "max_seconds": self.max_seconds,
                "reflection_minibatch_size": self.reflection_minibatch_size,
                "max_program_lm_calls": 2 * self.max_metric_calls}


def resolve_budget(**overrides: int | None) -> Budget:
    values = dict(SMOKE)
    for key, value in overrides.items():
        if value is None:
            continue
        if key not in SMOKE or not isinstance(value, int) or not 1 <= value <= CEILING[key]:
            raise ReplyOpsError("BUDGET_INVALID",
                                f"{key} must be an integer from 1 to {CEILING.get(key)}.")
        values[key] = value
    return Budget(**values)


class Meter:
    """Thread-safe counters and hard gates for one run."""

    def __init__(self, budget: Budget, deadline: float):
        self.budget, self.deadline = budget, deadline
        self.rollouts = self.metric_calls = self.reflection_calls = self.refused = 0
        self.stop_reason: str | None = None
        self.deadline_hit = False
        self._lock = threading.Lock()

    def start_rollout(self) -> None:
        with self._lock:
            if time.monotonic() > self.deadline:
                self.deadline_hit = True
                self.refused += 1
                raise ReplyOpsError("DEADLINE_EXCEEDED", "The optimization deadline passed.")
            if self.rollouts >= self.budget.max_metric_calls:
                self.refused += 1
                raise ReplyOpsError("BUDGET_EXHAUSTED", "The metric-call budget is spent.")
            self.rollouts += 1

    def reflect(self) -> int:
        with self._lock:
            if self.reflection_calls >= self.budget.max_reflection_calls:
                self.refused += 1
                raise ReplyOpsError("BUDGET_EXHAUSTED", "The reflection budget is spent.")
            self.reflection_calls += 1
            return self.reflection_calls

    def stopper(self, next_rollouts: int):
        def stop(_state: Any) -> bool:
            if time.monotonic() > self.deadline:
                self.deadline_hit = True
                self.stop_reason = "deadline"
            elif self.reflection_calls >= self.budget.max_reflection_calls:
                self.stop_reason = "reflection_budget"
            elif self.rollouts + next_rollouts > self.budget.max_metric_calls:
                self.stop_reason = "metric_budget"
            return self.stop_reason is not None
        return stop

    def usage(self) -> dict[str, int]:
        return {"rollouts": self.rollouts, "metric_calls": self.metric_calls,
                "reflection_calls": self.reflection_calls, "refused": self.refused}


class FakeReflection:
    """Deterministic stand-in for GEPA's reflection step (a ``ProposalFn``): appends one
    sentence from :data:`EDITS`, preferring themes named by the metric feedback in the
    reflective dataset and by approved synthetic corrections, chosen with a seeded RNG."""

    def __init__(self, seed: int, meter: Meter, themes: set[str]):
        self.seed, self.meter, self.themes = seed, meter, themes
        self.proposals: list[dict[str, Any]] = []

    def __call__(self, candidate: dict[str, str], reflective_dataset: Any,
                 components_to_update: list[str]) -> dict[str, str]:
        if list(components_to_update) != [COMPONENT]:
            raise ReplyOpsError("ONE_COMPONENT_VIOLATION",
                                "Only the writer instructions may be optimized.")
        call = self.meter.reflect()
        feedback = " ".join(str(r.get("Feedback", "")) for r in
                            reflective_dataset.get(COMPONENT, []))
        themes = self.themes | {t for code, t in CODE_THEMES.items() if code in feedback}
        current = candidate[COMPONENT]
        options = [(i, e) for i, (_, e) in enumerate(EDITS) if e not in current]
        preferred = [o for o in options if EDITS[o[0]][0] in themes] or options
        if not preferred:
            self.proposals.append({"call": call, "edit": None})
            return {COMPONENT: current}
        index, edit = random.Random(f"{self.seed}:{call}").choice(preferred)
        self.proposals.append({"call": call, "edit": index, "theme": EDITS[index][0]})
        return {COMPONENT: current.rstrip() + "\n\n" + edit}


def _iso_in(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _learning_set(ws: Workspace, account_id: str):
    from . import conversion, corrections
    from .context import build_context

    examples = conversion.learning_examples(ws, account_id)
    feedback = corrections.synthetic_feedback(ws, account_id)
    rows = []
    for ex in examples:
        context = build_context(ex.snapshot, ex.case["thread_id"], ex.case["target_message_id"])
        if context.cutoff != ex.case["cutoff"]:
            raise ReplyOpsError("CUTOFF_VIOLATION", "A learning context does not match its case.")
        rows.append((ex, context))
    manifest = [{"case_id": ex.case["case_id"], "family": ex.case["family"],
                 "split": ex.case["split"], "snapshot_id": ex.snapshot.snapshot_id,
                 "snapshot_digest": ex.snapshot.snapshot_digest,
                 "reference_digest": ex.reference.content_digest} for ex, _ in rows]
    themes = {FEEDBACK_THEMES[f["reason_code"]] for f in feedback
              if f.get("reason_code") in FEEDBACK_THEMES}
    return rows, sorted(manifest, key=lambda m: m["case_id"]), len(feedback), themes


def optimize(ws: Workspace, *, principal: str, account_id: str, seed: int = DEFAULT_SEED,
             max_metric_calls: int | None = None, max_reflection_calls: int | None = None,
             max_seconds: int | None = None, lm_factory: Any = None) -> dict[str, Any]:
    """Run one bounded GEPA job over the account's approved synthetic learning material."""
    from . import dspy_program, programs

    ws.authorize(principal, account_id, "optimize")

    def deny(code: str, message: str) -> ReplyOpsError:
        ws.audit(principal, account_id, "optimize", None, "denied", code)
        return ReplyOpsError(code, message)

    require_learning_consent(ws, principal, account_id, "optimize")
    budget = resolve_budget(max_metric_calls=max_metric_calls,
                            max_reflection_calls=max_reflection_calls, max_seconds=max_seconds)
    if not isinstance(seed, int):
        raise deny("BUDGET_INVALID", "seed must be an integer.")
    reap_stale_jobs(ws, account_id)
    if ws.conn.execute("SELECT 1 FROM optimization_jobs WHERE account_id = ? AND"
                       " status = 'running'", (account_id,)).fetchone():
        raise deny("OPTIMIZATION_RUNNING", "Another optimization job of this account is running.")
    dspy = dspy_program.load_dspy()
    if dspy.__version__ != OPTIMIZER["dspy"]:
        raise deny("OPTIMIZER_VERSION_UNVERIFIED", "dspy.GEPA was verified with DSPy 3.5.0 only.")
    try:
        rows, manifest, feedback_count, themes = _learning_set(ws, account_id)
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    train = [r for r in rows if r[0].case["split"] == "train"]
    val = [r for r in rows if r[0].case["split"] == "validation"]
    if not train or not val:
        raise deny("INSUFFICIENT_LEARNING_DATA",
                   "Optimization needs approved synthetic train and validation cases.")
    lm = lm_factory() if lm_factory else dspy_program.FakeReplyLM()
    if dspy_program.lm_network(lm) is not False:
        raise deny("NETWORK_LM_REFUSED", "Phase 4 optimization runs with offline LMs only.")
    base = programs.active_program(ws, account_id)
    programs.save_artifact(ws, account_id, base.artifact)

    job_id = "opt-" + uuid.uuid4().hex[:12]
    learning_digest = digest_json(manifest)
    ws.conn.execute(
        "INSERT INTO optimization_jobs (job_id, account_id, operator, started_at, deadline_at,"
        " status, seed, component, budget, optimizer, learning_set_digest, learning_set,"
        " base_program_digest, base_release_id) VALUES (?, ?, ?, ?, ?, 'running', ?, ?, ?, ?,"
        " ?, ?, ?, ?)",
        (job_id, account_id, principal, now(), _iso_in(budget.max_seconds), seed, COMPONENT,
         canonical_json(budget.as_dict()), canonical_json({**OPTIMIZER,
                                                            "reflection": FAKE_REFLECTION_ID}),
         learning_digest, canonical_json(manifest), base.digest, base.release_id))
    lm_id = getattr(lm, "lm_id", "custom")
    ledger(ws, account_id, job_id, "student", "reservation", lm_id, 2 * budget.max_metric_calls)
    ledger(ws, account_id, job_id, "reflection", "reservation", FAKE_REFLECTION_ID,
           budget.max_reflection_calls)
    ws.conn.commit()  # durable before the first LM call
    ws.audit(principal, account_id, "optimize", job_id, "started")
    _ACTIVE.add(job_id)
    meter = Meter(budget, time.monotonic() + budget.max_seconds)
    reflection = FakeReflection(seed, meter, themes)
    try:
        outcome = _run_gepa(dspy, dspy_program, lm, base, train, val, meter, reflection, seed)
    except BaseException as exc:
        status = "failed" if isinstance(exc, Exception) else "aborted"
        code = exc.code if isinstance(exc, ReplyOpsError) else type(exc).__name__
        ws.conn.rollback()
        _finish(ws, account_id, job_id, status, code, meter, reflection, lm, lm_id)
        ws.audit(principal, account_id, "optimize", job_id, status, code)
        _ACTIVE.discard(job_id)
        if isinstance(exc, ReplyOpsError):
            raise ReplyOpsError(exc.code, str(exc), {"job_id": job_id}) from None
        raise
    try:
        candidate_instructions, gepa_stats = outcome
        leak = _hidden_text_in_prompts(lm, rows)
        if candidate_instructions["plan"] != base.artifact["instructions"]["plan"]:
            status, code = "failed", "ONE_COMPONENT_VIOLATION"
        elif leak:
            status, code = "failed", "HINDSIGHT_LEAK"
        elif meter.refused or meter.deadline_hit:
            status = "incomplete"
            code = "DEADLINE_EXCEEDED" if meter.deadline_hit else "BUDGET_EXHAUSTED"
        else:
            status, code = "completed", None
        artifact = programs.make_artifact(
            candidate_instructions, parent_digest=base.digest, learning_component=COMPONENT,
            lineage={"optimization_job": job_id, "learning_set_digest": learning_digest,
                     "snapshot_ids": sorted({m["snapshot_id"] for m in manifest}),
                     "synthetic_feedback": feedback_count, "seed": seed})
        digest = programs.save_artifact(ws, account_id, artifact) if status == "completed" \
            else None
        diff = list(difflib.unified_diff(
            base.artifact["instructions"][COMPONENT].splitlines(),
            candidate_instructions[COMPONENT].splitlines(),
            "baseline/write", "candidate/write", lineterm=""))
        result = {**gepa_stats, "stop_reason": meter.stop_reason or "gepa_budget",
                  "changed": bool(diff), "train_cases": len(train),
                  "validation_cases": len(val), "synthetic_feedback": feedback_count,
                  "feedback_themes": sorted(themes),
                  "proposals": reflection.proposals,
                  "below_smoke_size": len(train) < 30 or len(val) < 10}
        ws.conn.execute("UPDATE optimization_jobs SET candidate_digest = ?, candidate_diff = ?,"
                        " result = ? WHERE job_id = ?",
                        (digest, canonical_json(diff), canonical_json(result), job_id))
        _finish(ws, account_id, job_id, status, code, meter, reflection, lm, lm_id)
    finally:
        _ACTIVE.discard(job_id)
    ws.audit(principal, account_id, "optimize", job_id, status, code)
    return {"ok": status == "completed", **job_view(ws, job_row(ws, account_id, job_id))}


def _finish(ws: Workspace, account_id: str, job_id: str, status: str, code: str | None,
            meter: Meter, reflection: FakeReflection, lm: Any, lm_id: str) -> None:
    calls = len(getattr(lm, "history", []))
    usage = {**meter.usage(), "program_lm_calls": calls, "lm": lm_id,
             "reflection": FAKE_REFLECTION_ID, "usd": 0.0}
    ws.conn.execute("UPDATE optimization_jobs SET status = ?, code = ?, finished_at = ?,"
                    " usage = ? WHERE job_id = ? AND status = 'running'",
                    (status, code, now(), canonical_json(usage), job_id))
    ledger(ws, account_id, job_id, "student", "usage", lm_id, calls)
    ledger(ws, account_id, job_id, "reflection", "usage", FAKE_REFLECTION_ID,
           meter.reflection_calls)
    ws.conn.commit()


def _hidden_text_in_prompts(lm: Any, rows: list) -> bool:
    prompts = list(getattr(lm, "prompts", []))
    for ex, context in rows:
        later = [m for m in ex.snapshot.thread(ex.case["thread_id"])
                 if m.message_id != ex.case["target_message_id"]
                 and m.message_id not in {c.message_id for c in context.messages}]
        for message in (ex.reference, *later):
            body = message.body_text.strip()
            if any(message.message_id in p or (body and body in p) for p in prompts):
                return True
    return False


def _run_gepa(dspy: Any, dspy_program: Any, lm: Any, base: Any, train: list, val: list,
              meter: Meter, reflection: FakeReflection, seed: int):
    from . import metric

    base_cls = dspy_program.components()["ReplyProgram"]

    class MeteredProgram(base_cls):  # a hard gate in front of every rollout
        def forward(self, context):
            meter.start_rollout()
            return super().forward(context)

    student = MeteredProgram()
    for name, pred in student.named_predictors():
        pred.signature = pred.signature.with_instructions(base.artifact["instructions"][name])
    lookup = {ex.case["case_id"]: (ex, context) for ex, context in (*train, *val)}

    def gepa_metric(gold, pred, trace=None, pred_name=None, pred_trace=None):
        meter.metric_calls += 1
        body = getattr(pred, "body", None)
        if not isinstance(body, str):
            score = metric.failure("INVALID_OUTPUT")
        else:
            ex, context = lookup[gold.case_key]
            score = metric.score_draft(body=body, context_text=context.render(), case=ex.case,
                                       reference_text=ex.reference.body_text)
        return dspy.Prediction(score=score.score, feedback=score.feedback)

    def to_example(row):
        ex, context = row
        return dspy.Example(context=context, case_key=ex.case["case_id"]).with_inputs("context")

    trainset, valset = [to_example(r) for r in train], [to_example(r) for r in val]
    optimizer = dspy.GEPA(
        metric=gepa_metric, max_metric_calls=meter.budget.max_metric_calls,
        reflection_minibatch_size=meter.budget.reflection_minibatch_size,
        candidate_selection_strategy="pareto", instruction_proposer=reflection,
        component_selector=lambda *_a, **_k: [COMPONENT], use_merge=False, num_threads=1,
        track_stats=True, seed=seed, warn_on_score_mismatch=False,
        gepa_kwargs={"stop_callbacks": [meter.stopper(
            2 * meter.budget.reflection_minibatch_size + len(valset))]})
    quiet = [logging.getLogger(n) for n in ("dspy", "gepa")]
    levels = [q.level for q in quiet]
    for q in quiet:
        q.setLevel(logging.WARNING)
    try:
        # GEPA prints progress to stdout; keep stdout for the command's JSON receipt.
        with contextlib.redirect_stdout(sys.stderr), dspy.context(
                lm=lm, adapter=dspy.ChatAdapter(use_json_adapter_fallback=False)):
            compiled = optimizer.compile(student, trainset=trainset, valset=valset)
    finally:
        for q, level in zip(quiet, levels, strict=True):
            q.setLevel(level)

    instructions = {name: pred.signature.instructions for name, pred in
                    compiled.named_predictors()}
    details = getattr(compiled, "detailed_results", None)
    stats = {"gepa_candidates": len(getattr(details, "candidates", []) or []),
             "best_candidate": getattr(details, "best_idx", None),
             "val_aggregate_scores": list(getattr(details, "val_aggregate_scores", []) or []),
             "gepa_total_metric_calls": getattr(details, "total_metric_calls", None),
             "gepa_full_val_evals": getattr(details, "num_full_val_evals", None)}
    return instructions, stats


# ---- status ---------------------------------------------------------------------------------
def job_view(ws: Workspace, row: dict[str, Any]) -> dict[str, Any]:
    import json

    view = {k: row[k] for k in ("job_id", "operator", "status", "code", "started_at",
                                "deadline_at", "finished_at", "seed", "component",
                                "learning_set_digest", "base_program_digest", "base_release_id",
                                "candidate_digest")}
    for key in ("budget", "optimizer", "usage", "result"):
        view[key] = json.loads(row[key]) if row[key] else None
    view["candidate_diff"] = json.loads(row["candidate_diff"]) if row["candidate_diff"] else None
    view["learning_cases"] = len(json.loads(row["learning_set"]))
    view["promotable"] = row["status"] == "completed" and row["candidate_digest"] is not None
    view["cost_ledger"] = [dict(r) for r in ws.conn.execute(
        "SELECT role, kind, lm, calls, input_tokens, output_tokens, usd FROM cost_ledger"
        " WHERE ref_id = ? ORDER BY entry_id", (row["job_id"],))]
    view["note"] = ("Offline: fake program LM and fake reflection proposer. This proves the "
                    "optimization machinery and its gates only; no quality change is claimed.")
    return view


def opt_status(ws: Workspace, *, principal: str, account_id: str,
               job_id: str | None = None) -> dict[str, Any]:
    ws.authorize(principal, account_id, "opt_status", job_id)
    reap_stale_jobs(ws, account_id)
    if job_id is not None:
        return {"ok": True, **job_view(ws, job_row(ws, account_id, job_id))}
    rows = ws.conn.execute("SELECT * FROM optimization_jobs WHERE account_id = ?"
                           " ORDER BY started_at, job_id", (account_id,)).fetchall()
    return {"ok": True, "jobs": [{k: r[k] for k in ("job_id", "operator", "status", "code",
                                                     "started_at", "candidate_digest")}
                                 for r in rows]}
