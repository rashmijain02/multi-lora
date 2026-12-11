# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Pieces added for the Docker deployment on real Hermes (deploy/hermes-docker).

* ``hermes replyops`` delegation to the lab's locked environment (``replyops_python`` plugin
  setting -> ``replyops.worker``): same dispatch, same operator (the OS account), the profile's
  job ledger from the ``state_db`` setting.
* Group-shared ReplyOps homes (a set-group-ID home on POSIX): 2770 directories, 0660 files;
  owner-only everywhere else, as before.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import stat
import subprocess
import sys

import pytest
from conftest import CSV_MAPPING, csv_bytes, thread_rows
from hermes_plugin import register
from test_hermes_hook import FakeCtx

from replyops import worker
from replyops.paths import restrict_dir, restrict_file, shared_group


def _parser(handler_setup):
    parser = argparse.ArgumentParser(prog="hermes replyops")
    handler_setup(parser)
    return parser


@pytest.fixture
def export_files(tmp_path):
    export = tmp_path / "export.csv"
    export.write_bytes(csv_bytes(thread_rows()))
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps(CSV_MAPPING), encoding="utf-8")
    return export, mapping


def test_worker_setting_must_be_an_absolute_existing_interpreter(home, config, store):
    with pytest.raises(ValueError, match="replyops_python"):
        register(FakeCtx({"writer_backend": "template", "replyops": True,
                          "replyops_python": "python"}))
    with pytest.raises(ValueError, match="replyops_python"):
        register(FakeCtx({"writer_backend": "template", "replyops": True,
                          "replyops_python": str(home / "missing-python")}))


def test_cli_is_delegated_to_the_worker_with_a_fixed_typed_payload(
        home, config, tmp_path, monkeypatch, capsys, export_files):
    ledger = tmp_path / "shared" / "ro-demo.db"
    ledger.parent.mkdir()
    ctx = FakeCtx({"writer_backend": "template", "replyops": True,
                   "replyops_python": sys.executable, "state_db": str(ledger)})
    register(ctx)
    calls = []

    def fake_run(cmd, *, input, text, check):
        calls.append((cmd, json.loads(input)))
        # Run the worker in-process (the subprocess cannot see the test config seam).
        monkeypatch.setattr(sys, "stdin", io.StringIO(input))
        return subprocess.CompletedProcess(cmd, worker.main())

    monkeypatch.setattr("hermes_plugin.replyops_hooks.subprocess.run", fake_run)
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    setup_fn, handler_fn = ctx.commands["replyops"]
    parser = _parser(setup_fn)
    export, mapping = export_files
    assert handler_fn(parser.parse_args(["import", str(export), "--mapping", str(mapping)])) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["stage"] == "quarantined"
    cmd, payload = calls[0]
    assert cmd == [sys.executable, "-I", "-m", "replyops.worker"]
    assert payload["schema"] == "replyops.worker/1" and payload["profile"] == "ro-demo"
    assert payload["state_db"] == str(ledger)
    assert payload["args"]["ro_command"] == "import"
    assert "principal" not in json.dumps(payload) and "alice" not in json.dumps(payload)
    # A production fake draft lands in the shared ledger named by the state_db setting.
    assert handler_fn(parser.parse_args(["fake-draft", receipt["dataset_id"], "--thread",
                                         "<m1@mailbox.replyops.test>"])) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "production"
    assert ledger.is_file()
    # The operator is the worker process's OS account: someone outside the allowlist is refused.
    monkeypatch.setattr("replyops.identity._provider", lambda: "mallory")
    assert handler_fn(parser.parse_args(["list"])) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "PERMISSION_DENIED"


def test_worker_refuses_malformed_payloads(monkeypatch, capsys):
    for raw in ("not json", json.dumps({"schema": "other"}),
                json.dumps({"schema": "replyops.worker/1", "profile": "ro-demo",
                            "state_db": "", "args": {}}),
                json.dumps({"schema": "replyops.worker/1", "profile": "../x",
                            "state_db": "x.db", "args": {}})):
        monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
        assert worker.main() == 2
        assert json.loads(capsys.readouterr().out)["error"] == "INVALID_REQUEST"


