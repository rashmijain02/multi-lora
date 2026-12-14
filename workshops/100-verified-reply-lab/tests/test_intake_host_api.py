import json
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest
from test_host import OTHER, OTHER_TOKEN, PERSONA, TOKEN, make_env

from verified_reply.host import NotFound, Refused
from verified_reply.intake.accesslog import AccessLog, IntakeDelivery
from verified_reply.intake.facts import Attachment, MessageFacts
from verified_reply.intake.gate import RouteDecision
from verified_reply.intake.store import GateStore
from verified_reply.service import make_server

ROUTES = {"0001-draft": "drafting", "0002-summary": "summary", "0003-file": "file",
          "0004-hold": "hold", "0005-quarantine": "quarantine", "0006-human": "human"}


def key(stem, owner="priya"):
    return f"mini:{owner}:{stem}"


def seed(path):
    store = GateStore(path)
    items = []
    for day, stem in enumerate(ROUTES, start=1):
        facts = MessageFacts(
            message_key=key(stem), owner="priya", source="mini", date=f"2026-03-0{day}T09:00:00Z",
            subject=f"Subject {stem}", sender_address="a@acme.example",
            sender_domain="acme.example",
            attachments=(Attachment("pdf", 10), Attachment("docx", 20)))
        items.append((facts, f"Body of {stem}"))
    items.append((MessageFacts(message_key=key("0001-other", "lucas"), owner="lucas",
                               source="mini", date="2026-03-01T09:00:00Z"), "Lucas body"))
    store.put_messages(items)
    decisions = [RouteDecision(key(stem), "priya", route, "Builds" if route == "file" else None,
                               f"rule-{route}", 1, f"because {route}",
                               ("docx",) if route in ("drafting", "summary") else ())
                 for stem, route in ROUTES.items()]
    decisions.append(RouteDecision(key("0001-other", "lucas"), "lucas", "drafting", None,
                                   "rule-drafting", 1, "lucas mail"))
    store.put_decisions(decisions, rule_version=1)
    store.close()


@pytest.fixture
def host(tmp_path):
    path = tmp_path / "gate.sqlite3"
    seed(path)
    host = make_env(tmp_path)[0]
    host.intake = IntakeDelivery(path)
    host.intake_owners = {PERSONA: "priya", OTHER: "lucas"}
    return host, path


def test_next_returns_only_admitted_mail_once_and_logs_it(host):
    host, path = host
    first = host.intake_next(TOKEN)
    second = host.intake_next(TOKEN)
    assert host.intake_next(TOKEN) == {"delivered": False, "message": None}
    assert [first["route"], second["route"]] == ["drafting", "summary"]
    assert first["may_draft"] is True and second["may_draft"] is False
    for item in (first, second):
        assert item["withheld_attachments"] == ["docx"]
        assert [a["type"] for a in item["message"]["attachments"]] == ["pdf"]
    store = GateStore(path)
    entries = AccessLog(store).entries("priya")
    assert [e["message_key"] for e in entries] == [key("0001-draft"), key("0002-summary")]
    assert all("body" not in e for e in entries)
    store.close()


def test_message_only_after_delivery_and_only_for_its_owner(host):
    host, _ = host
    with pytest.raises(NotFound):
        host.intake_message(TOKEN, key("0001-draft"))
    host.intake_next(TOKEN)
    assert host.intake_message(TOKEN, key("0001-draft"))["message"]["body"] == "Body of 0001-draft"
    with pytest.raises(NotFound):
        host.intake_message(OTHER_TOKEN, key("0001-draft"))
    for stem in ("0003-file", "0004-hold", "0005-quarantine", "0006-human"):
        with pytest.raises(NotFound):
            host.intake_message(TOKEN, key(stem))
    assert host.intake_next(OTHER_TOKEN)["message_key"] == key("0001-other", "lucas")


def test_unconfigured_host_refuses(tmp_path):
    host = make_env(tmp_path)[0]
    with pytest.raises(Refused):
        host.intake_next(TOKEN)


@pytest.fixture
def url(host):
    host_obj, path = host
    server = make_server(host_obj, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def get(url, token=None):
    request = urllib.request.Request(url, method="GET")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_http_endpoints(url):
    base, path = url
    seen = []
    while True:
        status, body = get(base + "/v1/intake/next", TOKEN)
        assert status == 200
        if not body["delivered"]:
            break
        seen.append(body["route"])
    assert seen == ["drafting", "summary"]
    assert get(base + f"/v1/intake/messages/{key('0002-summary')}", TOKEN)[0] == 200
    assert get(base + f"/v1/intake/messages/{key('0003-file')}", TOKEN)[0] == 404
    assert get(base + f"/v1/intake/messages/{key('0002-summary')}", OTHER_TOKEN)[0] == 404
    assert get(base + "/v1/intake/next")[0] == 401
    assert get(base + "/v1/intake/next", "wrong-token")[0] == 401
    conn = sqlite3.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM ai_access_log WHERE owner='priya'").fetchone()[0] == 2
    conn.close()
