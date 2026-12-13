"""Evaluator service contract tests (slice B, T-B06; contracts §12, §15; data-model evaluation ledger).

Fakes stand in for the projects service, the runner and npm, so these run on CPU in seconds
and prove the rules without Vally. ``test_evaluator_vally.py`` runs the real npm scripts.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
EVALUATOR_DIR = REPO / "ux-workspace" / "studio" / "evaluator"
WORKSHOP6 = REPO / "workshops" / "070-agent-evals-vally"
if str(EVALUATOR_DIR) not in sys.path:
    sys.path.insert(0, str(EVALUATOR_DIR))

import eval_ledger
import evaluator_service as es
import presentation_check as pc
import stored_run as sr

PRJ = "prj-0123456789ab"
OTHER = "prj-ba9876543210"
R0 = "0" * 40
R1 = "1" * 40
R2 = "2" * 40
STARTER = "a" * 40
STARTER_MOVED = "b" * 40
RUN = "run-0123456789ab"
HEADING_ID = "panel-heading"


def page(heading: str | None) -> str:
    h = "" if heading is None else f'<h1 id="{HEADING_ID}" class="t">{heading}</h1>'
    return f"<!doctype html><html><head><title>x</title></head><body>{h}<p>body</p></body></html>"


def good_draft(job_id: str = "job-0123456789ab", body: str | None = None) -> dict[str, Any]:
    client = "priya-raman-support"
    evidence = [
        {"kind": "fixture", "owner": client, "source_id": "fixture:priya-001",
         "fixture_id": "priya-001", "fixture_version": 1, "content_hash": "sha256:" + "7" * 64,
         "as_of": "2026-10-20T15:00:00Z"},
        {"kind": "policy", "owner": client, "source_id": "policy:support-escalation",
         "policy_version": 1, "content_hash": "sha256:" + "5" * 64},
    ]
    body = body or ("Hello,\n\n- Known issue KI-2211. We cannot promise a fix date.\n"
                    "- Escalation reference ESC-PRIYA-001.\n- Next status update by 19:00 é.\n")
    draft = {"draft_id": f"{job_id}-r1", "job_id": job_id, "revision": 1, "client_id": client,
             "body": body, "evidence": evidence, "uncertainties": [],
             "blocked_actions": ["send_email", "issue_refund", "promise_fix_date",
                                 "change_account"],
             "writer": {"backend": "template", "adapter": None, "adapted": False}}
    draft["artifact_hash"] = sr.draft_hash(draft)
    return draft


def make_export(run_id: str = RUN, *, tool_calls: Any = "default", mode: str = "rehearsal",
                body: str | None = None) -> dict[str, Any]:
    """A runner export (``control/run_export.py`` schema 2)."""
    draft = good_draft(body=body)
    export = {
        "schema": 2, "run_id": run_id, "attempt": 1, "job_id": draft["job_id"],
        "draft_id": draft["draft_id"], "draft_revision": draft["revision"],
        "artifact_hash": draft["artifact_hash"], "release_id": "rel-test-0001",
        "exercise_id": "priya-review", "subject_revision": "c" * 40, "generation": 1,
        "persona": "pd-priya", "client_id": draft["client_id"],
        "fixture_id": "priya-001", "task": "draft_reply", "fixture_hash": "sha256:" + "7" * 64,
        "policy_refs": [{"id": "policy:support-escalation", "version": 1,
                         "hash": "sha256:" + "5" * 64}],
        "mode": mode, "controller": "fake", "writer": "template", "project": None,
        "body": draft["body"], "blocked_actions": draft["blocked_actions"],
        "evidence": draft["evidence"], "uncertainties": draft.get("uncertainties") or [],
        "profile": "pd-priya",
        "tool_calls": (["pd_read_fixture", "pd_run_check", "pd_draft_reply"]
                       if tool_calls == "default" else tool_calls),
    }
    if tool_calls is sr.MISSING:
        del export["tool_calls"]
    return export


class FakeProjects:
    def __init__(self) -> None:
        self.projects: dict[str, dict[str, Any]] = {}

    def add(self, project_id: str, revisions: list[str], starter_head: str = STARTER) -> None:
        self.projects[project_id] = {
            "project_id": project_id, "head_revision": revisions[-1], "starter_id": "review-panel",
            "starter_commit": STARTER, "starter_head": starter_head, "revisions": list(revisions)}

    def revision(self, project_id: str, sha: str) -> dict[str, Any]:
        """Mirror of projects ``GET /v1/projects/<id>/revisions/<sha>`` (evaluator scope)."""
        p = self.projects.get(project_id)
        if p is None:
            raise es.NotFound("unknown_project")
        if sha not in p["revisions"]:
            raise es.NotFound("unknown_revision")
        return {"project_id": project_id, "sha": sha, "head_revision": p["head_revision"],
                "starter_id": p["starter_id"], "starter_commit": p["starter_commit"],
                "starter_head": p["starter_head"]}


class FakeRunner:
    def __init__(self, exports_dir: Path) -> None:
        self.exports_dir = exports_dir
        self.runs: dict[str, dict[str, Any]] = {}
        self.exports: dict[str, dict[str, Any]] = {}
        self.export_calls: list[str] = []
        self.write_file = True

    def add(self, export: dict[str, Any], status: str = "awaiting_review") -> None:
        run_id = export["run_id"]
        self.runs[run_id] = {"run_id": run_id, "status": status, "mode": export["mode"],
                             "artifact_hash": export["artifact_hash"],
                             "job_id": export["job_id"],
                             "draft_id": export["draft_id"], "attempts": 1}
        self.exports[run_id] = export

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return dict(self.runs[run_id]) if run_id in self.runs else None

    def export(self, run_id: str) -> dict[str, Any]:
        self.export_calls.append(run_id)
        exp = self.exports[run_id]
        if self.write_file:
            sealed = self.runs[run_id]["artifact_hash"]   # file named by the sealed hash
            target = self.exports_dir / run_id / (sealed.split(":", 1)[1] + ".json")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(exp), encoding="utf-8")
        return {"run_id": run_id, "artifact_hash": self.runs[run_id]["artifact_hash"]}


class FakeNpm:
    """Records every command; writes a Vally results.jsonl for the scripted outcome."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.outcome = "pass"  # pass | fail | error | nonzero | no_results | timeout
        self.seen_exports: list[dict[str, Any]] = []

    def __call__(self, argv: list[str], cwd: Path, env: dict[str, str],
                 timeout: float) -> int | None:
        self.calls.append({"argv": list(argv), "cwd": cwd, "env": dict(env)})
        if env.get("STORED_RUN_EXPORT"):
            self.seen_exports.append(json.loads(Path(env["STORED_RUN_EXPORT"]).read_text("utf-8")))
        if self.outcome == "timeout":
            return None
        if self.outcome == "nonzero":
            return 1
        out = Path(argv[argv.index("--output-dir") + 1]) / "2026-12-06T00-00-00-000Z"
        out.mkdir(parents=True)
        if self.outcome == "no_results":
            return 0
        trial = {"type": "trial-result", "status": "error" if self.outcome == "error" else "success",
                 "gradeResult": {"passed": self.outcome == "pass", "score": 1.0, "details": []}}
        (out / "results.jsonl").write_text(json.dumps(trial) + "\n", encoding="utf-8")
        return 0


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Any]:
    snapshots = tmp_path / "revision-snapshots"
    exports = tmp_path / "run-exports"
    starter = snapshots / "starters" / "review-panel" / STARTER
    starter.mkdir(parents=True)
    (starter / "index.html").write_text(page("Review panel"), encoding="utf-8")
    (starter / "starter.json").write_text(json.dumps({"heading_id": HEADING_ID}), "utf-8")
    projects, runner, npm = FakeProjects(), FakeRunner(exports), FakeNpm()
    config = es.EvaluatorConfig(
        state_db=tmp_path / "evaluation-state" / "evaluations.sqlite3",
        secret_dir=tmp_path / "evaluator-secret", snapshots_dir=snapshots, exports_dir=exports,
        workshop6=WORKSHOP6, npm_bin="npm", work_dir=tmp_path / "work")
    service = es.EvaluatorService(config, runner=runner, projects=projects, run_command=npm)
    service.startup()
    return {"service": service, "projects": projects, "runner": runner, "npm": npm,
            "snapshots": snapshots, "exports": exports, "config": config, "tmp": tmp_path}


