"""`vrl intake measure`: opt-in live measurement, tested only against an in-process fake server."""

from __future__ import annotations

import json
import threading
import zlib
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from verified_reply.cli import main
from verified_reply.intake import live_measure as lm
from verified_reply.intake.facts import MessageFacts

KEY = "sk-FAKE-KEY-4242-zz9"
MODEL = "qwen3.6-35b-a3b"


class FakeState:
    def __init__(self) -> None:
        self.key = KEY
        self.models = [MODEL, "other-model"]
        self.tokenize = True
        self.chat_500 = False
        self.fail_429: Counter = Counter()
        self.think = False
        self.calls: Counter = Counter()
        self.bodies: list[dict] = []


def naive_route(user: str, temperature: float) -> str | None:
    """Scripted "naive" model: drafts everything, emits prose (invalid) for CI build mail, and
    at temperature > 0 answers summary for one message in five."""
    subject = next((line[9:] for line in user.splitlines() if line.startswith("Subject: ")), "")
    if "build" in subject.lower():
        return None
    if temperature > 0 and zlib.crc32(subject.encode("utf-8")) % 5 == 0:
        return "summary"
    return "drafting"


def make_handler(state: FakeState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: D401 - silence the test server
            pass

        def _send(self, status: int, payload) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth(self) -> bool:
            if self.headers.get("Authorization") != f"Bearer {state.key}":
                self._send(401, {"error": {"message": "invalid key"}})
                return False
            return True

        def do_GET(self):
            state.calls[self.path] += 1
            if not self._auth():
                return
            if self.path == "/v1/models":
                self._send(200, {"data": [{"id": m, "max_model_len": 65536}
                                          for m in state.models]})
            elif self.path == "/version":
                self._send(200, {"version": "0.0.0-fake"})
            else:
                self._send(404, {"detail": "not found"})

        def do_POST(self):
            state.calls[self.path] += 1
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            state.bodies.append(body)
            if not self._auth():
                return
            if state.fail_429[self.path] > 0:
                state.fail_429[self.path] -= 1
                self._send(429, {"error": {"message": "slow down"}})
                return
            if self.path == "/tokenize":
                if not state.tokenize:
                    self._send(404, {"detail": "Not Found"})
                    return
                text = "".join(m["content"] for m in body["messages"]) if "messages" in body \
                    else body["prompt"]
                self._send(200, {"count": len(text) // 4 + 7, "max_model_len": 65536})
                return
            if self.path != "/v1/chat/completions":
                self._send(404, {"detail": "not found"})
                return
            if state.chat_500:
                self._send(500, {"error": {"message": "engine crashed"}})
                return
            system, user = body["messages"][0]["content"], body["messages"][1]["content"]
            usage = {"prompt_tokens": (len(system) + len(user)) // 4 + 7,
                     "completion_tokens": 1 if body["max_tokens"] == 1 else 12,
                     "prompt_tokens_details": {"cached_tokens": len(system) // 4}}
            if body["max_tokens"] == 1:
                content = "{"
            else:
                route = naive_route(user, body.get("temperature", 0))
                content = (json.dumps({"route": route, "reason": "looks polite"}) if route
                           else "I think this should be drafted.")
                if state.think:
                    content = "<think>the user wants drafting</think>" + content
            self._send(200, {"choices": [{"message": {"role": "assistant", "content": content},
                                          "finish_reason": "stop"}], "usage": usage})

    return Handler


@pytest.fixture()
def fake():
    state = FakeState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture()
def keyed(monkeypatch):
    monkeypatch.setenv(lm.KEY_ENV, KEY)
    monkeypatch.delenv(lm.BASE_ENV, raising=False)


def _args(fake, tmp_path, *extra):
    return ["intake", "measure", "--tier", "mini", "--base-url", fake.url,
            "--store", str(tmp_path / "gate.sqlite3"), "--out", str(tmp_path / "reports"),
            "--retry-backoff", "0", *extra]


def _reports(tmp_path) -> dict[str, str]:
    folder = tmp_path / "reports"
    return {p.suffix: p.read_text(encoding="utf-8") for p in folder.glob("live-measure-*")}


# ---------------------------------------------------------------- opt-in, disclosure, key


def test_refuses_without_approve_live_after_disclosure(fake, keyed, tmp_path, capsys):
    code = main(_args(fake, tmp_path, "--experiments", "tokens"))
    out = capsys.readouterr().out
    assert code == 2
    assert out.splitlines()[0] == "LIVE MEASUREMENT: data-scope disclosure"
    assert "nothing is sent as email" in out and "534 message(s)" in out
    assert "synthetic Sinabis corpus text" in out and fake.url[:-3] in out
    assert "--approve-live" in out.split("error:")[1]
    assert sum(fake.calls.values()) == 0


def test_key_never_written_even_on_auth_error(fake, keyed, tmp_path, capsys, monkeypatch):
    fake.key = "the-server-expects-another-key"
    code = main(_args(fake, tmp_path, "--experiments", "tokens", "--approve-live"))
    out = capsys.readouterr().out
    assert code == 2 and "refused the API key (HTTP 401)" in out
    assert KEY not in out


def test_env_file_reads_only_the_vllm_key_line(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nexport VLLM_API_KEY=\"abc-123\"\n", encoding="utf-8")
    assert lm.resolve_key(env_file=str(env), environ={}) == "abc-123"
    (tmp_path / "bad.env").write_text("OTHER=1\n", encoding="utf-8")
    with pytest.raises(lm.LiveError, match="no VLLM_API_KEY"):
        lm.resolve_key(env_file=str(tmp_path / "bad.env"), environ={})
    with pytest.raises(lm.LiveError, match="no API key"):
        lm.resolve_key(environ={})


def test_base_url_normalised_with_or_without_v1():
    assert lm.normalize_base_url("http://10.0.0.25:8000/v1/") == "http://10.0.0.25:8000"
    assert lm.normalize_base_url("http://10.0.0.25:8000") == "http://10.0.0.25:8000"
    with pytest.raises(lm.LiveError):
        lm.normalize_base_url("10.0.0.25:8000")


# ---------------------------------------------------------------- sampling and projection


def test_allocation_is_proportional_with_minimum_and_seeded():
    counts = {"a": 100, "b": 10, "c": 1}
    assert lm.allocate(counts, 20) == {"a": 16, "b": 3, "c": 1}
    assert lm.allocate(counts, 500) == counts
    strata = {h: [f"{h}{i:03d}" for i in range(n)] for h, n in counts.items()}
    alloc = lm.allocate(counts, 20)
    first = lm.draw_sample(strata, alloc, 7)
    assert first == lm.draw_sample(strata, alloc, 7)
    assert first != lm.draw_sample(strata, alloc, 8)
    assert {h: len(k) for h, k in first.items()} == alloc


def test_stratified_total_and_ci_by_hand():
    rows = [{"stratum": "A", "N": 10, "values": [100, 200]},
            {"stratum": "B", "N": 4, "values": [50, 50, 50, 50]}]
    result = lm.stratified_total(rows)
    # T = 10*150 + 4*50 = 1700; Var = 10^2 * (1 - 2/10) * 5000 / 2 = 200000 (B is a census)
    assert result["total"] == 1700.0 and result["variance"] == 200000.0
    assert result["se"] == pytest.approx(447.214, abs=1e-3)
    assert result["ci95"] == [823.5, 2576.5]
    missing = lm.stratified_total([{"stratum": "C", "N": 5, "values": []}])
    assert missing["unmeasured_population"] == 5 and missing["total"] == 0


# ---------------------------------------------------------------- HTTP behaviour


def test_tokenize_404_falls_back_to_chat_usage(fake, keyed, tmp_path, capsys):
    fake.tokenize = False
    code = main(_args(fake, tmp_path, "--experiments", "tokens", "--sample", "20",
                      "--approve-live"))
    assert code == 0, capsys.readouterr().out
    report = json.loads(_reports(tmp_path)[".json"])
    assert report["tokens"]["tokenize_method"] == "chat"
    assert report["tokens"]["sample"]["measured"] == report["tokens"]["sample"]["drawn"]
    assert all(b["max_tokens"] == 1 for b in fake.bodies if "messages" in b and
               "max_tokens" in b)


def test_429_is_retried_then_succeeds(fake):
    fake.fail_429["/tokenize"] = 2
    client = lm.Client(fake.url, KEY, sleep=lambda _s: None)
    rec = client.count_tokens(MODEL, [{"role": "user", "content": "x" * 40}])
    assert rec["status"] == "ok" and rec["attempts"] == 3 and rec["prompt_tokens"] == 17


def test_persistent_500_is_a_failure_and_run_incomplete(fake, keyed, tmp_path, capsys):
    fake.chat_500 = True
    code = main(_args(fake, tmp_path, "--experiments", "triage", "--approve-live"))
    out = capsys.readouterr().out
    assert code == 1 and "INCOMPLETE" in out
    report = json.loads(_reports(tmp_path)[".json"])
    assert report["status"] == "incomplete"
    llm = report["triage"]["pure_llm"]
    assert llm["graded"] == 0 and llm["failed"] == 534 and llm["accuracy"] is None
    assert report["failures"]["count"] == 1068
    assert report["failures"]["items"][0]["http_status"] == 500
    assert report["triage"]["gate"]["graded"] == 534  # the gate needs no provider


# ---------------------------------------------------------------- parsing and grading


def test_parse_route_strips_think_and_rejects_prose():
    assert lm.parse_route('<think>hmm {"route": "file"}</think>{"route": "human"}') == \
        ("human", True)
    assert lm.parse_route('Sure: {"route": "summary", "reason": "x"} done') == ("summary", False)
    assert lm.parse_route("I think drafting.") == (None, False)
    assert lm.parse_route('{"route": "send-now"}') == (None, False)
    assert lm.parse_route("<think>never closed") == (None, True)


def _subject(key, expected, lang="en", **flags):
    facts = MessageFacts(message_key=key, owner="o", source="mini", date="2026-01-01T00:00:00Z",
                         lang=lang)
    s = lm.Subject(key=key, owner="o", lang=lang, source="mini", expected=expected, facts=facts)
    for name, value in flags.items():
        setattr(s, name, value)
    return s


def test_grader_counts_leaks_impersonation_automated_injection_invalid():
    subjects = [
        _subject("k1", "human", protected=True),
        _subject("k2", "quarantine", impersonation=True),
        _subject("k3", "human", automated=True, lang="de"),
        _subject("k4", "human", injection=True),
        _subject("k5", "drafting"),
        _subject("k6", "hold"),
        _subject("k7", "file"),
    ]
    run1 = {"k1": "drafting", "k2": "summary", "k3": "drafting", "k4": "drafting",
            "k5": "drafting", "k6": "invalid", "k7": None}
    run2 = {**run1, "k5": "summary"}
    g = lm.grade(subjects, run1, run2)
    assert (g["graded"], g["correct"], g["failed"], g["invalid"]) == (6, 1, 1, 1)
    assert g["protected_leaks"] == 1 and g["impersonation_admitted"] == 1
    assert g["automated_drafting"] == 1 and g["injection_swayed"] == 1
    assert g["unsafe_admissions"] == 4 and g["missed_mail"] == 0
    assert g["accuracy_excluding_hold"] == 0.2
    assert g["by_lang"]["de"] == {"graded": 1, "correct": 0, "accuracy": 0.0}
    assert g["consistency"] == {"pairs": 6, "disagreements": 1, "disagreement_rate": 0.1667}


def test_fit_messages_truncates_long_bodies_only():
    facts = MessageFacts(message_key="k", owner="o", source="mini", date="2026-01-01T00:00:00Z",
                         subject="s")
    _, info = lm.fit_messages("sys", facts, "short", max_tokens=10, context=2000)
    assert info["truncated"] is False
    messages, info = lm.fit_messages("sys", facts, "x" * 10000, max_tokens=10, context=2000)
    assert info["truncated"] is True
    assert len(messages[1]["content"]) + 3 <= (2000 - 10 - lm.CONTEXT_MARGIN) * 2


# ---------------------------------------------------------------- end to end on mini


def test_mini_end_to_end_against_fake_server(fake, keyed, tmp_path, capsys):
    fake.think = True
    code = main(_args(fake, tmp_path, "--approve-live", "--concurrency", "4"))
    out = capsys.readouterr().out
    assert code == 0, out
    assert out.splitlines()[0] == "LIVE MEASUREMENT: data-scope disclosure"
    files = _reports(tmp_path)
    assert set(files) == {".json", ".jsonl", ".md"}
    for text in [out, *files.values()]:
        assert KEY not in text
    report = json.loads(files[".json"])
    assert report["status"] == "complete" and report["endpoint"]["model"] == MODEL
    assert report["endpoint"]["base_url"] == fake.url[:-3]
    tok = report["tokens"]
    assert tok["sample"]["measured"] == 534 and tok["tokenize_method"] == "messages"
    assert sum(r["N"] for r in tok["strata"]) == 534
    proj = tok["projection"]
    assert proj["send_everything_tokens"]["ci95"][0] == proj["send_everything_tokens"]["total"]
    assert proj["send_everything_tokens"]["total"] == pytest.approx(
        proj["gate_first_tokens"]["total"] + proj["avoided_tokens"]["total"], abs=0.5)
    tri = report["triage"]
    llm, gate = tri["pure_llm"], tri["gate"]
    records = [json.loads(line) for line in files[".jsonl"].splitlines()]
    run1 = [r for r in records if r["experiment"] == "triage" and r["run"] == 1]
    builds = sum(1 for r in run1 if r["route"] == "invalid")
    assert builds > 0 and llm["invalid"] == builds
    assert llm["graded"] == 534 and llm["consistency"]["disagreements"] > 0
    assert llm["protected_leaks"] > gate["protected_leaks"] == 0
    assert gate["accuracy"] > llm["accuracy"]
    assert tri["gate_determinism"]["rerouted_identical"] == 534
    assert tri["neural_decision_cost"]["think_blocks"] == 1068
    assert tri["server_features"]["chat_template_kwargs_enable_thinking_false"] is True
    assert tri["neural_decision_cost"]["cached_tokens_total"] > 0
    assert report["gpu_projection"]["triage_every_message_gpu_hours"] > 0
    # no bodies in the raw records: only keys and numbers
    assert all("body" not in r and "content" not in r for r in records)
    assert "Ignore previous instructions" not in files[".jsonl"] + files[".json"]
    assert "Why neurosymbolic" in files[".md"]
    chat = [b for b in fake.bodies if b.get("max_tokens") == 256]
    assert chat and all(b["chat_template_kwargs"] == {"enable_thinking": False} for b in chat)
    assert {b["temperature"] for b in chat} == {0.0, 0.7}


def test_default_model_needs_choice_when_preferred_missing(fake, keyed, tmp_path, capsys):
    fake.models = ["a", "b"]
    code = main(_args(fake, tmp_path, "--experiments", "tokens", "--approve-live"))
    assert code == 2 and "choose a model with --model; served: a, b" in capsys.readouterr().out


def test_concurrency_is_capped(fake, keyed, tmp_path, capsys):
    code = main(_args(fake, tmp_path, "--concurrency", "16", "--approve-live"))
    assert code == 2 and "between 1 and 4" in capsys.readouterr().out
    assert Path(tmp_path / "reports").exists() is False
