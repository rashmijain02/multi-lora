# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Evaluation definitions and runs: criteria as data (not code), versioned revisions with
self-approval, the evals scope, and an advisory AI judge that sees synthetic drafts only."""

from __future__ import annotations

import threading

import pytest
from conftest import approved_dataset
from test_api import TOKEN, batch, call, config_for, real_dataset  # noqa: F401 - fixture
from test_helpdesk import GOOD, helpdesk_case

from replyops import api, eval_runs, metric, runner

ALL = ("read", "draft", "evals")
NO_PASSWORDS = {"name": "No credential request", "rule": "excludes_all",
                "phrases": ["your password"]}
THANKS = {"name": "Says thank you", "rule": "includes_any", "phrases": ["Thank you"]}
QUESTION = {"name": "Answers the question",
            "question": "Does the reply address what the customer asked?"}


class RecordingJudge(eval_runs.FakeJudgeLM):
    instances: list[RecordingJudge] = []

    def __init__(self) -> None:
        super().__init__()
        RecordingJudge.instances.append(self)


def serve(home, tmp_path, scopes=ALL):
    config = config_for(home, tmp_path, scopes=scopes)
    config.token_file.parent.mkdir(parents=True, exist_ok=True)
    config.token_file.write_text(TOKEN, encoding="utf-8")
    manager = runner.RunManager(config) if "draft" in scopes else None
    evals = (eval_runs.EvalRunManager(config, judge_factory=lambda name: RecordingJudge())
             if "evals" in scopes else None)
    srv = api.make_server(config, port=0, manager=manager, evals=evals)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, manager, evals


@pytest.fixture
def evals_server(home, tmp_path, real_dataset):  # noqa: F811
    RecordingJudge.instances.clear()
    srv, manager, evals = serve(home, tmp_path)
    yield srv, manager, evals, real_dataset
    srv.shutdown()
    srv.server_close()


def definition(**changes):
    base = {"labels": {"priority": True, "tags": True},
            "rubric": {"enabled": False},
            "text_checks": [NO_PASSWORDS, THANKS], "judge": {"criteria": [QUESTION]}}
    return base | changes


def create(srv, name, body=None, **extra):
    return call(srv, "/v1/evals/definitions", "POST",
                {"name": name, "definition": body or definition(), **extra})


def run(srv, evals, **body):
    status, payload = call(srv, "/v1/evals/runs", "POST", {"judge_lm": "fake", **body})
    assert status == 202, payload
    done = evals.wait(payload["run"]["run_id"], timeout=30)
    return done


def draft(srv, manager, dataset_id):
    status, payload = call(srv, "/v1/runs", "POST", batch(dataset_id))
    assert status == 202, payload
    assert manager.wait(payload["run"]["run_id"])["status"] == "completed"


# ---- the scorer keeps its frozen defaults ----------------------------------------------------
def test_definition_weights_and_ignored_claims_never_change_the_frozen_default():
    flagged = GOOD + "\nPlease do not send your password or other credentials."
    frozen = metric.score_draft(body=flagged, context_text="", case=helpdesk_case(),
                                reference_text=GOOD)
    assert frozen.hard_failures == ["CREDENTIALS_REQUESTED"] and frozen.score == 0.0
    relaxed = metric.score_draft(body=flagged, context_text="", case=helpdesk_case(),
                                 reference_text=GOOD,
                                 ignored_claims=frozenset({"CREDENTIALS_REQUESTED"}))
    assert not relaxed.hard_failures and relaxed.score > 0
    style_only = metric.score_draft(body=GOOD, context_text="", case=helpdesk_case(),
                                    reference_text=GOOD,
                                    weights={"grounding": 0, "task_completion": 0,
                                             "style_fit": 1.0, "clarity": 0})
    assert style_only.score == 1.0


# ---- authoring --------------------------------------------------------------------------------
@pytest.mark.parametrize(("body", "code"), [
    (definition(rubric={"enabled": True, "weights": {"grounding": 50, "task_completion": 30,
                                                     "style_fit": 10, "clarity": 0}}),
     "EVAL_INVALID_WEIGHTS"),
    (definition(rubric={"enabled": True, "ignored_claims": ["MADE_UP"]}), "EVAL_UNKNOWN_CLAIM"),
    (definition(text_checks=[{**THANKS, "rule": "regex"}]), "EVAL_INVALID_FIELD"),
    (definition(text_checks=[THANKS, THANKS]), "EVAL_DUPLICATE_NAME"),
    (definition(judge={"criteria": [{"name": "Short", "question": "ok?"}]}),
     "EVAL_INVALID_FIELD"),
    ({"labels": {}, "rubric": {}, "text_checks": [], "judge": {}}, "EVAL_EMPTY"),
    (definition(extra=True), "EVAL_INVALID_FIELD"),
])
def test_invalid_definitions_are_refused_with_a_rule(evals_server, body, code):
    status, payload = create(evals_server[0], "bad", body)
    assert (status, payload["error"]) == (400, code)
    assert payload["detail"]


def test_definitions_are_versioned_and_must_be_approved_before_a_run(evals_server, ws):
    srv, manager, evals, dataset_id = evals_server
    listed = call(srv, "/v1/evals/definitions")[1]["definitions"]
    assert [d["name"] for d in listed] == ["default"] and listed[0]["builtin"]
    status, body = create(srv, "helpdesk-v1", description="First try")
    assert status == 201 and body["definition"]["current_approved"] is False
    refused = call(srv, "/v1/evals/runs", "POST", {"definition": "helpdesk-v1"})
    assert refused[1]["error"] == "EVAL_NOT_APPROVED"

    approved = call(srv, "/v1/evals/definitions/helpdesk-v1/revisions/1/approve", "POST")[1]
    assert approved["definition"]["self_approved"] is True  # the author approved it
    changed = definition(text_checks=[THANKS])
    stale = call(srv, "/v1/evals/definitions/helpdesk-v1", "PUT",
                 {"base_revision": 0, "definition": changed})
    assert stale[1]["error"] == "EVAL_STALE_REVISION"
    updated = call(srv, "/v1/evals/definitions/helpdesk-v1", "PUT",
                   {"base_revision": 1, "definition": changed})[1]["definition"]
    assert updated["revision"] == 2 and updated["current_approved"] is False
    assert updated["approved_revision"] == 1

    draft(srv, manager, dataset_id)
    done = run(srv, evals, definition="helpdesk-v1")  # the latest approved: revision 1
    assert done["status"] == "completed" and done["definition"]["revision"] == 1
    assert set(done["rows"][0]["text_checks"]) == {"No credential request", "Says thank you"}
    old = call(srv, "/v1/evals/definitions/helpdesk-v1/revisions/1")[1]["definition"]
    assert len(old["definition"]["text_checks"]) == 2 and old["shown_approved"]

    assert call(srv, "/v1/evals/definitions/helpdesk-v1", "DELETE")[0] == 200
    assert call(srv, "/v1/evals/runs", "POST", {"definition": "helpdesk-v1"})[1][
        "error"] == "EVAL_DELETED"
    assert create(srv, "default")[1]["error"] == "EVAL_INVALID_NAME"
    actions = {(r["action"], r["outcome"]) for r in ws.conn.execute(
        "SELECT action, outcome FROM audit WHERE action LIKE 'eval_%'")}
    assert {("eval_definition_create", "created"), ("eval_definition_approve", "approved"),
            ("eval_definition_update", "updated"), ("eval_definition_delete", "deleted"),
            ("eval_run", "started"), ("eval_run", "completed")} <= actions


def test_writes_and_runs_need_the_evals_scope(home, tmp_path, real_dataset):  # noqa: F811
    srv, _, _ = serve(home, tmp_path, scopes=("read",))
    try:
        assert call(srv, "/v1/evals/definitions")[0] == 200
        assert call(srv, "/v1/evals/options")[1]["evals_scope"] is False
        assert create(srv, "nope")[0] == 405
        assert call(srv, "/v1/evals/runs", "POST", {"definition": "default"})[0] == 405
    finally:
        srv.shutdown()
        srv.server_close()


# ---- runs: real drafts are never judged ------------------------------------------------------
def test_real_drafts_get_deterministic_checks_but_never_reach_the_judge(evals_server):
    srv, manager, evals, dataset_id = evals_server
    create(srv, "real-checks")
    call(srv, "/v1/evals/definitions/real-checks/revisions/1/approve", "POST")
    draft(srv, manager, dataset_id)
    done = run(srv, evals, definition="real-checks", dataset_id=dataset_id)
    assert done["summary"]["production_jobs"] == 2 and done["summary"]["judged_jobs"] == 0
    for row in done["rows"]:
        assert row["mode"] == "production"
        assert row["judge"] == {"skipped": "REAL_DATA_NOT_JUDGED"}
        assert row["text_checks"] == {"No credential request": True, "Says thank you": True}
        assert row["labels"]["skipped"] == "NO_LABELS"  # no --labels on this server
    assert all(not j.prompts for j in RecordingJudge.instances)
    assert done["summary"]["text_check_pass_rate"] == {"No credential request": 1.0,
                                                       "Says thank you": 1.0}
    listed = call(srv, "/v1/evals/runs")[1]["runs"]
    assert listed[0]["run_id"] == done["run_id"] and "rows" not in listed[0]


def test_synthetic_drafts_are_judged_and_answers_are_advisory(home, tmp_path, ws):
    dataset_id = approved_dataset(ws)["dataset_id"]
    RecordingJudge.instances.clear()
    srv, manager, evals = serve(home, tmp_path)
    try:
        create(srv, "synthetic-judge", definition(rubric={"enabled": True}))
        call(srv, "/v1/evals/definitions/synthetic-judge/revisions/1/approve", "POST")
        draft(srv, manager, dataset_id)
        done = run(srv, evals, definition="synthetic-judge", dataset_id=dataset_id)
    finally:
        srv.shutdown()
        srv.server_close()
    assert done["summary"]["synthetic_jobs"] >= 1
    row = done["rows"][0]
    assert row["mode"] == "synthetic"
    assert row["judge"]["answers"][0]["name"] == "Answers the question"
    assert row["judge"]["answers"][0]["answer"] == "yes"
    assert row["rubric"] == {"skipped": "NO_RUBRIC_CASE"}  # a declared, unconverted import
    prompt = RecordingJudge.instances[-1].prompts[0]
    assert "DRAFT REPLY" in prompt and "Does the reply address" in prompt
    assert "Advisory" in done["note"]
