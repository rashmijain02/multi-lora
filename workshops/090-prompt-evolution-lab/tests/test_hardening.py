# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Regression tests for the Phase 1/2 hardening review (one section per finding)."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import ssl
import time

import pytest
from conftest import (
    CSV_MAPPING,
    DEMO,
    JSONL_MAPPING,
    OWNER,
    PROVENANCE,
    THREAD_ROOT,
    approved_dataset,
    csv_bytes,
    declared_synthetic,
    import_csv,
    thread_rows,
)

from replyops import cli, corrections, drafter, drafting, hermes, identity, service
from replyops.accounts import require_id
from replyops.errors import PermissionDenied, ReplyOpsError
from replyops.mapping import FieldMapping
from replyops.records import sha256_bytes
from replyops.registry import Workspace
from replyops.validation import scan_text

SPOOF_VARS = ("LOGNAME", "USER", "LNAME", "USERNAME")


def run_cli(home, tmp_path, capsys, *argv):
    code = cli.main(["--profile", "ro-demo", "--home", str(home), "--state-db",
                     str(tmp_path / "ledger.db"), *argv])
    return code, json.loads(capsys.readouterr().out)


# ---- 1. identity spoofing and the authorization config ----
def test_os_principal_ignores_identity_environment_variables(monkeypatch):
    real = identity.os_principal()
    for name in SPOOF_VARS:
        monkeypatch.setenv(name, "spoofed-operator")
    assert identity.os_principal() == real != "spoofed-operator"


def test_cli_operator_cannot_be_spoofed_through_the_environment(home, config, tmp_path,
                                                                capsys, monkeypatch):
    for name in SPOOF_VARS:  # bob is an authorized operator in the test config
        monkeypatch.setenv(name, "bob")
    code, out = run_cli(home, tmp_path, capsys, "list")
    assert code == 2 and out["error"] == "PERMISSION_DENIED"
    ws = Workspace.open(home, config)
    actors = {r["actor"] for r in ws.conn.execute("SELECT actor FROM audit")}
    ws.close()
    assert actors == {identity.os_principal()} and "bob" not in actors


def test_hermes_operator_cannot_be_spoofed_through_the_environment(home, config, store,
                                                                   capsys, monkeypatch):
    import argparse

    from hermes_plugin import register
    from test_hermes_hook import FakeCtx

    ctx = FakeCtx({"writer_backend": "template", "replyops": True})
    register(ctx)
    setup_fn, handler_fn = ctx.commands["replyops"]
    parser = argparse.ArgumentParser(prog="hermes replyops")
    setup_fn(parser)
    for name in SPOOF_VARS:
        monkeypatch.setenv(name, "alice")
    assert handler_fn(parser.parse_args(["list"])) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "PERMISSION_DENIED"


def test_config_dir_environment_variable_cannot_swap_the_allowlist(home, config, tmp_path,
                                                                   capsys, monkeypatch):
    swapped = tmp_path / "swapped"
    swapped.mkdir()
    (swapped / "accounts.json").write_bytes((config / "accounts.json").read_bytes())
    (swapped / "operators.json").write_text(json.dumps({"operators": {"mallory": [DEMO]}}),
                                            encoding="utf-8")
    monkeypatch.setenv("REPLYOPS_CONFIG_DIR", str(swapped))
    monkeypatch.setattr("replyops.identity._provider", lambda: "mallory")
    code, out = run_cli(home, tmp_path, capsys, "list")
    assert code == 2 and out["error"] == "PERMISSION_DENIED"


