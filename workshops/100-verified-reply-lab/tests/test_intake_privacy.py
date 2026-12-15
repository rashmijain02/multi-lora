"""PII scrubbing in Workshop 10 through the shared synthdata library (tiny corpus in tmp_path)."""

from __future__ import annotations

import json
import subprocess
import sys
import threading

import pytest

pytest.importorskip("pyarrow")
synthdata = pytest.importorskip("synthdata")
sd_presidio = pytest.importorskip("synthdata.presidio")

from test_intake_trainpairs import ALICE, BOB, SIG_B, _r  # noqa: E402
from test_intake_viewer import _request, make_env  # noqa: E402

from verified_reply.intake import privacy, trainpairs, viewer  # noqa: E402

DOM = "sinabis-oil.com"
KERSTIN = {"name": "Thode, Kerstin", "email": f"kerstin.thode@{DOM}"}
PHONE = "+49 471 4319-38"
IBAN = "DE89 3704 0044 0532 0130 00"
BODY = (f"Hi Bob,\n\nplease call me on {PHONE} or write to alice.keller@{DOM}. Our account is "
        f"{IBAN}, VAT DE815263741, HRB 43217, portal https://portal.{DOM}/x. Kerstin Thode from "
        "finance agrees.\n\nRegards\nAlice\n")
ORIGINALS = ["Keller", "Alice", "Ludwig", "Kerstin", "Thode", PHONE, IBAN, "DE815263741",
             "HRB 43217", f"alice.keller@{DOM}", f"bob.ludwig@{DOM}", f"portal.{DOM}"]
presidio_ready = pytest.mark.skipif(not sd_presidio.available(),
                                    reason="presidio extra or model not installed")


def _rows():
    return [
        _r(0, (1, 8), ALICE, [BOB], "Hello Bob"),
        _r(1, (1, 9), BOB, [ALICE], "Hi Alice" + SIG_B, irt=f"m0@{DOM}"),
        _r(2, (1, 10), KERSTIN, [ALICE], "Hi Alice, budget attached."),
        _r(3, (2, 9), ALICE, [BOB], BODY, subject="Supplier account"),
        _r(4, (3, 9), BOB, [ALICE], f"Thanks Alice, I will call {PHONE} tomorrow.\n\n"
           "Regards\nBob\nLudwig, Bob\n", subject="RE: Supplier account", irt=f"m3@{DOM}"),
        _r(5, (4, 9), BOB, [ALICE], "Closing" + SIG_B),
        _r(6, (4, 10), ALICE, [BOB], "Last"),
        _r(7, (4, 11), KERSTIN, [ALICE], "Bye"),
    ]


@pytest.fixture()
def env(tmp_path):
    e = make_env(tmp_path, _rows(), templates=())
    yield e
    e["viewer"].close()


def _bob_item(v, pos=3):
    return [i["message_key"] for i in v._items(pos)].index(f"10k:bob.ludwig:{pos}")


def _scrub(v):
    return v.scrubbed(3, _bob_item(v))


def test_dictionary_and_pattern_entities_are_found(env):
    s = _scrub(env["viewer"])
    assert s["available"] and s["eligible"], s.get("exclusion")
    originals = {o: e["type"] for e in s["entities"] for o in e["originals"]}
    assert originals["Keller, Alice"] == "PERSON"  # "Last, First" from the header
    assert originals["Alice"] == "PERSON"  # first-name sign-off of a thread participant
    assert originals["Kerstin Thode"] == "PERSON"  # "First Last" from the corpus dictionary
    for value, type_ in ((PHONE, "PHONE"), (IBAN, "IBAN"), ("DE815263741", "VAT_ID"),
                         ("HRB 43217", "REGISTER_ID"), (f"alice.keller@{DOM}", "EMAIL"),
                         (f"https://portal.{DOM}/x", "URL")):
        assert originals[value] == type_
    assert s["leakage"]["placeholders"]["passed"] and s["leakage"]["fake"]["passed"]


def test_mapping_is_thread_consistent(env):
    s = _scrub(env["viewer"])
    rec = json.loads(s["views"]["placeholders"]["jsonl"])
    phone = next(e["placeholder"] for e in s["entities"] if e["type"] == "PHONE")
    alice = next(e["placeholder"] for e in s["entities"] if "Keller, Alice" in e["originals"])
    assert phone in rec["conversation"] and phone in rec["reply"]
    assert rec["reply"].startswith(f"Thanks {alice}")
    assert f"From: {alice} <" in rec["conversation"]


