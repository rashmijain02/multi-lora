import json
import threading
import urllib.error
import urllib.request

import pytest
from test_host import OTHER_TOKEN, TOKEN, make_env, plan

from verified_reply.client import HttpClient, LocalClient, VerifierError
from verified_reply.service import make_server


@pytest.fixture
def server_url(tmp_path):
    host = make_env(tmp_path)[0]
    server = make_server(host, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", host
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert not thread.is_alive()


def error_of(call):
    with pytest.raises(VerifierError) as info:
        call()
    return info.value.status, info.value.code


def test_health_and_happy_path_over_http(server_url):
    url, host = server_url
    client = HttpClient(url, TOKEN)
    assert client.health()["version"]
    assert client.get_case("demo-320")["case_id"] == "demo-320"
    result = client.verify(plan())
    assert result["decision"] == "VERIFIED"
    out = client.render(result["verification_id"])
    assert "$320.00" in out["draft"]
    assert client.check(out["envelope_id"], out["draft"])["valid"] is True
    assert client.check(out["envelope_id"], out["draft"] + "!")["reasons"] == ["draft_modified"]

    local = LocalClient(host, TOKEN)
    assert local.check(out["envelope_id"], out["draft"]) == client.check(
        out["envelope_id"], out["draft"])


def test_error_statuses(server_url):
    url, host = server_url
    client = HttpClient(url, TOKEN)
    assert error_of(lambda: HttpClient(url, "").verify(plan())) == (401, "unauthorized")
    assert error_of(lambda: HttpClient(url, "wrong").get_case("demo-320")) == (
        401, "unauthorized")
    assert error_of(lambda: client.verify({**plan(), "approved": True})) == (400, "bad_request")
    assert error_of(lambda: client.verify(plan(), backend="cvc5")) == (400, "bad_request")
    assert error_of(lambda: client.get_case("other-1")) == (404, "not_found")
    assert error_of(lambda: client.render("ver-000000000000")) == (404, "not_found")
    blocked = client.verify(plan(("process_refund",), ("acknowledge_issue", "refund_issued")))
    assert error_of(lambda: client.render(blocked["verification_id"])) == (409, "refused")
    verified = client.verify(plan())
    assert error_of(lambda: HttpClient(url, OTHER_TOKEN).render(
        verified["verification_id"])) == (404, "not_found")
    assert error_of(lambda: LocalClient(host, OTHER_TOKEN).render(
        verified["verification_id"])) == (404, "not_found")
    assert error_of(lambda: client.verify({"case_id": "x" * 70000})) == (
        413, "payload_too_large")


def test_rejects_unknown_request_fields_and_non_json(server_url):
    url, _ = server_url
    request = urllib.request.Request(
        url + "/v1/render", data=json.dumps({"verification_id": "x", "extra": 1}).encode(),
        method="POST", headers={"Authorization": f"Bearer {TOKEN}",
                                "Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(request, timeout=5)
    assert info.value.code == 400
    body = json.loads(info.value.read())
    assert body["ok"] is False and body["error"] == "bad_request"
    assert info.value.headers["Content-Type"].startswith("application/json")

    request = urllib.request.Request(
        url + "/v1/verify", data=b"plan=1", method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "text/plain"})
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(request, timeout=5)
    assert info.value.code == 400