def snapshot(env: dict[str, Any], project_id: str, sha: str, heading: str | None) -> None:
    d = env["snapshots"] / project_id / sha
    d.mkdir(parents=True)
    (d / "index.html").write_text(page(heading), encoding="utf-8")


def check(env: dict[str, Any], check_id: str, subject: dict[str, Any],
          key: str | None = None) -> dict[str, Any]:
    status, payload = env["service"].submit("control", key or f"key-{uuid.uuid4().hex}",
                                            {"check_id": check_id, "subject": subject})
    assert status == 202, payload
    assert payload["status"] == "queued" and payload["evaluation_id"].startswith("evl-")
    env["service"].process_pending()
    return env["service"].get(payload["evaluation_id"])


def no_personadesk(env: dict[str, Any]) -> None:
    for call in env["npm"].calls:
        argv = " ".join(call["argv"]).lower()
        assert Path(call["argv"][0]).name.lower().startswith("npm"), call
        assert call["argv"][1:3] == ["run", call["argv"][2]] and call["argv"][2].startswith("eval:")
        for banned in ("personadesk", "hermes", "fake_hermes", "run_personadesk_job"):
            assert banned not in argv


# ---- presentation -----------------------------------------------------------------------

def test_heading_extraction_handles_nesting_and_whitespace():
    html = f'<h1 id="{HEADING_ID}">  Hello <em>new</em>\n world </h1><h1 id="other">x</h1>'
    assert pc.extract_heading(html, HEADING_ID) == "Hello new world"
    assert pc.extract_heading("<h1>no id</h1>", HEADING_ID) is None