def test_fake_output_is_deterministic_and_linked(env, tmp_path):
    first = _scrub(env["viewer"])["views"]["fake"]
    again = viewer.Viewer("10k", corpus_root=env["corpus_root"], state_root=env["state_root"],
                          gate_path=env["gate_path"], index_root=tmp_path / "viewer",
                          out=lambda _m: None)
    try:
        second = _scrub(again)["views"]["fake"]
    finally:
        again.close()
    assert first["jsonl"] == second["jsonl"]
    head = first["received"]["from"][0]
    last, rest = head.split(", ", 1)
    first_name, email = rest.split(" <")
    local, domain = email.rstrip(">").split("@")
    assert domain.endswith(".example")
    from synthdata.render import _slug

    assert local == f"{_slug(first_name)}.{_slug(last)}".replace("-", "")


def test_leakage_gate_catches_planted_survivors(env):
    v = env["viewer"]
    pair = v.training_for({"message_key": "10k:bob.ludwig:3", "owner": "bob.ludwig", "pos": 3,
                           "route": "drafting"})
    sc = privacy.Scrubber(v, use_presidio=False)
    res = sc.scrub(pair["conversation_messages"], None, scope_key="t")
    index = synthdata.build_index([m["body"] for m in pair["conversation_messages"]],
                                  entity_map=res["entity_map"])
    clean = res["outputs"]["placeholders"]["messages"][-1]["body"]
    assert synthdata.check([clean], index).passed
    planted = synthdata.check([clean + "\nThode says hi", clean + "\ncall 0471 431938"], index)
    assert planted.codes["PROTECTED_STRING_SURVIVED"] == 2
    assert planted.by_type == {"PERSON": 1, "PHONE": 1}


@presidio_ready
def test_presidio_runs_on_english_messages(env):
    s = _scrub(env["viewer"])
    assert s["presidio_used"] and s["presidio_covered_messages"] >= 1
    assert "English" in s["coverage_note"]


def test_role_and_team_display_names_are_not_people():
    is_role = privacy._RoleNames()
    for name in ("Project Controls Lead", "Analyste cybersecurite", "Head of HR",
                 "Compliance-Officer:in", "IT Security Team", "HSE Department", "a"):
        assert is_role(name), name
    for name in ("Keller, Alice", "Kerstin Thode", "Lead, Marta", "Jonathan Whitaker"):
        assert not is_role(name), name


def test_role_named_sender_does_not_scrub_ordinary_words(tmp_path):
    role = {"name": "Project Controls Lead", "email": f"pcl@{DOM}"}
    rows = _rows() + [_r(8, (5, 9), role, [ALICE], "Weekly status attached.")]
    e = make_env(tmp_path, rows, templates=())
    try:
        sc = privacy.Scrubber(e["viewer"], use_presidio=False)
        assert sc.skipped_role_names >= 1
        msg = {"from": role["email"], "from_name": role["name"], "to": [], "cc": [],
               "subject": "Who will lead the review?", "date": "", "lang": "en",
               "body": "Marta will lead the review and report to project controls."}
        out = sc.scrub([msg], None, scope_key="role-test")["outputs"]["placeholders"]
        body = out["messages"][-1]["body"]
        assert "will lead the review" in body and "project controls" in body
    finally:
        e["viewer"].close()


def test_without_the_extra_the_viewer_reports_the_install_hint(env, monkeypatch):
    monkeypatch.setitem(sys.modules, "synthdata", None)
    assert privacy.status() == {"available": False, "reason": privacy.INSTALL_HINT,
                                "presidio": None, "faker": False}
    s = env["viewer"].scrubbed(3)
    assert s == {"pos": 3, "available": False, "reason": privacy.INSTALL_HINT}
    code = ("import sys; sys.modules['synthdata'] = None; "
            "import verified_reply.intake.viewer, verified_reply.intake.cmd_viewer, "
            "verified_reply.intake.privacy as p; assert not p.status()['available']")
    subprocess.run([sys.executable, "-c", code], check=True)


def test_scrubbed_api_is_get_only(env):
    server = viewer.make_server(env["viewer"], 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        resp, data = _request(port, "GET", f"/api/row/3/scrubbed?item={_bob_item(env['viewer'])}")
        assert resp.status == 200 and json.loads(data)["views"]["placeholders"]["jsonl"]
        resp, _ = _request(port, "POST", "/api/row/3/scrubbed")
        assert resp.status == 405
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("mode", ["placeholders", "fake"])
def test_exports_never_contain_originals(env, tmp_path, mode):
    out = tmp_path / "pairs" / f"reply-pairs.{mode}.jsonl"
    manifest = trainpairs.export(env["viewer"], out_path=out, scrub=mode,
                                 progress=lambda _m: None)
    text = out.read_text(encoding="utf-8")
    meta = out.with_name(f"reply-pairs.{mode}.manifest.json").read_text(encoding="utf-8")
    assert manifest["counts"]["pairs"] >= 1
    for original in ORIGINALS:
        assert original not in text and original not in meta, original
    priv = manifest["privacy"]
    assert priv["entities_by_type"]["PERSON"] >= 2 and "versions" in priv
    assert priv["presidio"]["languages"] == ["en"]
    for line in text.splitlines():
        assert trainpairs.validate_pair_fields(json.loads(line)) is None
