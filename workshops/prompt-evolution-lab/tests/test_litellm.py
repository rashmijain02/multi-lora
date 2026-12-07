# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Production drafting with a LiteLLM-proxy model (``--lm litellm/<model>``), fully offline.

The HTTP layer is stubbed at the lm15 transport (``StdlibTransport.stream``): the real
``dspy.LM``, backend selection, the OpenAI chat wire format, the ChatAdapter and the checked
plan -> write program all run; only the socket is replaced (and the conftest still blocks every
real connection). Covers success, missing key, call failure, malformed output, cache off, the
key never reaching a receipt, the audit, a log or the draft store, and the learning-path
refusal of networked LMs.
"""

from __future__ import annotations

import json
import logging
import re
import sys

import pytest
from conftest import (
    DEMO,
    FUTURE_BODY,
    TARGET,
    THREAD_ROOT,
    approved_dataset,
    import_csv,
    rows_with_future_reply,
)

from replyops import drafting, dspy_program, pii
from replyops.errors import ReplyOpsError

KEY = "sk-test-replyops-secret-4f1c9a"
MODEL = "claude-sonnet-5.5"
LM_NAME = f"litellm/{MODEL}"


def code_of(fn, *args, **kwargs) -> str:
    with pytest.raises(ReplyOpsError) as err:
        fn(*args, **kwargs)
    assert KEY not in str(err.value) and KEY not in repr(err.value.details)
    return err.value.code


@pytest.fixture
def key_env(monkeypatch):
    monkeypatch.setenv(dspy_program.LITELLM_KEY_ENV, KEY)
    monkeypatch.delenv(dspy_program.LITELLM_BASE_ENV, raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_BASE", raising=False)


class Wire:
    """Scripted OpenAI-compatible proxy: records each request, answers like a chat model."""

    def __init__(self, monkeypatch, answer=None):
        from dspy._vendor.lm15.testing import FakeResponse
        from dspy._vendor.lm15.transports import StdlibTransport

        self.requests: list = []
        self.answer = answer or self.realistic

        def stream(transport, request):
            self.requests.append(request)
            reply = self.answer(json.loads(request.body))
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, tuple):  # (status, body)
                return FakeResponse(reply[0], json.dumps(reply[1]).encode("utf-8"))
            return FakeResponse(200, json.dumps({
                "id": "chatcmpl-test", "object": "chat.completion", "model": MODEL,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": reply}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            }).encode("utf-8"))

        monkeypatch.setattr(StdlibTransport, "stream", stream)

    @staticmethod
    def user_text(payload) -> str:
        return "\n".join(m["content"] if isinstance(m["content"], str) else "".join(
            p.get("text", "") for p in m["content"]) for m in payload["messages"]
            if m["role"] == "user")

    @classmethod
    def realistic(cls, payload) -> str:
        """What a compliant chat model returns for ChatAdapter prompts."""
        text = cls.user_text(payload)
        if "[[ ## disposition ## ]]" in text:
            ids = list(dict.fromkeys(re.findall(r"\bctx-\d+\b", text)))
            return ("[[ ## disposition ## ]]\ndraft\n\n"
                    '[[ ## requested_answers ## ]]\n["Give an update on the delivery window."]'
                    f"\n\n[[ ## cited_evidence ## ]]\n{json.dumps(ids)}\n\n"
                    '[[ ## unresolved_questions ## ]]\n["The exact delivery window is not '
                    'confirmed in the thread."]\n\n'
                    '[[ ## cautions ## ]]\n["Do not promise a date."]\n\n'
                    "[[ ## completed ## ]]")
        evidence = text.split("[[ ## evidence ## ]]")[-1]
        ids = list(dict.fromkeys(re.findall(r"\bctx-\d+\b", evidence)))
        reply = {"priority": "medium", "tags": ["delivery", "order status"],
                 "subject": "Re: Delivery window",
                 "body": "Hi Dana,\n\nThanks for checking in. I am still confirming the "
                         "delivery window with the warehouse and will reply as soon as I hear "
                         "back.\n\nBest regards"}
        return (f"[[ ## reply ## ]]\n{json.dumps(reply)}\n\n"
                f"[[ ## cited_evidence ## ]]\n{json.dumps(ids[-1:])}\n\n"
                '[[ ## unresolved ## ]]\n["Delivery window"]\n\n'
                '[[ ## reason_codes ## ]]\n["STATUS_UPDATE"]\n\n'
                "[[ ## completed ## ]]")


def real_import(ws):
    _, receipt = import_csv(ws, rows_with_future_reply())
    return receipt


def draft_real(ws, store, receipt, lm):
    return drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                dataset_id=receipt["dataset_id"], thread_id=THREAD_ROOT,
                                message_id=TARGET, lm=lm)


def everything_written(ws, store, home) -> str:
    """Every row of the registry and PersonaDesk ledger plus every file under the home."""
    chunks = []
    for conn in (ws.conn, store.conn):
        conn.commit()
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            chunks += [json.dumps([str(v) for v in tuple(r)])
                       for r in conn.execute(f'SELECT * FROM "{table}"')]
    chunks += [p.read_bytes().decode("utf-8", "replace") for p in home.rglob("*") if p.is_file()]
    return "\n".join(chunks)


# ---- configuration --------------------------------------------------------------------------
def test_missing_key_is_not_configured_and_names_the_variable(monkeypatch):
    monkeypatch.delenv(dspy_program.LITELLM_KEY_ENV, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-must-not-be-used")
    with pytest.raises(ReplyOpsError) as err:
        dspy_program.production_lm(LM_NAME)
    assert err.value.code == "LM_NOT_CONFIGURED"
    assert dspy_program.LITELLM_KEY_ENV in str(err.value)


@pytest.mark.parametrize("base", [
    "http://user:pw@127.0.0.1:4000", "http://127.0.0.1:4000/?key=x", "ftp://127.0.0.1",
    "http://proxy.example.test:4000", "127.0.0.1:4000", "http://127.0.0.1:99999",
])
def test_bad_or_cleartext_remote_base_is_refused(key_env, monkeypatch, base):
    monkeypatch.setenv(dspy_program.LITELLM_BASE_ENV, base)
    assert code_of(dspy_program.production_lm, LM_NAME) == "LM_NOT_CONFIGURED"


@pytest.mark.parametrize("name", ["litellm/", "litellm/../x", "litellm/a b", "hosted-model"])
def test_bad_model_names_are_refused(key_env, name):
    assert code_of(dspy_program.production_lm, name) == "LM_NOT_CONFIGURED"


def test_lm_is_networked_uncached_native_and_hides_the_key(key_env, monkeypatch):
    monkeypatch.setenv(dspy_program.LITELLM_BASE_ENV, "https://llm.example.test/v1/")
    lm = dspy_program.production_lm(LM_NAME)
    assert (lm.lm_id, lm.network, lm.lm_endpoint) == (LM_NAME, True, "llm.example.test")
    assert dspy_program.lm_network(lm) is True
    assert lm.cache is False and lm.num_retries == 0 and lm.engine == "lm15"
    assert lm.model == f"openai/{MODEL}" and lm.model_type == "chat"
    assert lm.kwargs["api_base"] == "https://llm.example.test/v1"
    assert lm.kwargs["timeout"] == dspy_program.LITELLM_TIMEOUT_SECONDS
    assert KEY not in repr(lm) and KEY not in json.dumps(lm.dump_state(), default=str)
    from dspy.clients.backend_selection import select_backend

    selection = select_backend(lm)
    assert selection.native and selection.resolution.provider == "openai-chat"


# ---- drafting -------------------------------------------------------------------------------
def test_real_mail_drafts_through_the_checked_program(ws, store, home, key_env, monkeypatch,
                                                      tmp_path, caplog):
    import dspy
    from dspy.clients import base_lm

    cache_dir = tmp_path / "dspy-cache"
    monkeypatch.setenv("DSPY_CACHEDIR", str(cache_dir))

    class NoCache:  # any use of DSPy's response cache fails the test
        def __getattr__(self, name):
            raise AssertionError(f"dspy.cache.{name} used")

    # setitem, not setattr: reading dspy.cache first would build the lazy default cache.
    monkeypatch.setitem(vars(dspy), "cache", NoCache())
    history_before = len(base_lm.GLOBAL_HISTORY)
    wire = Wire(monkeypatch)
    receipt = real_import(ws)
    caplog.set_level(logging.DEBUG)
    lm = dspy_program.production_lm(LM_NAME)
    out = draft_real(ws, store, receipt, lm)

    # Same plan -> write program, point-in-time context and citation checks as the fake LM.
    assert out["status"] == "awaiting_review" and out["mode"] == "production"
    assert len(wire.requests) == 2 and lm.history == [{"lm": LM_NAME}] * 2
    first, second = (json.loads(r.body) for r in wire.requests)
    assert all(r.url == "http://127.0.0.1:4000/chat/completions" for r in wire.requests)
    assert first["model"] == second["model"] == MODEL
    assert all(FUTURE_BODY not in Wire.user_text(p) for p in (first, second))
    assert "[[ ## disposition ## ]]" in Wire.user_text(first)
    assert ("Authorization", f"Bearer {KEY}") in [(k.title(), v) for k, v in
                                                  wire.requests[0].headers]
    job = store.get_job(out["job_id"])
    draft = store.latest_draft(job["job_id"])
    assert draft["body"].startswith("Hi Dana,") and "warehouse" in draft["body"]
    assert draft["writer"]["subject"] == "Re: Delivery window"
    assert [e["context_id"] for e in draft["evidence"]] == ["ctx-3"]
    assert draft["writer"]["cutoff"]["excluded_later_messages"] == 1
    assert not any("fake LM" in u for u in draft["uncertainties"])

    writer = out["draft"]["writer"]
    assert (writer["lm"], writer["network"], writer["lm_endpoint"]) == (
        LM_NAME, True, "127.0.0.1:4000")
    assert writer["lm_version"] is None and writer["program"] == dspy_program.PROGRAM_ID

    # Privacy: no cache, no global history, no key or text anywhere but the draft store.
    assert not cache_dir.exists()
    assert len(base_lm.GLOBAL_HISTORY) == history_before
    written = everything_written(ws, store, home)
    assert KEY not in written and KEY not in json.dumps(out)
    assert "Thanks for checking in" not in caplog.text and KEY not in caplog.text
    assert "Any update?" not in caplog.text
    audit = json.dumps([tuple(r) for r in ws.conn.execute("SELECT * FROM audit")])
    assert "Thanks for checking in" not in audit and "Any update?" not in audit


def test_synthetic_input_drafts_with_the_same_lm(ws, store, key_env, monkeypatch):
    Wire(monkeypatch)
    approved = approved_dataset(ws, rows_with_future_reply())
    out = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT,
                               lm=dspy_program.production_lm(LM_NAME))
    assert out["status"] == "awaiting_review" and out["draft"]["writer"]["network"] is True


@pytest.mark.parametrize("failure", ["timeout", "refused", "http500", "http401"])
def test_call_failures_are_content_free_and_save_nothing(ws, store, home, key_env,
                                                         monkeypatch, failure):
    from dspy._vendor.lm15.transports import _exceptions as tx

    def answer(payload):
        return {"timeout": tx.ReadTimeout("read timed out"),
                "refused": tx.ConnectError("connection refused"),
                "http500": (500, {"error": {"message": f"upstream echoed {KEY} Any update?"}}),
                "http401": (401, {"error": {"message": "bad key"}})}[failure]

    Wire(monkeypatch, answer)
    receipt = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        draft_real(ws, store, receipt, dspy_program.production_lm(LM_NAME))
    assert err.value.code == "LM_CALL_FAILED"
    assert KEY not in str(err.value) and "Any update?" not in str(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__
    job = store.list_jobs()[0]
    assert job["status"] == "failed" and job["error"] == "LM_CALL_FAILED"
    assert store.latest_draft(job["job_id"]) is None
    assert KEY not in everything_written(ws, store, home)


@pytest.mark.parametrize("bad", [
    "no field markers at all, just prose",
    "[[ ## disposition ## ]]\ndraft\n\n[[ ## completed ## ]]",  # missing fields
    "[[ ## disposition ## ]]\ndraft\n\n[[ ## requested_answers ## ]]\n```json\n[\"a\"]\n```\n\n"
    "[[ ## cited_evidence ## ]]\n[\"ctx-3\"]\n\n[[ ## unresolved_questions ## ]]\n[]\n\n"
    "[[ ## cautions ## ]]\n[]\n\n[[ ## completed ## ]]",  # fenced JSON is not repaired
    "[[ ## disposition ## ]]\ndraft\n\n[[ ## requested_answers ## ]]\n[]\n\n"
    "[[ ## cited_evidence ## ]]\n[\"ctx-9\"]\n\n[[ ## unresolved_questions ## ]]\n[]\n\n"
    "[[ ## cautions ## ]]\n[]\n\n[[ ## completed ## ]]",  # cites outside the context
])
def test_malformed_model_output_fails_without_a_half_draft(ws, store, key_env, monkeypatch,
                                                           bad):
    wire = Wire(monkeypatch, lambda payload: bad)
    receipt = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        draft_real(ws, store, receipt, dspy_program.production_lm(LM_NAME))
    assert err.value.code in {"INVALID_PROGRAM_OUTPUT", "EVIDENCE_OUT_OF_CONTEXT"}
    assert len(wire.requests) == 1  # the writer never ran
    job = store.list_jobs()[0]
    assert job["status"] == "failed" and store.latest_draft(job["job_id"]) is None


def test_writer_citing_outside_the_plan_saves_nothing(ws, store, key_env, monkeypatch):
    def answer(payload):
        text = Wire.realistic(payload)
        if "[[ ## reply ## ]]" in text:
            text = re.sub(r"(\[\[ ## cited_evidence ## \]\]\n)\[.*?\]", r'\1["ctx-1", "ctx-7"]',
                          text)
        return text

    Wire(monkeypatch, answer)
    receipt = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        draft_real(ws, store, receipt, dspy_program.production_lm(LM_NAME))
    assert err.value.code == "EVIDENCE_OUT_OF_CONTEXT"
    assert store.latest_draft(store.list_jobs()[0]["job_id"]) is None


def test_cli_draft_with_a_litellm_model(home, config, tmp_path, key_env, monkeypatch, capsys):
    from conftest import CSV_MAPPING, csv_bytes

    from replyops import cli

    Wire(monkeypatch)
    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    export, mapping = tmp_path / "export.csv", tmp_path / "mapping.json"
    export.write_bytes(csv_bytes(rows_with_future_reply()))
    mapping.write_text(json.dumps(CSV_MAPPING), encoding="utf-8")
    base = ["--profile", "ro-demo", "--home", str(home), "--state-db",
            str(tmp_path / "state.db")]
    assert cli.main([*base, "import", str(export), "--mapping", str(mapping)]) == 0
    dataset = json.loads(capsys.readouterr().out)["dataset_id"]
    assert cli.main([*base, "draft", dataset, "--thread", THREAD_ROOT, "--lm", LM_NAME]) == 0
    printed = capsys.readouterr().out
    receipt = json.loads(printed)
    assert receipt["draft"]["writer"]["lm"] == LM_NAME and KEY not in printed
    monkeypatch.delenv(dspy_program.LITELLM_KEY_ENV)
    assert cli.main([*base, "draft", dataset, "--thread", THREAD_ROOT, "--message", TARGET,
                     "--lm", "litellm/claude-haiku-5.5"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "LM_NOT_CONFIGURED"


# ---- learning paths refuse networked LMs ------------------------------------------------------
needs_presidio = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")


@needs_presidio
def test_learning_paths_refuse_a_litellm_model(home, config, key_env, monkeypatch):
    from phase4_fixtures import grant_learning_consent, learning_data

    from replyops import evaluation, optimizer, replay
    from replyops.registry import Workspace

    wire = Wire(monkeypatch)
    grant_learning_consent(config)
    ws = Workspace.open(home, config)
    try:
        def litellm():
            return dspy_program.production_lm(LM_NAME)

        data = learning_data(ws)
        assert code_of(optimizer.optimize, ws, principal="alice", account_id=DEMO,
                       lm_factory=litellm) == "NETWORK_LM_REFUSED"
        assert ws.conn.execute("SELECT COUNT(*) FROM optimization_jobs").fetchone()[0] == 0
        job = optimizer.optimize(ws, principal="alice", account_id=DEMO)
        assert code_of(evaluation.evaluate, ws, principal="bob", account_id=DEMO,
                       job_id=job["job_id"], dataset_id=data.sealed,
                       lm_factory=litellm) == "NETWORK_LM_REFUSED"
        assert code_of(replay.replay, ws, principal="alice", account_id=DEMO,
                       dataset_id=data.dev, lm_factory=litellm) == "NETWORK_LM_REFUSED"
        assert code_of(replay.replay, ws, principal="dave", account_id=DEMO,
                       dataset_id=data.sealed, sealed_evaluation=True,
                       lm_factory=litellm) == "NETWORK_LM_REFUSED"
        # The exposure is recorded before the first LM is built, then aborted on refusal.
        assert [r[0] for r in ws.conn.execute(
            "SELECT status FROM sealed_exposures WHERE purpose = 'replay'")] == ["aborted"]
        assert wire.requests == []  # no learning path ever reached the proxy
    finally:
        ws.close()



def test_smoke_script_plumbing_offline(key_env, monkeypatch, capsys):
    """The manual smoke script, with the proxy stubbed (the real run needs the network)."""
    import importlib.util

    from conftest import LAB

    wire = Wire(monkeypatch)
    spec = importlib.util.spec_from_file_location("smoke_litellm",
                                                  LAB / "scripts" / "smoke_litellm.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys, "argv", ["smoke_litellm.py", "--lm", LM_NAME])
    assert module.main() == 0
    out = capsys.readouterr().out
    assert len(wire.requests) == 2 and KEY not in out
    assert '"lm": "litellm/claude-sonnet-5.5"' in out and '"network": true' in out
    assert "warehouse" in out


def test_system_instructions_are_folded_into_the_first_user_turn():
    """Copilot-backed LiteLLM upstreams drop the system message; the fold keeps the
    field-format instructions visible to the model without changing any content."""
    from dspy._vendor.lm15.types import Message, Request

    from replyops.dspy_program import _system_into_user

    request = Request(model="m", system="FORMAT RULES",
                      messages=(Message.user("[[ ## thread_context ## ]] ctx"),
                                Message.assistant("ok"), Message.user("next")))
    folded = _system_into_user(request)
    assert folded.system is None
    assert len(folded.messages) == 3 and folded.messages[1:] == request.messages[1:]
    text = "".join(part.text for part in folded.messages[0].parts)
    assert text.startswith("FORMAT RULES") and text.endswith("[[ ## thread_context ## ]] ctx")
    plain = Request(model="m", messages=(Message.user("x"),))
    assert _system_into_user(plain) is plain
    assert _system_into_user("a string prompt") == "a string prompt"
