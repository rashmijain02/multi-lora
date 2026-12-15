"""Side-by-side data viewer (`vrl corpus view`) on a tiny corpus built in tmp_path."""

from __future__ import annotations

import argparse
import http.client
import json
import re
import sqlite3
import threading
from datetime import UTC, datetime

import pytest

pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")

from verified_reply.intake import cmd_viewer, corpus, mailboxes, overlay, viewer  # noqa: E402
from verified_reply.intake.gate import route_mailbox  # noqa: E402
from verified_reply.intake.orgs import load_orgs  # noqa: E402
from verified_reply.intake.rules import load_protections  # noqa: E402
from verified_reply.intake.store import GateStore  # noqa: E402

TIER = "10k"
DOM = "sinabis-oil.com"
ALICE = f"alice.keller@{DOM}"
BOB = f"bob.ludwig@{DOM}"
CAROL = f"carol.never@{DOM}"
SIG_IT = "Regards\nKeller, Alice\nHead of IT, Sinabis Oil & Gas GmbH\n"
SIG_FIN = "Gruss\nLudwig, Bob\nController:in, Sinabis Oil & Gas GmbH\n"
SCRIPT = "<script>alert('x')</script>"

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


def _row(idx, day, sender, to, body, *, subject="Status", lang="en", dup="", atts=()):
    return {
        "idx": idx, "file": f"emails/{idx}.eml", "case_id": f"c{idx}", "case_kind": "thread",
        "case_size": 2, "position": 1, "date": datetime(2024, 1, day, 9, 0, tzinfo=UTC),
        "lang": lang, "subject": subject, "from": sender,
        "to": [{"name": "", "email": a} for a in to], "cc": [], "message_id": f"m{idx}@{DOM}",
        "in_reply_to": "", "model_tag": "", "model": "", "calendar_method": "",
        "attachments": list(atts), "words": len(body.split()), "bytes": len(body),
        "duplicate_of": dup, "text": body + "\nConfidential footer.\n", "body": body,
    }


def _rows():
    alice = {"name": "Keller, Alice", "email": ALICE}
    shouty = {"name": "Keller, Alice", "email": ALICE.replace("alice", "Alice")}
    bob = {"name": "Ludwig, Bob", "email": BOB}
    nobody = {"name": "Nobody Known", "email": ""}
    return [
        _row(0, 2, alice, [BOB], "Hi Bob\n" + SIG_IT),
        _row(1, 3, bob, [ALICE], "Hallo Alice\n" + SIG_FIN, lang="de", subject="Budget"),
        _row(2, 3, bob, [ALICE], "Invite\n" + SIG_FIN, dup="emails/1.eml"),
        _row(3, 4, {"name": "Some Supplier", "email": ""}, [ALICE], "Offer attached"),
        _row(4, 5, alice, [CAROL], "Hi Carol\n" + SIG_IT,
             atts=[{"filename": "plan.pdf", "content_type": "application/pdf", "bytes": 10}]),
        _row(5, 6, shouty, [BOB], f"Reply {SCRIPT}\n" + SIG_IT),
        _row(6, 20, bob, [ALICE], "Too late for Alice\n" + SIG_FIN),
        _row(7, 21, bob, [ALICE], "Still late\n" + SIG_FIN),
        _row(8, 7, nobody, [CAROL], "Nobody gets this"),
    ]


TEMPLATE = {
    "schema": "overlay-template/1", "template_id": "lookalike", "scenario": "lookalike-domain",
    "messages": [{
        "id": "lookalike-01",
        "headers": {"From": "IT Desk <it@sinabis-oil.com.evil.example>",
                    "To": "{owner_name} <{owner_address}>"},
        "subject": {"en": "Reset your password"}, "body": {"en": "Click <b>here</b>."},
        "date_offset_minutes": 0,
        "expected": {"route": "human", "folder": None, "reason": "lookalike"}}],
}


