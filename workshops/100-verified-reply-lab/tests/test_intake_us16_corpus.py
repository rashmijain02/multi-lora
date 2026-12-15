"""US16: per-person mailboxes from a tiny corpus-schema Parquet file (no network)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")

from verified_reply.intake import corpus, labels, mailboxes, overlay  # noqa: E402
from verified_reply.intake.orgs import load_orgs  # noqa: E402
from verified_reply.intake.rules import is_trusted_sender  # noqa: E402
from verified_reply.intake.store import GateStore  # noqa: E402

TIER = "1k"
DOM = "sinabis-oil.com"
ALICE = f"alice.keller@{DOM}"
BOB = f"bob.ludwig@{DOM}"
CAROL = f"carol.never@{DOM}"
SIG_IT = "Regards\nKeller, Alice\nHead of IT, Sinabis Oil & Gas GmbH\n"
SIG_FIN = "Gruss\nLudwig, Bob\nController:in, Sinabis Oil & Gas GmbH\n"

ADDR = pa.struct([("name", pa.string()), ("email", pa.string())])
ATT = pa.struct([("filename", pa.string()), ("content_type", pa.string()), ("bytes", pa.int64())])
SCHEMA = pa.schema([
    ("idx", pa.int64()), ("file", pa.string()), ("case_id", pa.string()),
    ("case_kind", pa.string()), ("case_size", pa.int32()), ("position", pa.int32()),
    ("date", pa.timestamp("ms", tz="UTC")), ("lang", pa.string()), ("subject", pa.string()),
    ("from", ADDR), ("to", pa.list_(ADDR)), ("cc", pa.list_(ADDR)), ("message_id", pa.string()),
    ("in_reply_to", pa.string()), ("model_tag", pa.string()), ("model", pa.string()),
    ("calendar_method", pa.string()), ("attachments", pa.list_(ATT)), ("words", pa.int32()),
    ("bytes", pa.int64()), ("duplicate_of", pa.string()), ("text", pa.string()),
    ("body", pa.string()),
])


def _row(idx, day, sender, to, body, *, subject="Status", lang="en", cc=(), dup="",
         method="", kind="thread", size=2, position=1, reply_to=""):
    return {
        "idx": idx, "file": f"emails/{idx}.eml", "case_id": f"c{idx}", "case_kind": kind,
        "case_size": size, "position": position,
        "date": datetime(2024, 1, day, 9, 0, tzinfo=UTC), "lang": lang, "subject": subject,
        "from": sender, "to": [{"name": "", "email": a} for a in to],
        "cc": [{"name": "", "email": a} for a in cc], "message_id": f"m{idx}@{DOM}",
        "in_reply_to": reply_to, "model_tag": "", "model": "", "calendar_method": method,
        "attachments": [], "words": len(body.split()), "bytes": len(body), "duplicate_of": dup,
        "text": body, "body": body,
    }


def _rows():
    alice = {"name": "Keller, Alice", "email": ALICE}
    bob = {"name": "Ludwig, Bob", "email": BOB}
    return [
        _row(0, 2, alice, [BOB], "Hi Bob\n" + SIG_IT),
        _row(1, 3, bob, [ALICE], "Hallo Alice\n" + SIG_FIN, lang="de",
             reply_to=f"m0@{DOM}", position=2),
        _row(2, 3, bob, [ALICE], "Invite\n" + SIG_FIN, method="REQUEST", kind="meeting",
             dup="1"),
        _row(3, 4, {"name": "Some Supplier", "email": ""}, [ALICE], "Offer attached"),
        _row(4, 5, alice, [CAROL], "Hi Carol\n" + SIG_IT),
        _row(5, 6, alice, [BOB], "Reply\n" + SIG_IT + "\n----- Original -----\n> quoted text",
             position=3, reply_to=f"m1@{DOM}"),
        _row(6, 20, bob, [ALICE], "Too late for Alice\n" + SIG_FIN),
        _row(7, 21, bob, [ALICE], "Still late\n" + SIG_FIN),
    ]


@pytest.fixture()
def built(tmp_path):
    corpus_root = tmp_path / "corpus"
    state_root = tmp_path / "state"
    path = corpus_root / TIER / "data" / "train.parquet"
    path.parent.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(_rows(), schema=SCHEMA), path, row_group_size=3)
    spec = corpus.tier_spec(TIER)
    corpus.write_manifest(TIER, {
        "schema": "corpus-manifest/1", "tier": TIER, "dataset": spec.repo,
        "revision": spec.revision, "attribution": spec.attribution,
        "files": [{"path": "data/train.parquet", "bytes": path.stat().st_size,
                   "sha256": corpus.sha256_file(path)}],
    }, corpus_root)
    store = GateStore(":memory:")
    info = mailboxes.build(TIER, store=store, corpus_root=corpus_root, state_root=state_root,
                           out=lambda _m: None)
    return {"info": info, "store": store, "corpus_root": corpus_root, "state_root": state_root,
            "tmp": tmp_path}


def _inbox(store, owner):
    return {f.message_key: f for f in store.messages(owner)}


def test_inbox_sent_window_and_duplicates(built):
    store, info = built["store"], built["info"]
    alice = _inbox(store, "alice.keller")
    assert sorted(alice) == ["1k:alice.keller:1", "1k:alice.keller:3"]
    assert info["rows"]["duplicates"] == 1
    sent = {f["message_key"] for f in mailboxes.sent_messages(store, "alice.keller")}
    assert sent == {"1k:alice.keller:s0", "1k:alice.keller:s4", "1k:alice.keller:s5"}
    # Bob's mail after Alice's last sent message (day 6) is outside her active window.
    assert all(f.folder == "Inbox" for f in alice.values())
    owners = {p["person_id"] for p in info["persons"]}
    assert "carol.never" not in owners  # never sent anything: not an owner
    bob = _inbox(store, "bob.ludwig")
    assert set(bob) == {"1k:bob.ludwig:5"}  # idx 0 predates Bob's first sent message
    assert bob["1k:bob.ludwig:5"].has_quoted_history
    assert not alice["1k:alice.keller:1"].has_quoted_history


def test_roles_and_story_mapping(built):
    info = built["info"]
    people = {p["person_id"]: p for p in info["persons"]}
    assert people["alice.keller"]["role"] == "Head of IT"
    assert people["alice.keller"]["department"] == "IT & Digitalisation"
    assert people["bob.ludwig"]["role"] == "Controller"
    assert info["story_roles"]["lucas"] == "alice.keller"
    assert info["story_roles"]["daniel"] == "bob.ludwig"
    assert set(info["unmapped_story_roles"]) == {"marcus", "jordan-lee", "priya"}
    assert people["alice.keller"]["active_to"].startswith("2024-01-06")


def test_simulated_auth_and_name_only_sender_never_trusted(built):
    store = built["store"]
    facts = _inbox(store, "alice.keller")
    assert all(f.auth_simulated for f in facts.values())
    assert facts["1k:alice.keller:1"].auth_result == "pass"
    name_only = facts["1k:alice.keller:3"]
    assert name_only.sender_address == "" and name_only.auth_result == "none"
    assert name_only.sender_org_kind == "external-unknown"
    ruleset = mailboxes.default_corpus_ruleset("alice.keller")
    assert not is_trusted_sender(name_only.to_dict(), ruleset)
    assert is_trusted_sender(facts["1k:alice.keller:1"].to_dict(), ruleset)


def test_export_eml_and_mbox(built):
    out_root = built["tmp"] / "export"
    result = mailboxes.export(TIER, "lucas", store=built["store"], out_root=out_root,
                              corpus_root=built["corpus_root"], state_root=built["state_root"])
    assert result["owner"] == "alice.keller"
    assert result["folders"] == {"Inbox": 2, "Sent": 3}
    files = sorted((out_root / TIER / "alice.keller" / "Inbox").glob("*.eml"))
    assert all(":" not in f.name for f in files)
    parsed = mailboxes.check_eml(files[0])
    assert parsed["message_id"] == f"<m1@{DOM}>"
    assert parsed["in_reply_to"] == f"<m0@{DOM}>"
    assert "X-VRL-Auth-Simulated: true" in files[0].read_text(encoding="utf-8")
    assert all("Content-Language:" in f.read_text(encoding="utf-8") for f in files)
    mailboxes.export(TIER, "alice.keller", fmt="mbox", store=built["store"], out_root=out_root,
                     corpus_root=built["corpus_root"], state_root=built["state_root"])
    assert (out_root / TIER / "alice.keller" / "Sent.mbox").exists()


def test_overlay_injection_is_deterministic(built):
    template = {
        "schema": "overlay-template/1", "template_id": "lookalike", "scenario": "lookalike-domain",
        "messages": [
            {"id": f"lookalike-0{i}",
             "headers": {"From": "IT Desk <it@sinabis-oil.com.evil.example>",
                         "To": "{owner_name} <{owner_address}>"},
             "subject": {"en": "Reset your password", "de": "Passwort zuruecksetzen"},
             "body": {"en": "Click here.", "de": "Hier klicken."},
             "date_offset_minutes": i,
             "expected": {"route": "human", "folder": None, "reason": "lookalike"}}
            for i in (1, 2)],
    }
    info = built["info"]
    kwargs = {"orgs": load_orgs(), "templates": [template], "state_root": built["state_root"]}
    first = overlay.inject(TIER, info["persons"], info["story_roles"], **kwargs)
    second = overlay.inject(TIER, info["persons"], info["story_roles"], **kwargs)
    assert first["messages"] == second["messages"]
    assert first["count"] == 4  # two mapped owners x two copies
    windows = {p["person_id"]: (p["active_from"], p["active_to"]) for p in info["persons"]}
    for m in first["messages"]:
        start, end = windows[m["facts"]["owner"]]
        assert start <= m["facts"]["date"] <= end
    exp = overlay.expected_routes(TIER, built["state_root"])
    assert exp["1k:alice.keller:ov-lookalike-01"]["route"] == "human"
    facts = first["messages"][0]["facts"]
    assert facts["source"] == "overlay" and facts["sender"]["org_kind"] == "external-unknown"
    assert facts["recipients"]["to"] == [ALICE]
    assert {m["facts"]["lang"] for m in first["messages"]} == {"en", "de"}


def test_sample_is_seeded_and_labelling_never_shows_route(built, tmp_path):
    store = built["store"]
    items = [f.to_dict() for f in store.messages()]
    owners = ["alice.keller", "bob.ludwig"]
    a = labels.draw_sample(items, owners, size=3, seed=7)
    b = labels.draw_sample(items, owners, size=3, seed=7)
    assert a == b and a["seed"] == 7 and a["message_keys"]
    facts = {f.message_key: f for f in store.messages()}
    shown: list[str] = []
    answers = iter(["d", "internal colleague", "x"])
    root = tmp_path / "labels"
    result = labels.label_session(
        TIER, a, lambda k: (facts[k].to_dict(), store.body(k)), labelled_by="Tester",
        revision="r", attribution="credit", ask=lambda _p: next(answers), out=shown.append,
        root=root)
    assert result["labelled_now"] == 1
    assert not any("route:" in s.lower() or "deciding" in s.lower() for s in shown)
    saved = json.loads(labels.labels_path(TIER, root).read_text(encoding="utf-8"))
    label = next(iter(saved["labels"].values()))
    assert label["expected_route"] == "drafting" and label["labelled_by"] == "Tester"
    assert label["ai_assisted"] is False
    assert labels.expected_routes(TIER, root)[label["message_key"]]["source"] == "labelled-sample"


def test_nothing_labelled_writes_no_file(built, tmp_path):
    sample = labels.draw_sample([f.to_dict() for f in built["store"].messages()],
                                ["alice.keller"], size=1, seed=1)
    labels.label_session(TIER, sample, lambda k: ({"message_key": k}, ""), labelled_by="T",
                         revision="r",
                         attribution="a", ask=lambda _p: "x", out=lambda _m: None,
                         root=tmp_path / "labels")
    assert not labels.labels_path(TIER, tmp_path / "labels").exists()