def test_without_the_worker_setting_commands_stay_in_process(home, config, store, monkeypatch,
                                                              capsys, export_files):
    ctx = FakeCtx({"writer_backend": "template", "replyops": True})
    register(ctx)
    monkeypatch.setattr("hermes_plugin.replyops_hooks.subprocess.run",
                        lambda *a, **k: pytest.fail("no worker without replyops_python"))
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    setup_fn, handler_fn = ctx.commands["replyops"]
    export, mapping = export_files
    assert handler_fn(_parser(setup_fn).parse_args(
        ["import", str(export), "--mapping", str(mapping)])) == 0
    assert json.loads(capsys.readouterr().out)["stage"] == "quarantined"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_owner_only_modes_without_a_shared_home(tmp_path):
    base = tmp_path / "plain"
    base.mkdir()
    os.chmod(base, 0o755)
    assert not shared_group(base)
    restrict_dir(base)
    target = base / "f"
    target.write_bytes(b"x")
    restrict_file(target)
    assert stat.S_IMODE(base.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_set_group_id_home_is_group_shared_and_never_world_readable(tmp_path, home, config,
                                                                     monkeypatch):
    from conftest import import_csv

    from replyops.registry import Workspace

    home.mkdir()
    os.chmod(home, 0o2770)
    assert shared_group(home)
    ws = Workspace.open(home, config)
    try:
        _, receipt = import_csv(ws)
        private = ws.private_records_path("ro-demo-owner", receipt["dataset_id"])
        key = ws.handle_key()
        assert len(key) == 32
    finally:
        ws.close()
    files = [p for p in home.rglob("*") if p.is_file()]
    dirs = [home, *(p for p in home.rglob("*") if p.is_dir())]
    assert private in files and (home / "registry.db") in files
    for directory in dirs:
        mode = directory.stat().st_mode
        assert mode & stat.S_ISGID and stat.S_IMODE(mode) & 0o070 == 0o070, directory
        assert stat.S_IMODE(mode) & 0o007 == 0, directory
    for path in files:
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode & 0o060 == 0o060 and mode & 0o007 == 0, path


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
@pytest.mark.parametrize(("shared", "expected"), [(False, 0o600), (True, 0o660)])
def test_worker_ledger_and_wal_files_follow_the_home_mode(tmp_path, shared, expected):
    import sqlite3

    from replyops.paths import restrict_sqlite

    folder = tmp_path / "state"
    folder.mkdir()
    os.chmod(folder, 0o2770 if shared else 0o700)
    db = folder / "ro-demo.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    restrict_sqlite(db)  # SQLite created all three 0644 minus the umask
    for path in (db, folder / "ro-demo.db-wal", folder / "ro-demo.db-shm"):
        assert stat.S_IMODE(path.stat().st_mode) == expected, path
    conn.close()


def test_registration_survives_a_changed_config_so_config_pin_is_reachable(
        home, config, store, monkeypatch, capsys):
    """Found on real Hermes: the registration probe verified the pin, so after an operator
    edited accounts.json the whole plugin failed to load and ``hermes replyops config-pin``
    did not exist ("'replyops' is not a hermes command")."""
    from replyops.registry import Workspace

    Workspace.open(home, config).close()  # first open pins the config
    accounts = json.loads((config / "accounts.json").read_text(encoding="utf-8"))
    accounts["accounts"]["ro-demo-owner"]["learning_consent"] = True
    (config / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")

    ctx = FakeCtx({"writer_backend": "template", "replyops": True})
    register(ctx)  # must not raise CONFIG_CHANGED
    assert {"pd_ro_dataset_status", "pd_ro_job_status"} <= set(ctx.tools)
    setup_fn, handler_fn = ctx.commands["replyops"]
    parser = _parser(setup_fn)
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    assert handler_fn(parser.parse_args(["list"])) == 2
    refused = json.loads(capsys.readouterr().out)
    assert refused["error"] == "CONFIG_CHANGED"
    digest = refused["config_digest"]
    # The tools refuse too (the pin is still enforced at call time).
    assert ctx.call("pd_ro_dataset_status", dataset_id="imp-1")["ok"] is False
    assert handler_fn(parser.parse_args(["config-pin", "--confirm-digest", digest])) == 0
    assert json.loads(capsys.readouterr().out)["pinned"] is True
    assert handler_fn(parser.parse_args(["list"])) == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask")
def test_worker_uses_a_group_umask_only_in_a_shared_home(home, config, tmp_path, monkeypatch):
    previous = os.umask(0o022)
    try:
        monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
        payload = {"schema": "replyops.worker/1", "profile": "ro-demo", "home": str(home),
                   "state_db": str(tmp_path / "ledger.db"), "args": {"ro_command": "list"}}
        assert worker.run(payload, out=lambda _: None) == 0
        assert os.umask(0o022) == 0o022  # owner-only home: unchanged
        os.chmod(home, 0o2770)
        assert worker.run(payload, out=lambda _: None) == 0
        assert os.umask(0o022) == 0o007
    finally:
        os.umask(previous)