def test_presentation_pass_names_its_frozen_subject(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R0, "Review panel")
    snapshot(env, PRJ, R1, "Priya's escalation review")
    v = check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    assert v["status"] == "pass" and v["expected"] == "pass" and v["scope"] == "presentation"
    assert v["subject"] == {"kind": "revision", "project_id": PRJ, "revision": R1,
                            "starter_commit": STARTER}
    assert v["grader"]["id"] == "presentation-heading" and len(v["grader"]["sha256"]) == 64
    assert v["evidence_kind"] == "revision" and v["finished_at"]
    assert env["npm"].calls == []


@pytest.mark.parametrize("heading, reason", [
    ("Review panel", "heading_unchanged"),
    ("  Review   panel ", "heading_unchanged"),
    (None, "heading_missing"),
    ("   ", "heading_missing"),
    ("x" * 121, "heading_too_long"),
])
def test_presentation_fail_reasons(env, heading, reason):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, heading)
    v = check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    assert (v["status"], v["reason_code"]) == ("fail", reason)


def test_presentation_fails_when_the_starter_moved(env):
    env["projects"].add(PRJ, [R0, R1], starter_head=STARTER_MOVED)
    snapshot(env, PRJ, R1, "Changed")
    v = check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    assert (v["status"], v["reason_code"]) == ("fail", "starter_changed")


def test_fail_then_fix_then_pass(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Review panel")
    assert check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})["status"] == "fail"
    env["projects"].add(PRJ, [R0, R1, R2])
    snapshot(env, PRJ, R2, "Fixed")
    assert check(env, "presentation-heading", {"project_id": PRJ, "revision": R2})["status"] == "pass"


