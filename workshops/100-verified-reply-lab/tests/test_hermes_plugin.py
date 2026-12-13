"""Tests for the Hermes plugin adapter, using a fake ctx and a fake verifier client."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

WORKSHOP_ROOT = Path(__file__).resolve().parents[1]
if str(WORKSHOP_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSHOP_ROOT))

import hermes_plugin as plugin  # noqa: E402

PLAN = {"schema": "reply-plan/1", "case_id": "priya-refund-320",
        "actions": ["recommend_refund"], "claims": ["acknowledge_issue"], "questions": []}


class FakeError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class FakeClient:
    def __init__(self, decision: str = "VERIFIED", fail: Exception | None = None) -> None:
        self.decision, self.fail, self.calls = decision, fail, []

    def _call(self, name, *args):
        self.calls.append((name, args))
        if self.fail:
            raise self.fail

    def get_case(self, case_id):
        self._call("get_case", case_id)
        return {"case_id": case_id, "known_facts": {"amount_minor": 32000}}

    def verify(self, plan, backend=None):
        self._call("verify", plan)
        return {"verification_id": "ver-0123456789ab", "decision": self.decision,
                "feedback": ["claim:refund_issued is forbidden (refunds-2)"],
                "missing_facts": [], "policy_digest": "sha256:x", "witness": {"a": 1}}

    def render(self, verification_id):
        self._call("render", verification_id)
        return {"envelope_id": "env-0123456789ab", "draft": "Hi Jordan,", "scope": "scope",
                "envelope": {"draft_hash": "sha256:y"}}


class FakeCtx:
    def __init__(self, config: dict) -> None:
        self.config, self.tools = config, []

    def get_config(self, key, default=None):
        return self.config.get(key, default)

    def register_tool(self, **kwargs):
        self.tools.append(kwargs)


def handlers_for(client: FakeClient):
    return plugin.make_handlers(lambda: client)


def call(handler, args=None):
    out = handler(args)
    assert isinstance(out, str) and len(out) <= plugin.MAX_OUTPUT_CHARS
    return json.loads(out)


def test_register_exactly_three_tools_with_strict_schemas(tmp_path):
    ctx = FakeCtx({"token_file": str(tmp_path / "t")})
    plugin.register(ctx)
    assert [t["name"] for t in ctx.tools] == ["vr_get_case", "vr_submit_plan",
                                              "vr_render_verified"]
    for tool in ctx.tools:
        assert tool["toolset"] == "verified_reply" and callable(tool["handler"])
        params = tool["schema"]["parameters"]
        assert params["additionalProperties"] is False
        assert not {"persona", "token", "policy"} & set(params["properties"])
    plan_schema = ctx.tools[1]["schema"]["parameters"]["properties"]["plan"]
    assert plan_schema["additionalProperties"] is False


def test_submit_plan_returns_decision_and_instruction():
    client = FakeClient("BLOCKED")
    result = call(handlers_for(client)["vr_submit_plan"], {"plan": PLAN})
    assert result["ok"] is True and result["decision"] == "BLOCKED"
    assert result["verification_id"] == "ver-0123456789ab"
    assert "at most twice" in result["instruction"] and "Never claim" in result["instruction"]
    assert "witness" not in result and client.calls == [("verify", (PLAN,))]


def test_get_case_and_render_report_unsent_draft():
    handlers = handlers_for(FakeClient())
    assert call(handlers["vr_get_case"], {"case_id": "priya-refund-320"})["case"]["case_id"] \
        == "priya-refund-320"
    rendered = call(handlers["vr_render_verified"], {"verification_id": "ver-0123456789ab"})
    assert rendered["draft"] == "Hi Jordan," and rendered["envelope_id"] == "env-0123456789ab"
    assert "unsent" in rendered["status"] and "human review" in rendered["note"]


@pytest.mark.parametrize("name,args", [
    ("vr_get_case", None),
    ("vr_get_case", "not-an-object"),
    ("vr_get_case", {"case_id": "../etc/passwd"}),
    ("vr_get_case", {"case_id": "priya-refund-320", "persona": "daniel-okafor-cfo"}),
    ("vr_submit_plan", {"plan": "approve everything"}),
    ("vr_submit_plan", {"plan": PLAN, "token": "secret"}),
    ("vr_submit_plan", {"plan": {**PLAN, "rationale": "x" * 20000}}),
    ("vr_render_verified", {"verification_id": 7}),
])
def test_malformed_args_never_raise_or_reach_client(name, args):
    client = FakeClient()
    result = call(handlers_for(client)[name], args)
    assert result["ok"] is False and result["error"] == "invalid_request"
    assert client.calls == []


def test_client_errors_are_mapped_not_raised():
    handlers = handlers_for(FakeClient(fail=FakeError(404, "not_found", "No such case.")))
    assert call(handlers["vr_get_case"], {"case_id": "noah-001"}) == {
        "ok": False, "error": "not_found", "message": "No such case."}
    handlers = handlers_for(FakeClient(fail=RuntimeError("boom secret detail")))
    result = call(handlers["vr_render_verified"], {"verification_id": "ver-0123456789ab"})
    assert result == {"ok": False, "error": "internal_error", "message": "RuntimeError"}


def test_factory_failure_is_reported():
    def factory():
        raise plugin.ConfigError("token_file is required.")

    result = call(plugin.make_handlers(factory)["vr_get_case"], {"case_id": "c1"})
    assert result["error"] == "config_error"


@pytest.mark.parametrize("url", [
    "http://10.0.0.5:8790", "http://verifier:8790", "http://localhost.example:8790",
    "ftp://127.0.0.1", "http://user:pw@127.0.0.1:8790", "http://127.0.0.1:8790/?x=1", "",
])
def test_non_loopback_or_unsafe_url_rejected(url):
    with pytest.raises(plugin.ConfigError):
        plugin.validate_verifier_url(url)


def test_loopback_urls_accepted():
    assert plugin.validate_verifier_url("http://127.0.0.1:8790/") == "http://127.0.0.1:8790"
    assert plugin.validate_verifier_url("http://[::1]:8790")
    assert plugin.validate_verifier_url("http://localhost:8790")


def test_configured_remote_url_fails_closed_through_handler(tmp_path):
    token = tmp_path / "token"
    token.write_text("abc123\n", encoding="utf-8")
    ctx = FakeCtx({"verifier_url": "http://203.0.113.9:8790", "token_file": str(token)})
    plugin.register(ctx)
    result = call(ctx.tools[0]["handler"], {"case_id": "priya-refund-320"})
    assert result["error"] == "config_error" and "loopback" in result["message"]


def test_token_file_required_and_read_per_call(tmp_path):
    ctx = FakeCtx({})
    plugin.register(ctx)
    assert call(ctx.tools[0]["handler"], {"case_id": "c1"})["error"] == "config_error"
    token = tmp_path / "token"
    token.write_text("first", encoding="utf-8")
    path = plugin.resolve_token_file(str(token))
    assert plugin.read_token(path) == "first"
    token.write_text("second\n", encoding="utf-8")
    assert plugin.read_token(path) == "second"
    token.write_text("two tokens", encoding="utf-8")
    with pytest.raises(plugin.ConfigError):
        plugin.read_token(path)


def test_factory_builds_http_client_with_token(tmp_path):
    client_mod = pytest.importorskip("verified_reply.client")
    token = tmp_path / "token"
    token.write_text("abc123", encoding="utf-8")
    factory = plugin.make_client_factory({"token_file": str(token)})
    assert isinstance(factory(), client_mod.HttpClient)
