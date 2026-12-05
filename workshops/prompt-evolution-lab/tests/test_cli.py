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
        monkeypatch.setattr("getpass.getuser", lambda: principal)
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


@pytest.fixture
def no_network_expected(no_network):
    yield
    no_network.clear()  # this test deliberately trips the guard once


def test_network_guard_records_attempts(no_network_expected, no_network):
    with pytest.raises(AssertionError):
        socket.create_connection(("192.0.2.1", 80), timeout=0.01)
    assert no_network == ["create_connection"]