def make_env(tmp_path, rows, templates=(TEMPLATE,)):
    """Tiny corpus tier, mailboxes, overlay, and routed gate store under ``tmp_path``."""
    corpus_root = tmp_path / "corpus"
    state_root = tmp_path / "state"
    path = corpus_root / TIER / "data" / "train.parquet"
    path.parent.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path, row_group_size=3)
    spec = corpus.tier_spec(TIER)
    corpus.write_manifest(TIER, {
        "schema": "corpus-manifest/1", "tier": TIER, "dataset": spec.repo,
        "revision": spec.revision, "attribution": spec.attribution,
        "files": [{"path": "data/train.parquet", "bytes": path.stat().st_size,
                   "sha256": corpus.sha256_file(path)}],
    }, corpus_root)
    gate_path = mailboxes.tier_state_dir(TIER, state_root) / "gate.sqlite3"
    store = GateStore(gate_path)
    orgs = load_orgs()
    info = mailboxes.build(TIER, store=store, corpus_root=corpus_root, state_root=state_root,
                           orgs=orgs, out=lambda _m: None)
    if templates:
        injected = overlay.inject(TIER, info["persons"], info["story_roles"], orgs=orgs,
                                  templates=list(templates), state_root=state_root)
        store.put_messages([mailboxes._facts(m["facts"], m["body"])
                            for m in injected["messages"]])
    protections = load_protections()
    for owner in store.owners():
        ruleset = mailboxes.default_corpus_ruleset(owner)
        store.put_decisions(route_mailbox(store.messages(owner), ruleset, protections),
                            rule_version=ruleset.version)
    store.close()
    v = viewer.Viewer(TIER, corpus_root=corpus_root, state_root=state_root, gate_path=gate_path,
                      index_root=tmp_path / "viewer", out=lambda _m: None)
    return {"viewer": v, "corpus_root": corpus_root, "state_root": state_root,
            "gate_path": gate_path, "tmp": tmp_path}


@pytest.fixture()
def built(tmp_path):
    env = make_env(tmp_path, _rows())
    yield env
    env["viewer"].close()


def test_index_built_once_and_random_access(built, tmp_path):
    v = built["viewer"]
    assert v.total == 9
    assert v.index_file == tmp_path / "viewer" / TIER / "index.sqlite3"
    row, loc, _ = v.raw_row(7)
    assert row["idx"] == 7 and (loc["rg"], loc["off"]) == (2, 1)
    assert row["body"].startswith("Still late")
    messages: list[str] = []
    again = viewer.Viewer(TIER, corpus_root=built["corpus_root"], state_root=built["state_root"],
                          gate_path=built["gate_path"], index_root=tmp_path / "viewer",
                          out=messages.append)
    again.close()
    assert messages == []  # cached: neither rows nor routes rebuilt


def test_row_to_items_mapping_matches_store(built):
    v = built["viewer"]
    keys = {i["message_key"] for i in v.row_detail(1)["items"]}
    assert keys == {"10k:bob.ludwig:s1", "10k:alice.keller:1"}
    dup = v.row_detail(2)
    assert dup["items"] == [] and "duplicate" in dup["no_items_reason"]
    lonely = v.row_detail(8)
    assert lonely["items"] == []
    assert "name-only" in lonely["no_items_reason"]
    assert "never sent mail" in lonely["no_items_reason"]
    late = v.row_detail(6)
    assert [i["message_key"] for i in late["items"]] == ["10k:bob.ludwig:s6"]
    check = v.meta()["index"]["store_check"]
    assert check["derived_inbox_missing_in_store"] == 0
    assert check["derived_sent_missing_in_store"] == 0
    assert check["derived_inbox"] == check["store_corpus_inbox"]


def test_detail_has_original_rendering_facts_and_decision(built):
    d = built["viewer"].row_detail(1)
    assert [c["name"] for c in d["original"]] == SCHEMA.names
    assert d["file"].endswith("train.parquet") and d["message_id"] == f"m1@{DOM}"
    inbox = next(i for i in d["items"] if i["folder"] == "Inbox")
    assert inbox["in_store"] and inbox["owner"] == "alice.keller"
    assert "Subject: Budget" in inbox["eml"]
    assert "X-VRL-Auth-Simulated: true" in inbox["eml"]
    assert inbox["facts"]["auth"] == {"result": "pass", "simulated": True}
    assert inbox["facts"]["lang"] == "de"
    dec = inbox["decision"]
    assert dec["route"] in viewer.ROUTES and dec["rule_version"] == 1
    assert dec["deciding_rule"] and dec["reason"]
    sent = next(i for i in d["items"] if i["folder"] == "Sent")
    assert sent["decision"] is None and "never routed" in sent["decision_note"]
    fields = {f["field"]: f for f in inbox["comparison"]["fields"]}
    assert fields["subject"]["kind"] == "same" and fields["date"]["kind"] == "same"
    assert fields["text_vs_body"]["kind"] == "info"


def test_corpus_header_matches_export_path(built):
    v = built["viewer"]
    for pos in (0, 3, 5):
        row, _, _ = v.raw_row(pos)
        expected = mailboxes.corpus_headers(TIER, {row["idx"]}, built["corpus_root"])[row["idx"]]
        assert viewer.corpus_header(row) == expected