def test_registry_pins_the_authorization_config(home, config, tmp_path):
    Workspace.open(home, config).close()  # first use pins this configuration
    operators = json.loads((config / "operators.json").read_text(encoding="utf-8"))
    operators["operators"]["mallory"] = [DEMO]
    (config / "operators.json").write_text(json.dumps(operators), encoding="utf-8")
    with pytest.raises(ReplyOpsError) as err:
        Workspace.open(home, config)
    assert err.value.code == "CONFIG_CHANGED"
    new_digest = err.value.details["config_digest"]

    other = tmp_path / "other-config"  # pointing the shared registry elsewhere is refused too
    other.mkdir()
    for name in ("accounts.json", "operators.json"):
        (other / name).write_bytes((config / name).read_bytes())
    with pytest.raises(ReplyOpsError) as err:
        Workspace.open(home, other)
    assert err.value.code == "CONFIG_CHANGED"

    ws = Workspace.open(home, config, verify_config=False)
    with pytest.raises(PermissionDenied):  # mallory is not an operator of the pinned config
        ws.repin_config("mallory", new_digest)
    with pytest.raises(ReplyOpsError) as err:
        ws.repin_config("alice", "0" * 64)
    assert err.value.code == "CONFIG_PIN_UNCONFIRMED"
    assert ws.repin_config("alice", new_digest)["pinned"] is True
    ws.close()
    Workspace.open(home, config).close()  # the re-pinned configuration opens again


