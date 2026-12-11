# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The triage_reply baseline program: prompt file bound into the program digest, strict JSON
contract, point-in-time prompt without labels, drafting/CLI wiring with stored labels, replay
label accuracy and the raw-ticket runner. Offline only (fake triage LM)."""

from __future__ import annotations

import importlib.util
import json

import pytest
from conftest import (
    DEMO,
    FUTURE,
    FUTURE_BODY,
    LAB,
    TARGET,
    THREAD_ROOT,
    import_csv,
    rows_with_future_reply,
)

from replyops import drafting, helpdesk, pii, replay, sidecar, triage_reply
from replyops.context import build_context
from replyops.errors import ReplyOpsError
from replyops.mapping import FieldMapping
from replyops.service import import_file

VALID = {"priority": "high", "tags": ["Technical Support"], "subject": "Re: Crash",
         "body": "Hello,\n\nThanks."}
needs_presidio = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")


def code_of(fn, *args, **kwargs) -> str:
    with pytest.raises(ReplyOpsError) as err:
        fn(*args, **kwargs)
    return err.value.code


def real_import(ws):
    _, receipt = import_csv(ws, rows_with_future_reply())
    return receipt["dataset_id"]


def triage_draft(ws, store, dataset, lm=None, **kwargs):
    return drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                dataset_id=dataset, thread_id=THREAD_ROOT, message_id=TARGET,
                                lm=lm, program="triage_reply", **kwargs)


# ---- prompt file and program digest ------------------------------------------------------
def test_prompt_file_digest_is_bound_into_program_digest(tmp_path, monkeypatch):
    from test_prompts import copy_prompts

    skill = copy_prompts(tmp_path, monkeypatch) / "replyops-triage-reply" / "SKILL.md"
    shipped = skill.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert shipped.startswith("---\nname: replyops-triage-reply\n")
    base_prompt, base_program = triage_reply.prompt_digest(), triage_reply.program_digest()
    skill.write_bytes(shipped.replace("\n", "\r\n").encode("utf-8"))
    assert triage_reply.program_digest() == base_program  # line endings do not matter
    skill.write_bytes(shipped.replace("one JSON object", "a JSON object").encode("utf-8"))
    assert triage_reply.prompt_digest() != base_prompt
    assert triage_reply.program_digest() != base_program
    skill.unlink()
    assert code_of(triage_reply.program_digest) == "PROGRAM_PROMPT_MISSING"


def test_prompt_template_is_the_skill_body_and_names_the_contract():
    template = triage_reply.prompt_template()
    assert not template.startswith("---") and "name: replyops-triage-reply" not in template
    assert template.startswith("# Triage and Reply to a Support Email")
    for placeholder in ("{{PRIORITIES}}", "{{TAGS}}", "{{EMAIL}}"):
        assert template.count(placeholder) == 1
    assert triage_reply.TAGS == tuple(helpdesk.QUEUES) and len(triage_reply.TAGS) == 10
    assert triage_reply.PRIORITIES == ("low", "medium", "high")


def test_a_template_without_its_placeholders_is_refused(tmp_path, monkeypatch):
    from test_prompts import copy_prompts

    skill = copy_prompts(tmp_path, monkeypatch) / "replyops-triage-reply" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("{{EMAIL}}", "the thread"),
                     encoding="utf-8")
    assert code_of(triage_reply.prompt_template) == "PROMPT_CONFIG_INVALID"


# ---- strict JSON contract ----------------------------------------------------------------
def test_strict_json_accepts_the_exact_contract():
    assert triage_reply.parse_output(json.dumps(VALID)) == VALID
    assert triage_reply.parse_output("\n " + json.dumps(VALID) + "\n")["tags"] == VALID["tags"]
    for tag in triage_reply.TAGS:
        assert triage_reply.parse_output(json.dumps({**VALID, "tags": [tag]}))["tags"] == [tag]
    several = ["IT Support", "Technical Support", "Customer Service"]
    assert triage_reply.parse_output(json.dumps({**VALID, "tags": several}))["tags"] == several


@pytest.mark.parametrize("raw", [
    "```json\n" + json.dumps(VALID) + "\n```",                       # code fence
    "```\n" + json.dumps(VALID) + "\n```",
    json.dumps({**VALID, "tag": "IT Support"}),                      # extra key
    json.dumps({**VALID, "greeting": "Hello"}),
    json.dumps({k: v for k, v in VALID.items() if k != "tags"}),     # missing key
    json.dumps({k: v for k, v in VALID.items() if k != "subject"}),
    json.dumps({k: v for k, v in VALID.items() if k != "body"}),
    json.dumps({**VALID, "priority": "urgent"}),                     # wrong enum
    json.dumps({**VALID, "priority": "High"}),
    json.dumps({**VALID, "tags": ["technical_support"]}),
    json.dumps({**VALID, "tags": ["Billing"]}),
    json.dumps({**VALID, "tags": "Technical Support"}),             # not a list
    json.dumps({**VALID, "tags": []}),                               # no tag
    json.dumps({**VALID, "tags": ["IT Support", "IT Support"]}),     # duplicate tag
    json.dumps({**VALID, "subject": ""}),                            # empty subject
    json.dumps({**VALID, "subject": "Re: a\nb"}),                    # two lines
    json.dumps({**VALID, "body": ""}),                               # empty body
    json.dumps({**VALID, "body": "   \n"}),
    json.dumps({**VALID, "body": 42}),
    "Here is the JSON: " + json.dumps(VALID),                        # prose around JSON
    json.dumps(VALID) + "\nLet me know if you need anything else.",  # trailing text
    json.dumps(VALID) + json.dumps(VALID),
    '{"priority": "high", "priority": "low", "tags": ["IT Support"], "subject": "s", '
    '"body": "x"}',  # duplicate key
    json.dumps([VALID]),
    "",
    "null",
])
def test_strict_json_refuses_every_violation(raw):
    assert code_of(triage_reply.parse_output, raw) == "INVALID_PROGRAM_OUTPUT"


def test_plan_write_reply_tags_are_free_one_line_strings():
    from replyops import reply_contract

    ok = {**VALID, "tags": ["delivery", "order status", "B2B/EU", "a", "b", "c"]}
    assert reply_contract.parse_reply(json.dumps(ok))["tags"] == ok["tags"]
    for tags in (["line\nbreak"], [""], ["  "], ["a", "a"], [1]):
        assert code_of(reply_contract.parse_reply,
                       json.dumps({**VALID, "tags": tags})) == "INVALID_PROGRAM_OUTPUT"


def test_fake_lm_is_deterministic_valid_json():
    prompt = "x (target: reply to this message)\nSubject: Invoice charged twice\n\nURGENT"
    first, second = triage_reply.fake_triage_text(prompt), triage_reply.fake_triage_text(prompt)
    assert first == second
    parsed = triage_reply.parse_output(first)
    assert parsed["priority"] == "high" and parsed["tags"][0] == "Billing and Payments"
    assert parsed["subject"] == "Re: Invoice charged twice"


# ---- prompt content: point in time, instructions in the user message, no labels ----------
def test_prompt_is_one_user_message_point_in_time_without_labels(ws, store):
    dataset = real_import(ws)
    lm = triage_reply.FakeTriageLM()
    triage_draft(ws, store, dataset, lm)
    (prompt,) = lm.prompts
    assert isinstance(prompt, str)  # a string prompt: one user message, no system message
    assert lm.options == [{"cache": False}]
    snapshot = drafting.resolve_draft_source(ws, DEMO, dataset).snapshot
    context = build_context(snapshot, THREAD_ROOT, TARGET)
    assert prompt == triage_reply.build_prompt(context)
    assert prompt.startswith("# Triage and Reply to a Support Email\n\nYou are a customer "
                             "support agent.")
    assert "Any update?" in prompt and "Delivery window" in prompt  # target and thread
    assert FUTURE_BODY not in prompt and FUTURE not in prompt  # nothing after the cutoff
    for hidden in ("ticket_type", "technical_support", "queue:", "labels", "reference"):
        assert hidden not in prompt


# ---- drafting ----------------------------------------------------------------------------
def test_triage_draft_records_program_and_labels(ws, store):
    dataset = real_import(ws)
    drafted = triage_draft(ws, store, dataset)
    assert drafted["status"] == "awaiting_review" and drafted["mode"] == "production"
    writer = drafted["draft"]["writer"]
    assert writer["program"] == "replyops.triage_reply" and writer["program_version"] == "2.0.0"
    assert writer["program_digest"] == triage_reply.program_digest()
    assert writer["prompt_digest"] == triage_reply.prompt_digest()
    assert writer["lm"] == "fake" and writer["network"] is False
    assert writer["priority"] in triage_reply.PRIORITIES and "tag" not in writer
    assert writer["tags"] and set(writer["tags"]) <= set(triage_reply.TAGS)
    stored = store.latest_draft(drafted["job_id"])
    assert stored["blocked_actions"] == ["send_email"]
    assert [e["message_id"] for e in stored["evidence"]] == [TARGET]
    assert stored["writer"]["subject"] == "Re: Delivery window"
    assert "fake LM output" in " ".join(stored["uncertainties"])
    # revise keeps the labels visible; history shows them per revision
    revised = drafting.revise_draft(ws, store, principal="alice", account_id=DEMO,
                                    job_id=drafted["job_id"],
                                    expected_hash=drafted["draft"]["artifact_hash"],
                                    body="Edited reply.")
    assert revised["draft"]["writer"]["tags"] == writer["tags"]
    history = drafting.draft_history(ws, store, principal="alice", account_id=DEMO,
                                     job_id=drafted["job_id"])
    assert [(r["priority"], r["tags"]) for r in history["revisions"]] == [
        (writer["priority"], writer["tags"])] * 2


def test_sidecar_job_detail_shows_the_labels(ws, store, home, tmp_path):
    dataset = real_import(ws)
    drafted = triage_draft(ws, store, dataset)
    config = sidecar.SidecarConfig(profile="ro-demo", home=home.resolve(),
                                   token_file=tmp_path / "t", principal="alice",
                                   state_db=tmp_path / "state.db")
    with sidecar._DataScope(config) as data:
        detail = data.job_detail(drafted["job_id"])
        listed = {j["job_id"]: j for j in data.jobs()}
    writer = drafted["draft"]["writer"]
    labels = {"priority": writer["priority"], "tag": ", ".join(writer["tags"]),
              "tags": writer["tags"]}
    assert detail["triage"] == labels and listed[drafted["job_id"]]["triage"] == labels
    assert listed[drafted["job_id"]]["lm"] == "fake"


def test_triage_evaluation_scores_each_model_separately(ws, store, home, tmp_path):
    dataset = real_import(ws)
    triage_draft(ws, store, dataset)
    other = triage_reply.FakeTriageLM()
    other.lm_id = "litellm/other-model"  # a second model creates its own job for the ticket
    triage_draft(ws, store, dataset, other)
    config = sidecar.SidecarConfig(profile="ro-demo", home=home.resolve(),
                                   token_file=tmp_path / "t", principal="alice",
                                   state_db=tmp_path / "state.db")
    with sidecar._DataScope(config) as data:
        result = data.triage_evaluation()
    assert result["total_triage_jobs"] == 2
    assert [(m["lm"], m["jobs"]) for m in result["by_model"]] == [
        ("fake", 1), ("litellm/other-model", 1)]
    assert {r["lm"] for r in result["rows"]} == {"fake", "litellm/other-model"}


def test_invalid_output_saves_no_draft(ws, store):
    dataset = real_import(ws)
    fenced = "```json\n" + json.dumps(VALID) + "\n```"
    lm = triage_reply.FakeTriageLM(reply=fenced)
    assert code_of(triage_draft, ws, store, dataset, lm) == "INVALID_PROGRAM_OUTPUT"
    job = store.conn.execute("SELECT * FROM jobs").fetchone()
    assert job["status"] == "failed" and store.latest_draft(job["job_id"]) is None


def test_lm_call_failure_is_content_free(ws, store):
    dataset = real_import(ws)

    def boom(prompt):
        raise RuntimeError("secret prompt text")

    with pytest.raises(ReplyOpsError) as err:
        triage_draft(ws, store, dataset, triage_reply.FakeTriageLM(boom))
    assert err.value.code == "LM_CALL_FAILED" and "secret" not in json.dumps(err.value.as_dict())


def test_default_program_is_unchanged(ws, store):
    dataset = real_import(ws)
    default = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=dataset, thread_id=THREAD_ROOT, message_id=TARGET)
    writer = default["draft"]["writer"]
    # plan_write returns the same reply contract (priority, tags) but no helpdesk queue tag
    assert writer["program"] == "replyops.plan_write" and writer["program_version"] == "3.0.0"
    assert writer["priority"] in triage_reply.PRIORITIES and writer["tags"]
    assert "plan" in store.latest_draft(default["job_id"])["writer"]
    triage = triage_draft(ws, store, dataset)
    assert triage["job_id"] != default["job_id"]  # separate jobs per program
    assert code_of(drafting.draft_reply, ws, store, principal="alice", account_id=DEMO,
                   dataset_id=dataset, thread_id=THREAD_ROOT,
                   program="other") == "PROGRAM_NOT_CONFIGURED"


def test_cli_draft_with_program(home, config, tmp_path, monkeypatch, capsys, ws):
    from replyops.cli import main

    dataset = real_import(ws)
    db = tmp_path / "ledger.db"
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")

    def run(*argv):
        code = main(["--profile", "ro-demo", "--home", str(home), "--state-db", str(db),
                     *argv])
        return code, json.loads(capsys.readouterr().out)

    code, out = run("draft", dataset, "--thread", THREAD_ROOT, "--program", "triage_reply")
    assert code == 0 and out["draft"]["writer"]["program"] == "replyops.triage_reply"
    assert set(out["draft"]["writer"]["tags"]) <= set(triage_reply.TAGS)
    code, shown = run("show", out["job_id"])
    assert code == 0 and shown["draft"]["writer"]["priority"] in triage_reply.PRIORITIES
    code, default = run("draft", dataset, "--thread", THREAD_ROOT)
    assert code == 0 and default["draft"]["writer"]["program"] == "replyops.plan_write"
    with pytest.raises(SystemExit):
        main(["--profile", "ro-demo", "draft", dataset, "--thread", THREAD_ROOT,
              "--program", "bogus"])


# ---- replay on converted helpdesk cases --------------------------------------------------
@pytest.fixture(scope="module")
def adapter():
    spec = importlib.util.spec_from_file_location(
        "prepare_hf_tickets", LAB / "scripts" / "prepare_hf_tickets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepared_import(ws, adapter):
    from test_helpdesk import prepared

    result = prepared(adapter)
    receipt = import_file(ws, principal="alice", account_id=DEMO, data=result["csv"],
                          mapping=FieldMapping.from_dict(result["mapping"]))
    return receipt["dataset_id"], result["labels"]


@needs_presidio
def test_replay_reports_label_accuracy_and_rubric(ws, adapter):
    from replyops import conversion

    dataset, labels = prepared_import(ws, adapter)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset,
                            domain="helpdesk", generator_lm="fake")
    converted = conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                   scope="development", labels=labels)
    approved = conversion.approve_conversion(
        ws, principal="bob", account_id=DEMO, conversion_id=converted["conversion_id"],
        confirm_digest=converted["records_digest"], accept_incomplete=True)
    target = approved["dataset_id"]
    lms = []

    def factory():
        lms.append(triage_reply.FakeTriageLM())
        return lms[-1]

    report = replay.replay(ws, principal="bob", account_id=DEMO, dataset_id=target,
                           program="triage_reply", lm_factory=factory)
    assert report["ok"] and report["leakage_free"]
    assert report["program"]["id"] == "replyops.triage_reply"
    assert report["program"]["digest"] == triage_reply.program_digest()
    cases = report["cases"]
    for case in cases:
        m = case["metrics"]
        assert m["gold_priority"] in triage_reply.PRIORITIES and m["gold_tag"] in triage_reply.TAGS
        assert m["priority_correct"] == (m["predicted_priority"] == m["gold_priority"])
        assert m["tag_correct"] == (m["gold_tag"] in m["predicted_tags"])
        assert 0 <= m["rubric"]["score"] <= 1 and m["invalid_output"] is None
    metrics = report["metrics"]
    assert metrics["labeled_cases"] == len(cases) and metrics["invalid_outputs"] == 0
    assert metrics["tag_accuracy"] == round(
        sum(c["metrics"]["tag_correct"] for c in cases) / len(cases), 4)
    assert metrics["priority_accuracy"] is not None and metrics["mean_rubric_score"] > 0
    # The prompts are the drafting prompt only: no spec, label or reference text.
    for lm in lms:
        (prompt,) = lm.prompts
        for hidden in ("ticket_type", "spec_digest", "expected_behaviors", "rubric"):
            assert hidden not in prompt
    # A scripted-bad LM is recorded per case, scored 0, never a crash or partial draft.
    bad = replay.replay(ws, principal="bob", account_id=DEMO, dataset_id=target,
                        program="triage_reply",
                        lm_factory=lambda: triage_reply.FakeTriageLM(reply="not json"))
    assert bad["metrics"]["invalid_outputs"] == len(cases)
    assert bad["metrics"]["tag_accuracy"] == 0 and bad["metrics"]["mean_rubric_score"] == 0
    assert all(c["metrics"]["invalid_output"] == "INVALID_PROGRAM_OUTPUT" for c in bad["cases"])

    class Networked(triage_reply.FakeTriageLM):
        network = True

    assert code_of(replay.replay, ws, principal="bob", account_id=DEMO, dataset_id=target,
                   program="triage_reply", lm_factory=Networked) == "NETWORK_LM_REFUSED"
    plain = replay.replay(ws, principal="bob", account_id=DEMO, dataset_id=target)
    assert plain["program"]["id"] == "replyops.plan_write"
    assert "tag_accuracy" not in plain["metrics"]


# ---- raw-ticket runner -------------------------------------------------------------------
@pytest.fixture(scope="module")
def runner():
    spec = importlib.util.spec_from_file_location(
        "triage_tickets", LAB / "scripts" / "triage_tickets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_triage_runner_compares_labels_after_drafting(ws, store, adapter, runner, tmp_path):
    dataset, labels = prepared_import(ws, adapter)
    lm = triage_reply.FakeTriageLM()
    report = runner.triage_tickets(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=dataset, labels_raw=labels, limit=4, lm=lm)
    assert report["mode"] == "production" and report["network"] is False
    assert report["counts"]["tickets"] == 4 == report["counts"]["drafted"] == len(lm.prompts)
    gold = {k: v for k, v in labels["labels"].items()}
    for row in report["rows"]:
        label = gold[row["target_message_id"]]
        assert row["gold_priority"] == label["priority"]
        assert row["gold_tag"] == triage_reply.TAG_FOR_QUEUE[label["queue"]]
        assert row["tag_correct"] == (row["gold_tag"] in row["predicted_tag"].split(", "))
    assert report["metrics"]["tag_accuracy"] == round(
        sum(r["tag_correct"] for r in report["rows"]) / 4, 4)
    for prompt in lm.prompts:  # the drafting prompt only: no label enum or labels file text
        assert "ticket_type" not in prompt and "replyops.helpdesk_labels" not in prompt
        assert not any(q in prompt for q in helpdesk.QUEUES.values())
    json_path, csv_path = runner.write_report(report, tmp_path / "out" / "triage-report")
    dumped = json_path.read_text(encoding="utf-8") + csv_path.read_text(encoding="utf-8")
    assert "Thank you for your message" not in dumped  # no draft or ticket text
    assert csv_path.read_text(encoding="utf-8").splitlines()[0].startswith("n,target_message_id")
    again = runner.triage_tickets(ws, store, principal="alice", account_id=DEMO,
                                  dataset_id=dataset, labels_raw=labels, limit=4, lm=lm)
    assert len(lm.prompts) == 4 and again["rows"] == report["rows"]  # reused, no new calls
    assert code_of(runner.triage_tickets, ws, store, principal="alice", account_id=DEMO,
                   dataset_id=dataset, labels_raw={"schema": "x"}, limit=4,
                   lm=lm) == "LABELS_INVALID"


def test_triage_runner_cli_offline(home, config, tmp_path, monkeypatch, capsys, ws, adapter,
                                   runner):
    dataset, labels = prepared_import(ws, adapter)
    labels_file = tmp_path / "labels.json"
    labels_file.write_text(json.dumps(labels), encoding="utf-8")
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    out = tmp_path / "report" / "triage"
    code = runner.main(["--profile", "ro-demo", "--home", str(home), "--state-db",
                        str(tmp_path / "ledger.db"), "--dataset", dataset, "--labels",
                        str(labels_file), "--limit", "3", "--program", "triage_reply",
                        "--lm", "fake", "--out", str(out)])
    summary = json.loads(capsys.readouterr().out)
    assert code == 0 and summary["counts"]["drafted"] == 3 and summary["network"] is False
    report = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert report["program"]["digest"] == triage_reply.program_digest()
    assert len(report["rows"]) == 3