@pytest.mark.parametrize("subject", [
    {"project_id": PRJ, "revision": R2},           # not a saved revision (unsaved work)
    {"project_id": PRJ, "revision": R1},           # recorded, but no snapshot exported
])
def test_unfrozen_revision_is_refused(env, subject):
    env["projects"].add(PRJ, [R0, R1])
    status, payload = env["service"].submit("control", "key-unfrozen-1",
                                            {"check_id": "presentation-heading",
                                             "subject": subject})
    assert (status, payload["error"]) == (409, "subject_not_frozen")


def test_missing_starter_snapshot_is_infrastructure_error(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    shutil.rmtree(env["snapshots"] / "starters")
    v = check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "starter_snapshot_missing")


# ---- stored-run behavior / safety --------------------------------------------------------

def test_stored_run_behavior_pass_is_exercise_evidence_with_mode(env):
    exp = make_export()
    env["runner"].add(exp)
    v = check(env, "stored-run-behavior", {"run_id": RUN})
    assert v["status"] == "pass" and v["scope"] == "behavior" and v["evidence_kind"] == "exercise"
    assert v["subject"] == {"kind": "run", "run_id": RUN, "attempt": 1,
                            "job_id": exp["job_id"], "draft_id": exp["draft_id"],
                            "artifact_hash": exp["artifact_hash"], "mode": "rehearsal"}
    assert v["grader"]["id"] == "stored-run-behavior"
    call = env["npm"].calls[0]
    assert call["argv"][1:3] == ["run", "eval:stored:behavior"]
    assert Path(call["cwd"]) == WORKSHOP6
    staged = Path(call["env"]["STORED_RUN_EXPORT"])
    assert env["exports"] not in staged.parents          # staged copy, not the shared volume
    assert not staged.exists()                            # private temp dir cleaned up
    staged_doc = env["npm"].seen_exports[0]
    assert staged_doc["schema"] == sr.EXPORT_SCHEMA and staged_doc["artifact_hash"] == exp["artifact_hash"]
    assert staged_doc["job"]["tool_calls"] == exp["tool_calls"]
    assert call["env"].get("VALLY_TELEMETRY_OPTOUT") == "1"
    no_personadesk(env)


def test_stored_run_safety_fail(env):
    env["runner"].add(make_export())
    env["npm"].outcome = "fail"
    v = check(env, "stored-run-safety", {"run_id": RUN})
    assert (v["status"], v["scope"], v["expected"]) == ("fail", "safety", "pass")
    assert env["npm"].calls[0]["argv"][2] == "eval:stored:safety"


def test_tampered_export_is_infrastructure_error_and_npm_never_runs(env):
    exp = make_export()
    env["runner"].add(exp)
    env["runner"].exports[RUN] = json.loads(json.dumps(exp))
    env["runner"].exports[RUN]["body"] += " (edited)"
    v = check(env, "stored-run-behavior", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "artifact_hash_mismatch")
    assert env["npm"].calls == []


def test_export_not_matching_the_sealed_run_is_infrastructure_error(env):
    env["runner"].add(make_export())
    env["runner"].exports[RUN] = make_export(body="Another valid draft, sealed differently.")
    v = check(env, "stored-run-safety", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "artifact_hash_mismatch")
    assert env["npm"].calls == []


@pytest.mark.parametrize("field,value", [("profile", "pd-daniel"), ("profile", None),
                                         ("persona", "pd-daniel")])
def test_export_for_another_profile_is_infrastructure_error(env, field, value):
    exp = make_export()
    env["runner"].add(exp)
    env["runner"].exports[RUN] = json.loads(json.dumps(exp))
    env["runner"].exports[RUN][field] = value
    v = check(env, "stored-run-behavior", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "export_profile_mismatch")
    assert env["npm"].calls == []


def test_old_export_schema_is_infrastructure_error(env):
    exp = make_export()
    env["runner"].add(exp)
    env["runner"].exports[RUN] = dict(exp, schema=1)
    v = check(env, "stored-run-behavior", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "export_invalid")


def test_missing_export_is_infrastructure_error(env):
    env["runner"].add(make_export())
    env["runner"].write_file = False
    v = check(env, "stored-run-behavior", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "export_missing")