def test_config_pin_command(home, config, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    assert run_cli(home, tmp_path, capsys, "list")[0] == 0
    accounts = json.loads((config / "accounts.json").read_text(encoding="utf-8"))
    accounts["version"] = "changed"
    (config / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    code, refused = run_cli(home, tmp_path, capsys, "list")
    assert code == 2 and refused["error"] == "CONFIG_CHANGED"
    code, pinned = run_cli(home, tmp_path, capsys, "config-pin", "--confirm-digest",
                           refused["config_digest"])
    assert code == 0 and pinned["pinned"] is True
    assert run_cli(home, tmp_path, capsys, "list")[0] == 0


# ---- 2a. retry after rejection with overlapping records ----
def extra_row(n: int = 4) -> dict[str, str]:
    return {"Message-ID": f"<x{n}@mailbox.replyops.test>", "From": "x@client.replyops.test",
            "To": OWNER, "Date": f"2026-11-0{n}T08:00:00+00:00", "Subject": "Another",
            "Body": "Another fictional question?"}


def synthetic_import(ws, rows):
    data = csv_bytes(rows)
    return service.import_file(ws, principal="alice", account_id=DEMO, data=data,
                               mapping=FieldMapping.from_dict(CSV_MAPPING), declare="synthetic",
                               confirm_digest=sha256_bytes(data), provenance=PROVENANCE)


def test_records_held_as_real_cannot_return_in_a_new_synthetic_import(ws):
    import_csv(ws)  # default real, quarantined
    before = ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0]
    with pytest.raises(ReplyOpsError) as err:
        synthetic_import(ws, [*thread_rows(), extra_row()])  # different bytes, same records
    assert err.value.code == "OVERLAPS_REAL_INPUT"
    rendered = json.dumps(err.value.as_dict())
    assert "Dana" not in rendered and "m1@" not in rendered
    assert ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == before


def test_rejected_declaration_cannot_be_retried_with_the_bad_record_removed(ws):
    rows = [*thread_rows(), {**extra_row(), "Body": "Reach me at someone@gmail.com"}]
    with pytest.raises(ReplyOpsError):
        declared_synthetic(ws, rows)
    with pytest.raises(ReplyOpsError) as err:
        synthetic_import(ws, thread_rows())
    assert err.value.code == "OVERLAPS_REAL_INPUT"


def test_overlapping_import_cannot_be_declared_synthetic_later(ws):
    import_csv(ws)
    data, other = import_csv(ws, [*thread_rows(), extra_row()])  # real: allowed, quarantined
    with pytest.raises(ReplyOpsError) as err:
        service.declare_import(ws, principal="alice", account_id=DEMO,
                               import_id=other["dataset_id"], declared_class="synthetic",
                               confirm_digest=sha256_bytes(data), provenance=PROVENANCE)
    assert err.value.code == "OVERLAPS_REAL_INPUT"
    assert ws.declaration(other["dataset_id"]) is None


def test_purged_real_records_cannot_return_as_synthetic(ws):
    _, receipt = import_csv(ws)
    corrections.purge(ws, principal="alice", account_id=DEMO, handle=receipt["dataset_id"],
                      confirm_digest=receipt["file_digest"])
    with pytest.raises(ReplyOpsError) as err:
        synthetic_import(ws, [*thread_rows(), extra_row()])
    assert err.value.code == "OVERLAPS_REAL_INPUT"


def test_approval_refuses_records_later_imported_as_real(ws):
    pending = declared_synthetic(ws)
    import_csv(ws, [*thread_rows(), extra_row()])  # someone holds these records as real
    with pytest.raises(ReplyOpsError) as err:
        service.approve_import(ws, principal="bob", account_id=DEMO,
                               import_id=pending["dataset_id"],
                               confirm_digest=pending["records_digest"])
    assert err.value.code == "OVERLAPS_REAL_INPUT"


# ---- 2b. detectors ----
@pytest.mark.parametrize("text, code", [
    ("Call +44 20 7123 4567 tomorrow", "PHONE_NUMBER"),
    ("WhatsApp +91 98765 43210", "PHONE_NUMBER"),
    ("Office +49 30 1234567", "PHONE_NUMBER"),
    ("SSN: 123456789", "NATIONAL_ID"),
    ("social security number 123 45 6789", "NATIONAL_ID"),
    ("wire to gb82 west 1234 5698 7654 32", "BANK_ACCOUNT"),
    ("see realcompany.io/terms for details", "NON_RESERVED_URL"),
    ("https://portal.example.com\\@evil.com/login", "NON_RESERVED_URL"),
    ("https://evil.com\\.example.test/", "NON_RESERVED_URL"),
    ("https://portal.example.com:443@evil.com/", "NON_RESERVED_URL"),
    ("https://user@evil.com/", "NON_RESERVED_URL"),
    ("write to jane (at) gmail (dot) com", "NON_RESERVED_DOMAIN"),
    ("write to jane [at] gmail.com", "NON_RESERVED_DOMAIN"),
    ("write to jane AT gmail DOT com", "NON_RESERVED_DOMAIN"),
    ("jane@1.2.3.4.5.6.7.8.test.evil.com", "NON_RESERVED_DOMAIN"),
])
def test_hardened_detectors(text, code):
    assert code in scan_text(text)


@pytest.mark.parametrize("text", [
    "Call 555-0142 or +1 555 0142.", "UK drama line +44 7700 900123.",
    "Sent 2026-11-02T09:15:00+00:00.", "Write to jane (at) example (dot) com.",
    "See portal.example.com/orders and files.replyops.test/a.", "v2.0/ and/or 1.5/2 e.g./",
    "Order SYN-1001, ref 123 45 6789 without a label.",
])
def test_fictional_and_benign_text_still_passes(text):
    assert scan_text(text) == []


def test_receipts_state_that_detectors_are_heuristic(ws):
    pending = declared_synthetic(ws)
    assert "heuristic" in pending["validation_note"]
    with pytest.raises(ReplyOpsError) as err:
        declared_synthetic(ws, thread_rows(body="Reach me at someone@gmail.com"))
    assert "heuristic" in err.value.details["validation_note"]


# ---- 2c. linear-time scanning ----
ADVERSARIAL = {
    "letters": "a" * 200_000, "digits": "1" * 200_000, "local-at": "a@" * 100_000,
    "api-key": "sk-" * 66_667, "jwt": "eyJ" * 66_667, "dotted-digits": "1." * 100_000,
    "intl-phone": "+1 " * 66_667, "www": "www." * 50_000, "scheme": "http://" * 28_572,
    "host-path": "x.y/" * 50_000, "spaces": " " * 200_000, "obfuscated": "a (at) b" * 25_000,
    "AT-DOT": "a AT b DOT " * 18_000, "ssn-label": "ssn " * 50_000, "iban": "GB82" * 50_000,
    "labels": "a." * 100_000, "password": "password " * 22_222, "dashes": "1-" * 100_000,
    "private-key": "-----BEGIN " * 18_000, "long-host": "ab.cd" * 40_000 + "/",
}


@pytest.mark.parametrize("name", sorted(ADVERSARIAL))
def test_a_200k_character_field_scans_quickly(name):
    text = ADVERSARIAL[name][:200_000]
    started = time.perf_counter()
    scan_text(text)
    assert time.perf_counter() - started < 2.0


# ---- 3. opaque thread handles ----
SECRET_THREAD = "Merger talks with Initech Q3"


def subject_threaded_rows() -> bytes:
    rows = [("s1", "dana.lee@client.replyops.test", [OWNER], "2026-11-02T09:00:00Z",
             "Can we meet on the 4th?"),
            ("s2", OWNER, ["dana.lee@client.replyops.test"], "2026-11-02T10:00:00Z",
             "Checking my calendar."),
            ("s3", "dana.lee@client.replyops.test", [OWNER], "2026-11-03T09:00:00Z",
             "Any news?")]
    return "\n".join(json.dumps({
        "id": f"<{i}@mailbox.replyops.test>", "thread": SECRET_THREAD,
        "sender": {"address": sender}, "recipients": to, "sent": sent, "subject": "Meeting",
        "text": text}) for i, sender, to, sent, text in rows).encode("utf-8")


def test_thread_ids_never_reach_source_refs_or_tool_receipts(ws, store, home, config):
    from hermes_plugin import register
    from test_hermes_hook import FakeCtx

    data = subject_threaded_rows()
    pending = service.import_file(ws, principal="alice", account_id=DEMO, data=data,
                                  mapping=FieldMapping.from_dict(JSONL_MAPPING),
                                  declare="synthetic", confirm_digest=sha256_bytes(data),
                                  provenance=PROVENANCE)
    approved = service.approve_import(ws, principal="bob", account_id=DEMO,
                                      import_id=pending["dataset_id"],
                                      confirm_digest=pending["records_digest"])
    fake = drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                                dataset_id=approved["dataset_id"], thread_id=SECRET_THREAD)
    dspy = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                dataset_id=approved["dataset_id"], thread_id=SECRET_THREAD)
    ctx = FakeCtx({"writer_backend": "template", "replyops": True})
    register(ctx)
    receipts = [fake, dspy, ctx.call("pd_ro_job_status", job_id=fake["job_id"]),
                ctx.call("pd_ro_job_status", job_id=dspy["job_id"]),
                ctx.call("pd_ro_dataset_status", dataset_id=approved["dataset_id"])]
    rendered = json.dumps(receipts)
    assert all(r.get("ok", True) for r in receipts[2:])
    for private in (SECRET_THREAD, "Initech", "s3@mailbox"):
        assert private not in rendered
    for job in store.list_jobs():
        assert SECRET_THREAD not in job["source_ref"] and "Initech" not in job["source_key"]


