"""Scripted (fake) planner and the bounded repair loop.

The scripted planner stands in for a neural planner: it replays a fixed sequence of
candidate plans for a case. The repair loop submits candidates to the verifier through a
client and stops at the first terminal decision or when the repair budget is spent.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .contracts import ContractError, ReplyPlan, require_id

PLAN_SCRIPT_SCHEMA = "plan-script/1"
TERMINAL_DECISIONS = frozenset({"VERIFIED", "POLICY_CONFLICT", "INDETERMINATE"})


class ScriptedPlanner:
    def __init__(self, plans_dir: Path):
        self.plans_dir = Path(plans_dir)

    def candidates(self, case_id: str) -> list[dict[str, Any]]:
        require_id(case_id, "case_id")
        path = self.plans_dir / f"{case_id}.json"
        if not path.is_file():
            raise ContractError(f"No plan script for case {case_id!r}.")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("schema") != PLAN_SCRIPT_SCHEMA:
            raise ContractError(f"Plan script must use schema {PLAN_SCRIPT_SCHEMA!r}.")
        if raw.get("case_id") != case_id:
            raise ContractError("Plan script case_id does not match its file name.")
        plans = raw.get("candidates")
        if not isinstance(plans, list) or not plans:
            raise ContractError("Plan script needs a non-empty candidates list.")
        for plan in plans:
            ReplyPlan.from_dict(plan)
        return [dict(plan) for plan in plans]


@dataclass
class LoopResult:
    case_id: str
    attempts: list[dict[str, Any]] = field(default_factory=list)
    final: dict[str, Any] = field(default_factory=dict)

    @property
    def decisions(self) -> list[str]:
        return [attempt["result"]["decision"] for attempt in self.attempts]

    @property
    def final_plan(self) -> dict[str, Any] | None:
        return self.attempts[-1]["plan"] if self.attempts else None


def repair_loop(client, planner, case_id: str, *, max_repairs: int = 2,
                backend: str | None = None) -> LoopResult:
    """Submit the initial candidate plus at most ``max_repairs`` repairs.

    Feedback from a rejected attempt is recorded with it; a scripted planner ignores
    it, while a model-backed planner would receive it as repair context.
    """
    if max_repairs < 0:
        raise ValueError("max_repairs must be non-negative.")
    loop = LoopResult(case_id=case_id)
    for plan in planner.candidates(case_id)[: max_repairs + 1]:
        result = client.verify(plan, backend=backend)
        loop.attempts.append({"plan": plan, "result": result})
        loop.final = result
        if result.get("decision") in TERMINAL_DECISIONS:
            break
    return loop
