# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Standalone operator CLI end to end, offline, with two distinct operators."""

from __future__ import annotations

import json
import socket

import pytest
from conftest import CSV_MAPPING, PROVENANCE, THREAD_ROOT, csv_bytes, thread_rows

from replyops.cli import main


@pytest.fixture
def run(home, config, tmp_path, monkeypatch, capsys):
    db = tmp_path / "ledger.db"

    def _run(principal, *argv):
        monkeypatch.setattr("replyops.identity._provider", lambda: principal)
        code = main(["--profile", "ro-demo", "--home", str(home), "--state-db", str(db),
                     *argv])
        return code, json.loads(capsys.readouterr().out)

    return _run


def test_cli_full_flow_offline(run, tmp_path, no_network):
    export = tmp_path / "fictional-export.csv"
    export.write_bytes(csv_bytes(thread_rows()))
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(CSV_MAPPING), encoding="utf-8")
    provenance = tmp_path / "provenance.json"
    provenance.write_text(json.dumps(PROVENANCE), encoding="utf-8")

    code, digest = run("alice", "digest", str(export))
    assert code == 0
    code, pending = run("alice", "import", str(export), "--mapping", str(mapping),
                        "--declare", "synthetic", "--confirm-digest", digest["sha256"],
                        "--provenance", str(provenance))
    assert code == 0 and pending["stage"] == "pending_approval"
    dataset = pending["dataset_id"]

    code, refused = run("alice", "approve", dataset, "--confirm-digest",
                        pending["records_digest"])
    assert code == 2 and refused["error"] == "SELF_APPROVAL"
    code, approved = run("bob", "approve", dataset, "--confirm-digest",
                         pending["records_digest"])
    assert code == 0 and approved["stage"] == "approved"

    code, job = run("alice", "fake-draft", dataset, "--thread", THREAD_ROOT)
    assert code == 0 and job["status"] == "awaiting_review"
    code, shown = run("alice", "show", job["job_id"])
    assert code == 0 and shown["draft"]["body"].startswith("Hello Dana,")
    code, reviewed = run("bob", "review", job["job_id"], "--draft-hash",
                         shown["draft"]["artifact_hash"], "--decision", "approve")
    assert code == 0 and reviewed["job"]["status"] == "approved"

    code, listing = run("alice", "list")
    assert code == 0 and [d["stage"] for d in listing] == ["approved"]
    assert "Dana" not in json.dumps(listing)
    assert no_network == []  # the autouse guard also fails the test on any attempt


def test_cli_phase2_draft_revise_review_correct_purge(run, tmp_path):
    from conftest import FUTURE_BODY, rows_with_future_reply

    export = tmp_path / "fictional-export.csv"
    export.write_bytes(csv_bytes(rows_with_future_reply()))
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(CSV_MAPPING), encoding="utf-8")
    provenance = tmp_path / "provenance.json"
    provenance.write_text(json.dumps(PROVENANCE), encoding="utf-8")
    _, digest = run("alice", "digest", str(export))
    _, pending = run("alice", "import", str(export), "--mapping", str(mapping), "--declare",
                     "synthetic", "--confirm-digest", digest["sha256"], "--provenance",
                     str(provenance))
    dataset = pending["dataset_id"]
    run("bob", "approve", dataset, "--confirm-digest", pending["records_digest"])

    code, job = run("alice", "draft", dataset, "--thread", THREAD_ROOT)
    assert code == 0 and job["status"] == "awaiting_review"
    assert job["draft"]["writer"]["lm"] == "fake"
    code, shown = run("alice", "show", job["job_id"])
    assert FUTURE_BODY not in json.dumps(shown)
    r1 = shown["draft"]["artifact_hash"]

    body = tmp_path / "revision.txt"
    body.write_text("Hello Dana,\n\nThe window is being confirmed.\n", encoding="utf-8")
    code, revised = run("alice", "revise", job["job_id"], "--expected-hash", r1, "--body-file",
                        str(body))
    assert code == 0 and revised["draft"]["revision"] == 2
    code, stale = run("bob", "revise", job["job_id"], "--expected-hash", r1, "--body-file",
                      str(body))
    assert code == 2 and stale["error"] == "STALE_REVISION"
    code, refused = run("bob", "review", job["job_id"], "--draft-hash", r1, "--decision",
                        "approve")
    assert code == 2 and refused["error"] == "STALE_REVISION"
    code, reviewed = run("bob", "review", job["job_id"], "--draft-hash",
                         revised["draft"]["artifact_hash"], "--decision", "approve")
    assert code == 0 and reviewed["job"]["approval_valid"] is True

    text = tmp_path / "correction.txt"
    text.write_bytes(b"Say the depot reference is 4471.")
    code, correction = run("alice", "correct", job["job_id"], "--draft-hash", r1,
                           "--text-file", str(text), "--reason-code", "factual_correction")
    assert code == 0 and correction["stage"] == "quarantined"
    code, history = run("alice", "history", job["job_id"])
    assert code == 0 and [r["revision"] for r in history["revisions"]] == [1, 2]
    assert [c["correction_id"] for c in history["corrections"]] == [
        correction["correction_id"]]
    assert "4471" not in json.dumps(history)
    code, purged = run("alice", "purge", correction["correction_id"], "--confirm-digest",
                       correction["text_digest"])
    assert code == 0 and purged["purged"] == correction["correction_id"]
    code, history = run("alice", "history", job["job_id"])
    assert history["corrections"] == []


@pytest.fixture
def no_network_expected(no_network):
    yield
    no_network.clear()  # this test deliberately trips the guard once


def test_network_guard_records_attempts(no_network_expected, no_network):
    with pytest.raises(AssertionError):
        socket.create_connection(("192.0.2.1", 80), timeout=0.01)
    assert no_network == ["create_connection"]