# ---- 4. the pre_tool_call guard uses the handlers' account view ----
@pytest.fixture
def hooked(home, config, store):
    from hermes_plugin import register
    from test_hermes_hook import FakeCtx

    ctx = FakeCtx({"writer_backend": "template", "replyops": True})
    register(ctx)
    return ctx, ctx.hooks[1][1]


def test_guard_fails_closed_when_the_config_cannot_be_loaded(hooked, config):
    _, guard = hooked
    assert guard(tool_name="pd_ro_dataset_status", args={}) is None
    (config / "accounts.json").write_text("{not json", encoding="utf-8")
    assert guard(tool_name="pd_ro_dataset_status", args={})["action"] == "block"


def test_guard_and_handlers_share_the_current_account_view(hooked, home, config):
    ctx, guard = hooked
    accounts = json.loads((config / "accounts.json").read_text(encoding="utf-8"))
    accounts["accounts"][DEMO]["tools"] = ["pd_ro_dataset_status"]
    (config / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    ws = Workspace.open(home, config, verify_config=False)
    ws.repin_config("alice", ws.config_digest)
    ws.close()
    assert guard(tool_name="pd_ro_job_status", args={})["action"] == "block"
    assert ctx.call("pd_ro_job_status", job_id="job-x")["error"] == "PERMISSION_DENIED"
    assert guard(tool_name="pd_ro_dataset_status", args={}) is None


# ---- 5. private store ----
def test_concurrent_duplicate_import_leaves_no_orphan_raw_file(ws, home, config, monkeypatch):
    original = service.parse_export
    data = csv_bytes(thread_rows())

    def racing_parse(*args, **kwargs):
        # Another operator session imports the same file between the duplicate check and
        # this session's INSERT, so this session hits the UNIQUE constraint.
        monkeypatch.setattr(service, "parse_export", original)
        other = Workspace.open(home, config)
        service.import_file(other, principal="alice", account_id=DEMO, data=data,
                            mapping=FieldMapping.from_dict(CSV_MAPPING))
        other.close()
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "parse_export", racing_parse)
    receipt = service.import_file(ws, principal="alice", account_id=DEMO, data=data,
                                  mapping=FieldMapping.from_dict(CSV_MAPPING))
    assert receipt["created"] is False
    imports = [r["import_id"] for r in ws.conn.execute("SELECT import_id FROM imports")]
    assert imports == [receipt["dataset_id"]]
    raw = sorted(p.parent.name for p in (ws.home / "private" / DEMO).rglob("records.jsonl"))
    assert raw == imports  # no orphan raw file for the losing session
    leftovers = [p for p in (ws.home / "private" / DEMO).iterdir()
                 if p.name not in imports]
    assert leftovers == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits; Windows uses profile ACLs")
