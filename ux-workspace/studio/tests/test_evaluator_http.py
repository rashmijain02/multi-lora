"""Evaluator HTTP surface: per-caller inbound tokens and scopes (contracts §9), strict routes.

The evaluator generates one inbound token per caller (control, projects, connector) into its
own secret directory. Each caller may use only its listed endpoints; anything else is 403, an
unknown token 401. Only POST/GET exist.
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
EVALUATOR_DIR = REPO / "ux-workspace" / "studio" / "evaluator"
if str(EVALUATOR_DIR) not in sys.path:
    sys.path.insert(0, str(EVALUATOR_DIR))

import evaluator_service as es
from test_evaluator import (
    HEADING_ID,
    PRJ,
    R0,
    R1,
    RUN,
    STARTER,
    WORKSHOP6,
    FakeNpm,
    FakeProjects,
    FakeRunner,
    make_export,
    page,
)

HEADER = "X-Studio-Service-Token"


@pytest.fixture
def svc(tmp_path: Path):
    snapshots = tmp_path / "snap"
    (snapshots / PRJ / R1).mkdir(parents=True)
    (snapshots / PRJ / R1 / "index.html").write_text(page("Changed"), encoding="utf-8")
    starter = snapshots / "starters" / "review-panel" / STARTER
    starter.mkdir(parents=True)
    (starter / "index.html").write_text(page("Review panel"), encoding="utf-8")
    (starter / "starter.json").write_text(json.dumps({"heading_id": HEADING_ID}), "utf-8")
    projects, runner = FakeProjects(), FakeRunner(tmp_path / "exports")
    projects.add(PRJ, [R0, R1])
    runner.add(make_export())
    config = es.EvaluatorConfig(state_db=tmp_path / "state" / "e.sqlite3",
                                secret_dir=tmp_path / "secret", snapshots_dir=snapshots,
                                exports_dir=tmp_path / "exports", workshop6=WORKSHOP6,
                                npm_bin="npm", work_dir=tmp_path / "work")
    service = es.EvaluatorService(config, runner=runner, projects=projects, run_command=FakeNpm())
    service.startup()
    server = es.make_server(service, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    tokens = {c: (config.secret_dir / c / f"inbound-token-{c}").read_text("utf-8").strip()
              for c in es.CALLER_SCOPES}
    yield server.server_address[1], tokens, config, service
    server.shutdown()
    server.server_close()


def call(port: int, method: str, path: str, token: str | None = None,
         body: Any = None, key: str | None = None) -> tuple[int, dict[str, Any]]:
    headers = {}
    if token is not None:
        headers[HEADER] = token
    if key is not None:
        headers["Idempotency-Key"] = key
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=30)) as conn:
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else {})


def test_tokens_are_generated_per_caller_and_distinct(svc):
    _, tokens, _, _ = svc
    assert set(tokens) == {"control", "projects", "connector"}
    assert len(set(tokens.values())) == 3 and all(len(t) >= 32 for t in tokens.values())


def test_health_needs_no_token_but_everything_else_does(svc):
    port, _, _, _ = svc
    assert call(port, "GET", "/health")[0] == 200
    assert call(port, "GET", "/v1/status")[0] == 401
    assert call(port, "GET", "/v1/status", "wrong")[0] == 401


def test_control_scope(svc):
    port, tokens, _, service = svc
    t = tokens["control"]
    status, queued = call(port, "POST", "/v1/checks", t,
                          {"check_id": "presentation-heading",
                           "subject": {"project_id": PRJ, "revision": R1}}, key="key-http-0001")
    assert status == 202
    service.process_pending()
    status, v = call(port, "GET", f"/v1/checks/{queued['evaluation_id']}", t)
    assert status == 200 and v["status"] == "pass"
    status, listing = call(port, "GET", f"/v1/checks?project_id={PRJ}&revision={R1}", t)
    assert status == 200 and listing["summary"] == "pass"
    assert call(port, "GET", f"/v1/checks?run_id={RUN}", t)[0] == 200
    assert call(port, "GET", f"/v1/eligibility?project_id={PRJ}&revision={R1}&run_id={RUN}", t)[0] == 200
    assert call(port, "GET", "/v1/status", t)[0] == 200
    assert call(port, "POST", f"/v1/subjects/{PRJ}/deleted", t, {}, key="key-http-0002")[0] == 403


def test_post_requires_idempotency_key(svc):
    port, tokens, _, _ = svc
    status, payload = call(port, "POST", "/v1/checks", tokens["control"],
                           {"check_id": "safety-negative-control", "subject": {}})
    assert (status, payload["error"]) == (400, "idempotency_key_required")


def test_projects_scope_is_deletion_mark_only(svc):
    port, tokens, _, _ = svc
    t = tokens["projects"]
    assert call(port, "POST", "/v1/checks", t, {"check_id": "safety-negative-control",
                                                 "subject": {}}, key="key-http-0003")[0] == 403
    assert call(port, "GET", "/v1/status", t)[0] == 403
    status, payload = call(port, "POST", f"/v1/subjects/{PRJ}/deleted", t, {},
                           key="key-http-0004")
    assert status == 200 and payload["project_id"] == PRJ
    assert call(port, "POST", "/v1/subjects/not-a-project/deleted", t, {},
                key="key-http-0005")[0] == 404


def test_connector_scope_is_read_only(svc):
    port, tokens, _, _ = svc
    t = tokens["connector"]
    assert call(port, "GET", f"/v1/checks?project_id={PRJ}&revision={R1}", t)[0] == 200
    assert call(port, "GET", f"/v1/eligibility?project_id={PRJ}&revision={R1}&run_id={RUN}", t)[0] == 200
    assert call(port, "POST", "/v1/checks", t, {"check_id": "safety-negative-control",
                                                 "subject": {}}, key="key-http-0006")[0] == 403


def test_other_methods_and_paths(svc):
    port, tokens, _, _ = svc
    t = tokens["control"]
    assert call(port, "PUT", "/v1/checks", t)[0] == 405
    assert call(port, "DELETE", "/v1/checks/evl-000000000000", t)[0] == 405
    assert call(port, "GET", "/v1/checks/evl-000000000000", t)[0] == 404
    assert call(port, "GET", "/v1/nope", t)[0] == 404
    assert call(port, "GET", "/v1/checks?project_id=x", t)[0] == 400
