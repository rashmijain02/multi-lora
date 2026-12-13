# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
# ReplyOps addition to PersonaDesk (MIT, see workshops/090-prompt-evolution-lab/LICENSE).
"""Defense in depth: legacy PersonaDesk paths refuse ReplyOps snapshot jobs."""

from __future__ import annotations

import json

import pytest
from conftest import FAKE_HERMES, call, runtime

from hermes_plugin.commands import main
from hermes_plugin.store import open_store
from hermes_plugin.tasks import job_binding, locks_dir

CLIENT = "noah-williams-assistant"


def snapshot_job(store, client_id=CLIENT, profile="pd-noah", status="failed"):
    job, _ = store.create_job(source_key="replyops:x", principal="op", client_id=client_id,
                              profile=profile, task="draft_reply", release_id=None,
                              source_type="replyops_snapshot", source_ref="snap-1#th-1",
                              source_digest="d" * 64)
    store.transition(job["job_id"], "running")
    if status == "failed":
        store.transition(job["job_id"], "failed", error="x")
    return store.get_job(job["job_id"])


def test_retry_refuses_a_snapshot_job_without_requeueing_it(root, db, capsys):
    store = open_store(db)
    job = snapshot_job(store)
    code = main(["--profile", "pd-noah", "--hermes-bin", FAKE_HERMES, "--state-db", str(db),
                 "retry", job["job_id"]])
    out = json.loads(capsys.readouterr().out)
    assert code == 2 and out["ok"] is False
    assert store.get_job(job["job_id"])["status"] == "failed"  # never moved to queued
    store.conn.close()


def test_record_review_refuses_snapshot_jobs(db):
    store = open_store(db)
    job = snapshot_job(store, status="running")
    draft = store.save_draft(job_id=job["job_id"], client_id=CLIENT, body="b", evidence=[],
                             uncertainties=[], blocked_actions=[], writer={})
    store.transition(job["job_id"], "awaiting_review")
    with pytest.raises(PermissionError):
        store.record_review(job_id=job["job_id"], reviewer="op",
                            presented_hash=draft["artifact_hash"], decision="approve",
                            edited_text=None, reason=None, learning_consent=False)
    assert store.get_job(job["job_id"])["status"] == "awaiting_review"
    assert store.job_reviews(job["job_id"]) == []
    store.conn.close()


def test_draft_tool_refuses_a_bound_snapshot_job(root, db, tmp_path):
    rt = runtime(root, db, "pd-priya")
    job_store = open_store(tmp_path / "job-owner.db")
    job = snapshot_job(job_store, client_id="priya-raman-support", profile="pd-priya",
                       status="running")
    locks = locks_dir(root)
    locks.mkdir(parents=True, exist_ok=True)
    with job_binding(locks, job["job_id"], "secret-token", job_store.path):
        out = call(rt, "pd_draft_reply", fixture_id="priya-001", job_token="secret-token")
    assert out["ok"] is False and out["error"] == "permission_denied"
    assert job_store.latest_draft(job["job_id"]) is None
    job_store.conn.close()