def test_private_store_is_owner_only(ws):
    _, receipt = import_csv(ws)
    path = ws.private_records_path(DEMO, receipt["dataset_id"])
    assert path.stat().st_mode & 0o077 == 0
    for directory in (ws.home, ws.home / "private", path.parent):
        assert directory.stat().st_mode & 0o077 == 0
    assert (ws.home / "registry.db").stat().st_mode & 0o077 == 0


# ---- 6. snapshot manifest integrity ----
def tamper_manifest(ws, approved, **changes):
    path = ws.snapshot_dir(DEMO, approved["snapshot"]["snapshot_id"]) / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(changes)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")


@pytest.mark.parametrize("changes", [{"approved_by": "mallory"},
                                     {"grants": ["synthetic_drafting", "publication"]}])
def test_tampered_manifest_blocks_drafting_and_shows_in_status(ws, store, changes):
    approved = approved_dataset(ws)
    tamper_manifest(ws, approved, **changes)
    with pytest.raises(ReplyOpsError) as err:
        drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert err.value.code == "SYNTHETIC_DATA_NOT_READY"
    status = service.dataset_view(ws, ws.get_import(approved["dataset_id"], DEMO))
    assert status["snapshot"]["integrity"] == "SNAPSHOT_MANIFEST_CHANGED"


def test_snapshot_tampered_after_drafting_blocks_review_approval(ws, store):
    approved = approved_dataset(ws)
    job = drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert job["snapshot_integrity"] == "verified"
    tamper_manifest(ws, approved, approved_by="alice")
    receipt = drafter.job_receipt(store, store.get_job(job["job_id"]), ws)
    assert receipt["snapshot_integrity"] == "SNAPSHOT_MANIFEST_CHANGED"
    with pytest.raises(ReplyOpsError) as err:
        drafting.review_draft(ws, store, principal="bob", account_id=DEMO,
                              job_id=job["job_id"], presented_hash=job["draft"]["artifact_hash"],
                              decision="approve")
    assert err.value.code == "SNAPSHOT_INTEGRITY_FAILED"
    assert store.get_job(job["job_id"])["status"] == "awaiting_review"


# ---- 7. concurrency errors are explicit codes; tools never raise ----
@pytest.mark.parametrize("exc, code", [
    (sqlite3.IntegrityError("UNIQUE constraint failed"), "CONFLICT"),
    (sqlite3.OperationalError("database is locked"), "REGISTRY_BUSY"),
    ("invalid_transition", "INVALID_STATE"),
])
def test_dispatch_maps_concurrency_errors_to_codes(home, config, tmp_path, capsys,
                                                   monkeypatch, exc, code):
    from hermes_plugin.store import InvalidTransition

    if exc == "invalid_transition":
        exc = InvalidTransition("job-x changed concurrently.")

    def boom(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    monkeypatch.setattr(drafting, "draft_reply", boom)
    rc, out = run_cli(home, tmp_path, capsys, "draft", "imp-x", "--thread", THREAD_ROOT)
    assert rc == 2 and out["error"] == code and "job-x" not in json.dumps(out)


def test_tool_handlers_never_raise_when_auditing_fails(hooked, monkeypatch):
    ctx, guard = hooked

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Workspace, "audit", locked)
    out = ctx.call("pd_ro_dataset_status", dataset_id="imp-unknown")
    assert out["ok"] is False and out["error"] == "UNKNOWN_HANDLE"
    out = ctx.call("pd_ro_dataset_status", dataset_id="../x")
    assert out["ok"] is False and out["error"] == "INVALID_REQUEST"


