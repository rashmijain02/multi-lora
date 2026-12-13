# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Opt-in registration through PersonaDesk's real ``register(ctx)`` entry point.

This uses a fake plugin context (like PersonaDesk's ``test_lifecycle.py``); it is contract
evidence, not proof of real Hermes discovery (see docs/090-prompt-evolution-lab/evidence).
"""

from __future__ import annotations

import argparse
import json

import pytest
from conftest import DEMO, approved_dataset, import_csv
from hermes_plugin import register
from hermes_plugin.tools import SCHEMAS as LEGACY_SCHEMAS

from replyops import drafter


class FakeCtx:
    def __init__(self, settings, profile="ro-demo"):
        self.settings, self.profile_name = settings, profile
        self.tools, self.hooks, self.commands = {}, [], {}

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def register_tool(self, *, name, toolset, schema, handler):
        self.tools[name] = (toolset, schema, handler)

    def register_hook(self, name, fn):
        self.hooks.append((name, fn))

    def register_cli_command(self, *, name, help, setup_fn, handler_fn):
        self.commands[name] = (setup_fn, handler_fn)

    def call(self, tool, **args):
        return json.loads(self.tools[tool][2](args))

    def pre_tool_call(self, tool_name):
        return [fn(tool_name=tool_name, args={}, task_id="t") for _, fn in self.hooks]


@pytest.fixture
def enabled(home, config, store):
    return FakeCtx({"writer_backend": "template", "replyops": True})


def test_replyops_is_not_registered_by_default(home, config, store):
    ctx = FakeCtx({"writer_backend": "template"}, profile="pd-priya")
    register(ctx)
    assert set(ctx.tools) == set(LEGACY_SCHEMAS)
    assert set(ctx.commands) == {"personadesk"} and len(ctx.hooks) == 1


def test_opt_in_adds_readonly_tools_guard_and_operator_cli(enabled):
    register(enabled)
    added = {n: t for n, t in enabled.tools.items() if n not in LEGACY_SCHEMAS}
    assert set(added) == {"pd_ro_dataset_status", "pd_ro_job_status"}
    assert {t[0] for t in added.values()} == {"replyops"}
    assert set(enabled.commands) == {"personadesk", "replyops"}
    assert [name for name, _ in enabled.hooks] == ["pre_tool_call", "pre_tool_call"]
    for _, schema, _ in added.values():  # no account, path, URL or class argument
        assert set(schema["parameters"]["properties"]) <= {"dataset_id", "job_id"}


def test_tools_return_metadata_only_receipts(enabled, ws, store):
    register(enabled)
    approved = approved_dataset(ws)
    job = drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"],
                               thread_id="<m1@mailbox.replyops.test>")
    status = enabled.call("pd_ro_dataset_status", dataset_id=approved["dataset_id"])
    assert status["ok"] and status["dataset"]["stage"] == "approved"
    job_status = enabled.call("pd_ro_job_status", job_id=job["job_id"])
    assert job_status["ok"] and job_status["job"]["draft"]["artifact_hash"]
    rendered = json.dumps([status, job_status])
    for private in ("Hello Dana", "Delivery window", "warehouse", "dana.lee", "body"):
        assert private not in rendered


def test_quarantined_dataset_status_shows_codes_only(enabled, ws):
    register(enabled)
    _, receipt = import_csv(ws)
    status = enabled.call("pd_ro_dataset_status", dataset_id=receipt["dataset_id"])
    assert status["dataset"]["blocking_codes"] == ["REAL_INPUT_QUARANTINED"]


def test_foreign_and_unbound_profiles_are_denied(enabled, ws):
    register(enabled)
    _, receipt = import_csv(ws)
    enabled.profile_name = "ro-other"  # another ReplyOps account
    denied = enabled.call("pd_ro_dataset_status", dataset_id=receipt["dataset_id"])
    assert denied == {"ok": False, "error": "UNKNOWN_HANDLE",
                      "message": "No such dataset for this account."}
    enabled.profile_name = "pd-priya"  # a legacy persona profile
    assert enabled.call("pd_ro_dataset_status",
                        dataset_id=receipt["dataset_id"])["error"] == "PERMISSION_DENIED"
    enabled.profile_name = None
    assert enabled.call("pd_ro_job_status", job_id="job-x")["error"] == "PERMISSION_DENIED"


def test_invalid_arguments_are_typed_errors_without_echo(enabled):
    register(enabled)
    bad = enabled.call("pd_ro_dataset_status", dataset_id="../../private/secret")
    assert bad["error"] == "INVALID_REQUEST" and "secret" not in json.dumps(bad)
    extra = enabled.call("pd_ro_dataset_status", dataset_id="imp-1", path="x")
    assert extra["error"] == "INVALID_REQUEST"


def test_guards_restrict_both_profile_families(enabled):
    register(enabled)
    legacy_guard, replyops_guard = (fn for _, fn in enabled.hooks)
    enabled.profile_name = "ro-demo"
    for tool in ("terminal", "write_file", "pd_read_fixture", "pd_draft_reply", "mail_get"):
        assert replyops_guard(tool_name=tool, args={})["action"] == "block"
    assert replyops_guard(tool_name="pd_ro_dataset_status", args={}) is None
    assert legacy_guard(tool_name="terminal", args={}) is None  # unbound for PersonaDesk
    enabled.profile_name = "pd-priya"
    assert replyops_guard(tool_name="pd_ro_dataset_status", args={}) is None  # not its call
    assert legacy_guard(tool_name="pd_ro_dataset_status", args={})["action"] == "block"


def test_account_reusing_a_persona_profile_is_refused(home, config, store):
    accounts = json.loads((config / "accounts.json").read_text(encoding="utf-8"))
    accounts["accounts"]["ro-demo-owner"]["hermes_profile"] = "pd-priya"
    (config / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    with pytest.raises(ValueError, match="reuses a PersonaDesk"):
        register(FakeCtx({"writer_backend": "template", "replyops": True}))


def test_operator_cli_runs_through_the_registered_command(enabled, tmp_path, monkeypatch,
                                                          capsys):
    from conftest import CSV_MAPPING, csv_bytes, thread_rows

    register(enabled)
    setup_fn, handler_fn = enabled.commands["replyops"]
    parser = argparse.ArgumentParser(prog="hermes replyops")
    setup_fn(parser)
    export = tmp_path / "export.csv"
    export.write_bytes(csv_bytes(thread_rows()))
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(CSV_MAPPING), encoding="utf-8")
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    assert handler_fn(parser.parse_args(["import", str(export), "--mapping", str(mapping)])) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["stage"] == "quarantined"
    # Two modes (owner decision 2026-12-05): a real import may be drafted in production
    # mode, but a learning path (replay) still refuses it.
    assert handler_fn(parser.parse_args(["replay", receipt["dataset_id"]])) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "REAL_INPUT_QUARANTINED"
    assert handler_fn(parser.parse_args(["fake-draft", receipt["dataset_id"], "--thread",
                                         "<m1@mailbox.replyops.test>"])) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "production"
    monkeypatch.setattr("replyops.identity._provider", lambda: "mallory")
    assert handler_fn(parser.parse_args(["list"])) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "PERMISSION_DENIED"


def test_phase2_adds_no_model_tools_and_guards_operator_actions(enabled):
    register(enabled)
    added = {n for n in enabled.tools if n not in LEGACY_SCHEMAS}
    assert added == {"pd_ro_dataset_status", "pd_ro_job_status"}  # unchanged in Phase 2
    _, replyops_guard = (fn for _, fn in enabled.hooks)
    for tool in ("draft", "revise", "review", "correct", "purge", "pd_ro_draft",
                 "pd_ro_revise", "pd_ro_correct", "pd_ro_purge", "replyops"):
        assert replyops_guard(tool_name=tool, args={})["action"] == "block"


def test_job_receipts_stay_metadata_only_through_phase2(enabled, ws, store):
    from conftest import rows_with_future_reply

    from replyops import corrections, drafting
    from replyops.records import sha256_bytes

    register(enabled)
    approved = approved_dataset(ws, rows_with_future_reply())
    job = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"],
                               thread_id="<m1@mailbox.replyops.test>")
    r1 = job["draft"]["artifact_hash"]
    revised = drafting.revise_draft(ws, store, principal="alice", account_id=DEMO,
                                    job_id=job["job_id"], expected_hash=r1,
                                    body="REVISED-BODY-MARKER", reason="EDIT-REASON-MARKER")
    corrections.submit_correction(ws, store, principal="alice", account_id=DEMO,
                                  job_id=job["job_id"], draft_hash=r1,
                                  data=b"REAL-CORRECTION-MARKER", reason_code="tone")
    data = b"SYNTHETIC-CORRECTION-MARKER for the fictional courier."
    corrections.submit_correction(ws, store, principal="alice", account_id=DEMO,
                                  job_id=job["job_id"], draft_hash=r1, data=data,
                                  reason_code="tone", declare="synthetic",
                                  confirm_digest=sha256_bytes(data),
                                  provenance={"license": "MIT", "derivation": "original_fixture",
                                              "author": "t", "generator": "hand-written",
                                              "created": "2026-12-05"})
    status = enabled.call("pd_ro_job_status", job_id=job["job_id"])
    assert status["ok"] and status["job"]["draft"]["revision"] == 2
    assert status["job"]["draft"]["artifact_hash"] == revised["draft"]["artifact_hash"]
    assert status["job"]["approval_valid"] is False
    writer = status["job"]["draft"]["writer"]
    # an operator edit keeps only the model draft's reply labels (priority, tags), no content
    assert writer["backend"] == "operator-edit" and set(writer) <= {
        "backend", "network", "priority", "tags"}
    rendered = json.dumps(status)
    for private in ("REVISED-BODY-MARKER", "EDIT-REASON-MARKER", "CORRECTION-MARKER",
                    "Acknowledge and answer", "Delivery window", "Any update", "body",
                    "plan", "author", "alice"):
        assert private not in rendered


def test_converted_dataset_status_is_metadata_only(enabled, ws):
    """Phase 3 adds no tool; the existing status tool reports conversion counts only."""
    from replyops import pii

    if pii.unavailable_reason() is not None:
        pytest.skip(f"Presidio unavailable: {pii.unavailable_reason()}")
    from phase3_fixtures import THREADS, approve, real_import, split_and_convert

    register(enabled)
    approved = approve(ws, split_and_convert(ws, real_import(ws)))
    status = enabled.call("pd_ro_dataset_status", dataset_id=approved["dataset_id"])
    assert status["dataset"]["conversion"]["case_count"] == 5
    rendered = json.dumps(status)
    assert "body" not in rendered and "example.test" not in rendered
    for sender, subject, body, *_ in THREADS:
        assert sender not in rendered and subject not in rendered and body not in rendered
