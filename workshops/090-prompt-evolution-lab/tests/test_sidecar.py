# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 5 read-only sidecar: loopback only, token-v1, GET only, no-store, read-only registry
and ledger, production draft text only in the detail/context views, no sealed or hidden
content.

The HTTP tests talk to a real ``ThreadingHTTPServer`` on 127.0.0.1. The conftest blocks
outbound ``socket.connect`` (and name resolution) for every test, so :func:`call` opens its
loopback socket with the original ``connect`` and hands it to ``http.client``.
"""

from __future__ import annotations

import http.client
import json
import socket
import sqlite3
import threading
from pathlib import Path

import pytest
from conftest import (
    DEMO,
    FUTURE,
    FUTURE_BODY,
    TARGET,
    THREAD_ROOT,
    approved_dataset,
    import_csv,
    rows_with_future_reply,
)

from replyops import drafting, pii, sidecar
from replyops.errors import ReplyOpsError
from replyops.registry import Workspace

TOKEN = "s" * 32
REAL_CONNECT = socket.socket.connect
PROFILE = "ro-demo"
DATA_ROUTES = ("/v1/overview", "/v1/imports", "/v1/jobs", "/v1/triage", "/v1/corrections",
               "/v1/learning/conversions", "/v1/learning/snapshots", "/v1/learning/splits",
               "/v1/learning/replays", "/v1/learning/optimizations",
               "/v1/learning/evaluations", "/v1/learning/releases", "/v1/audit")


def call(server, path, method="GET", token=TOKEN):
    host, port = server.server_address[:2]
    assert host == "127.0.0.1"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(10)
    REAL_CONNECT(sock, (host, port))  # loopback test client only
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.sock = sock
    headers = {sidecar.TOKEN_HEADER: token} if token is not None else {}
    conn.request(method, path, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, (json.loads(raw) if raw else None), resp.headers, raw


@pytest.fixture
def production(ws, store):
    """A production draft of real mail: r1 approved, then revised (r2), so the approval is
    stale; plus a synthetic draft of an approved declared dataset."""
    synthetic = approved_dataset(ws)  # first: real input may not later be declared synthetic
    _, receipt = import_csv(ws, rows_with_future_reply())
    drafted = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=receipt["dataset_id"], thread_id=THREAD_ROOT,
                                   message_id=TARGET)
    job_id, r1 = drafted["job_id"], drafted["draft"]["artifact_hash"]
    drafting.review_draft(ws, store, principal="alice", account_id=DEMO, job_id=job_id,
                          presented_hash=r1, decision="approve")
    drafting.revise_draft(ws, store, principal="alice", account_id=DEMO, job_id=job_id,
                          expected_hash=r1, body="Edited production reply.")
    synth = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                 dataset_id=synthetic["dataset_id"], thread_id=THREAD_ROOT)
    store.conn.close()
    return {"real_job": job_id, "r1": r1, "synthetic_job": synth["job_id"],
            "real_dataset": receipt["dataset_id"]}


def start(home: Path, tmp_path: Path, *, principal="alice", state_db=None, labels_file=None):
    token_file = tmp_path / "webui" / "sidecar-auth" / "replyops.token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    if not token_file.exists():
        token_file.write_text(TOKEN, encoding="utf-8")
    config = sidecar.SidecarConfig(profile=PROFILE, home=home, token_file=token_file,
                                   principal=principal, state_db=state_db,
                                   labels_file=labels_file)
    server = sidecar.make_server(config, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token_file


@pytest.fixture
def server(home, tmp_path, production):
    ws_home = home.resolve()
    srv, token_file = start(ws_home, tmp_path, state_db=tmp_path / "state.db")
    yield srv, production, token_file
    srv.shutdown()
    srv.server_close()


def snapshot_files(*roots: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for root in roots for p in sorted(root.rglob("*"))
            if p.is_file()}


# ---- transport rules ---------------------------------------------------------------------
@pytest.mark.parametrize("host", ["0.0.0.0", "", "::", "192.168.1.10", "localhost"])
def test_non_loopback_bind_is_refused(tmp_path, host):
    config = sidecar.SidecarConfig(PROFILE, tmp_path, tmp_path / "t", "alice")
    with pytest.raises(ValueError):
        sidecar.make_server(config, port=0, host=host)
    assert sidecar.main(["--profile", PROFILE, "--home", str(tmp_path), "--host", host]) == 2


def test_binds_to_loopback_and_health_is_data_free(server):
    srv, *_ = server
    assert srv.server_address[0] == "127.0.0.1"
    status, body, headers, _ = call(srv, "/health", token=None)
    assert (status, body) == (200, {"ok": True, "extension": "replyops"})
    assert headers["Access-Control-Allow-Origin"] == "*"


@pytest.mark.parametrize("token", [None, "", "wrong-token-wrong-token", TOKEN + "x"])
def test_token_is_required(server, token):
    srv, *_ = server
    for path in DATA_ROUTES:
        assert call(srv, path, token=token)[0] == 401


def test_absent_token_file_is_503_and_rotation_is_picked_up(server):
    srv, _, token_file = server
    token_file.unlink()
    assert call(srv, "/v1/overview")[0] == 503
    token_file.write_text("r" * 32, encoding="utf-8")
    assert call(srv, "/v1/overview")[0] == 401
    assert call(srv, "/v1/overview", token="r" * 32)[0] == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD",
                                    "TRACE"])
def test_write_methods_are_refused(server, method):
    srv, production, _ = server
    for path in ("/v1/jobs", f"/v1/jobs/{production['real_job']}", "/health"):
        status, _, headers, _ = call(srv, path, method=method)
        assert status == 405 and headers["Allow"] == "GET"


def test_every_response_is_no_store(server):
    srv, production, _ = server
    paths = (*DATA_ROUTES, "/health", "/v1/nope", f"/v1/jobs/{production['real_job']}",
             f"/v1/jobs/{production['real_job']}/context")
    for path in paths:
        status, _, headers, _ = call(srv, path)
        assert headers["Cache-Control"] == "no-store", path
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Content-Security-Policy"].startswith("default-src 'none'")
    for token in (None, "x" * 20):
        assert call(srv, "/v1/jobs", token=token)[2]["Cache-Control"] == "no-store"
    assert call(srv, "/v1/jobs", method="POST")[2]["Cache-Control"] == "no-store"


def test_unknown_routes_and_foreign_jobs_are_404(server, store):
    srv, *_ = server
    assert call(srv, "/v1/approve")[0] == 404
    assert call(srv, "/v1/jobs/../../registry.db")[0] == 404
    assert call(srv, "/v1/jobs/job-000000000000")[0] == 404
    assert call(srv, "/v1/jobs/not-a-job/context")[0] == 404


def test_operator_outside_the_pinned_allowlist_is_403(home, tmp_path, production):
    srv, _ = start(home.resolve(), tmp_path, principal="mallory", state_db=tmp_path / "state.db")
    try:
        assert call(srv, "/v1/overview")[0] == 403
        assert call(srv, "/health")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_missing_registry_is_503_and_nothing_is_created(tmp_path):
    empty = tmp_path / "no-home"
    srv, _ = start(empty, tmp_path)
    try:
        assert call(srv, "/v1/overview")[0] == 503
        assert not empty.exists()
    finally:
        srv.shutdown()
        srv.server_close()


# ---- read-only -----------------------------------------------------------------------------
def test_registry_and_ledger_are_opened_read_only(server, home, tmp_path):
    srv, production, _ = server
    before = snapshot_files(home)
    ledger = (tmp_path / "state.db").read_bytes()
    paths = (*DATA_ROUTES, f"/v1/jobs/{production['real_job']}",
             f"/v1/jobs/{production['real_job']}/context",
             f"/v1/jobs/{production['synthetic_job']}/context")
    for path in paths:
        assert call(srv, path)[0] == 200, path
    assert snapshot_files(home) == before  # no file created, changed or removed
    assert (tmp_path / "state.db").read_bytes() == ledger


def test_read_only_workspace_refuses_writes(ws, home):
    conn = sidecar.connect_read_only(home / "registry.db")
    try:
        ro = sidecar.ReadOnlyWorkspace(home, conn)
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO audit (at, actor, action, outcome) VALUES"
                         " ('t', 'x', 'y', 'z')")
        for call_ in (lambda: ro.audit("x", DEMO, "y", None, "z"), ro.handle_key,
                      lambda: ro.authorize("alice", DEMO, "list"),
                      lambda: ro.repin_config("alice", "d")):
            with pytest.raises(ReplyOpsError) as err:
                call_()
            assert err.value.code == "SIDECAR_READ_ONLY"
    finally:
        conn.close()
    with pytest.raises(sidecar.Unavailable):
        sidecar.connect_read_only(home / "absent.db")
    assert not (home / "absent.db").exists()


# ---- production drafting views -----------------------------------------------------------
SOURCE_TEXT = ("Any update?", "Could you confirm the delivery window", "Checking with the "
               "warehouse now.", "Dana Lee", "dana.lee@", "Delivery window", FUTURE_BODY)


def test_lists_never_carry_source_or_draft_text(server):
    srv, production, _ = server
    for path in DATA_ROUTES:
        _, body, _, raw = call(srv, path)
        text = raw.decode("utf-8")
        assert "Edited production reply." not in text, path
        assert FUTURE_BODY not in text, path
        if path != "/v1/jobs":
            for needle in SOURCE_TEXT:
                assert needle not in text, (path, needle)
    _, jobs, _, _ = call(srv, "/v1/jobs")
    by_id = {j["job_id"]: j for j in jobs["jobs"]}
    real = by_id[production["real_job"]]
    assert (real["mode"], real["input_class"]) == ("production", "real")
    assert real["approval_state"] == "STALE_REVISION" and real["revisions"] == 2
    assert real["snapshot_integrity"] == "verified" and real["approval_valid"] is False
    assert "evidence" not in real
    assert real["target_preview"]["subject"]
    assert real["target_preview"]["from"]
    assert "Any update?" in real["target_preview"]["body_preview"]
    assert FUTURE_BODY not in real["target_preview"]["body_preview"]
    synth = by_id[production["synthetic_job"]]
    assert synth["mode"] == "synthetic" and synth["approval_state"] == "AWAITING_REVIEW"
    assert synth["target_preview"]["subject"] and synth["target_preview"]["body_preview"]


def test_job_detail_has_revision_chain_reviews_and_draft_text(server):
    srv, production, _ = server
    status, detail, _, raw = call(srv, f"/v1/jobs/{production['real_job']}")
    assert status == 200 and detail["read_only"] is True and detail["send_blocked"] is True
    assert detail["approval_state"] == "STALE_REVISION"
    r1, r2 = detail["revisions"]
    assert r1["artifact_hash"] == production["r1"] and not r1["latest"] and r2["latest"]
    assert r2["writer"]["parent_hash"] == production["r1"]
    assert r2["body"] == "Edited production reply." and r1["body"]
    (review,) = r1["reviews"]
    assert review["decision"] == "approve" and review["binding_valid"] is True
    assert review["applies_to_latest"] is False and r2["reviews"] == []
    assert r1["writer"]["network"] is False and "plan" in r1["writer"]
    assert r1["writer"]["input_class"] == "real" and r1["blocked_actions"] == ["send_email"]
    # The detail view carries the draft, never the source message bodies.
    assert "Any update?" not in raw.decode("utf-8")
    assert FUTURE_BODY not in raw.decode("utf-8")


def test_context_view_is_point_in_time(server):
    srv, production, _ = server
    _, ctx, _, raw = call(srv, f"/v1/jobs/{production['real_job']}/context")
    assert ctx["available"] is True and ctx["mode"] == "production"
    assert ctx["matches_draft"] is True and ctx["excluded_later_messages"] == 1
    bodies = [m["body"] for m in ctx["messages"]]
    assert any("Any update?" in b for b in bodies) and ctx["messages"][-1]["target"] is True
    text = raw.decode("utf-8")
    assert FUTURE_BODY not in text and FUTURE not in text  # the later reply stays hidden
    assert all(m["sent_at"] <= ctx["cutoff"] for m in ctx["messages"])
    _, synth, _, _ = call(srv, f"/v1/jobs/{production['synthetic_job']}/context")
    assert synth["available"] is True and synth["mode"] == "synthetic"


def test_context_of_a_changed_source_is_refused(server, home):
    srv, production, _ = server
    records = next(home.rglob(f"private/{DEMO}/{production['real_dataset']}/records.jsonl"))
    records.write_bytes(records.read_bytes() + b"\n")
    _, ctx, _, raw = call(srv, f"/v1/jobs/{production['real_job']}/context")
    assert ctx["available"] is False and ctx["code"] == "SOURCE_CONTENT_CHANGED"
    assert "Any update?" not in raw.decode("utf-8")
    _, jobs, _, _ = call(srv, "/v1/jobs")
    real = next(j for j in jobs["jobs"] if j["job_id"] == production["real_job"])
    assert real["snapshot_integrity"] == "SOURCE_CONTENT_CHANGED"


def test_imports_are_metadata_only(server):
    srv, production, _ = server
    _, body, _, _ = call(srv, "/v1/imports")
    real = next(i for i in body["imports"] if i["dataset_id"] == production["real_dataset"])
    assert (real["input_class"], real["stage"], real["class_source"]) == (
        "real", "quarantined", "default")
    assert real["blocking_codes"] == ["REAL_INPUT_QUARANTINED"]
    assert {"record_count", "records_digest", "file_digest"} <= set(real)
    _, overview, _, _ = call(srv, "/v1/overview")
    assert overview["overview"]["account"]["account_id"] == DEMO
    assert overview["overview"]["counts"]["jobs"]["production/awaiting_review"] == 1
    assert overview["overview"]["baseline_active"] is True


# ---- learning views: no sealed or hidden content -----------------------------------------
@pytest.mark.skipif(pii.unavailable_reason() is not None,
                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")
def test_learning_views_expose_no_sealed_or_hidden_content(home, config, tmp_path):
    from phase4_fixtures import grant_learning_consent, learning_data

    from replyops import evaluation, optimizer, replay

    grant_learning_consent(config)
    lws = Workspace.open(home, config)
    try:
        data = learning_data(lws)
        replay.replay(lws, principal="alice", account_id=DEMO, dataset_id=data.dev)
        job = optimizer.optimize(lws, principal="alice", account_id=DEMO)
        report = evaluation.evaluate(lws, principal="bob", account_id=DEMO,
                                     job_id=job["job_id"], dataset_id=data.sealed)
        key = lws.handle_key().hex()
    finally:
        lws.close()
    hidden = []
    for name in ("references.jsonl", "cases.jsonl", "messages.jsonl"):
        for path in home.rglob(f"synthetic/{DEMO}/{data.sealed_snapshot}/{name}"):
            for line in path.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                message = item.get("message", item)
                if isinstance(message, dict) and message.get("body_text"):
                    hidden.append(message["body_text"])
    for path in home.rglob(f"synthetic/{DEMO}/{data.dev_snapshot}/references.jsonl"):
        hidden += [json.loads(x)["message"]["body_text"]
                   for x in path.read_text(encoding="utf-8").splitlines() if x]
    assert hidden
    srv, _ = start(home.resolve(), tmp_path)
    try:
        before = snapshot_files(home)
        out = {}
        for path in DATA_ROUTES:
            status, body, _, raw = call(srv, path)
            assert status == 200, path
            out[path] = body
            text = raw.decode("utf-8")
            assert key not in text
            for body_text in hidden:
                assert body_text not in text, path
        assert snapshot_files(home) == before
    finally:
        srv.shutdown()
        srv.server_close()
    (ev,) = out["/v1/learning/evaluations"]["evaluations"]
    assert ev["evaluation_id"] == report["evaluation_id"] and ev["decision"] == "reject"
    assert ev["report_integrity"] == "verified" and ev["report"]["ci95"] == report["ci95"]
    assert "cases" not in ev["report"]
    snaps = {s["dataset_id"]: s for s in out["/v1/learning/snapshots"]["snapshots"]}
    assert snaps[data.sealed]["sealed_test"] is True
    assert snaps[data.dev]["learning_eligible"] is True
    assert snaps[data.sealed]["learning_eligible"] is False
    conversions = out["/v1/learning/conversions"]["conversions"]
    assert {c["scope"] for c in conversions} == {"development", "sealed_test"}
    assert all("family_outcomes" not in c and "cases" not in c for c in conversions)
    (split,) = out["/v1/learning/splits"]["splits"]
    assert all(f["family"].startswith("fam-") for f in split["families"])
    (rpl,) = out["/v1/learning/replays"]["replays"]
    assert rpl["summary"]["leakage_free"] is True
    (opt,) = out["/v1/learning/optimizations"]["optimizations"]
    assert opt["job_id"] == job["job_id"] and opt["status"] == "completed"
    releases = out["/v1/learning/releases"]["releases"]
    assert releases["baseline_active"] is True and releases["releases"] == []
    audit = out["/v1/audit"]["audit"]
    assert audit and set(audit[0]) == {"event_id", "at", "actor", "action", "subject",
                                       "outcome", "code", "simulated"}


def test_token_file_lookup_order(tmp_path):
    explicit = tmp_path / "x.token"
    assert sidecar.resolve_token_file({"HERMES_EXT_SIDECAR_TOKEN_FILE": str(explicit),
                                       "HERMES_WEBUI_STATE_DIR": "s"}) == explicit
    assert sidecar.resolve_token_file({"HERMES_WEBUI_STATE_DIR": str(tmp_path)}) == (
        tmp_path / "sidecar-auth" / "replyops.token")
    assert sidecar.resolve_token_file({"HERMES_HOME": str(tmp_path)}) == (
        tmp_path / "webui" / "sidecar-auth" / "replyops.token")


def test_default_home_does_not_create_anything(tmp_path):
    target = tmp_path / "not-yet"
    assert sidecar.default_home({"REPLYOPS_HOME": str(target)}) == target
    assert not target.exists()


def test_an_unexpected_error_is_a_content_free_500(server, monkeypatch):
    def boom(self):
        raise ValueError("private detail that must not leak")
    monkeypatch.setattr(sidecar.ReplyOpsData, "imports", boom)
    status, body, _, raw = call(server[0], "/v1/imports")
    assert status == 500 and body == {"error": "internal error"}
    assert b"private detail" not in raw


def test_unreadable_token_file_is_503(server):
    srv, _, token_file = server
    token_file.unlink()
    token_file.mkdir()
    status, _, _, _ = call(srv, "/v1/overview")
    assert status == 503


def test_audit_lists_only_this_accounts_events(server, home):
    db = sqlite3.connect(home / "registry.db")
    columns = [r[1] for r in db.execute("PRAGMA table_info(audit)")]
    row = {c: None for c in columns if c != "event_id"}
    row.update(at="2026-01-01T00:00:00Z", actor="someone-else", action="config_pin",
               subject="other", outcome="pinned", simulated=0)
    db.execute(f"INSERT INTO audit ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
               list(row.values()))
    db.commit()
    db.close()
    status, body, _, _ = call(server[0], "/v1/audit")
    assert status == 200
    assert all(event["actor"] != "someone-else" for event in body["audit"])


def test_import_messages_view_checks_integrity(server, home):
    srv, production, _ = server
    ds = production["real_dataset"]
    status, body, headers, _ = call(srv, f"/v1/imports/{ds}/messages")
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert body["available"] is True and body["mode"] == "production"
    assert body["thread_count"] >= 1 and body["message_count"] >= 2
    first_msg = body["threads"][0]["messages"][0]
    assert {"message_id", "from", "to", "sent_at", "subject", "body"} <= set(first_msg)
    assert any("Any update?" in m["body"] for t in body["threads"] for m in t["messages"])
    assert call(srv, "/v1/imports/imp-000000000000/messages")[0] == 404
    assert call(srv, "/v1/imports/../bad/messages")[0] == 404

    records = next(home.rglob(f"private/{DEMO}/{ds}/records.jsonl"))
    records.write_bytes(records.read_bytes() + b"\n")
    status, changed, _, raw = call(srv, f"/v1/imports/{ds}/messages")
    assert status == 200 and changed["available"] is False
    assert changed["code"] == "DIGEST_MISMATCH"
    assert "Any update?" not in raw.decode("utf-8")


@pytest.mark.skipif(pii.unavailable_reason() is not None,
                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")
def test_snapshot_messages_allows_dev_and_blocks_sealed(home, config, tmp_path):
    from phase4_fixtures import grant_learning_consent, learning_data

    grant_learning_consent(config)
    lws = Workspace.open(home, config)
    try:
        data = learning_data(lws)
    finally:
        lws.close()
    sealed_bodies = []
    for name in ("messages.jsonl", "references.jsonl"):
        for path in home.rglob(f"synthetic/{DEMO}/{data.sealed_snapshot}/{name}"):
            for line in path.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                m = item.get("message", item)
                if isinstance(m, dict) and m.get("body_text"):
                    sealed_bodies.append(m["body_text"])
    assert sealed_bodies
    srv, _ = start(home.resolve(), tmp_path)
    try:
        status, dev_msgs, _, _ = call(srv, f"/v1/learning/snapshots/{data.dev_snapshot}/messages")
        assert status == 200 and dev_msgs["available"] is True
        assert dev_msgs["mode"] == "synthetic" and dev_msgs["thread_count"] >= 1
        assert dev_msgs["threads"][0]["messages"][0]["body"]

        status, sealed_snap, _, raw1 = call(
            srv, f"/v1/learning/snapshots/{data.sealed_snapshot}/messages")
        assert status == 200 and sealed_snap["available"] is False
        assert sealed_snap["code"] == "SEALED_TEST_RESTRICTED"
        status, sealed_imp, _, raw2 = call(srv, f"/v1/imports/{data.sealed}/messages")
        assert status == 200 and sealed_imp["available"] is False
        assert sealed_imp["code"] == "SEALED_TEST_RESTRICTED"
        for text in (raw1.decode("utf-8"), raw2.decode("utf-8")):
            for needle in sealed_bodies:
                assert needle not in text
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.skipif(pii.unavailable_reason() is not None,
                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")
def test_replay_detail_shows_dev_draft_and_ref_and_hides_sealed(home, config, tmp_path):
    from phase4_fixtures import grant_learning_consent, learning_data

    from replyops import replay

    grant_learning_consent(config)
    lws = Workspace.open(home, config)
    try:
        data = learning_data(lws)
        dev_rep = replay.replay(lws, principal="alice", account_id=DEMO, dataset_id=data.dev)
        sealed_rep = replay.replay(lws, principal="bob", account_id=DEMO, dataset_id=data.sealed,
                                   sealed_evaluation=True)
    finally:
        lws.close()
    sealed_refs = [
        json.loads(x)["message"]["body_text"]
        for p in home.rglob(f"synthetic/{DEMO}/{data.sealed_snapshot}/references.jsonl")
        for x in p.read_text(encoding="utf-8").splitlines() if x
    ]
    assert sealed_refs
    srv, _ = start(home.resolve(), tmp_path)
    try:
        status, dev_view, _, _ = call(srv, f"/v1/learning/replays/{dev_rep['replay_id']}")
        assert status == 200 and dev_view["available"] is True
        assert dev_view["cases"]
        assert all(c["split"] in ("train", "validation") for c in dev_view["cases"])
        assert all(c["draft_body"] and c["reference_body"] for c in dev_view["cases"])
        assert all("reference_token_f1" in c and "prohibited_claim_codes" in c
                   for c in dev_view["cases"])

        status, sealed_view, _, raw = call(srv, f"/v1/learning/replays/{sealed_rep['replay_id']}")
        assert status == 200 and sealed_view["available"] is False
        assert sealed_view["code"] == "SEALED_TEST_RESTRICTED"
        text = raw.decode("utf-8")
        for needle in sealed_refs:
            assert needle not in text
        assert call(srv, "/v1/learning/replays/rpl-000000000000")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_triage_eval_view_with_and_without_labels(ws, store, home, tmp_path):
    _, receipt = import_csv(ws, rows_with_future_reply())
    drafted = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=receipt["dataset_id"], thread_id=THREAD_ROOT,
                                   message_id=TARGET, program="triage_reply")
    store.conn.close()
    state_db = tmp_path / "state.db"
    srv, _ = start(home.resolve(), tmp_path, state_db=state_db)
    try:
        status, body, _, _ = call(srv, "/v1/triage")
        assert status == 200
        t = body["triage"]
        assert t["labels_configured"] is False and t["total_triage_jobs"] == 1
        assert t["labeled_jobs"] == 0 and t["priority_accuracy"] is None
        assert t["rows"][0]["job_id"] == drafted["job_id"]
        assert t["rows"][0]["predicted_priority"] in ("low", "medium", "high")
    finally:
        srv.shutdown()
        srv.server_close()

    pred_p = drafted["draft"]["writer"]["priority"]
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(json.dumps({
        "schema": "replyops.helpdesk_labels/1",
        "labels": {TARGET: {"priority": pred_p, "queue": "technical_support"}},
    }), encoding="utf-8")
    srv2, _ = start(home.resolve(), tmp_path, state_db=state_db, labels_file=labels_path)
    try:
        status, body, _, _ = call(srv2, "/v1/triage")
        assert status == 200
        t = body["triage"]
        assert t["labels_configured"] is True and t["labels_loaded"] is True
        assert t["labeled_jobs"] == 1 and t["priority_accuracy"] == 1.0
        assert t["rows"][0]["gold_priority"] == pred_p
        assert t["rows"][0]["gold_tag"] == "Technical Support"
        assert t["priority_confusion"] == [
            {"gold": pred_p, "predicted": pred_p, "count": 1, "correct": True}]
        assert len(t["tag_confusion"]) == 1
    finally:
        srv2.shutdown()
        srv2.server_close()


@pytest.mark.skipif(pii.unavailable_reason() is not None,
                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")
def test_conversion_detail_shows_spec_fictional_gates_and_source_and_blocks_sealed(
        home, config, tmp_path):
    from phase4_fixtures import grant_learning_consent, learning_data

    grant_learning_consent(config)
    lws = Workspace.open(home, config)
    try:
        data = learning_data(lws)
        convs = {
            r["scope"]: r["conversion_id"]
            for r in lws.conn.execute("SELECT conversion_id, scope FROM conversions").fetchall()
        }
    finally:
        lws.close()
    sealed_bodies = [
        json.loads(x)["body_text"]
        for p in home.rglob(f"synthetic/{DEMO}/{data.sealed_snapshot}/messages.jsonl")
        for x in p.read_text(encoding="utf-8").splitlines() if x
    ]
    assert sealed_bodies
    srv, _ = start(home.resolve(), tmp_path)
    try:
        before = snapshot_files(home)
        status, dev_view, headers, _ = call(
            srv, f"/v1/learning/conversions/{convs['development']}")
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert dev_view["available"] is True and dev_view["scope"] == "development"
        assert dev_view["cases"]
        c0 = dev_view["cases"][0]
        assert c0["spec"] and c0["fictional_thread"] and c0["gate_outcome"] == "accepted"
        assert c0["source_thread"] and c0["source_thread"][0]["body"]
        assert snapshot_files(home) == before  # strictly read-only

        status, sealed_view, _, raw = call(
            srv, f"/v1/learning/conversions/{convs['sealed_test']}")
        assert status == 200 and sealed_view["available"] is False
        assert sealed_view["code"] == "SEALED_TEST_RESTRICTED"
        text = raw.decode("utf-8")
        for needle in sealed_bodies:
            assert needle not in text
        assert call(srv, "/v1/learning/conversions/conv-000000000000")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


# ---- W4: rendering safety and comprehensive sealed-test isolation --------------------------
def test_panel_js_uses_text_content_only_no_inner_html_or_content_links():
    import re
    import shutil
    import subprocess

    repo = Path(__file__).resolve().parents[3]
    js_path = repo / "external" / "hermes-webui" / "extensions" / "replyops" / "replyops.js"
    src = js_path.read_text(encoding="utf-8")
    # Strip block and line comments before checking for unsafe DOM sinks.
    no_comments = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    no_comments = re.sub(r"//[^\n]*", "", no_comments)
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                      "eval(", "new Function", "setAttribute('href'", 'setAttribute("href"',
                      "href:", "javascript:"):
        assert forbidden not in no_comments, f"Unsafe DOM sink in replyops.js: {forbidden}"
    assert "node.textContent" in no_comments

    # Verify in Node that rendering an HTML/XSS payload via textContent escapes it as text.
    node = shutil.which("node")
    if node:
        script = (
            "const payload = '<img src=x onerror=alert(1)><script>alert(1)</script>';\n"
            "const escapeHtml = (s) => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')"
            ".replace(/>/g,'&gt;').replace(/\"/g,'&quot;');\n"
            "class FakeNode { constructor(t){ this.tag=t; this._text=''; this.children=[]; }"
            " set textContent(v){ this._text=String(v); }"
            " get textContent(){ return this._text; }"
            " setAttribute(){}"
            " appendChild(c){ this.children.push(c); }"
            " toHTML(){ return '<'+this.tag+'>'+escapeHtml(this._text)"
            "+this.children.map(c=>c.toHTML()).join('')+'</'+this.tag+'>'; } }\n"
            "const pre = new FakeNode('pre');\n"
            "pre.textContent = payload;\n"
            "const out = pre.toHTML();\n"
            "if (out.includes('<script>') || out.includes('<img ')) process.exit(1);\n"
            "if (!out.includes('&lt;script&gt;') || !out.includes('&lt;img ')) process.exit(2);\n"
        )
        res = subprocess.run([node, "-e", script], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr


def test_html_payload_in_email_has_safe_headers_and_stays_data(ws, store, home, tmp_path):
    xss = "<img src=x onerror=alert(1)><script>alert(1)</script>"
    rows = rows_with_future_reply()
    for row in rows:
        if row["Message-ID"] == TARGET:
            row["Subject"] = f"Help {xss}"
            row["Body"] = f"Body with {xss} inside."
    _, receipt = import_csv(ws, rows)
    drafted = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=receipt["dataset_id"], thread_id=THREAD_ROOT,
                                   message_id=TARGET)
    store.conn.close()
    srv, _ = start(home.resolve(), tmp_path, state_db=tmp_path / "state.db")
    try:
        for path in (
            f"/v1/imports/{receipt['dataset_id']}/messages",
            "/v1/jobs",
            f"/v1/jobs/{drafted['job_id']}/context",
        ):
            status, body, headers, _ = call(srv, path)
            assert status == 200, path
            assert headers["Content-Type"].startswith("application/json")
            assert headers["Cache-Control"] == "no-store"
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert headers["Content-Security-Policy"].startswith("default-src 'none'")
            assert call(srv, path, token=None)[0] == 401
            assert call(srv, path, method="POST")[0] == 405
            assert xss in json.dumps(body)
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.skipif(pii.unavailable_reason() is not None,
                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")
def test_sealed_test_content_never_appears_in_any_route(home, config, tmp_path):
    from phase4_fixtures import grant_learning_consent, learning_data

    from replyops import evaluation, optimizer, replay

    grant_learning_consent(config)
    lws = Workspace.open(home, config)
    try:
        data = learning_data(lws)
        dev_rpl = replay.replay(lws, principal="alice", account_id=DEMO, dataset_id=data.dev)
        sealed_rpl = replay.replay(lws, principal="bob", account_id=DEMO, dataset_id=data.sealed,
                                   sealed_evaluation=True)
        job = optimizer.optimize(lws, principal="alice", account_id=DEMO)
        evaluation.evaluate(lws, principal="bob", account_id=DEMO,
                            job_id=job["job_id"], dataset_id=data.sealed)
        convs = {
            r["scope"]: r["conversion_id"]
            for r in lws.conn.execute("SELECT conversion_id, scope FROM conversions").fetchall()
        }
        key = lws.handle_key().hex()
    finally:
        lws.close()
    sealed_needles = []
    for name in ("messages.jsonl", "references.jsonl"):
        for path in home.rglob(f"synthetic/{DEMO}/{data.sealed_snapshot}/{name}"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                item = json.loads(line)
                m = item.get("message", item)
                if isinstance(m, dict) and m.get("body_text"):
                    sealed_needles.append(m["body_text"])
    assert sealed_needles
    all_routes = (
        *DATA_ROUTES,
        f"/v1/imports/{data.sealed}/messages",
        f"/v1/learning/snapshots/{data.sealed_snapshot}/messages",
        f"/v1/learning/conversions/{convs['sealed_test']}",
        f"/v1/learning/replays/{sealed_rpl['replay_id']}",
        f"/v1/learning/replays/{dev_rpl['replay_id']}",
        f"/v1/learning/conversions/{convs['development']}",
        f"/v1/learning/snapshots/{data.dev_snapshot}/messages",
    )
    srv, _ = start(home.resolve(), tmp_path)
    try:
        for path in all_routes:
            status, _, headers, raw = call(srv, path)
            assert status == 200, path
            assert headers["Cache-Control"] == "no-store"
            text = raw.decode("utf-8")
            assert key not in text, path
            for needle in sealed_needles:
                assert needle not in text, (path, needle)
    finally:
        srv.shutdown()
        srv.server_close()



def test_an_unreadable_ledger_is_503_not_an_empty_job_list(server, monkeypatch):
    """Found on real Hermes in Docker: a WAL ledger on a read-only mount could not create its
    -shm file, the OperationalError was taken for a pre-ReplyOps ledger and /v1/jobs showed
    no jobs at all."""
    real = sidecar.read_only_store

    class Failing:
        def __init__(self, store):
            self._store = store
            self.conn = self

        def execute(self, sql, *args):
            if "FROM jobs" in sql:
                raise sqlite3.OperationalError("unable to open database file")
            return self._store.conn.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._store, name)

    monkeypatch.setattr(sidecar, "read_only_store", lambda conn: Failing(real(conn)))
    status, body, _, _ = call(server[0], "/v1/jobs")
    assert status == 503 and body == {"error": "job ledger unavailable"}