def test_tool_handlers_never_raise_when_the_profile_lookup_fails(home, config, store):
    def broken_profile():
        raise RuntimeError("host error")

    rt = hermes.ToolRuntime(profile_name=broken_profile,
                            workspace_factory=lambda: Workspace.open(home, config),
                            store_factory=lambda: store)
    out = json.loads(hermes.make_handlers(rt)["pd_ro_dataset_status"]({"dataset_id": "imp-1"}))
    assert out["ok"] is False
    assert hermes.make_pre_tool_call(rt)(tool_name="x")["action"] == "block"


# ---- 9. network guard and anchored patterns ----
@pytest.fixture
def tripped(no_network):
    yield no_network
    no_network.clear()  # these tests deliberately trip the guard


def test_network_guard_covers_resolution_datagrams_and_tls(tripped):
    with pytest.raises(AssertionError):
        socket.gethostbyname("localhost")
    with pytest.raises(AssertionError):
        socket.gethostbyname_ex("localhost")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(AssertionError):
            sock.sendto(b"x", ("192.0.2.1", 9))
    finally:
        sock.close()
    raw = socket.socket()
    try:
        with pytest.raises(AssertionError):
            ssl.create_default_context().wrap_socket(raw, server_hostname="example.test")
    finally:
        raw.close()
    assert tripped == ["gethostbyname", "gethostbyname_ex", "sendto", "ssl_wrap_socket"]


def test_handles_and_ids_are_fully_anchored(hooked):
    ctx, _ = hooked
    out = ctx.call("pd_ro_dataset_status", dataset_id="imp-1\n")
    assert out["error"] == "INVALID_REQUEST"
    with pytest.raises(ValueError):
        require_id("ro-demo\n", "profile")


# ---- 10b. synthetic corrections need a second operator ----
def test_synthetic_correction_approval_is_four_eyes(ws, store):
    approved = approved_dataset(ws)
    job = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    text = b"Mention that the fictional courier window is 2-4 pm."
    out = corrections.submit_correction(
        ws, store, principal="alice", account_id=DEMO, job_id=job["job_id"],
        draft_hash=job["draft"]["artifact_hash"], data=text, reason_code="missing_answer",
        declare="synthetic", confirm_digest=sha256_bytes(text), provenance=PROVENANCE)
    assert out["stage"] == "pending_approval"
    assert out["blocking_codes"] == ["APPROVAL_REQUIRED"]
    assert corrections.synthetic_feedback(ws, DEMO) == []

    def approve(principal, digest=out["text_digest"]):
        return corrections.approve_correction(ws, principal=principal, account_id=DEMO,
                                              correction_id=out["correction_id"],
                                              confirm_digest=digest)

    with pytest.raises(ReplyOpsError) as err:
        approve("alice")
    assert err.value.code == "SELF_APPROVAL"
    for principal in ("mallory", "carol"):
        with pytest.raises(PermissionDenied):
            approve(principal)
    with pytest.raises(ReplyOpsError) as err:
        approve("bob", digest="0" * 64)
    assert err.value.code == "APPROVAL_UNCONFIRMED"
    assert corrections.synthetic_feedback(ws, DEMO) == []
    assert approve("bob")["stage"] == "synthetic_feedback"
    assert [f["correction_id"] for f in corrections.synthetic_feedback(ws, DEMO)] == [
        out["correction_id"]]
    with pytest.raises(ReplyOpsError) as err:
        approve("bob")
    assert err.value.code == "NOT_PENDING_APPROVAL"
