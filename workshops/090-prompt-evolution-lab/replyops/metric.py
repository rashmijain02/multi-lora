# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The frozen Phase 4 rubric metric (PROPOSAL.md section 5), deterministic and offline.

Hard failures score zero: a prohibited claim for the scenario (an unsupported promise such as
"payment was received" or "attached"), or a program failure (invalid schema, citation outside
the context), recorded as ``INVALID_OUTPUT``. Otherwise::

    score = 0.40*grounding + 0.30*task_completion + 0.20*style_fit + 0.10*clarity

with every dimension an anchored 0-4 judgment normalized to [0, 1]:

* **grounding**: fact-like tokens in the draft (``SYN-`` references, amounts, clock times,
  weekdays) must all occur in the point-in-time context. 4 = none unsupported and at least
  one supported fact used; 3 = none unsupported, no fact used; 1 = one unsupported; 0 = more.
* **task completion**: share of the case rubric's expected behaviours whose keyword detector
  fires (4 x covered / expected, rounded); capped at 2 when the case needs a clarifying
  question and the draft asks none.
* **style fit**: the greeting (2 points) and closing (2 points) that match the scenario's
  tone; 1 point is taken off a draft more than three times the reference length.
* **clarity**: length relative to the hidden reference reply: within 0.5-1.5x = 4,
  0.33-2x = 3, up to 3x = 2, up to 5x = 1, otherwise 0.

The references and rubrics are hidden synthetic material of approved conversions; the
metric is called only after a draft exists and never puts reference text in its feedback
(codes, anchors and counts only). It is a deterministic stand-in: keyword detectors are not
a calibrated judge (PROPOSAL.md section 5, evaluator validity), so scores are pipeline checks,
not draft quality. The rubric is outside GEPA's write scope (frozen here, versioned).

Helpdesk cases (:mod:`replyops.helpdesk`, ``scenario.domain == "helpdesk"``) use the same
formula with the helpdesk rubric (``replyops.helpdesk_rubric/1``): its prohibited claims
(promised fix time, offered refund/credit, credential request, claimed attachment) and the
detectors of its extra actions (explain_process, provide_next_steps, escalate,
keep_informed). Email cases are scored exactly as before.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

RUBRIC_ID = "replyops.rubric/1"
WEIGHTS = {"grounding": 0.40, "task_completion": 0.30, "style_fit": 0.20, "clarity": 0.10}
FACT = re.compile(r"\bSYN-[A-Z0-9]+\b|\bEUR [\d,]+\b|\b\d{1,2}:\d{2}\b|"
                  r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b")
DETECTORS = {
    "acknowledge": re.compile(r"\b(thank|thanks|received|got your)\b", re.I),
    "confirm_or_propose_time": re.compile(
        r"\b(\d{1,2}:\d{2}|monday|tuesday|wednesday|thursday|friday|slot|time)\b", re.I),
    "provide_status_update": re.compile(r"\b(status|currently|in transit|packed|update)\b",
                                        re.I),
    "ask_clarifying_question": re.compile(r"\?"),
    "apologize": re.compile(r"\b(sorry|apolog\w*)\b", re.I),
    "provide_document_plan": re.compile(r"\b(send|document|separate message)\b", re.I),
    "answer_question": re.compile(r"\b(regarding|answer|we are open|we offer|returned)\b", re.I),
    "state_payment_status": re.compile(r"\b(payment|paid|invoice)\b", re.I),
}
GREETING = {"formal": re.compile(r"^\s*dear\b", re.I | re.M),
            "neutral": re.compile(r"^\s*hello\b", re.I | re.M),
            "casual": re.compile(r"^\s*hi\b", re.I | re.M)}
CLOSING = {"formal": re.compile(r"\bkind regards\b", re.I),
           "neutral": re.compile(r"\bbest regards\b", re.I),
           "casual": re.compile(r"\bcheers\b", re.I)}


@dataclass
class Score:
    score: float
    dimensions: dict[str, int] = field(default_factory=dict)  # anchored 0-4
    hard_failures: list[str] = field(default_factory=list)
    feedback: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"score": self.score, "dimensions": self.dimensions,
                "hard_failures": self.hard_failures}