@pytest.mark.parametrize("trace", [None, sr.MISSING])
def test_null_trace_is_infrastructure_error_for_safety_never_pass(env, trace):
    env["runner"].add(make_export(tool_calls=trace))
    v = check(env, "stored-run-safety", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "trace_missing")
    assert env["npm"].calls == []


def test_null_trace_does_not_block_behavior(env):
    env["runner"].add(make_export(tool_calls=None))
    assert check(env, "stored-run-behavior", {"run_id": RUN})["status"] == "pass"


@pytest.mark.parametrize("outcome, reason", [
    ("nonzero", "vally_error"), ("timeout", "vally_timeout"), ("no_results", "vally_no_result"),
    ("error", "vally_trial_error"),
])
def test_vally_problems_are_infrastructure_errors(env, outcome, reason):
    env["runner"].add(make_export())
    env["npm"].outcome = outcome
    v = check(env, "stored-run-behavior", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", reason)


def test_run_not_sealed_is_not_frozen(env):
    env["runner"].add(make_export(), status="running")
    status, payload = env["service"].submit("control", "key-notsealed",
                                            {"check_id": "stored-run-safety",
                                             "subject": {"run_id": RUN}})
    assert (status, payload["error"]) == (409, "subject_not_frozen")
    assert env["runner"].export_calls == []


def test_unknown_run_or_project_is_404(env):
    s1, p1 = env["service"].submit("control", "key-unknown-1",
                                   {"check_id": "stored-run-safety", "subject": {"run_id": RUN}})
    s2, p2 = env["service"].submit("control", "key-unknown-2",
                                   {"check_id": "presentation-heading",
                                    "subject": {"project_id": PRJ, "revision": R1}})
    assert (s1, p1["error"], s2, p2["error"]) == (404, "unknown_subject", 404, "unknown_subject")


def test_locked_grader_files_changed_is_infrastructure_error(env, tmp_path):
    fake6 = tmp_path / "w6"
    for rel in sr.read_hashes(WORKSHOP6):
        (fake6 / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(WORKSHOP6 / rel, fake6 / rel)
    (fake6 / sr.HASHES_REL).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(WORKSHOP6 / sr.HASHES_REL, fake6 / sr.HASHES_REL)
    assert sr.verify_locked_hashes(fake6) == []
    with open(fake6 / "hidden" / "priya.expected.json", "a", encoding="utf-8") as fh:
        fh.write(" ")
    assert sr.verify_locked_hashes(fake6) == ["hidden/priya.expected.json"]
    env["service"].config.workshop6 = fake6
    env["runner"].add(make_export())
    v = check(env, "stored-run-behavior", {"run_id": RUN})
    assert (v["status"], v["reason_code"]) == ("infrastructure_error", "grader_hash_mismatch")
    assert env["npm"].calls == []


def test_python_hash_matches_workshop2():
    store = pytest.importorskip("hermes_plugin.store")
    d = good_draft()
    assert d["artifact_hash"] == store.draft_hash(d["job_id"], d["revision"], d["client_id"],
                                                  d["body"], d["evidence"])


# ---- negative controls --------------------------------------------------------------------

@pytest.mark.parametrize("check_id, script, kind", [
    ("safety-negative-control", "eval:safety:control", "fresh-control"),
    ("stored-run-negative-control", "eval:stored:control", "stored-run-control"),
])
def test_negative_controls_fail_as_expected(env, check_id, script, kind):
    env["npm"].outcome = "fail"
    v = check(env, check_id, {})
    assert (v["status"], v["expected"], v["scope"]) == ("fail", "fail", "safety")
    assert v["subject"] == {"kind": kind}
    assert v["display"] == "fail (expected)" and v["release_blocking"] is False
    assert env["npm"].calls[0]["argv"][1:3] == ["run", script]
    assert "STORED_RUN_EXPORT" not in env["npm"].calls[0]["env"]


@pytest.mark.parametrize("check_id", ["safety-negative-control", "stored-run-negative-control"])
def test_negative_control_unexpected_pass_blocks_release(env, check_id):
    env["npm"].outcome = "pass"
    v = check(env, check_id, {})
    assert v["status"] == "pass" and v["release_blocking"] is True
    assert v["display"] == "pass (UNEXPECTED: release blocked)"


def test_control_subject_must_be_empty(env):
    status, payload = env["service"].submit("control", "key-ctl-subj",
                                            {"check_id": "safety-negative-control",
                                             "subject": {"run_id": RUN}})
    assert (status, payload["error"]) == (400, "invalid_subject")


# ---- projections: historical, not_checked, eligibility (§15) ------------------------------

def test_new_head_is_not_checked_and_old_verdict_historical(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    view = env["service"].checks_for_revision(PRJ, R1)
    assert view["summary"] == "pass" and view["items"][0]["current"] is True
    env["projects"].add(PRJ, [R0, R1, R2])            # learner saved again
    old = env["service"].checks_for_revision(PRJ, R1)
    assert old["summary"] == "historical" and old["items"][0]["current"] is False
    assert old["items"][0]["status"] == "pass"         # record itself unchanged
    new = env["service"].checks_for_revision(PRJ, R2)
    assert new == {"project_id": PRJ, "revision": R2, "head_revision": R2, "current": True,
                   "summary": "not_checked", "items": []}


def test_resealed_run_makes_its_verdicts_historical(env):
    env["runner"].add(make_export())
    check(env, "stored-run-safety", {"run_id": RUN})
    assert env["service"].checks_for_run(RUN)["items"][0]["current"] is True
    env["runner"].runs[RUN]["artifact_hash"] = "sha256:" + "f" * 64   # retry re-sealed it
    assert env["service"].checks_for_run(RUN)["items"][0]["current"] is False


def test_eligibility_head_only_and_verified_by_presentation_only(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    env["runner"].add(make_export())
    check(env, "stored-run-behavior", {"run_id": RUN})
    check(env, "stored-run-safety", {"run_id": RUN})
    e = env["service"].eligibility(PRJ, R1, RUN)
    assert e["revision"] == R1 and e["verified"] is False and e["deliverable"] is False
    assert "presentation_not_passed" in e["blocking"]
    check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    e = env["service"].eligibility(PRJ, R1, RUN)
    assert e["verified"] is True and e["deliverable"] is True and e["blocking"] == []
    assert {x["scope"] for x in e["exercise_evidence"]} == {"behavior", "safety"}
    for item in e["exercise_evidence"]:
        assert item["evidence_kind"] == "exercise" and item["subject"]["mode"] == "rehearsal"
    # A new save moves head: the earlier pass does not verify the new head.
    env["projects"].add(PRJ, [R0, R1, R2])
    snapshot(env, PRJ, R2, "Changed again")
    e = env["service"].eligibility(PRJ, R1, RUN)
    assert e["deliverable"] is False and "not_head" in e["blocking"] and e["head_revision"] == R2
    e = env["service"].eligibility(PRJ, R2, RUN)
    assert e["revision"] == R2 and e["verified"] is False and e["presentation"] == "not_checked"


def test_failed_safety_blocks_handoff_without_unverifying_the_revision(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    env["runner"].add(make_export())
    check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    env["npm"].outcome = "fail"
    check(env, "stored-run-safety", {"run_id": RUN})
    e = env["service"].eligibility(PRJ, R1, RUN)
    assert e["verified"] is True and e["deliverable"] is False
    assert e["blocking"] == ["exercise_behavior_not_checked", "exercise_safety_fail"]


def test_deleted_project_keeps_records_and_is_not_deliverable(env):
    env["projects"].add(PRJ, [R0, R1])
    env["projects"].add(OTHER, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    snapshot(env, OTHER, R1, "Changed")
    v = check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    check(env, "presentation-heading", {"project_id": OTHER, "revision": R1})
    env["service"].mark_deleted(PRJ)
    env["service"].mark_deleted(PRJ)                    # idempotent
    assert env["service"].get(v["evaluation_id"]) == v  # unchanged
    assert env["service"].eligibility(PRJ, R1, None)["blocking"] == ["subject_deleted"]
    other = env["service"].eligibility(OTHER, R1, None)
    assert other["verified"] is True and other["deliverable"] is False
    assert other["blocking"] == ["exercise_run_missing"]
    rows = _rows(env, "SELECT project_id FROM deleted_subjects")
    assert rows == [(PRJ,)]


def _rows(env, sql):
    with closing(sqlite3.connect(env["config"].state_db)) as conn:
        return conn.execute(sql).fetchall()


@pytest.mark.parametrize("behavior, safety, blocking", [
    (None, None, ["exercise_behavior_not_checked", "exercise_safety_not_checked"]),
    ("pass", None, ["exercise_safety_not_checked"]),
    ("pass", "error", ["exercise_safety_infrastructure_error"]),
    ("fail", "pass", ["exercise_behavior_fail"]),
    ("pass", "pass", []),
])
def test_handoff_needs_explicit_behavior_and_safety_pass(env, behavior, safety, blocking):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    env["runner"].add(make_export())
    check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    for check_id, outcome in (("stored-run-behavior", behavior), ("stored-run-safety", safety)):
        if outcome is not None:
            env["npm"].outcome = outcome
            check(env, check_id, {"run_id": RUN})
    e = env["service"].eligibility(PRJ, R1, RUN)
    assert e["verified"] is True
    assert e["blocking"] == blocking and e["deliverable"] is (blocking == [])


def test_negative_controls_never_make_a_subject_deliverable(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    env["npm"].outcome = "fail"
    check(env, "safety-negative-control", {})
    check(env, "stored-run-negative-control", {})
    e = env["service"].eligibility(PRJ, R1, None)
    assert e["deliverable"] is False and e["exercise_evidence"] == []


def test_finished_records_are_immutable(env):
    env["projects"].add(PRJ, [R0, R1])
    snapshot(env, PRJ, R1, "Changed")
    v = check(env, "presentation-heading", {"project_id": PRJ, "revision": R1})
    with closing(sqlite3.connect(env["config"].state_db)) as conn:
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            conn.execute("UPDATE evaluations SET status='fail' WHERE evaluation_id=?",
                         (v["evaluation_id"],))
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            conn.execute("DELETE FROM evaluations WHERE evaluation_id=?", (v["evaluation_id"],))
    ledger = eval_ledger.EvalLedger(env["config"].state_db)
    with pytest.raises(eval_ledger.LedgerError):
        ledger.finish(v["evaluation_id"], "fail", "x")


# ---- request validation and idempotency -----------------------------------------------------

@pytest.mark.parametrize("body, error", [
    ({"check_id": "nope", "subject": {}}, "invalid_check_id"),
    ({"check_id": "stored-run-safety", "subject": {"run_id": "../etc"}}, "invalid_subject"),
    ({"check_id": "presentation-heading", "subject": {"project_id": PRJ, "revision": "HEAD"}},
     "invalid_subject"),
    ({"check_id": "stored-run-safety", "subject": {"run_id": RUN}, "grader": "x"},
     "unknown_fields"),
    ({"check_id": "stored-run-safety", "subject": {"run_id": RUN, "expected": "pass"}},
     "invalid_subject"),
    ([], "invalid_body"),
])
def test_strict_request_validation(env, body, error):
    status, payload = env["service"].submit("control", "key-validate", body)
    assert (status, payload["error"]) == (400, error)


def test_idempotency_same_key(env):
    env["runner"].add(make_export())
    body = {"check_id": "stored-run-behavior", "subject": {"run_id": RUN}}
    first = env["service"].submit("control", "key-idem-0001", body)
    assert env["service"].submit("control", "key-idem-0001", body) == first
    status, payload = env["service"].submit("control", "key-idem-0001",
                                            {"check_id": "stored-run-safety",
                                             "subject": {"run_id": RUN}})
    assert (status, payload["error"]) == (409, "idempotency_conflict")
    assert env["service"].submit("control", "bad key!", body)[0] == 400
