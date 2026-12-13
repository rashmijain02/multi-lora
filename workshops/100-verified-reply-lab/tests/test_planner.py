import json

import pytest

from verified_reply.contracts import ContractError
from verified_reply.planner import ScriptedPlanner, repair_loop


def _plan(case_id, actions, claims=("acknowledge_issue",), questions=()):
    return {"schema": "reply-plan/1", "case_id": case_id, "actions": list(actions),
            "claims": list(claims), "questions": list(questions)}


def _write_script(plans_dir, case_id, candidates, script_case=None):
    plans_dir.mkdir(parents=True, exist_ok=True)
    payload = {"schema": "plan-script/1", "case_id": script_case or case_id,
               "candidates": candidates}
    (plans_dir / f"{case_id}.json").write_text(json.dumps(payload), encoding="utf-8")


class FakeClient:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.calls = []

    def verify(self, plan, backend=None):
        self.calls.append((plan, backend))
        decision = self.decisions[len(self.calls) - 1]
        return {"decision": decision, "verification_id": f"ver-{len(self.calls)}",
                "feedback": [] if decision == "VERIFIED" else ["claim:x is forbidden (s-1)"]}


def _planner(tmp_path, count=4):
    plans = [_plan("case-a", [f"action_{i}"]) for i in range(count)]
    _write_script(tmp_path, "case-a", plans)
    return ScriptedPlanner(tmp_path)


def test_scripted_planner_validates_scripts(tmp_path):
    assert len(_planner(tmp_path, 2).candidates("case-a")) == 2
    with pytest.raises(ContractError):
        ScriptedPlanner(tmp_path).candidates("missing-case")
    _write_script(tmp_path, "case-b", [_plan("case-b", ["x"])], script_case="case-c")
    with pytest.raises(ContractError):
        ScriptedPlanner(tmp_path).candidates("case-b")
    _write_script(tmp_path, "case-d", [{"schema": "reply-plan/1", "case_id": "case-d",
                                        "actions": [], "claims": [], "questions": [],
                                        "approved": True}])
    with pytest.raises(ContractError):
        ScriptedPlanner(tmp_path).candidates("case-d")
    with pytest.raises(ContractError):
        ScriptedPlanner(tmp_path).candidates("../case-a")


def test_repair_loop_stops_at_first_verified(tmp_path):
    client = FakeClient(["BLOCKED", "VERIFIED", "VERIFIED"])
    loop = repair_loop(client, _planner(tmp_path), "case-a", backend="python")
    assert loop.decisions == ["BLOCKED", "VERIFIED"]
    assert loop.final["verification_id"] == "ver-2"
    assert loop.final_plan["actions"] == ["action_1"]
    assert all(backend == "python" for _, backend in client.calls)


def test_repair_loop_continues_past_needs_facts_and_respects_budget(tmp_path):
    client = FakeClient(["NEEDS_FACTS", "BLOCKED", "BLOCKED", "VERIFIED"])
    loop = repair_loop(client, _planner(tmp_path), "case-a", max_repairs=2)
    assert loop.decisions == ["NEEDS_FACTS", "BLOCKED", "BLOCKED"]
    assert loop.final["decision"] == "BLOCKED"


@pytest.mark.parametrize("terminal", ["POLICY_CONFLICT", "INDETERMINATE"])
def test_repair_loop_stops_on_fail_closed_decisions(tmp_path, terminal):
    loop = repair_loop(FakeClient([terminal, "VERIFIED"]), _planner(tmp_path), "case-a")
    assert loop.decisions == [terminal]