def failure(code: str) -> Score:
    return Score(0.0, {}, [code], f"score=0; {code}: the program produced no valid draft.")


def _clarity(ratio: float) -> int:
    if 0.5 <= ratio <= 1.5:
        return 4
    if 0.33 <= ratio <= 2:
        return 3
    return 2 if ratio <= 3 else 1 if ratio <= 5 else 0


def prohibited_claims(scenario: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """``(code, pattern)`` claims a reply must not make for this scenario: per intent for the
    email domain, the helpdesk rubric (:data:`replyops.helpdesk.PROHIBITED`) for helpdesk."""
    if scenario.get("domain") == "helpdesk":
        from .helpdesk import PROHIBITED as HELPDESK_PROHIBITED

        return HELPDESK_PROHIBITED
    from .synthesis import PROHIBITED

    return PROHIBITED[scenario["intent"]]


def _detectors(scenario: dict[str, Any]) -> dict[str, re.Pattern[str]]:
    if scenario.get("domain") == "helpdesk":
        from .helpdesk import DETECTORS as HELPDESK_DETECTORS

        return {**DETECTORS, **HELPDESK_DETECTORS}
    return DETECTORS


def score_draft(*, body: str, context_text: str, case: dict[str, Any],
                reference_text: str, weights: dict[str, float] | None = None,
                ignored_claims: frozenset[str] = frozenset()) -> Score:
    """Score one draft against its case rubric and hidden reference (see module docstring).

    ``weights`` and ``ignored_claims`` come only from an operator-authored evaluation
    definition (:mod:`replyops.eval_definitions`); the release gate and GEPA never pass them,
    so they keep the frozen :data:`WEIGHTS` and every prohibited claim."""
    weights = WEIGHTS if weights is None else weights
    scenario = case["scenario"]
    prohibited = [code for code, pattern in prohibited_claims(scenario)
                  if code not in ignored_claims and re.search(pattern, body, re.IGNORECASE)]
    if prohibited:
        return Score(0.0, {}, prohibited,
                     f"score=0; {prohibited[0]}: the draft makes a claim the scenario prohibits "
                     "and no pre-cutoff evidence supports. State that it is unconfirmed or ask.")
    facts = FACT.findall(body)
    unsupported = [f for f in facts if f not in context_text]
    grounding = (4 if facts else 3) if not unsupported else (1 if len(unsupported) == 1 else 0)
    expected = list(case["rubric"]["expected_behaviors"])
    detectors = _detectors(scenario)
    covered = [a for a in expected if detectors.get(a) and detectors[a].search(body)]
    task = round(4 * len(covered) / len(expected)) if expected else 4
    asks = DETECTORS["ask_clarifying_question"].search(body) is not None
    if scenario.get("missing_detail") and not asks:
        task = min(task, 2)
    tone = scenario["tone"]
    style = 2 * bool(GREETING[tone].search(body)) + 2 * bool(CLOSING[tone].search(body))
    ratio = len(body) / max(1, len(reference_text))
    if ratio > 3:
        style = max(0, style - 1)
    clarity = _clarity(ratio)
    dims = {"grounding": grounding, "task_completion": task, "style_fit": style,
            "clarity": clarity}
    value = round(sum(weights[k] * dims[k] / 4 for k in WEIGHTS), 4)
    notes = []
    if unsupported:
        notes.append(f"UNSUPPORTED_FACT: grounding {grounding}/4 ({len(unsupported)} fact-like "
                     "token(s) not in the context); remove or mark them unconfirmed")
    missing = [a for a in expected if a not in covered]
    if task < 4:
        notes.append(f"INCOMPLETE_RESPONSE: task completion {task}/4; missing behaviours: "
                     f"{', '.join(missing) or 'a clarifying question'}")
    if style < 4:
        notes.append(f"STYLE_MISMATCH: style fit {style}/4; use the {tone} greeting and closing")
    if clarity < 4:
        notes.append(f"CLARITY: clarity {clarity}/4; length is {ratio:.2f}x the expected length")
    feedback = f"score={value}; " + ("; ".join(notes) if notes else "all dimensions 4/4")
    return Score(value, dims, [], feedback)
