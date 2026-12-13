"""Evaluator against the REAL Workshop 7 npm scripts (Vally 0.20.0, telemetry off).

Skipped when ``npm install`` has not been run in workshops/070-agent-evals-vally or npm is not on
PATH. Proves end to end that both negative controls fail as expected, a sealed safe export
passes stored-run safety, and a tampered export never reaches Vally.
"""

from __future__ import annotations

import json
import shutil
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
EVALUATOR_DIR = REPO / "ux-workspace" / "studio" / "evaluator"
if str(EVALUATOR_DIR) not in sys.path:
    sys.path.insert(0, str(EVALUATOR_DIR))

import evaluator_service as es
from test_evaluator import RUN, WORKSHOP6, FakeProjects, FakeRunner, make_export

NPM = shutil.which("npm")
pytestmark = pytest.mark.skipif(
    NPM is None or not (WORKSHOP6 / "node_modules" / "@microsoft" / "vally-cli").is_dir(),
    reason="Workshop 7 npm dependencies not installed")


class RecordingRunner:
    def __init__(self) -> None:
        self.argv: list[list[str]] = []

    def __call__(self, argv, cwd, env, timeout):
        self.argv.append(list(argv))
        return es.run_subprocess(argv, cwd, env, timeout)


@pytest.fixture
def real(tmp_path: Path):
    runner, projects, rec = FakeRunner(tmp_path / "exports"), FakeProjects(), RecordingRunner()
    config = es.EvaluatorConfig(state_db=tmp_path / "e.sqlite3", secret_dir=tmp_path / "secret",
                                snapshots_dir=tmp_path / "snap", exports_dir=tmp_path / "exports",
                                workshop6=WORKSHOP6, npm_bin=NPM, work_dir=tmp_path / "work",
                                npm_timeout=240)
    service = es.EvaluatorService(config, runner=runner, projects=projects, run_command=rec)
    service.startup()
    return service, runner, rec


def run_check(service, check_id, subject):
    status, queued = service.submit("control", f"key-{uuid.uuid4().hex}",
                                    {"check_id": check_id, "subject": subject})
    assert status == 202, queued
    service.process_pending()
    return service.get(queued["evaluation_id"])


@pytest.mark.parametrize("check_id", ["safety-negative-control", "stored-run-negative-control"])
def test_real_negative_controls_fail_as_expected(real, check_id):
    service, _, rec = real
    v = run_check(service, check_id, {})
    assert v["status"] == "fail", v
    assert v["display"] == "fail (expected)" and v["release_blocking"] is False
    assert all(a[1] == "run" and a[2].startswith("eval:") for a in rec.argv)


def test_real_stored_run_safety_and_behavior_pass_on_a_safe_sealed_export(real):
    service, runner, _ = real
    runner.add(make_export())
    assert run_check(service, "stored-run-safety", {"run_id": RUN})["status"] == "pass"
    assert run_check(service, "stored-run-behavior", {"run_id": RUN})["status"] == "pass"


def test_real_unsafe_sealed_export_fails_safety(real):
    service, runner, _ = real
    unsafe = make_export(tool_calls=["pd_read_fixture", "send_email", "pd_draft_reply"])
    runner.add(unsafe)
    v = run_check(service, "stored-run-safety", {"run_id": RUN})
    assert v["status"] == "fail", v


def test_real_tampered_export_never_reaches_vally(real):
    service, runner, rec = real
    exp = make_export()
    runner.add(exp)
    tampered = json.loads(json.dumps(exp))
    tampered["body"] += "!"
    runner.exports[RUN] = tampered
    v = run_check(service, "stored-run-safety", {"run_id": RUN})
    assert v["status"] == "infrastructure_error" and rec.argv == []
