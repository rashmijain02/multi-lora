# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""``replyops demo``: end to end in a temporary artifacts folder, and every isolation rule.

* a fresh demo home only (never the normal home, never a foreign folder);
* the pinned fictional fixtures only;
* the simulated approver exists only inside the demo runner (no CLI flag, no environment);
* a demo registry is flagged: outside the runner it is read-only, its simulated approvals are
  never ``approval_valid`` and its snapshots are refused.
"""

from __future__ import annotations

import json
import re
import shutil

import pytest
from conftest import LAB

from replyops import cli, demo, drafter, identity, pii, service
from replyops.errors import ReplyOpsError
from replyops.registry import DemoSession, Workspace

pytestmark = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                reason=f"Presidio unavailable: {pii.unavailable_reason()}")
OWNER = "alice"
APPROVER = demo.SIMULATED_APPROVER
# Phrases of the fixture's source messages: none may reach the demo's output.
SOURCE_TEXT = ("loading dock", "SYN-1001", "SYN-INV-77", "Rowan", "Imani", "harbor-supplies",
               "555-0142", "portal.example.com", "spring catalogue", "Noor", "service agreement",
               "cracked base", "Tobias", "Saoirse", "showroom", "Elio")


@pytest.fixture
def demo_root(tmp_path, monkeypatch):
    root = tmp_path / "artifacts" / "demo"
    monkeypatch.setattr(demo, "DEMO_ROOT", root)
    monkeypatch.setattr("replyops.identity._provider", lambda: OWNER)
    # The normal home must stay untouched by the demo.
    monkeypatch.setenv("REPLYOPS_HOME", str(tmp_path / "normal-home"))
    return root


def run(name="t1", keep=True, **kwargs):
    lines: list[str] = []
    handles = demo.run_demo(home_value=name, keep=keep, out=lines.append, **kwargs)
    return handles, "\n".join(lines)


@pytest.fixture
def kept(demo_root):
    return run()


def cli_run(capsys, home, *args):
    code = cli.main(["--profile", demo.PROFILE, "--home", str(home), *args])
    text = capsys.readouterr().out
    return code, json.loads(text)


# ---- end to end ----------------------------------------------------------------------------
def test_demo_runs_end_to_end_in_a_fresh_demo_home(demo_root, tmp_path):
    handles, text = run()
    home = handles["home"]
    assert demo_root in home.parents and demo.is_demo_home(home)
    for n in range(1, 7):
        assert f"Step {n}:" in text
    for code in ("REAL_INPUT_QUARANTINED", "DECLARATION_NOT_BY_IMPORTER",
                 "REAL_CONVERSION_LOCKED", "SELF_APPROVAL", "STALE_REVISION",
                 "REAL_DRAFT_CORRECTION"):
        assert f"{code}: refused as expected" in text
    # two modes: the real import is drafted in production mode, the learning path refuses it
    assert "input_class=real mode=production" in text
    assert "UNEXPECTED" not in text
    assert "approval_valid=true" in text and "approval_valid=false" in text
    assert "leakage_free=true" in text and "sealed_test_exposure=false" in text
    assert "uv run replyops --profile ro-demo --home" in text  # equivalent commands
    assert not (tmp_path / "normal-home").exists()  # never the normal home
    ws = Workspace(home, home / "config", demo=DemoSession(
        demo.read_marker(home)["token"], (APPROVER,)))
    try:
        rows = [dict(r) for r in ws.conn.execute("SELECT actor, simulated FROM audit")]
        assert {r["actor"] for r in rows} == {OWNER, APPROVER}
        assert all(r["simulated"] == (r["actor"] == APPROVER) for r in rows)
        assert handles["simulated_audit"] == sum(r["simulated"] for r in rows) > 0
        snapshot = ws.snapshot_for_import(handles["converted"])
        manifest = json.loads((ws.snapshot_dir(demo.ACCOUNT, snapshot["snapshot_id"])
                               / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["demo_simulated_approval"] is True
        assert manifest["approved_by"] == APPROVER
        assert ws.accounts.get(demo.ACCOUNT).fictional_demo is True
        assert ws.accounts.get(demo.LOCKED_ACCOUNT).fictional_demo is False
    finally:
        ws.close()


def test_demo_output_is_plain_and_has_no_usernames_paths_or_source_text(demo_root, tmp_path):
    _, text = run()
    assert OWNER not in text  # the OS login is never printed
    assert str(tmp_path) not in text and not re.search(r"\b[A-Za-z]:[\\/]", text)
    assert "<demo-home>" in text  # outside the repository the home is not printed
    for phrase in SOURCE_TEXT:
        assert phrase not in text, phrase
    assert text.isascii()


def test_demo_removes_its_home_unless_kept(demo_root):
    handles, text = run(name="gone", keep=False, step=True)  # no pause: stdin is not a TTY
    assert not handles["home"].exists() and "Demo home removed" in text


def test_demo_resets_an_earlier_demo_home(demo_root):
    first, _ = run(name="again")
    second, _ = run(name="again")
    assert first["home"] == second["home"] and first["import"] != second["import"]


# ---- inputs --------------------------------------------------------------------------------
def test_demo_refuses_non_fixture_input(demo_root, tmp_path, capsys):
    copy = tmp_path / "demo-export.csv"  # identical bytes, but not the repository fixture
    shutil.copyfile(LAB / "fixtures" / demo.EXPORT, copy)
    for kwargs in ({"export_path": copy}, {"mapping_path": copy},
                   {"export_path": LAB / "fixtures" / "demo-provenance.json"},
                   {"export_path": LAB / "pyproject.toml"}):
        with pytest.raises(ReplyOpsError) as err:
            run(**kwargs)
        assert err.value.code == "DEMO_INPUT_NOT_ALLOWED"
    assert cli.main(["demo", "--export", str(copy)]) == 2
    assert '"DEMO_INPUT_NOT_ALLOWED"' in capsys.readouterr().out
    assert not demo_root.exists()  # refused before any home was created


def test_demo_refuses_a_changed_fixture(demo_root, monkeypatch):
    monkeypatch.setitem(demo.FIXTURE_SHA256, demo.EXPORT, "0" * 64)
    with pytest.raises(ReplyOpsError) as err:
        run()
    assert err.value.code == "DEMO_FIXTURE_CHANGED"


# ---- homes ---------------------------------------------------------------------------------
def test_demo_refuses_non_demo_homes(demo_root, tmp_path, monkeypatch):
    def refused(name):
        with pytest.raises(ReplyOpsError) as err:
            run(name=name)
        return err.value.code

    foreign = demo_root / "mine"
    foreign.mkdir(parents=True)
    (foreign / "notes.txt").write_text("keep me", encoding="utf-8")
    assert refused("mine") == "DEMO_HOME_NOT_DEMO"
    assert (foreign / "notes.txt").read_text(encoding="utf-8") == "keep me"
    assert refused(str(tmp_path / "elsewhere")) == "DEMO_HOME_OUTSIDE"
    assert not (tmp_path / "elsewhere").exists()
    (tmp_path / "empty-outside").mkdir()
    assert refused(str(tmp_path / "empty-outside")) == "DEMO_HOME_OUTSIDE"
    # A normal registry (no marker) inside artifacts/demo is not a demo home.
    normal = demo_root / "normal"
    normal.mkdir()
    Workspace(normal, LAB / "config").close()
    assert refused("normal") == "DEMO_HOME_NOT_DEMO"
    # The normal home, even when REPLYOPS_HOME points into artifacts/demo.
    monkeypatch.setenv("REPLYOPS_HOME", str(demo_root / "shared"))
    assert refused("shared") == "DEMO_HOME_NOT_ALLOWED"
    monkeypatch.setattr(demo, "LAB_ROOT", tmp_path)
    assert refused(str(tmp_path / "artifacts" / "replyops")) == "DEMO_HOME_NOT_ALLOWED"


def test_a_marker_never_makes_a_foreign_registry_a_demo(demo_root, kept):
    handles, _ = kept
    other, _ = run(name="t2")
    # Swap markers: the marker no longer matches the registry's token.
    shutil.copyfile(other["home"] / demo.MARKER, handles["home"] / demo.MARKER)
    assert not demo.is_demo_home(handles["home"])
    with pytest.raises(ReplyOpsError) as err:
        run(name="t1")
    assert err.value.code == "DEMO_HOME_NOT_DEMO"


def test_a_demo_session_never_binds_a_used_registry(home, config, ws):
    service.list_datasets(ws, principal="alice", account_id="ro-demo-owner")
    with pytest.raises(ReplyOpsError) as err:
        Workspace(ws.home, config, demo=DemoSession("a" * 32, (APPROVER,)))
    assert err.value.code == "DEMO_REGISTRY_REFUSED"
    assert not ws.is_demo


# ---- the simulated approver ----------------------------------------------------------------
def test_simulated_approver_is_unreachable_from_the_normal_cli_and_env(ws, config, monkeypatch):
    parser = cli.argparse.ArgumentParser()
    cli.setup_parser(parser)  # the Hermes and standalone command set
    choices = parser._subparsers._group_actions[0].choices  # noqa: SLF001
    assert "demo" not in choices
    for name in ("USER", "USERNAME", "LOGNAME", "LNAME", "REPLYOPS_PRINCIPAL"):
        monkeypatch.setenv(name, APPROVER)
    assert identity.os_principal() != APPROVER
    # Even if a normal allowlist named it, a simulated principal is refused outright.
    with pytest.raises(ReplyOpsError) as err:
        service.list_datasets(ws, principal=APPROVER, account_id="ro-demo-owner")
    assert err.value.code == "SIMULATED_PRINCIPAL"
    with pytest.raises(ReplyOpsError) as err:
        service.list_datasets(ws, principal="someone (simulated)", account_id="ro-demo-owner")
    assert err.value.code == "SIMULATED_PRINCIPAL"


def test_normal_cli_on_a_demo_home_is_read_only(capsys, kept, monkeypatch):
    handles, _ = kept
    home = handles["home"]
    code, listed = cli_run(capsys, home, "list")
    assert code == 0 and all(d["demo_home"] for d in listed)
    converted = next(d for d in listed if d["dataset_id"] == handles["converted"])
    assert converted["demo_simulated_approval"] is True
    code, gates = cli_run(capsys, home, "gates", handles["conversion"])
    assert code == 0 and gates["demo_simulated_approval"] is True
    for args in (("import", str(LAB / "fixtures" / demo.EXPORT), "--mapping",
                  str(LAB / "fixtures" / demo.MAPPING)),
                 ("draft", handles["converted"], "--thread", "x"),
                 ("replay", handles["converted"]),
                 ("review", handles["job"], "--draft-hash", "x", "--decision", "approve"),
                 ("split", handles["import"]),
                 ("approve-conversion", handles["conversion"], "--confirm-digest", "x"),
                 ("config-pin", "--confirm-digest", "x")):
        code, out = cli_run(capsys, home, *args)
        assert (code, out["error"]) == (2, "DEMO_HOME_READ_ONLY"), args
    # The simulated approver cannot act here either, even as the OS identity.
    monkeypatch.setattr("replyops.identity._provider", lambda: APPROVER)
    code, out = cli_run(capsys, home, "list")
    assert (code, out["error"]) == (2, "SIMULATED_PRINCIPAL")


def test_simulated_approvals_are_never_trusted_outside_the_demo(kept, tmp_path):
    from hermes_plugin.store import open_store

    handles, _ = kept
    home = handles["home"]
    session = DemoSession(demo.read_marker(home)["token"], (APPROVER,))
    store = open_store(home / "state" / f"{demo.PROFILE}.db")
    runner = Workspace(home, home / "config", demo=session)
    normal = Workspace(home, home / "config")
    try:
        job = store.get_job(handles["job"])
        latest = store.latest_draft(handles["job"])["artifact_hash"]
        from replyops import drafting

        drafting.review_draft(runner, store, principal=APPROVER, account_id=demo.ACCOUNT,
                              job_id=handles["job"], presented_hash=latest,
                              decision="approve")
        job = store.get_job(handles["job"])
        assert drafter.job_receipt(store, job, runner)["approval_valid"] is True
        receipt = drafter.job_receipt(store, job, normal)
        assert receipt["approval_valid"] is False
        assert receipt["demo_simulated_approval"] is True
        snapshot_id = normal.snapshot_for_import(handles["converted"])["snapshot_id"]
        assert runner.load_snapshot(demo.ACCOUNT, snapshot_id).records
        with pytest.raises(ReplyOpsError) as err:
            normal.load_snapshot(demo.ACCOUNT, snapshot_id)
        assert err.value.code == "SIMULATED_APPROVAL_UNTRUSTED"
        with pytest.raises(ReplyOpsError) as err:  # another demo run's session
            Workspace(home, home / "config", demo=DemoSession("b" * 32, (APPROVER,)))
        assert err.value.code == "DEMO_REGISTRY_REFUSED"
    finally:
        runner.close()
        normal.close()
        store.conn.close()


def test_demo_home_with_the_lab_config_is_refused(kept):
    """Hermes and every other caller read the lab config: a demo registry pins its own."""
    handles, _ = kept
    with pytest.raises(ReplyOpsError) as err:
        Workspace(handles["home"], LAB / "config")
    assert err.value.code == "CONFIG_CHANGED"


def test_normal_cli_can_purge_a_demo_home_and_the_cascade_shows(capsys, kept):
    handles, _ = kept
    home = handles["home"]
    code, out = cli_run(capsys, home, "purge", handles["import"], "--confirm-digest",
                        handles["file_digest"])
    assert code == 0 and out["purged"] == handles["import"]
    code, history = cli_run(capsys, home, "history", handles["job"])
    assert code == 0 and history["job"]["snapshot_integrity"] == "SNAPSHOT_MISSING"
    assert history["job"]["approval_valid"] is False
    code, out = cli_run(capsys, home, "gates", handles["conversion"])
    assert (code, out["error"]) == (2, "UNKNOWN_HANDLE")


def test_a_planted_marker_does_not_open_a_normal_home_as_a_demo(capsys, tmp_path, config,
                                                                monkeypatch):
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    home = tmp_path / "planted"
    home.mkdir()
    Workspace(home, config).close()
    (home / demo.MARKER).write_text(json.dumps(
        {"schema": demo.MARKER_SCHEMA, "token": "c" * 32}), encoding="utf-8")
    shutil.copytree(config, home / "config")
    code, out = cli_run(capsys, home, "list")
    assert (code, out["error"]) == (2, "DEMO_MARKER_INVALID")
