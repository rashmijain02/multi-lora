# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""The ReplyOps API: one catalog for HTTP and in-process clients, scopes, and drafting runs
(model allowlist, the CLI's drafting path, one run at a time, cancellation between threads)."""

from __future__ import annotations

import http.client
import json
import socket
import threading

import pytest
from conftest import DEMO, THREAD_ROOT, import_csv, thread_rows

from replyops import api, cli, runner, sidecar, triage_reply

TOKEN = "r" * 32
REAL_CONNECT = socket.socket.connect
PROFILE = "ro-demo"


def call(server, path, method="GET", body=None, token=TOKEN, content_type="application/json"):
    host, port = server.server_address[:2]
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(10)
    REAL_CONNECT(sock, (host, port))  # loopback test client only
    conn = http.client.HTTPConnection(host, port, timeout=10)
    conn.sock = sock
    headers = {sidecar.TOKEN_HEADER: token} if token is not None else {}
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        headers["Content-Type"] = content_type
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, (json.loads(raw) if raw else None)


def two_threads() -> list[dict[str, str]]:
    first = thread_rows()
    second = [{**row,
               "Message-ID": row["Message-ID"].replace("<m", "<n"),
               "In-Reply-To": row.get("In-Reply-To", "").replace("<m", "<n"),
               "Date": row["Date"].replace("2026-11-0", "2026-11-1"),
               "Subject": row["Subject"].replace("Delivery window", "Invoice copy"),
               "Body": row["Body"] + " (invoice)"} for row in first]
    return first + second


@pytest.fixture
def real_dataset(ws, store):
    _, receipt = import_csv(ws, two_threads())
    store.conn.close()
    return receipt["dataset_id"]


def config_for(home, tmp_path, *, principal="alice", scopes=("read", "draft"),
               models=("fake",), max_limit=5):
    token_file = tmp_path / "webui" / "sidecar-auth" / "replyops.token"
    return api.ApiConfig(profile=PROFILE, home=home.resolve(), token_file=token_file,
                         principal=principal, state_db=tmp_path / "state.db",
                         scopes=frozenset(scopes), models=models, max_limit=max_limit)


def start(home, tmp_path, *, lm_factory=runner.resolve_lm, write_token=True, **kwargs):
    config = config_for(home, tmp_path, **kwargs)
    config.token_file.parent.mkdir(parents=True, exist_ok=True)
    if write_token:
        config.token_file.write_text(TOKEN, encoding="utf-8")
    manager = runner.RunManager(config, lm_factory=lm_factory) if "draft" in config.scopes \
        else None
    srv = api.make_server(config, port=0, manager=manager)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, manager


@pytest.fixture
def served(home, tmp_path, real_dataset):
    srv, manager = start(home, tmp_path)
    yield srv, manager, real_dataset
    srv.shutdown()
    srv.server_close()


def batch(dataset_id, **extra):
    return {"dataset_id": dataset_id, "program": "triage_reply", "lm": "fake",
            "scope": "batch", "limit": 2} | extra


# ---- catalog, transport and scopes ---------------------------------------------------------
def test_catalog_names_paths_and_scopes_are_unique_and_known():
    names = [op.name for op in api.CATALOG]
    assert len(names) == len(set(names))
    assert {(op.method, op.path) for op in api.CATALOG}.__len__() == len(api.CATALOG)
    assert {op.scope for op in api.CATALOG} == set(api.SCOPES)
    assert all(op.method == "GET" for op in api.CATALOG if op.scope == "read")


@pytest.mark.parametrize("host", ["0.0.0.0", "", "192.168.1.10", "localhost"])
def test_non_loopback_bind_is_refused(home, tmp_path, host):
    with pytest.raises(ValueError):
        api.make_server(config_for(home, tmp_path), port=0, host=host)


@pytest.mark.parametrize("change", [{"models": ("gpt-4",)}, {"models": ("litellm/",)},
                                    {"scopes": ("draft",)}, {"scopes": ("read", "admin")},
                                    {"max_limit": 0}])
def test_invalid_server_configuration_is_refused(home, tmp_path, change):
    with pytest.raises(ValueError):
        api.make_server(config_for(home, tmp_path, **change), port=0)


def test_health_is_data_free_and_routes_need_the_token(home, tmp_path, real_dataset):
    srv, _ = start(home, tmp_path, write_token=False)
    try:
        assert call(srv, "/health", token=None) == (200, {"ok": True, "extension": "replyops"})
        assert call(srv, "/v1/runs/options")[0] == 503  # consent not granted: no token file
        (tmp_path / "webui" / "sidecar-auth" / "replyops.token").write_text(
            TOKEN, encoding="utf-8")
        assert call(srv, "/v1/runs/options", token="wrong-token-wrong-token")[0] == 401
        assert call(srv, "/v1/runs", "POST", batch(real_dataset), token=None)[0] == 401
        assert call(srv, "/v1/runs/options")[0] == 200
        assert call(srv, "/v1/runs", "DELETE")[0] == 405
    finally:
        srv.shutdown()
        srv.server_close()


def test_read_only_server_refuses_runs(home, tmp_path, real_dataset):
    srv, _ = start(home, tmp_path, scopes=("read",))
    try:
        assert call(srv, "/v1/runs") == (403, {"error": "SCOPE_NOT_ENABLED"})
        status, _ = call(srv, "/v1/runs", "POST", batch(real_dataset))
        assert status == 405  # a read-only server answers GET only
        assert call(srv, "/v1/overview")[0] == 200
        described = call(srv, "/v1/api")[1]
        assert described["scopes_enabled"] == ["read"]
        assert {"runs.start", "jobs.list"} <= {op["name"] for op in described["operations"]}
    finally:
        srv.shutdown()
        srv.server_close()


def test_options_list_allowed_models_and_draftable_datasets(served, monkeypatch):
    srv, _, dataset_id = served
    monkeypatch.delenv(runner.LITELLM_KEY_ENV, raising=False)
    status, body = call(srv, "/v1/runs/options")
    assert status == 200 and body["account_id"] == DEMO
    assert body["models"] == [{"id": "fake", "network": False}]
    assert body["key_configured"] is False and body["max_limit"] == 5
    assert [(d["dataset_id"], d["mode"]) for d in body["datasets"]] == [
        (dataset_id, "production")]


def test_models_from_the_proxy_extend_the_allowlist(home, tmp_path, real_dataset, monkeypatch):
    calls = []

    def fetch():
        calls.append(1)
        return ["claude-haiku-5.5", "gpt-5", "bad name"]  # an invalid name is dropped

    config = config_for(home, tmp_path)
    config = api.ApiConfig(**{**config.__dict__, "models_from_proxy": True})
    config.token_file.parent.mkdir(parents=True, exist_ok=True)
    config.token_file.write_text(TOKEN, encoding="utf-8")
    ctx = api.make_context(config)
    ctx.catalog._fetch = fetch
    srv = api.make_server(config, port=0, manager=ctx.manager)
    srv.RequestHandlerClass.ctx = ctx
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        body = call(srv, "/v1/runs/options")[1]
        assert [m["id"] for m in body["models"]] == [
            "fake", "litellm/claude-haiku-5.5", "litellm/gpt-5"]
        assert body["proxy_error"] is None and "proxy" in body["models_source"]
        assert call(srv, "/v1/runs/options")[0] == 200 and len(calls) == 1  # cached
        assert call(srv, "/v1/runs", "POST", batch(real_dataset, lm="litellm/other")) == (
            400, {"error": "MODEL_NOT_ALLOWED"})  # still only what the proxy serves
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_proxy_failure_keeps_the_server_allowlist():
    def fail():
        raise api.ReplyOpsError("LM_CALL_FAILED", "down")

    catalog = runner.ModelCatalog(("fake",), from_proxy=True, fetch=fail)
    assert catalog.models() == ["fake"] and catalog.error == "LM_CALL_FAILED"
    assert runner.ModelCatalog(("fake",), fetch=fail).models() == ["fake"]  # proxy off


# ---- run request validation ----------------------------------------------------------------
@pytest.mark.parametrize(("change", "code"), [
    ({"lm": "litellm/claude-opus-5.5"}, "MODEL_NOT_ALLOWED"),
    ({"limit": 6}, "INVALID_LIMIT"),
    ({"limit": 0}, "INVALID_LIMIT"),
    ({"limit": True}, "INVALID_LIMIT"),
    ({"program": "unknown"}, "PROGRAM_NOT_CONFIGURED"),
    ({"scope": "all"}, "INVALID_SCOPE"),
    ({"dataset_id": "../etc"}, "INVALID_DATASET"),
    ({"api_base": "http://evil"}, "UNKNOWN_FIELD"),
    ({"thread_id": THREAD_ROOT}, "UNKNOWN_FIELD"),
])
def test_invalid_run_requests_are_refused(served, change, code):
    srv, manager, dataset_id = served
    assert call(srv, "/v1/runs", "POST", batch(dataset_id) | change) == (400, {"error": code})
    assert manager.list() == []


def test_json_body_is_required(served):
    srv, _, dataset_id = served
    status, body = call(srv, "/v1/runs", "POST", json.dumps(batch(dataset_id)).encode(),
                        content_type="text/plain")
    assert (status, body) == (415, {"error": "JSON_REQUIRED"})
    assert call(srv, "/v1/runs", "POST", b"{not json")[0] == 400


def test_a_non_operator_is_refused_before_a_run_starts(home, tmp_path, real_dataset):
    srv, manager = start(home, tmp_path, principal="mallory")
    try:
        status, body = call(srv, "/v1/runs", "POST", batch(real_dataset))
        assert status == 409 and body["error"]
        assert manager.list() == []
    finally:
        srv.shutdown()
        srv.server_close()


# ---- runs ---------------------------------------------------------------------------------
def test_batch_run_drafts_through_the_cli_path_and_reuses_jobs(served, tmp_path):
    from hermes_plugin.store import open_store

    srv, manager, dataset_id = served
    status, body = call(srv, "/v1/runs", "POST", batch(dataset_id))
    assert status == 202
    run = manager.wait(body["run"]["run_id"])
    assert run["status"] == "completed" and run["error"] is None
    assert run["counts"] == {"total": 2, "done": 2, "drafted": 2, "new_jobs": 2, "failed": {}}
    assert run["network"] is False
    store = open_store(tmp_path / "state.db")
    try:
        for item in run["items"]:
            draft = store.latest_draft(item["job_id"])
            assert item["status"] == "awaiting_review"
            assert draft["writer"]["lm"] == "fake"
            assert draft["writer"]["program"] == triage_reply.PROGRAM_ID
    finally:
        store.conn.close()
    assert call(srv, f"/v1/runs/{run['run_id']}")[1]["run"]["status"] == "completed"
    # The new jobs are visible through the read operations of the same API.
    jobs = call(srv, "/v1/jobs")[1]["jobs"]
    assert {item["job_id"] for item in run["items"]} <= {j["job_id"] for j in jobs}
    assert all(j["lm"] == "fake" for j in jobs)
    # Same dataset, program and model: the existing jobs are reused, no new drafts.
    again = manager.wait(call(srv, "/v1/runs", "POST", batch(dataset_id))[1]["run"]["run_id"])
    assert again["counts"]["new_jobs"] == 0 and again["counts"]["drafted"] == 2
    assert [r["run_id"] for r in call(srv, "/v1/runs")[1]["runs"]] == [
        again["run_id"], run["run_id"]]


def test_thread_run_drafts_one_thread(served):
    srv, manager, dataset_id = served
    request = {"dataset_id": dataset_id, "program": "plan_write", "lm": "fake",
               "scope": "thread", "thread_id": THREAD_ROOT}
    run = manager.wait(call(srv, "/v1/runs", "POST", request)[1]["run"]["run_id"])
    assert run["status"] == "completed"
    assert run["counts"]["total"] == 1 and run["counts"]["drafted"] == 1


def test_unknown_thread_fails_the_item_with_a_code(served):
    srv, manager, dataset_id = served
    request = {"dataset_id": dataset_id, "lm": "fake", "scope": "thread",
               "thread_id": "<missing@mailbox.replyops.test>"}
    run = manager.wait(call(srv, "/v1/runs", "POST", request)[1]["run"]["run_id"])
    assert run["counts"]["drafted"] == 0 and run["items"][0]["error"]


def test_one_run_at_a_time_and_cancel_between_threads(home, tmp_path, real_dataset):
    gate, entered = threading.Event(), threading.Event()

    def slow(prompt):
        entered.set()
        gate.wait(10)
        return triage_reply.fake_triage_text(prompt)

    srv, manager = start(home, tmp_path,
                         lm_factory=lambda program, name: triage_reply.FakeTriageLM(slow))
    try:
        run_id = call(srv, "/v1/runs", "POST", batch(real_dataset))[1]["run"]["run_id"]
        assert entered.wait(10)
        assert call(srv, "/v1/runs", "POST", batch(real_dataset)) == (
            409, {"error": "RUN_IN_PROGRESS"})
        assert call(srv, f"/v1/runs/{run_id}/cancel", "POST", {})[1]["run"][
            "cancel_requested"] is True
        gate.set()
        run = manager.wait(run_id)
        assert run["status"] == "cancelled"
        assert run["counts"]["done"] == 1 and run["counts"]["total"] == 2
        assert call(srv, "/v1/runs/run-000000000000")[0] == 404
    finally:
        gate.set()
        srv.shutdown()
        srv.server_close()


# ---- in-process client: the CLI dispatches through the same catalog --------------------------
def test_cli_api_calls_the_same_operations_in_process(home, tmp_path, real_dataset, ws):
    out: list[str] = []

    def store():
        from hermes_plugin.store import open_store

        return open_store(tmp_path / "state.db")

    cc = cli.CommandContext(profile=PROFILE, principal="alice",
                            workspace_factory=lambda verify_config=True: ws,
                            store_factory=store, out=out.append, home=home)
    parser = __import__("argparse").ArgumentParser()
    cli.setup_parser(parser)
    body = json.dumps(batch(real_dataset, limit=1))
    assert cli.dispatch(cc, parser.parse_args(["api", "runs.start", "--json", body])) == 0
    started = json.loads(out[-1])
    assert started["status"] == 200 and started["run"]["status"] == "completed"
    assert cli.dispatch(cc, parser.parse_args(["api", "jobs.list"])) == 0
    jobs = json.loads(out[-1])["jobs"]
    assert started["run"]["items"][0]["job_id"] in {j["job_id"] for j in jobs}
    assert cli.dispatch(cc, parser.parse_args(["api", "runs.get", "run-000000000000"])) == 2
