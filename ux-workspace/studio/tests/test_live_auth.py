"""Live authorization ledger and owner key intake (contracts §16, data-model "Broker ledger";
T-C04, T-C09).

One active authorization per agent; the data-scope acknowledgement must equal the disclosed
classes for that agent; per-use tokens are stored as a hash only and end with their run or
proposal; terminal states (revoked, expired, exhausted) never return to active; no ledger row is
ever deleted. ``configure_live.py`` validates ``broker.json`` (aliases and caps, never a key) and
checks the owner's env file has a master-key line without printing the value or copying the file.

Every key below is fake and assembled at runtime so the repository scan
(``test_no_key_in_repo.py``) never sees a key-shaped literal.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
STUDIO = REPO / "ux-workspace" / "studio"
for _p in (STUDIO / "broker", STUDIO / "control", STUDIO / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import authorizations as AZ
import configure_live

KEY_VAR = "LITELLM_MASTER" + "_KEY"
FAKE_KEY = "s" + "k-" + "fakeowner" + "9f8e7d6c5b4a"
OPENCODE_SCOPE = ["learner_copy_files", "brief_and_criteria", "learner_prompt"]
HERMES_SCOPE = ["synthetic_fixture_priya-001", "synthetic_fixture_priya-003", "persona_policy",
                "persona_profile"]
CAPS = AZ.Caps(requests=3, tokens=1000, concurrent=1)
RUN = "run-0123456789ab"
RUN2 = "run-0123456789ac"
PRP = "prp-0123456789ab"
UPSTREAM = "lab-vllm"


class Clock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def ledger(tmp_path: Path, clock: Clock) -> AZ.AuthLedger:
    return AZ.AuthLedger(tmp_path / "broker-state" / "broker.sqlite3", now=clock)


def grant(ledger: AZ.AuthLedger, agent: str = "hermes", alias: str = "alias-a",
          ttl: int = 3600, caps: AZ.Caps = CAPS) -> dict:
    scope = HERMES_SCOPE if agent == "hermes" else OPENCODE_SCOPE
    return ledger.grant(agent, alias, list(scope), upstream=UPSTREAM, caps=caps,
                        ttl_seconds=ttl)


# ---- authorizations --------------------------------------------------------------------------

def test_disclosed_scopes_match_the_contract() -> None:
    assert AZ.DATA_SCOPES == {"opencode": tuple(OPENCODE_SCOPE), "hermes": tuple(HERMES_SCOPE)}


def test_grant_returns_an_opaque_id_caps_and_expiry(ledger: AZ.AuthLedger) -> None:
    auth = grant(ledger)
    assert auth["authorization_id"].startswith("lau-") and len(auth["authorization_id"]) == 16
    assert auth["agent"] == "hermes" and auth["model_alias"] == "alias-a"
    assert auth["upstream"] == UPSTREAM
    assert auth["state"] == "active"
    assert auth["caps"] == {"requests": 3, "tokens": 1000, "concurrent": 1}
    assert auth["used"] == {"requests": 0, "tokens": 0}
    assert auth["expires_at"] > auth["created_at"]
    assert ledger.get(auth["authorization_id"]) == auth


def test_one_active_authorization_per_agent(ledger: AZ.AuthLedger) -> None:
    first = grant(ledger, "hermes")
    with pytest.raises(AZ.AuthError) as err:
        grant(ledger, "hermes", alias="alias-b")
    assert (err.value.status, err.value.code) == (409, "already_authorized")
    other = grant(ledger, "opencode")
    assert other["state"] == "active"
    assert ledger.active_for("hermes")["authorization_id"] == first["authorization_id"]
    ledger.revoke(first["authorization_id"])
    assert ledger.active_for("hermes") is None
    assert grant(ledger, "hermes")["authorization_id"] != first["authorization_id"]


@pytest.mark.parametrize("agent,ack", [
    ("hermes", OPENCODE_SCOPE),
    ("hermes", HERMES_SCOPE[:2]),
    ("hermes", [*HERMES_SCOPE, "learner_prompt"]),
    ("hermes", [*HERMES_SCOPE, HERMES_SCOPE[0]]),
    ("opencode", HERMES_SCOPE),
    ("opencode", []),
    ("opencode", "learner_copy_files"),
])
def test_data_scope_ack_must_equal_the_disclosure(ledger: AZ.AuthLedger, agent, ack) -> None:
    with pytest.raises(AZ.AuthError) as err:
        ledger.grant(agent, "alias-a", ack, upstream=UPSTREAM, caps=CAPS, ttl_seconds=60)
    assert (err.value.status, err.value.code) == (400, "data_scope_mismatch")
    assert ledger.active_for(agent) is None


def test_data_scope_ack_order_does_not_matter(ledger: AZ.AuthLedger) -> None:
    auth = ledger.grant("opencode", "alias-a", list(reversed(OPENCODE_SCOPE)),
                        upstream=UPSTREAM, caps=CAPS, ttl_seconds=60)
    assert sorted(auth["data_scope"]) == sorted(OPENCODE_SCOPE)


@pytest.mark.parametrize("agent", ["claude", "", "HERMES", None])
def test_unknown_agent_is_refused(ledger: AZ.AuthLedger, agent) -> None:
    with pytest.raises(AZ.AuthError) as err:
        ledger.grant(agent, "alias-a", HERMES_SCOPE, upstream=UPSTREAM, caps=CAPS,
                     ttl_seconds=60)
    assert err.value.status == 400


def test_project_id_shape_is_checked(ledger: AZ.AuthLedger) -> None:
    with pytest.raises(AZ.AuthError):
        ledger.grant("opencode", "alias-a", OPENCODE_SCOPE, upstream=UPSTREAM, caps=CAPS,
                     ttl_seconds=60, project_id="../etc")
    auth = ledger.grant("opencode", "alias-a", OPENCODE_SCOPE, upstream=UPSTREAM, caps=CAPS,
                        ttl_seconds=60, project_id="prj-0123456789ab")
    assert auth["project_id"] == "prj-0123456789ab"


# ---- per-use tokens --------------------------------------------------------------------------

def test_token_is_stored_as_a_hash_only(ledger: AZ.AuthLedger, tmp_path: Path) -> None:
    auth = grant(ledger)
    token, row = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=600)
    assert len(token) >= 32 and "token" not in row
    resolved_auth, resolved = ledger.resolve(token)
    assert resolved_auth["authorization_id"] == auth["authorization_id"]
    assert resolved["use_id"] == RUN and resolved["use_kind"] == "run"
    db = (tmp_path / "broker-state" / "broker.sqlite3")
    raw = b"".join(p.read_bytes() for p in db.parent.iterdir() if p.is_file())
    assert token.encode() not in raw
    with closing(sqlite3.connect(db)) as conn:
        hashes = [r[0] for r in conn.execute("SELECT token_hash FROM use_tokens")]
    assert hashes == [hashlib.sha256(token.encode()).hexdigest()]


def test_use_kind_must_match_the_id(ledger: AZ.AuthLedger) -> None:
    auth = grant(ledger)
    for kind, use_id in (("run", PRP), ("proposal", RUN), ("job", RUN), ("run", "run-x")):
        with pytest.raises(AZ.AuthError):
            ledger.issue_token(auth["authorization_id"], kind, use_id, ttl_seconds=60)


@pytest.mark.parametrize("token", ["", "nope", "x" * 300, None])
def test_unknown_token_is_not_authorized(ledger: AZ.AuthLedger, token) -> None:
    grant(ledger)
    with pytest.raises(AZ.AuthError) as err:
        ledger.resolve(token)
    assert (err.value.status, err.value.code) == (403, "not_authorized")


def test_revoke_invalidates_tokens_and_is_terminal(ledger: AZ.AuthLedger) -> None:
    auth = grant(ledger)
    token, _ = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=600)
    revoked = ledger.revoke(auth["authorization_id"])
    assert revoked["state"] == "revoked" and revoked["ended_at"]
    with pytest.raises(AZ.AuthError) as err:
        ledger.resolve(token)
    assert err.value.code == "not_authorized"
    with pytest.raises(AZ.AuthError):
        ledger.issue_token(auth["authorization_id"], "run", RUN2, ttl_seconds=600)
    assert ledger.revoke(auth["authorization_id"])["state"] == "revoked"  # idempotent


def test_unknown_authorization(ledger: AZ.AuthLedger) -> None:
    assert ledger.get("lau-000000000000") is None
    with pytest.raises(AZ.AuthError) as err:
        ledger.revoke("lau-000000000000")
    assert err.value.status == 404


def test_expiry_is_terminal_and_frees_the_agent(ledger: AZ.AuthLedger, clock: Clock) -> None:
    auth = grant(ledger, ttl=60)
    token, _ = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=600)
    clock.advance(61)
    assert ledger.get(auth["authorization_id"])["state"] == "expired"
    with pytest.raises(AZ.AuthError):
        ledger.resolve(token)
    assert ledger.active_for("hermes") is None
    assert grant(ledger)["state"] == "active"
    assert ledger.get(auth["authorization_id"])["state"] == "expired"


def test_use_token_expires_on_its_own_ttl(ledger: AZ.AuthLedger, clock: Clock) -> None:
    auth = grant(ledger)
    token, _ = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=30)
    clock.advance(31)
    with pytest.raises(AZ.AuthError):
        ledger.resolve(token)
    assert ledger.get(auth["authorization_id"])["state"] == "active"


def test_use_token_ttl_never_outlives_the_authorization(ledger: AZ.AuthLedger) -> None:
    auth = grant(ledger, ttl=60)
    _, row = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=10_000)
    assert row["expires_at"] <= auth["expires_at"]


def test_end_use_invalidates_only_that_use(ledger: AZ.AuthLedger) -> None:
    auth = grant(ledger)
    t1, _ = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=600)
    t2, _ = ledger.issue_token(auth["authorization_id"], "run", RUN2, ttl_seconds=600)
    assert ledger.end_use(RUN) == 1
    with pytest.raises(AZ.AuthError):
        ledger.resolve(t1)
    assert ledger.resolve(t2)[1]["use_id"] == RUN2
    assert ledger.end_use(RUN) == 0


def test_reissue_for_the_same_use_revokes_the_previous_token(ledger: AZ.AuthLedger) -> None:
    auth = grant(ledger)
    old, _ = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=600)
    new, _ = ledger.issue_token(auth["authorization_id"], "run", RUN, ttl_seconds=600)
    with pytest.raises(AZ.AuthError):
        ledger.resolve(old)
    assert ledger.resolve(new)[1]["use_id"] == RUN


# ---- caps and usage --------------------------------------------------------------------------

def test_request_cap_exhausts_the_authorization(ledger: AZ.AuthLedger) -> None:
    auth = grant(ledger)
    aid = auth["authorization_id"]
    for _ in range(3):
        ledger.reserve_request(aid)
    assert ledger.get(aid)["state"] == "exhausted"
    with pytest.raises(AZ.AuthError) as err:
        ledger.reserve_request(aid)
    assert (err.value.status, err.value.code) == (429, "cap_exceeded")
    token, _ = ("", None)
    with pytest.raises(AZ.AuthError):
        ledger.issue_token(aid, "run", RUN, ttl_seconds=60)
    del token


def test_token_cap_exhausts_the_authorization(ledger: AZ.AuthLedger) -> None:
    aid = grant(ledger)["authorization_id"]
    token, _ = ledger.issue_token(aid, "run", RUN, ttl_seconds=600)
    ledger.reserve_request(aid)
    ledger.add_usage(aid, 600, 500)
    auth = ledger.get(aid)
    assert auth["state"] == "exhausted" and auth["used"] == {"requests": 1, "tokens": 1100}
    with pytest.raises(AZ.AuthError) as err:
        ledger.resolve(token)
    assert (err.value.status, err.value.code) == (429, "cap_exceeded")


def test_usage_after_revoke_is_still_counted(ledger: AZ.AuthLedger) -> None:
    aid = grant(ledger)["authorization_id"]
    ledger.reserve_request(aid)
    ledger.revoke(aid)
    ledger.add_usage(aid, 5, 7)
    auth = ledger.get(aid)
    assert auth["state"] == "revoked" and auth["used"]["tokens"] == 12


def test_call_records_hold_metadata_only(ledger: AZ.AuthLedger) -> None:
    aid = grant(ledger)["authorization_id"]
    ledger.record_call({"authorization_id": aid, "use_id": RUN, "alias": "alias-a",
                        "upstream": UPSTREAM, "status": 200, "prompt_tokens": 3,
                        "completion_tokens": 4, "duration_ms": 12, "stream": False, "system_into_user": True,
                        "usage_source": "upstream", "error_code": None,
                        "stripped_fields": ["api_base"]})
    calls = ledger.calls_for_use(RUN)
    assert len(calls) == 1
    assert set(calls[0]) == {"at", "authorization_id", "use_id", "alias", "upstream",
                             "status", "prompt_tokens", "completion_tokens", "duration_ms", "stream",
                             "system_into_user", "usage_source", "error_code",
                             "stripped_fields"}
    assert calls[0]["system_into_user"] is True and calls[0]["stream"] is False
    assert calls[0]["upstream"] == UPSTREAM
    with pytest.raises(ValueError):
        ledger.record_call({"authorization_id": aid, "use_id": RUN, "alias": "alias-a",
                            "status": 200, "messages": [{"role": "user", "content": "hi"}]})


# ---- immutability (SQLite triggers) ----------------------------------------------------------

def _sql(ledger: AZ.AuthLedger, statement: str, *args) -> None:
    with closing(sqlite3.connect(ledger.path)) as conn:
        conn.execute(statement, args)
        conn.commit()


def test_terminal_state_never_returns_to_active(ledger: AZ.AuthLedger) -> None:
    aid = grant(ledger)["authorization_id"]
    ledger.revoke(aid)
    with pytest.raises(sqlite3.DatabaseError):
        _sql(ledger, "UPDATE authorizations SET state = 'active' WHERE authorization_id = ?", aid)
    with pytest.raises(sqlite3.DatabaseError):
        _sql(ledger, "UPDATE authorizations SET ended_at = NULL WHERE authorization_id = ?", aid)


def test_fixed_fields_are_immutable(ledger: AZ.AuthLedger) -> None:
    aid = grant(ledger)["authorization_id"]
    for column, value in (("agent", "opencode"), ("model_alias", "alias-x"),
                          ("upstream", "owner-litellm"),
                          ("data_scope", "[]"), ("caps_requests", 999),
                          ("expires_at", "2999-01-01T00:00:00+00:00")):
        with pytest.raises(sqlite3.DatabaseError):
            _sql(ledger, f"UPDATE authorizations SET {column} = ? WHERE authorization_id = ?",
                 value, aid)


def test_no_row_is_ever_deleted(ledger: AZ.AuthLedger) -> None:
    aid = grant(ledger)["authorization_id"]
    ledger.issue_token(aid, "run", RUN, ttl_seconds=60)
    ledger.record_call({"authorization_id": aid, "use_id": RUN, "alias": "alias-a",
                        "upstream": UPSTREAM, "status": 200})
    for table in ("authorizations", "use_tokens", "calls"):
        with pytest.raises(sqlite3.DatabaseError):
            _sql(ledger, f"DELETE FROM {table}")
    with pytest.raises(sqlite3.DatabaseError):
        _sql(ledger, "UPDATE calls SET status = 500")


def test_revoked_token_stays_revoked(ledger: AZ.AuthLedger) -> None:
    aid = grant(ledger)["authorization_id"]
    ledger.issue_token(aid, "run", RUN, ttl_seconds=60)
    ledger.end_use(RUN)
    with pytest.raises(sqlite3.DatabaseError):
        _sql(ledger, "UPDATE use_tokens SET revoked_at = NULL")
    with pytest.raises(sqlite3.DatabaseError):
        _sql(ledger, "UPDATE use_tokens SET token_hash = 'x'")


# ---- configure_live.py -----------------------------------------------------------------------
# Upstreams are fixed in code (owner decision 2026-12-06): ``owner-litellm`` (owner's manual
# testing only; master key from the owner's env file) and ``lab-vllm`` (LAN vLLM; key from a
# key file). broker.json selects the active one and maps aliases to upstream + model.

EXAMPLE = STUDIO / "broker" / "broker.example.json"
VLLM_KEY = "lab" + "vllm" + "-0a1b2c3d4e5f6a7b"


def _example() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _policy(tmp_path: Path, active: str) -> Path:
    data = _example()
    data["active_upstream"] = active
    return _write(tmp_path / "broker.json", json.dumps(data))


def _run(argv: list[str], environ: dict[str, str] | None = None) -> tuple[int, str]:
    out = io.StringIO()
    code = configure_live.main(argv, environ=environ or {}, out=out)
    return code, out.getvalue()


def test_example_policy_is_valid_keyless_and_automation_safe() -> None:
    data = _example()
    assert "key" not in json.dumps(data).lower()
    assert configure_live.validate_policy(data) == []
    assert data["active_upstream"] == "lab-vllm"
    upstreams = {v["upstream"] for v in data["aliases"].values()}
    assert upstreams == {"lab-vllm", "owner-litellm"}
    for alias in data["aliases"].values():
        assert alias["system_into_user"] is (alias["upstream"] == "owner-litellm")


def test_init_writes_broker_json_once(tmp_path: Path) -> None:
    target = tmp_path / "secrets" / "broker.json"
    code, out = _run(["init", "--broker-json", str(target)])
    assert code == 0, out
    first = target.read_bytes()
    assert configure_live.validate_policy(json.loads(first)) == []
    code, out = _run(["init", "--broker-json", str(target), "--alias", "x=y"])
    assert code != 0 and "exists" in out
    assert target.read_bytes() == first


def test_init_with_upstream_and_aliases(tmp_path: Path) -> None:
    target = tmp_path / "broker.json"
    code, out = _run(["init", "--broker-json", str(target), "--upstream", "lab-vllm",
                      "--alias", "lab-chat=Org/Model-8B", "--alias", "lab-small=small"])
    assert code == 0, out
    data = json.loads(target.read_text("utf-8"))
    assert data["active_upstream"] == "lab-vllm"
    assert data["aliases"]["lab-chat"] == {"upstream": "lab-vllm", "model": "Org/Model-8B",
                                           "system_into_user": False}
    assert set(data["aliases"]) == {"lab-chat", "lab-small"}
    target2 = tmp_path / "b2.json"
    _run(["init", "--broker-json", str(target2), "--upstream", "owner-litellm",
          "--alias", "sonnet=claude-sonnet-5.5"])
    assert json.loads(target2.read_text("utf-8"))["aliases"]["sonnet"]["system_into_user"] is True


@pytest.mark.parametrize("mutate,problem", [
    (lambda d: d.update(api_key="x"), "unknown_field"),
    (lambda d: d.update(upstream_url="http://evil.example:4000"), "unknown_field"),
    (lambda d: d.update(active_upstream="http://evil.example:4000"), "active_upstream"),
    (lambda d: d.update(active_upstream="other"), "active_upstream"),
    (lambda d: d["aliases"].update({"bad alias!": {"upstream": "lab-vllm", "model": "m",
                                                   "system_into_user": False}}), "alias"),
    (lambda d: d["aliases"].update({"x": {"upstream": "lab-vllm", "model": "m",
                                          "system_into_user": "yes"}}), "system_into_user"),
    (lambda d: d["aliases"].update({"x": {"upstream": "lab-vllm", "model": "m",
                                          "system_into_user": False,
                                          "api_base": "http://h"}}), "unknown_field"),
    (lambda d: d["aliases"].update({"x": {"upstream": "nowhere", "model": "m",
                                          "system_into_user": False}}), "upstream"),
    (lambda d: d["aliases"].update({"x": {"upstream": "lab-vllm", "model": "",
                                          "system_into_user": False}}), "model"),
    (lambda d: d.update(aliases={}), "aliases"),
    (lambda d: d.update(aliases={k: v for k, v in d["aliases"].items()
                                 if v["upstream"] != d["active_upstream"]}), "aliases"),
    (lambda d: d["caps"].update(requests=0), "caps"),
    (lambda d: d["caps"].update(tokens="many"), "caps"),
    (lambda d: d["caps"].update(master_key="x"), "unknown_field"),
    (lambda d: d.update(schema=2), "schema"),
])
def test_policy_validation_rejects(mutate, problem) -> None:
    data = _example()
    mutate(data)
    problems = configure_live.validate_policy(data)
    assert problems and any(problem in p for p in problems), problems


def test_policy_with_a_key_shaped_value_is_refused() -> None:
    data = _example()
    data["aliases"]["x"] = {"upstream": "lab-vllm", "model": FAKE_KEY, "system_into_user": False}
    problems = configure_live.validate_policy(data)
    assert any("key" in p for p in problems)
    assert all(FAKE_KEY not in p for p in problems)


def test_check_owner_litellm_without_printing_value_or_path(tmp_path: Path) -> None:
    broker_json = _policy(tmp_path, "owner-litellm")
    env = _write(tmp_path / "owner-secret-dir-name" / "o.env",
                 f"OTHER=1\n# comment\n{KEY_VAR}={FAKE_KEY}\n")
    before = set(tmp_path.rglob("*"))
    code, out = _run(["check", "--broker-json", str(broker_json)],
                     environ={"STUDIO_LITELLM_ENV_FILE": str(env)})
    assert code == 0, out
    assert "active_upstream: owner-litellm" in out and "key_value: present" in out
    assert FAKE_KEY not in out and "fakeowner" not in out
    assert str(env) not in out and "owner-secret-dir-name" not in out
    assert set(tmp_path.rglob("*")) == before  # nothing copied or written


def test_check_lab_vllm_key_file(tmp_path: Path) -> None:
    broker_json = _policy(tmp_path, "lab-vllm")
    key = _write(tmp_path / "lab-secret-dir" / "k", VLLM_KEY + "\n")
    code, out = _run(["check", "--broker-json", str(broker_json), "--for-automation"],
                     environ={"STUDIO_VLLM_KEY_FILE": str(key)})
    assert code == 0, out
    assert "active_upstream: lab-vllm" in out and "key_value: present" in out
    assert VLLM_KEY not in out and "lab-secret-dir" not in out
    # Only the active upstream's key source is checked; the owner env var is irrelevant here.
    assert "STUDIO_LITELLM_ENV_FILE" not in out


@pytest.mark.parametrize("body", [VLLM_KEY, f"  {VLLM_KEY}\r\n", f"\n{VLLM_KEY}\n\n"])
def test_lab_vllm_key_is_trimmed(tmp_path: Path, body: str) -> None:
    import broker_service as BS

    key, status = BS.read_key(BS.UPSTREAMS["lab-vllm"], _write(tmp_path / "k", body))
    assert status == "present" and key is not None and key.value == VLLM_KEY


@pytest.mark.parametrize("body", ["", "\n", "two words\n", "a\nb\n"])
def test_check_lab_vllm_rejects_a_malformed_key_file(tmp_path: Path, body: str) -> None:
    broker_json = _policy(tmp_path, "lab-vllm")
    key = _write(tmp_path / "k", body)
    code, out = _run(["check", "--broker-json", str(broker_json), "--vllm-key-file", str(key)])
    assert code != 0 and "key_value: missing" in out


def test_check_accepts_quoted_and_exported_values(tmp_path: Path) -> None:
    broker_json = _policy(tmp_path, "owner-litellm")
    for line in (f'{KEY_VAR}="{FAKE_KEY}"', f"export {KEY_VAR}='{FAKE_KEY}'"):
        env = _write(tmp_path / "o.env", line + "\n")
        code, out = _run(["check", "--broker-json", str(broker_json), "--env-file", str(env)])
        assert code == 0, out
        assert FAKE_KEY not in out


@pytest.mark.parametrize("body", ["", "OTHER=1\n", f"{KEY_VAR}=\n", f"{KEY_VAR}=\"\"\n",
                                  f"# {KEY_VAR}={FAKE_KEY}\n"])
def test_check_fails_without_a_key_line(tmp_path: Path, body: str) -> None:
    broker_json = _policy(tmp_path, "owner-litellm")
    env = _write(tmp_path / "o.env", body)
    code, out = _run(["check", "--broker-json", str(broker_json), "--env-file", str(env)])
    assert code != 0 and "key_value: missing" in out
    assert FAKE_KEY not in out


def test_check_fails_when_key_file_is_missing_or_unset(tmp_path: Path) -> None:
    broker_json = _policy(tmp_path, "owner-litellm")
    code, out = _run(["check", "--broker-json", str(broker_json)])
    assert code != 0 and "STUDIO_LITELLM_ENV_FILE" in out
    missing = tmp_path / "nowhere" / "o.env"
    code, out = _run(["check", "--broker-json", str(broker_json), "--env-file", str(missing)])
    assert code != 0 and "key_file: missing" in out and str(missing) not in out
    lab = _policy(tmp_path, "lab-vllm")
    code, out = _run(["check", "--broker-json", str(lab)])
    assert code != 0 and "STUDIO_VLLM_KEY_FILE" in out


def test_check_fails_on_an_invalid_policy(tmp_path: Path) -> None:
    broker_json = _write(tmp_path / "broker.json",
                         json.dumps({"schema": 1, "aliases": {}, "caps": {}}))
    env = _write(tmp_path / "o.env", f"{KEY_VAR}={FAKE_KEY}\n")
    code, out = _run(["check", "--broker-json", str(broker_json), "--env-file", str(env)])
    assert code != 0 and "broker_json: invalid" in out


def test_key_file_inside_the_repository_is_refused(tmp_path: Path) -> None:
    broker_json = _policy(tmp_path, "lab-vllm")
    code, out = _run(["check", "--broker-json", str(broker_json), "--vllm-key-file",
                      str(EXAMPLE)])
    assert code != 0 and "inside_repository" in out


# ---- automation can never select owner-litellm ------------------------------------------------

def test_automation_check_refuses_owner_litellm(tmp_path: Path) -> None:
    broker_json = _policy(tmp_path, "owner-litellm")
    env = _write(tmp_path / "o.env", f"{KEY_VAR}={FAKE_KEY}\n")
    code, out = _run(["check", "--for-automation", "--broker-json", str(broker_json),
                      "--env-file", str(env)])
    assert code != 0 and "owner_upstream_not_for_automation" in out


def test_automation_init_refuses_owner_litellm(tmp_path: Path) -> None:
    target = tmp_path / "broker.json"
    code, out = _run(["init", "--for-automation", "--broker-json", str(target),
                      "--upstream", "owner-litellm", "--alias", "s=claude-sonnet-5.5"])
    assert code != 0 and "owner_upstream_not_for_automation" in out
    assert not target.exists()


def test_automation_init_defaults_to_lab_vllm(tmp_path: Path) -> None:
    target = tmp_path / "broker.json"
    code, out = _run(["init", "--for-automation", "--broker-json", str(target)])
    assert code == 0, out
    assert json.loads(target.read_text("utf-8"))["active_upstream"] == "lab-vllm"


def test_acceptance_files_never_name_owner_litellm() -> None:
    """Automated acceptance must not be able to select the owner's proxy (owner decision)."""
    for path in (STUDIO / "acceptance").rglob("*"):
        if path.is_file() and path.suffix in {".py", ".yaml", ".yml", ".json", ".md"}:
            text = path.read_text(encoding="utf-8", errors="replace")
            assert "owner-litellm" not in text, path.name
            assert "host.docker.internal:4000" not in text, path.name
