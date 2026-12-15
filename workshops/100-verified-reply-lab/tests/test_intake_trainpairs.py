"""Gate-curated reply-training pairs (Workshop 2 two-field JSONL)."""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime

import pytest

pytest.importorskip("pyarrow")

from test_intake_viewer import TIER, _request, make_env  # noqa: E402

from verified_reply.intake import trainpairs  # noqa: E402

DOM = "sinabis-oil.com"
ALICE = {"name": "Keller, Alice", "email": f"alice.keller@{DOM}"}
BOB = {"name": "Ludwig, Bob", "email": f"bob.ludwig@{DOM}"}
DANA = {"name": "Fischer, Dana", "email": f"dana.fischer@{DOM}"}
SIG_A = "\nRegards\nKeller, Alice\nHead of IT, Sinabis Oil & Gas GmbH\n"
SIG_B = ("\nRegards\nLudwig, Bob\nController, Sinabis Oil & Gas GmbH\n+49 471 0000-00\n\n"
         "This e-mail and any attachments are confidential.\n")
BUDGET = "Please confirm the numbers for the quarterly budget review meeting today."


def _r(idx, when, sender, to, body, *, subject="Status", irt="", cc=(), mid=None):
    day, hour = when
    return {
        "idx": idx, "file": f"emails/{idx}.eml", "case_id": f"c{idx}", "case_kind": "thread",
        "case_size": 2, "position": 1, "date": datetime(2024, 1, day, hour, 0, tzinfo=UTC),
        "lang": "en", "subject": subject, "from": sender,
        "to": [{"name": p["name"], "email": p["email"]} for p in to],
        "cc": [{"name": "", "email": a} for a in cc], "message_id": mid or f"m{idx}@{DOM}",
        "in_reply_to": irt, "model_tag": "", "model": "", "calendar_method": "",
        "attachments": [], "words": len(body.split()), "bytes": len(body), "duplicate_of": "",
        "text": body, "body": body,
    }


def _rows():
    many = [f"reader{i}@{DOM}" for i in range(9)]
    rows = [
        _r(0, (1, 8), ALICE, [BOB], "Hello Bob" + SIG_A),
        _r(1, (1, 9), BOB, [ALICE], "Hi Alice" + SIG_B, irt=f"m0@{DOM}"),
        _r(2, (1, 10), DANA, [ALICE], "Hey Alice"),
        _r(3, (2, 9), ALICE, [BOB], "Can you check the budget figures?" + SIG_A,
           subject="Budget", irt=f"m1@{DOM}"),
        _r(4, (3, 9), BOB, [ALICE], "Yes, the figures are fine, I checked them twice." + SIG_B
           + "\n-----Original Message-----\n> Can you check the budget figures?",
           subject="RE: Budget", irt=f"m3@{DOM}"),
        _r(5, (4, 9), DANA, [BOB], "Lunch on Friday?"),
        _r(6, (5, 9), ALICE, [BOB], "We have new bank details for the supplier.",
           subject="New bank details"),
        _r(7, (5, 11), BOB, [ALICE], "Noted, thanks." + SIG_B, irt=f"m6@{DOM}"),
        _r(8, (6, 9), ALICE, [BOB], BUDGET + "\nThanks" + SIG_A, subject="Numbers"),
        _r(9, (6, 11), BOB, [ALICE], BUDGET, irt=f"m8@{DOM}"),
        _r(10, (7, 9), ALICE, [BOB], "Ping" + SIG_A, subject="Ping"),
        _r(11, (7, 11), BOB, [ALICE], "> Ping", irt=f"m10@{DOM}"),
        _r(12, (8, 9), ALICE, [BOB], "Same question again" + SIG_A, subject="Dup"),
        _r(13, (8, 11), BOB, [ALICE], "Sure, will do." + SIG_B, irt=f"m12@{DOM}"),
        _r(14, (8, 9), ALICE, [BOB], "Same question again" + SIG_A, subject="Dup"),
        _r(15, (8, 12), BOB, [ALICE], "Sure, will do." + SIG_B, irt=f"m14@{DOM}"),
        _r(16, (9, 9), ALICE, [BOB], "Circular to everyone" + SIG_A, subject="Circular",
           cc=many),
        _r(17, (9, 11), BOB, [ALICE], "Thanks for the circular." + SIG_B, irt=f"m16@{DOM}"),
    ]
    # A long chain: alice and bob alternate, each replying to the previous message.
    prev = ""
    for k in range(8):
        idx = 18 + k
        sender, to = (ALICE, [BOB]) if k % 2 == 0 else (BOB, [ALICE])
        rows.append(_r(idx, (10, 8 + k), sender, to, f"Chain message {k}" +
                       (SIG_A if sender is ALICE else SIG_B), subject="Chain", irt=prev))
        prev = f"m{idx}@{DOM}"
    rows.append(_r(26, (11, 9), BOB, [ALICE], "Closing the loop" + SIG_B))
    rows.append(_r(27, (11, 10), ALICE, [BOB], "Last note" + SIG_A))
    return rows


