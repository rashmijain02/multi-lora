"""Slice B (H1): each job persists the sanitized tool-call trace parsed from its worker stream.

``jobs.tool_calls`` is an additive, nullable TEXT column holding a JSON array of tool names
(``^[a-z_][a-z0-9_]{0,63}$``, no arguments). NULL means "no trace recorded", never "no tool
calls". The migration is guarded by ``PRAGMA table_info`` and is safe on an existing database.
ReplyOps source-schema rebuilds preserve the column and recorded traces; ``artifact_hash``
is unchanged.
"""

from __future__ import annotations

import json
import re
import sqlite3

from conftest import FAKE_HERMES

from hermes_plugin.permissions import load_permissions
from hermes_plugin.store import draft_hash, open_store, sanitize_tool_names
from hermes_plugin.tasks import locks_dir, run_job

NAME = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")

# The jobs table exactly as it existed before slice B (no tool_calls column).
LEGACY_JOBS = """
CREATE TABLE jobs (
    job_id TEXT PRIMARY KEY,
    source_key TEXT NOT NULL UNIQUE,
    principal TEXT NOT NULL,
    client_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    fixture_id TEXT NOT NULL,
    task TEXT NOT NULL,
    release_id TEXT,
    status TEXT NOT NULL,
    hermes_session_id TEXT,
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _columns(conn: sqlite3.Connection) -> list[str]:
    return [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]


def _new_job(store, key="k1", fixture="priya-001"):
    job, _ = store.create_job(source_key=key, principal="op", client_id="priya-raman-support",
                              profile="pd-priya", fixture_id=fixture, task="draft_reply",
                              release_id=None)
    return job


def test_fresh_store_has_nullable_tool_calls_column(db):
    store = open_store(db)
    assert "tool_calls" in _columns(store.conn)
    job = _new_job(store)
    assert store.get_job(job["job_id"])["tool_calls"] is None
    assert store.job_tool_calls(job["job_id"]) is None


def test_migration_is_additive_on_an_existing_database(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_JOBS)
    conn.execute(
        "INSERT INTO jobs (job_id, source_key, principal, client_id, profile, fixture_id, task,"
        " status, created_at, updated_at) VALUES ('job-old000000001', 'old', 'op',"
        " 'priya-raman-support', 'pd-priya', 'priya-001', 'draft_reply', 'awaiting_review',"
        " 't', 't')")
    conn.commit()
    conn.close()

    store = open_store(path)
    assert _columns(store.conn)[-1] == "tool_calls"
    old = store.get_job("job-old000000001")
    assert old["tool_calls"] is None and old["status"] == "awaiting_review"
    assert store.job_tool_calls("job-old000000001") is None
    store.conn.close()
    # Re-opening does not try to add the column twice.
    again = open_store(path)
    assert _columns(again.conn).count("tool_calls") == 1
    again.conn.close()


def test_run_persists_the_trace_from_the_parsed_stream(root, db):
    permissions = load_permissions(root)
    store = open_store(db)
    job = _new_job(store)
    final = run_job(store=store, job=job, grant=permissions.personas["priya-raman-support"],
                    permissions=permissions, hermes_bin=FAKE_HERMES, lock_dir=locks_dir(root))
    assert final["status"] == "awaiting_review"
    trace = store.job_tool_calls(job["job_id"])
    assert trace is not None and trace[0] == "pd_read_fixture" and trace[-1] == "pd_draft_reply"
    assert "pd_run_check" in trace
    assert all(NAME.match(name) for name in trace)
    assert json.loads(final["tool_calls"]) == trace

    # artifact_hash keeps its definition: the trace is not part of it.
    draft = store.latest_draft(job["job_id"])
    assert draft["artifact_hash"] == draft_hash(job["job_id"], draft["revision"],
                                                draft["client_id"], draft["body"],
                                                draft["evidence"])


def test_failed_run_still_records_the_partial_trace(root, db, monkeypatch):
    monkeypatch.setenv("FAKE_HERMES_MODE", "error")
    permissions = load_permissions(root)
    store = open_store(db)
    job = _new_job(store, fixture="priya-002")
    final = run_job(store=store, job=job, grant=permissions.personas["priya-raman-support"],
                    permissions=permissions, hermes_bin=FAKE_HERMES, lock_dir=locks_dir(root))
    assert final["status"] == "failed"
    assert store.job_tool_calls(job["job_id"])[0] == "pd_read_fixture"


def test_missing_worker_leaves_no_trace(root, db):
    permissions = load_permissions(root)
    store = open_store(db)
    job = _new_job(store)
    final = run_job(store=store, job=job, grant=permissions.personas["priya-raman-support"],
                    permissions=permissions, hermes_bin="definitely-not-hermes-xyz",
                    lock_dir=locks_dir(root))
    assert final["status"] == "failed"
    assert store.job_tool_calls(job["job_id"]) is None


def test_names_are_sanitized_and_carry_no_arguments():
    assert sanitize_tool_names(["pd_read_fixture", "Send-Email", "9lives", None, "",
                                "x" * 100, "mcp.server/tool"]) == [
        "pd_read_fixture", "send_email", "_9lives", "unknown", "unknown", "x" * 64,
        "mcp_server_tool"]
    for name in sanitize_tool_names(["a b c", "ÄÖÜ", "{\"to\":\"x\"}"]):
        assert NAME.match(name)


def test_trace_is_written_once_per_attempt_and_reset_on_retry(db):
    store = open_store(db)
    job = _new_job(store)
    store.transition(job["job_id"], "running")
    store.record_tool_calls(job["job_id"], ["pd_read_fixture"])
    assert store.job_tool_calls(job["job_id"]) == ["pd_read_fixture"]
    store.transition(job["job_id"], "failed", error="boom")
    store.transition(job["job_id"], "queued")
    store.transition(job["job_id"], "running")
    # A new attempt starts with no trace; it never inherits the previous attempt's calls.
    assert store.job_tool_calls(job["job_id"]) is None
