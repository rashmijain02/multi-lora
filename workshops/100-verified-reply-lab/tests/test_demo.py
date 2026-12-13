import json
import shutil
import threading
from pathlib import Path

import pytest

from verified_reply.demo import (
    OTHER_PERSONA,
    PERSONA,
    TAMPER_SENTENCE,
    V2_BUNDLE,
    load_state,
    run_in_process,
    run_remote,
    tamper,
)
from verified_reply.host import Principals, VerifierHost
from verified_reply.ledger import Ledger
from verified_reply.policy import PolicyStore, activate
from verified_reply.service import make_server

WR = Path(__file__).resolve().parents[1]
POLICIES = WR / "policies"
CASES = WR / "fixtures" / "cases"
PLANS = WR / "fixtures" / "plans"


def test_tamper_changes_the_draft_bytes():
    draft = "Hi Jordan,\n\nBody.\n\nBest regards"
    assert TAMPER_SENTENCE in tamper(draft) and tamper(draft) != draft


def test_in_process_demo_meets_every_expectation():
    lines: list[str] = []
    run = run_in_process(policy_dir=POLICIES, case_dir=CASES, plans_dir=PLANS, out=lines.append)
    assert run.ok, "\n".join(lines)
    assert len(run.steps) == 13
    assert "13 passed, 0 failed." in lines


def test_demo_reports_failure_when_a_candidate_changes(tmp_path):
    plans = tmp_path / "plans"
    shutil.copytree(PLANS, plans)
    script_path = plans / "priya-refund-320.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["candidates"][1] = script["candidates"][0]
    script_path.write_text(json.dumps(script), encoding="utf-8")
    run = run_in_process(policy_dir=POLICIES, case_dir=CASES, plans_dir=plans,
                         out=lambda _: None)
    assert not run.ok
    assert any(not step.passed and "Repair loop" in step.title for step in run.steps)


def test_remote_demo_parts_over_http(tmp_path):
    operator = tmp_path / "operator"
    tokens = {PERSONA: "priya-test-token", OTHER_PERSONA: "daniel-test-token"}
    principals = Principals({Principals.hash_token(t): p for p, t in tokens.items()})
    host = VerifierHost(policy_store=PolicyStore(POLICIES, operator), case_dir=CASES,
                        principals=principals, ledger=Ledger(":memory:"))
    server = make_server(host, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    state = tmp_path / "state" / "demo.json"
    try:
        common = dict(base_url=url, token=tokens[PERSONA], plans_dir=PLANS, state_path=state,
                      out=lambda _: None)
        part1 = run_remote(part="1", other_token=tokens[OTHER_PERSONA], **common)
        assert part1.ok
        saved = load_state(state)
        assert saved["envelope_id"].startswith("env-") and saved["draft"]
        activate(operator, PERSONA, V2_BUNDLE, POLICIES)
        part2 = run_remote(part="2", other_token=None, **common)
        assert part2.ok
        with pytest.raises(ValueError):
            run_remote(part="all", other_token=None, **common)
    finally:
        server.shutdown()
        server.server_close()
