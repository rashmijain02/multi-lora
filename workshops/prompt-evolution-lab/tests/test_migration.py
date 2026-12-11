# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""PersonaDesk store migration: legacy fixture jobs keep working; snapshot jobs are explicit."""

from __future__ import annotations

import sqlite3

import pytest
from hermes_plugin import migrations
from hermes_plugin.store import SCHEMA as LEGACY_SCHEMA
from hermes_plugin.store import Store, open_store

CLIENT = "priya-raman-support"


def legacy_db(path):
    """A version-0 database exactly as the pre-migration store wrote it, with history."""
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    conn.execute(
        "INSERT INTO jobs (job_id, source_key, principal, client_id, profile, fixture_id, task,"
        " release_id, status, attempts, created_at, updated_at) VALUES"
        " ('job-legacy', 'manual:p:priya-001:v1:draft_reply', 'op', ?, 'pd-priya', 'priya-001',"
        " 'draft_reply', NULL, 'awaiting_review', 1, '2026-11-01T00:00:00+00:00',"
        " '2026-11-01T00:00:00+00:00')", (CLIENT,))
    conn.execute(
        "INSERT INTO drafts (draft_id, job_id, revision, client_id, body, evidence,"
        " uncertainties, blocked_actions, writer, artifact_hash, created_at) VALUES"
        " ('job-legacy-r1', 'job-legacy', 1, ?, 'legacy body', '[]', '[]', '[]', '{}', 'h1',"
        " '2026-11-01T00:00:00+00:00')", (CLIENT,))
    conn.commit()
    conn.close()


def test_legacy_database_migrates_without_losing_jobs(tmp_path):
    path = tmp_path / "legacy.db"
    legacy_db(path)
    store = open_store(path)
    assert migrations.current_version(store.conn) == migrations.LATEST_VERSION
    job = store.get_job("job-legacy")
    assert (job["fixture_id"], job["source_type"], job["source_ref"]) == (
        "priya-001", "fixture", None)
    assert job["status"] == "awaiting_review" and job["attempts"] == 1
    assert store.latest_draft("job-legacy")["body"] == "legacy body"
    review = store.record_review(job_id="job-legacy", reviewer="op", presented_hash="h1",
                                 decision="approve", edited_text=None, reason=None,
                                 learning_consent=False)
    assert review["decision"] == "approve"
    again, created = store.create_job(  # the legacy idempotency key still resolves
        source_key="manual:p:priya-001:v1:draft_reply", principal="op", client_id=CLIENT,
        profile="pd-priya", fixture_id="priya-001", task="draft_reply", release_id=None)
    assert not created and again["job_id"] == "job-legacy"
    store.conn.close()


def test_migration_runs_once_and_is_recorded(tmp_path):
    path = tmp_path / "state.db"
    open_store(path).conn.close()
    store = open_store(path)
    rows = store.conn.execute("SELECT version, description FROM schema_migrations").fetchall()
    assert [r[0] for r in rows] == [1, 2]  # 2: ReplyOps production drafts of real imports
    store.conn.close()


def test_studio_tool_trace_survives_source_migrations(tmp_path):
    path = tmp_path / "studio.db"
    legacy_db(path)
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE jobs ADD COLUMN tool_calls TEXT")
        conn.execute("UPDATE jobs SET tool_calls = ?", ('["pd_read_fixture"]',))

    store = open_store(path)
    try:
        assert store.job_tool_calls("job-legacy") == ["pd_read_fixture"]
        assert store.latest_draft("job-legacy")["body"] == "legacy body"
    finally:
        store.conn.close()


def test_migration_restores_foreign_keys_like_hermes_plugin_db(tmp_path):
    path = tmp_path / "fk.db"
    legacy_db(path)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=ON")  # Hermes's plugin_db opens connections this way
    store = Store(conn)
    assert store.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert store.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(sqlite3.IntegrityError):  # drafts still reference jobs
        store.conn.execute(
            "INSERT INTO drafts (draft_id, job_id, revision, client_id, body, evidence,"
            " uncertainties, blocked_actions, writer, artifact_hash, created_at) VALUES"
            " ('x', 'job-missing', 1, 'c', 'b', '[]', '[]', '[]', '{}', 'h', 'now')")
    conn.close()


def test_source_reference_is_explicit_and_constrained(tmp_path):
    store = open_store(tmp_path / "state.db")
    common = dict(principal="op", client_id="ro-demo-owner", profile="ro-demo",
                  task="draft_reply", release_id=None)
    with pytest.raises(ValueError):  # a fixture job needs a fixture
        store.create_job(source_key="a", **common)
    with pytest.raises(ValueError):  # a snapshot job cannot also invent a fixture ID
        store.create_job(source_key="b", fixture_id="priya-001", source_type="replyops_snapshot",
                         source_ref="snap-1#t", source_digest="d", **common)
    with pytest.raises(ValueError):
        store.create_job(source_key="c", source_type="mailbox", source_ref="x",
                         source_digest="d", **common)
    with pytest.raises(sqlite3.IntegrityError):  # the database enforces it too
        store.conn.execute(
            "INSERT INTO jobs (job_id, source_key, principal, client_id, profile, task, status,"
            " created_at, updated_at) VALUES ('j', 'k', 'op', 'c', 'p', 't', 'queued', 'n', 'n')")
    store.conn.rollback()
    job, created = store.create_job(source_key="d", source_type="replyops_snapshot",
                                    source_ref="snap-1#t", source_digest="d1", **common)
    assert created and job["fixture_id"] is None
    with pytest.raises(ValueError, match="different request"):
        store.create_job(source_key="d", source_type="replyops_snapshot",
                         source_ref="snap-1#t", source_digest="d2", **common)
    store.conn.close()


def test_snapshot_job_cannot_run_through_the_hermes_worker(tmp_path):
    from hermes_plugin.tasks import WorkerFailed, run_job

    store = open_store(tmp_path / "state.db")
    job, _ = store.create_job(source_key="s", principal="op", client_id="ro-demo-owner",
                              profile="ro-demo", task="draft_reply", release_id=None,
                              source_type="replyops_snapshot", source_ref="snap#t",
                              source_digest="d")
    with pytest.raises(WorkerFailed):
        run_job(store=store, job=job, grant=None, permissions=None, hermes_bin="hermes",
                lock_dir=tmp_path)
    assert store.get_job(job["job_id"])["status"] == "queued"
    store.conn.close()