@pytest.fixture()
def env(tmp_path):
    e = make_env(tmp_path, _rows(), templates=())
    yield e
    e["viewer"].close()


def test_reply_found_via_in_reply_to_and_cleaned(env):
    t = env["viewer"].training(3)
    assert t["eligible"], t["exclusion"]
    assert t["meta"]["owner"] == "bob.ludwig"
    assert t["meta"]["reply_message_key"] == f"{TIER}:bob.ludwig:s4"
    reply = json.loads(t["jsonl"])["reply"]
    assert reply == "Yes, the figures are fine, I checked them twice."
    assert "Ludwig, Bob" in t["stripped"]["signature"]
    assert "confidential" in t["stripped"]["signature"]
    assert "Can you check" in t["stripped"]["quoted_history"]
    assert trainpairs.validate_pair_fields(json.loads(t["jsonl"])) is None


def test_ancestor_chain_order_and_cap(env):
    t = env["viewer"].training(3)
    subjects = [m["body"].splitlines()[0] for m in t["conversation_mails"]]
    assert subjects == ["Hello Bob", "Hi Alice", "Can you check the budget figures?"]
    conv = json.loads(t["jsonl"])["conversation"]
    assert conv.index("Can you check") < conv.index("Hi Alice") < conv.index("Hello Bob")
    assert conv.startswith("-----Original Message-----\nFrom: Keller, Alice")
    chain = env["viewer"].training(24)  # alice's 7th chain message, bob's copy
    assert chain["meta"]["thread_depth"] == trainpairs.MAX_ANCESTORS + 1
    firsts = [m["body"].splitlines()[0] for m in chain["conversation_mails"]]
    assert firsts == [f"Chain message {k}" for k in range(1, 7)]


def test_each_exclusion_code(env):
    v = env["viewer"]
    assert v.training(5)["exclusion"]["code"] == "no_owner_reply"
    protected = v.training(6)
    assert protected["exclusion"]["code"] == "gate_not_drafting"
    assert "payment-change" in protected["exclusion"]["reason"]
    circular = v.training(16)
    assert circular["meta"]["gate_route"] == "file"
    assert circular["exclusion"]["reason"].startswith("gate route file")
    assert v.training(8)["exclusion"]["code"] == "target_in_conversation"
    assert v.training(10)["exclusion"]["code"] == "empty"
    sent_only = v.training(4, 0)
    assert sent_only["meta"]["owner"] == "alice.keller"  # falls back to the Inbox copy


def test_spoofed_or_quarantined_mail_is_excluded_with_the_gate_reason():
    decision = {"route": "quarantine", "deciding_rule": "builtin:auth-required",
                "reason": "suspected spoofing (FR-029)", "rule_version": 1}
    header = {"from": "a@x.example", "from_name": "A", "to": [], "cc": [], "subject": "s",
              "date": "2024-01-01T00:00:00Z", "lang": "en", "body": "hello"}
    pair = trainpairs.build_pair(header, ancestors=[], reply=dict(header, body="reply text"),
                                 decision=decision, message_key="10k:o:1", owner="o")
    assert not pair["eligible"]
    assert pair["exclusion"] == {"code": "gate_not_drafting",
                                 "reason": "gate route quarantine: suspected spoofing (FR-029)"}


def test_export_drops_duplicates_and_manifest_reconciles(env, tmp_path):
    out = tmp_path / "pairs" / "reply-pairs.jsonl"
    manifest = trainpairs.export(env["viewer"], out_path=out, progress=lambda _m: None)
    lines = out.read_text(encoding="utf-8").splitlines()
    counts = manifest["counts"]
    assert counts["pairs"] == len(lines) > 0
    assert counts["inbox_items_examined"] == counts["pairs"] + counts["excluded"]
    assert manifest["exclusions_by_code"]["duplicate"] == 1
    assert sum(manifest["inbox_by_gate_route"].values()) == counts["inbox_items_examined"]
    assert manifest["jsonl_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    for line in lines:
        row = json.loads(line)
        assert set(row) == {"conversation", "reply"}
        assert trainpairs.validate_pair_fields(row) is None
    again = trainpairs.export(env["viewer"], out_path=out, progress=lambda _m: None)
    assert again["jsonl_sha256"] == manifest["jsonl_sha256"]


def test_training_api_is_get_only(env):
    from verified_reply.intake import viewer

    server = viewer.make_server(env["viewer"], 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        resp, data = _request(port, "GET", "/api/row/3/training")
        assert resp.status == 200 and json.loads(data)["eligible"] is True
        resp, _ = _request(port, "POST", "/api/row/3/training")
        assert resp.status == 405
    finally:
        server.shutdown()
        server.server_close()