def test_comparison_flags_intentional_mismatches(built):
    v = built["viewer"]
    shouty = v.row_detail(5)["items"][0]["comparison"]
    assert "from" in shouty["mismatches"]
    note = next(f["note"] for f in shouty["fields"] if f["field"] == "from")
    assert note == "address lower-cased"
    with_pdf = v.row_detail(4)["items"][0]["comparison"]
    assert "attachments" in with_pdf["mismatches"]
    assert v.row_detail(1)["items"][0]["comparison"]["body_identical"] in (True, False)


def test_overlay_neighbours_same_owner_nearest_in_time(built):
    v = built["viewer"]
    listing = v.overlay_list(owner="alice.keller")["items"]
    assert len(listing) == 1 and listing[0]["template"] == "lookalike"
    d = v.overlay_detail(listing[0]["i"], n=1)
    assert d["label"] == viewer.SYNTHETIC_LABEL and d["pass"] in (True, False)
    assert d["expected"]["route"] == "human"
    con = sqlite3.connect(built["gate_path"])
    real = con.execute("SELECT message_key, date FROM messages WHERE owner='alice.keller' AND "
                       "message_key NOT LIKE '%:ov-%'").fetchall()
    con.close()
    anchor = viewer._dt(d["date"])
    nearest = min(real, key=lambda r: abs((viewer._dt(r[1]) - anchor).total_seconds()))[0]
    assert [n["message_key"] for n in d["neighbours"]] == [nearest]
    wide = v.overlay_detail(listing[0]["i"], n=10)["neighbours"]
    assert {n["message_key"] for n in wide} == {k for k, _ in real}
    assert all(n["label"] == viewer.CORPUS_LABEL and n["stats"] for n in wide)


def test_rows_filters_and_bounded_search(built):
    v = built["viewer"]
    alice_rows = [r["pos"] for r in v.rows(owner="alice.keller")["rows"]]
    assert alice_rows == [0, 1, 3, 4, 5]
    assert [r["pos"] for r in v.rows(lang="de")["rows"]] == [1]
    assert [r["pos"] for r in v.rows(route="sent", owner="bob.ludwig")["rows"]] == [1, 6, 7]
    found = v.rows(q="budget")
    assert [r["pos"] for r in found["rows"]] == [1] and found["searched"]["rows"] == 9
    assert [r["pos"] for r in v.rows(start=4, limit=1, direction="prev", lang="de")["rows"]] == [1]


def test_stores_are_opened_read_only(built):
    v = built["viewer"]
    with pytest.raises(sqlite3.OperationalError):
        v.gate.execute("DELETE FROM decisions")
    with pytest.raises(sqlite3.OperationalError):
        v.idx.execute("DELETE FROM rows")


def _request(port, method, path, host="127.0.0.1"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=b"{}" if method == "POST" else None, headers={"Host": host})
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp, data


def test_http_api_get_only_loopback_and_escaped(built):
    server = viewer.make_server(built["viewer"], 0)
    assert server.server_address[0] == "127.0.0.1"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        resp, data = _request(port, "GET", "/api/meta")
        assert resp.status == 200
        assert resp.getheader("Content-Security-Policy") == "default-src 'self'"
        assert json.loads(data)["tier"] == TIER
        resp, _ = _request(port, "POST", "/api/meta")
        assert resp.status == 405 and resp.getheader("Allow") == "GET"
        resp, _ = _request(port, "GET", "/api/meta", host="evil.example")
        assert resp.status == 403
        resp, data = _request(port, "GET", "/api/row/5")
        detail = json.loads(data)
        body = next(c["value"] for c in detail["original"] if c["name"] == "body")
        assert SCRIPT in body  # raw text in JSON; the page inserts it as text only
        resp, page = _request(port, "GET", "/")
        assert resp.status == 200 and b"<script src=\"/static/app.js\"" in page
        assert not re.search(rb"https?://", page)
        with pytest.raises(viewer.PortInUse):
            viewer.make_server(None, port)
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(viewer.ViewerError):
        viewer.make_server(None, 0, host="0.0.0.0")


def test_page_script_never_parses_content_as_markup():
    js = (viewer.STATIC / "app.js").read_text(encoding="utf-8")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                 "new Function"):
        assert sink not in js
    assert "textContent" in js and "createTextNode" in js
    assert not re.search(r"https?://", js)
    assert 'method: "GET"' in js


def test_cli_host_is_fixed_to_loopback():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    groups = {"corpus": sub.add_parser("corpus").add_subparsers(dest="corpus_cmd")}
    cmd_viewer.register(groups)
    args = parser.parse_args(["corpus", "view", "--tier", "1m", "--no-browser"])
    assert (args.host, args.port, args.tier) == ("127.0.0.1", 8797, "1m")
    with pytest.raises(SystemExit):
        parser.parse_args(["corpus", "view", "--host", "0.0.0.0"])
