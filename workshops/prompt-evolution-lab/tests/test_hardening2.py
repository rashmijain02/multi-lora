# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Regression tests for the second hardening review (one section per finding)."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest
from conftest import (
    CSV_MAPPING,
    DEMO,
    FUTURE,
    FUTURE_BODY,
    OTHER,
    OWNER,
    PROVENANCE,
    TARGET,
    THREAD_ROOT,
    approved_dataset,
    csv_bytes,
    declared_synthetic,
    import_csv,
    rows_with_future_reply,
    thread_rows,
)

from replyops import cli, corrections, drafter, drafting, dspy_program, service
from replyops.errors import PermissionDenied, ReplyOpsError
from replyops.mapping import FieldMapping
from replyops.records import canonical_json, digest_json, sha256_bytes
from replyops.registry import Workspace
from replyops.validation import scan_text


def synthetic_bytes(ws, data: bytes):
    return service.import_file(ws, principal="alice", account_id=DEMO, data=data,
                               mapping=FieldMapping.from_dict(CSV_MAPPING), declare="synthetic",
                               confirm_digest=sha256_bytes(data), provenance=PROVENANCE)


def refused_as_overlap(ws, data: bytes) -> None:
    before = ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0]
    with pytest.raises(ReplyOpsError) as err:
        synthetic_bytes(ws, data)
    assert err.value.code == "OVERLAPS_REAL_INPUT"
    assert ws.conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == before


# ---- 1. normalized overlap digest ----------------------------------------------------------
def _variant(name: str) -> list[dict[str, str]]:
    """Every record changed trivially, so no record keeps its exact content digest."""
    rows = thread_rows()
    for row in rows:
        if name == "trailing-newline":
            row["Body"] += "\n"
        elif name == "trailing-space":
            row["Body"] += " "
        elif name == "double-spaces":
            row["Body"] = row["Body"].replace(" ", "  ")
        elif name == "upper-subject":
            row["Subject"] = row["Subject"].upper()
        elif name == "fullwidth-letter":  # e.g. C -> U+FF23
            row["Body"] = chr(ord(row["Body"][0]) + 0xFEE0) + row["Body"][1:]
        elif name == "rewritten-message-ids":
            for key in ("Message-ID", "In-Reply-To"):
                row[key] = row.get(key, "").replace("@mailbox.", "@relay.")
    return rows


@pytest.mark.parametrize("variant", ["trailing-newline", "trailing-space", "double-spaces",
                                     "upper-subject", "fullwidth-letter",
                                     "rewritten-message-ids"])
def test_trivially_changed_real_records_cannot_return_as_synthetic(ws, variant):
    import_csv(ws)  # default real, quarantined
    refused_as_overlap(ws, csv_bytes(_variant(variant)))


def test_csv_without_message_ids_plus_trailing_crlf_is_refused(ws):
    rows = [{**r, "Message-ID": "", "In-Reply-To": ""} for r in thread_rows()]
    data = csv_bytes(rows)
    import_csv(ws, rows)
    refused_as_overlap(ws, data + b"\r\n")


def test_assigned_ids_derive_from_record_content_not_the_file(ws):
    from replyops.adapters import parse_export

    rows = [{**r, "Message-ID": "", "In-Reply-To": ""} for r in thread_rows()]
    kwargs = {"account_id": DEMO, "source_id": "s", "owned_addresses": (OWNER,),
              "imported_at": "2026-12-05T00:00:00+00:00"}
    mapping = FieldMapping.from_dict(CSV_MAPPING)
    first, _ = parse_export(csv_bytes(rows), mapping, **kwargs)
    reordered, _ = parse_export(csv_bytes(rows[::-1]) + b"\r\n", mapping, **kwargs)
    assert {r.message_id for r in first} == {r.message_id for r in reordered}
    assert {r.content_digest for r in first} == {r.content_digest for r in reordered}


def test_overlap_index_is_backfilled_for_existing_registries(ws, home, config):
    import_csv(ws)
    ws.conn.execute("DELETE FROM record_overlap")  # a registry from before this index
    ws.conn.execute("DELETE FROM overlap_indexed_imports")
    ws.conn.commit()
    reopened = Workspace.open(home, config)
    try:
        assert reopened.conn.execute("SELECT COUNT(*) FROM record_overlap").fetchone()[0] == 3
        refused_as_overlap(reopened, csv_bytes(_variant("upper-subject")))
    finally:
        reopened.close()


def test_unrelated_synthetic_records_still_import(ws):
    import_csv(ws)
    # Genuinely unrelated text: reusing the real thread's bodies would (correctly) trip the
    # Phase 3 copying gate, which is not what this overlap-index test is about.
    rows = thread_rows(body="A different fictional question about order SYN-2002?")
    replies = ["Pallet count confirmed for the Tuesday slot.", "Great, see you then."]
    for row, text in zip(rows[1:], replies, strict=True):
        row["Body"] = text
    for row in rows:
        row["Subject"] = row["Subject"].replace("Delivery window", "Pallet booking")
        row["Date"] = row["Date"].replace("2026-11-0", "2026-10-1")
    assert synthetic_bytes(ws, csv_bytes(rows))["stage"] == "pending_approval"


# ---- 2. corrections real-history guard --------------------------------------------------------
@pytest.fixture
def job(ws, store):
    approved = approved_dataset(ws)
    return drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                                dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)


def correct(ws, store, job, text: str, *, declare=None, principal="alice"):
    data = text.encode("utf-8")
    return corrections.submit_correction(
        ws, store, principal=principal, account_id=DEMO, job_id=job["job_id"],
        draft_hash=job["draft"]["artifact_hash"], data=data, reason_code="tone",
        declare=declare, confirm_digest=sha256_bytes(data) if declare else None,
        provenance=PROVENANCE if declare == "synthetic" else None)


REAL_TEXT = "Tell Dana the courier for order SYN-1001 arrives Thursday between two and four."


@pytest.mark.parametrize("variant", [REAL_TEXT, REAL_TEXT.upper(), "  " + REAL_TEXT + "\r\n",
                                     REAL_TEXT.replace(" ", "  ")])
def test_real_correction_text_cannot_be_declared_synthetic(ws, store, job, variant):
    correct(ws, store, job, REAL_TEXT)  # default real: quarantined
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, variant, declare="synthetic")
    assert err.value.code == "OVERLAPS_REAL_INPUT"
    assert corrections.synthetic_feedback(ws, DEMO) == []


def test_rejected_synthetic_correction_cannot_be_retried_without_the_flagged_token(ws, store,
                                                                                 job):
    flagged = REAL_TEXT + " Copy jane.doe@gmail.com on the reply."
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, flagged, declare="synthetic")
    assert err.value.code == "SYNTHETIC_DECLARATION_REJECTED"
    with pytest.raises(ReplyOpsError) as err:  # same text, flagged token removed
        correct(ws, store, job, REAL_TEXT + " Copy on the reply.", declare="synthetic")
    assert err.value.code == "OVERLAPS_REAL_INPUT"


def test_purged_real_correction_cannot_return_as_synthetic(ws, store, job):
    out = correct(ws, store, job, REAL_TEXT)
    corrections.purge(ws, principal="alice", account_id=DEMO, handle=out["correction_id"],
                      confirm_digest=out["text_digest"])
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, REAL_TEXT, declare="synthetic")
    assert err.value.code == "OVERLAPS_REAL_INPUT"


def test_approval_refuses_a_correction_later_held_as_real(ws, store, job):
    text = "Mention that the fictional courier window is two to four in the afternoon."
    pending = correct(ws, store, job, text, declare="synthetic")
    correct(ws, store, job, text)  # someone holds the same text as real
    with pytest.raises(ReplyOpsError) as err:
        corrections.approve_correction(ws, principal="bob", account_id=DEMO,
                                       correction_id=pending["correction_id"],
                                       confirm_digest=pending["text_digest"])
    assert err.value.code == "OVERLAPS_REAL_INPUT"


def test_correction_history_keeps_no_text(ws, store, job):
    correct(ws, store, job, REAL_TEXT)
    rows = [dict(r) for r in ws.conn.execute("SELECT * FROM correction_history")]
    assert rows and "courier" not in json.dumps(rows).lower()
    plain = hashlib.sha256(REAL_TEXT.encode()).hexdigest()  # keyed, not plain digests
    assert all(r["digest"] != plain for r in rows)


# ---- 3. re-pin escalation -----------------------------------------------------------------
def edit_config(config: Path, *, accounts=None, operators=None) -> None:
    if accounts is not None:
        current = json.loads((config / "accounts.json").read_text(encoding="utf-8"))
        accounts(current)
        (config / "accounts.json").write_text(json.dumps(current), encoding="utf-8")
    if operators is not None:
        current = json.loads((config / "operators.json").read_text(encoding="utf-8"))
        operators(current["operators"])
        (config / "operators.json").write_text(json.dumps(current), encoding="utf-8")


def pinned_workspace(home, config):
    Workspace.open(home, config).close()  # pin the original configuration


def try_repin(home, config, principal):
    ws = Workspace.open(home, config, verify_config=False)
    try:
        return ws.repin_config(principal, ws.config_digest)
    finally:
        ws.close()


def test_repin_requires_an_operator_of_every_changed_account(home, config):
    pinned_workspace(home, config)
    edit_config(config, accounts=lambda a: a["accounts"][DEMO].update(tools=[
        "pd_ro_dataset_status"]))
    with pytest.raises(PermissionDenied):  # carol operates only the other account
        try_repin(home, config, "carol")
    assert try_repin(home, config, "bob")["pinned"] is True  # bob operates the demo


def test_repin_refuses_self_grants_but_another_operator_may_grant(home, config):
    pinned_workspace(home, config)
    edit_config(config, operators=lambda ops: ops.update(bob=[DEMO, OTHER]))
    with pytest.raises(ReplyOpsError) as err:  # bob grants himself the other account
        try_repin(home, config, "bob")
    assert err.value.code == "SELF_GRANT"
    with pytest.raises(PermissionDenied):  # mallory operates nothing in the pinned config
        try_repin(home, config, "mallory")
    assert try_repin(home, config, "carol")["pinned"] is True  # a pinned operator of OTHER


def test_repin_cannot_add_a_new_account(home, config):
    pinned_workspace(home, config)
    edit_config(config, accounts=lambda a: a["accounts"].update({"ro-new": {
        "enabled": True, "hermes_profile": "ro-new", "owned_addresses": [],
        "tools": ["pd_ro_dataset_status"]}}))
    with pytest.raises(PermissionDenied):
        try_repin(home, config, "alice")


# ---- 4. disabled and removed accounts stay bound ---------------------------------------------
@pytest.fixture
def guard(home, config, store):
    from hermes_plugin import register
    from test_hermes_hook import FakeCtx

    ctx = FakeCtx({"writer_backend": "template", "replyops": True})
    register(ctx)
    return ctx, ctx.hooks[1][1]


def test_disabled_account_profile_is_denied_every_tool(guard, home, config):
    ctx, pre = guard
    edit_config(config, accounts=lambda a: a["accounts"][DEMO].update(enabled=False))
    try_repin(home, config, "alice")
    for tool in ("pd_ro_dataset_status", "pd_ro_job_status", "terminal", "write_file"):
        assert pre(tool_name=tool, args={})["action"] == "block"
    assert ctx.call("pd_ro_dataset_status", dataset_id="imp-1")["error"] == "PERMISSION_DENIED"


def test_removed_account_profile_is_still_denied(guard, home, config):
    _, pre = guard
    edit_config(config, accounts=lambda a: a["accounts"].pop(DEMO))
    edit_config(config, operators=lambda ops: [v.remove(DEMO) for v in ops.values()
                                               if DEMO in v])
    try_repin(home, config, "alice")
    ws = Workspace.open(home, config)
    try:
        assert not ws.accounts.is_bound_profile("ro-demo")
        assert "ro-demo" in ws.ever_bound_profiles()
    finally:
        ws.close()
    for tool in ("pd_ro_dataset_status", "terminal"):
        assert pre(tool_name=tool, args={})["action"] == "block"


def test_disabled_account_may_not_name_a_persona_profile(home, config, store):
    from hermes_plugin import register
    from test_hermes_hook import FakeCtx

    edit_config(config, accounts=lambda a: a["accounts"].update({"ro-old": {
        "enabled": False, "hermes_profile": "pd-priya"}}))
    with pytest.raises(ValueError, match="reuses a PersonaDesk"):
        register(FakeCtx({"writer_backend": "template", "replyops": True}))


# ---- 5. no JSON repair of structured outputs ----------------------------------------------
def _raw_output(stage: str, field: str, raw: str):
    def responder(inputs, outputs):
        answer = dspy_program.fake_responder(inputs, outputs)
        if (stage == "plan") == ("disposition" in outputs):
            answer[field] = raw  # a str is emitted verbatim by the fake engine
        return answer
    return responder


@pytest.mark.parametrize("stage, field, raw", [
    ("plan", "cited_evidence", '["ctx-1", "ctx-2"'),  # truncated array
    ("plan", "cited_evidence", "['ctx-1', 'ctx-2']"),  # Python literal
    ("plan", "requested_answers", '["Answer the question",]'),  # trailing comma
    ("plan", "cautions", '["No new dates" "or prices"]'),  # missing comma
    ("plan", "disposition", '"draft"'),  # quoted literal
    ("plan", "disposition", "Literal[draft]"),
    ("plan", "disposition", "Draft"),
    ("write", "cited_evidence", '["ctx-3"'),
    ("write", "reason_codes", "[FAKE_LM_PLACEHOLDER]"),
    ("write", "unresolved", "{'a': 1}"),
])
def test_malformed_structured_output_fails_the_draft(ws, store, stage, field, raw):
    approved = approved_dataset(ws, rows_with_future_reply())
    lm = dspy_program.FakeReplyLM(_raw_output(stage, field, raw))
    with pytest.raises(ReplyOpsError) as err:
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT, lm=lm)
    assert err.value.code == "INVALID_PROGRAM_OUTPUT"
    job = store.list_jobs()[0]
    assert job["status"] == "failed" and job["error"] == "INVALID_PROGRAM_OUTPUT"
    assert store.latest_draft(job["job_id"]) is None


# ---- 6. causal cutoff ----------------------------------------------------------------------
def early_reply_rows() -> list[dict[str, str]]:
    """The reply to the target is stamped one second *before* the target."""
    rows = rows_with_future_reply()
    rows[3]["Date"] = "2026-11-03T08:29:59+00:00"  # target m3 is 08:30:00
    return rows


def test_reply_dated_before_its_parent_is_flagged(ws):
    with pytest.raises(ReplyOpsError) as err:
        declared_synthetic(ws, early_reply_rows())
    assert "CAUSAL_ORDER" in err.value.details["codes"]


def test_causal_descendants_never_reach_the_program(ws, store, monkeypatch):
    # A snapshot approved before the CAUSAL_ORDER check existed.
    monkeypatch.setattr("replyops.validation.causal_order_findings", lambda records: [])
    approved = approved_dataset(ws, early_reply_rows())
    lm = dspy_program.FakeReplyLM()
    receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT,
                                   message_id=TARGET, lm=lm)
    assert lm.prompts and all(FUTURE_BODY not in p for p in lm.prompts)
    cutoff = store.latest_draft(receipt["job_id"])["writer"]["cutoff"]
    assert FUTURE not in cutoff["context_message_ids"]
    assert cutoff["excluded_later_messages"] == 1


def test_descendants_of_later_messages_are_excluded_too(ws, store, monkeypatch):
    from replyops.context import build_context

    monkeypatch.setattr("replyops.validation.causal_order_findings", lambda records: [])
    rows = rows_with_future_reply()  # m4 replies to m3 at 12:00
    rows.append({"Message-ID": "<m5@mailbox.replyops.test>", "In-Reply-To": FUTURE,
                 "From": "dana.lee@client.replyops.test", "To": OWNER,
                 "Date": "2026-11-02T09:00:00+00:00", "Subject": "Re: Delivery window",
                 "Body": "Back-dated reply quoting the hidden answer."})
    approved = approved_dataset(ws, rows)
    ws_snapshot = drafter.resolve_snapshot(ws, DEMO, approved["dataset_id"])
    context = build_context(ws_snapshot, THREAD_ROOT, TARGET)
    ids = [m.message_id for m in context.messages]
    assert "<m5@mailbox.replyops.test>" not in ids and FUTURE not in ids


# ---- 7. config read race -----------------------------------------------------------------
def _swap_reads(monkeypatch, path: Path, first: bytes, later: bytes) -> None:
    """The first read of ``path`` returns ``first``; every later read returns ``later``."""
    reads = {"n": 0}
    real_bytes, real_text = Path.read_bytes, Path.read_text

    def pick(self):
        if self.resolve() == path.resolve():
            reads["n"] += 1
            return first if reads["n"] == 1 else later
        return None

    def read_bytes(self):
        data = pick(self)
        return real_bytes(self) if data is None else data

    def read_text(self, *args, **kwargs):
        data = pick(self)
        if data is None:
            return real_text(self, *args, **kwargs)
        return data.decode(kwargs.get("encoding") or (args[0] if args else "utf-8"))

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)


def test_authorization_uses_the_bytes_whose_digest_matched_the_pin(home, config, monkeypatch):
    pinned_workspace(home, config)
    path = config / "operators.json"
    original = path.read_bytes()
    escalated = json.dumps({"operators": {**json.loads(original)["operators"],
                                          "mallory": [DEMO]}}).encode()
    _swap_reads(monkeypatch, path, escalated, original)
    try:
        ws = Workspace.open(home, config)
    except ReplyOpsError as exc:
        assert exc.code == "CONFIG_CHANGED"
        return
    try:
        with pytest.raises(PermissionDenied):
            ws.authorize("mallory", DEMO, "list")
    finally:
        ws.close()


def test_repin_stores_the_content_it_confirmed(home, config, monkeypatch):
    pinned_workspace(home, config)
    edit_config(config, accounts=lambda a: a.update(version="benign-change"))
    path = config / "operators.json"
    original = path.read_bytes()
    escalated = json.dumps({"operators": {**json.loads(original)["operators"],
                                          "mallory": [DEMO]}}).encode()
    ws = Workspace.open(home, config, verify_config=False)  # reads the benign config
    try:
        _swap_reads(monkeypatch, path, escalated, escalated)  # swapped before re-pin
        ws.repin_config("alice", ws.config_digest)
        content = json.loads(ws.pinned["content"])
        assert digest_json(content) == ws.pinned["digest"]
        assert content["operators"]["operators"]["mallory"] == []
    finally:
        ws.close()


# ---- 8. detectors --------------------------------------------------------------------------
@pytest.mark.parametrize("text, code", [
    ("DOB: 1985-03-12", "DATE_OF_BIRTH"),
    ("Date of birth 12/03/1985", "DATE_OF_BIRTH"),
    ("She was born on 12 March 1985.", "DATE_OF_BIRTH"),
    ("NI number AB 12 34 56 C", "NATIONAL_ID"),
    ("Canadian SIN 130 692 544 attached", "NATIONAL_ID"),
    ("ref 130-692-544", "NATIONAL_ID"),
    ("Aadhaar: 2345 6789 0123", "NATIONAL_ID"),
    ("Passport No. X1234567", "NATIONAL_ID"),
    ("send to bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "CRYPTO_ADDRESS"),
    ("send to 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2", "CRYPTO_ADDRESS"),
    ("wallet 0x52908400098527886E0F7030069857D2E4169EE7", "CRYPTO_ADDRESS"),
    ("token eyJhbGciOiJub25lIn0.eyJzdWIiOiIxMjM0In0.", "JWT"),
    ("token eyAiYWxnIjogIkhTMjU2IiB9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl", "JWT"),
    ("oauth ya29.a0AfH6SMBx1234567890abcdefghij", "API_KEY"),
    ("github_pat_11ABCDEFG0123456789_abcdefghijklmnop", "API_KEY"),
    ("key sk_live_51H8abcdEFGHijkl", "API_KEY"),
    ("Authorization: Bearer abc.def.ghi123", "BEARER_TOKEN"),
    ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "AWS_SECRET_KEY"),
    ("AccountName=x;AccountKey=abcdEFGHijklMNOPqrstUVWX==", "AZURE_KEY"),
    ("my password is Tr0ub4dor&3", "PASSWORD_ASSIGNMENT"),
    ("write to jöhn@exämple.de", "NON_RESERVED_DOMAIN"),
    ("mail jane＠gmail.com", "NON_RESERVED_DOMAIN"),
    ("mail jane@gmail。com", "NON_RESERVED_DOMAIN"),
    ("ring 020 7123 4567 today", "PHONE_NUMBER"),
    ("Tel. 030 1234567", "PHONE_NUMBER"),
    ("server 2606:4700:4700::1111", "PUBLIC_IP"),
    ("card 4111.1111.1111.1111", "CARD_NUMBER"),
    ("IBAN GB82-WEST-1234-5698-7654-32", "BANK_ACCOUNT"),
])
def test_round2_detectors(text, code):
    assert code in scan_text(text)


@pytest.mark.parametrize("text", [
    "The drama number 020 7946 0018 is fictional.", "Mobile 07700 900123 (drama range).",
    "Meeting on 05/11/2026 10:00.", "Born to run, 2026 edition.",
    "The password is required for login.", "Docs use 2001:db8::1 and ::1.",
    "Time 09:15:00 UTC", "Version 10.0.19041.1234", "Order SYN-1001 ships Thursday.",
])
def test_round2_benign_text_still_passes(text):
    assert scan_text(text) == []


def test_oversized_fields_are_refused_unscanned():
    assert scan_text("a" * 200_001) == ["FIELD_TOO_LARGE"]
    assert scan_text("ﷺ" * 20_000) == ["FIELD_TOO_LARGE"]  # NFKC expands 18x


ADVERSARIAL2 = {
    "dob": "dob " * 50_000, "born-on": "born on " * 25_000, "zero-space": "0 " * 100_000,
    "zero-dash": "0-" * 100_000, "paren-zero": "(0) " * 50_000, "colons": ":" * 200_000,
    "hex-colons": "a:" * 100_000, "bc1": "bc1" * 66_667, "zero-x": "0x" * 100_000,
    "ewo": "ewo" * 66_667, "eyA-dots": "eyAxxxxxxxx." * 16_667, "nino": "AB 12 " * 33_334,
    "sin": "123 456 " * 25_000, "passport": "passport " * 22_223,
    "aadhaar": "aadhaar " * 25_000, "bearer": "bearer " * 28_572,
    "authorization": "authorization: " * 13_334, "password-is": "password is " * 16_667,
    "account-key": "AccountKey=" * 18_182, "aws": "secret_access_key=" * 11_112,
    "fullwidth-at": "＠" * 200_000, "dotted": "1.2." * 50_000, "iban-dash": "GB82-" * 40_000,
    "ya29": "ya29." * 40_000, "base58": "1" + "A" * 199_999, "months": "12 march " * 22_223,
}


@pytest.mark.parametrize("name", sorted(ADVERSARIAL2))
def test_new_patterns_scan_a_200k_field_quickly(name):
    text = ADVERSARIAL2[name][:200_000]
    started = time.perf_counter()
    scan_text(text)
    assert time.perf_counter() - started < 2.0


# ---- 9. handles keyed by a private secret ----------------------------------------------------
def test_source_digest_does_not_confirm_a_guessed_thread_id(ws, store, home):
    approved = approved_dataset(ws)
    job = drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    source_ref = store.get_job(job["job_id"])["source_ref"]
    guess = sha256_bytes(canonical_json([job["source_digest"], THREAD_ROOT]).encode())[:16]
    assert guess not in source_ref
    key = (home / "private" / "handle.key").read_text(encoding="ascii").strip()
    assert len(key) == 64 and key not in json.dumps(job)
    again = drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                                 dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert again["job_id"] == job["job_id"] and again["created"] is False  # stable handle


# ---- 10. withdraw ------------------------------------------------------------------------
def test_withdrawn_synthetic_import_leaves_drafting_and_joins_real_history(ws, store, home):
    data = csv_bytes(thread_rows())
    approved = approved_dataset(ws)
    snapshot_dir = ws.snapshot_dir(DEMO, approved["snapshot"]["snapshot_id"])
    job = drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    with pytest.raises(ReplyOpsError) as err:
        corrections.withdraw(ws, principal="alice", account_id=DEMO,
                             handle=approved["dataset_id"], confirm_digest="0" * 64)
    assert err.value.code == "WITHDRAW_UNCONFIRMED"
    out = corrections.withdraw(ws, principal="alice", account_id=DEMO,
                               handle=approved["dataset_id"], confirm_digest=sha256_bytes(data))
    assert out["withdrawn"] == approved["dataset_id"]
    view = service.dataset_view(ws, ws.get_import(approved["dataset_id"], DEMO))
    assert (view["input_class"], view["stage"], view["blocking_codes"]) == (
        "real", "quarantined", ["WITHDRAWN"])
    assert not snapshot_dir.exists()
    assert not ws.private_records_path(DEMO, approved["dataset_id"]).exists()
    with pytest.raises(ReplyOpsError) as err:
        drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert err.value.code == "SOURCE_WITHDRAWN"  # was REAL_INPUT_QUARANTINED (two modes)
    receipt = drafter.job_receipt(store, store.get_job(job["job_id"]), ws)
    assert receipt["snapshot_integrity"] == "SNAPSHOT_MISSING"
    refused_as_overlap(ws, csv_bytes(_variant("trailing-space")))
    audit = [dict(r) for r in ws.conn.execute(
        "SELECT * FROM audit WHERE action = 'withdraw' AND outcome = 'withdrawn'")]
    assert [a["subject"] for a in audit] == [approved["dataset_id"]]


def test_withdrawn_synthetic_correction_leaves_feedback(ws, store, job):
    text = "Mention that the fictional courier window is two to four in the afternoon."
    pending = correct(ws, store, job, text, declare="synthetic")
    corrections.approve_correction(ws, principal="bob", account_id=DEMO,
                                   correction_id=pending["correction_id"],
                                   confirm_digest=pending["text_digest"])
    assert len(corrections.synthetic_feedback(ws, DEMO)) == 1
    corrections.withdraw(ws, principal="bob", account_id=DEMO,
                         handle=pending["correction_id"], confirm_digest=pending["text_digest"])
    assert corrections.synthetic_feedback(ws, DEMO) == []
    assert not ws.feedback_path(DEMO, pending["correction_id"]).exists()
    with pytest.raises(ReplyOpsError) as err:
        correct(ws, store, job, text, declare="synthetic")
    assert err.value.code == "OVERLAPS_REAL_INPUT"
    with pytest.raises(ReplyOpsError) as err:  # real input is not withdrawable
        corrections.withdraw(ws, principal="bob", account_id=DEMO,
                             handle=pending["correction_id"],
                             confirm_digest=pending["text_digest"])
    assert err.value.code == "NOT_WITHDRAWABLE"


def test_withdraw_command(ws, home, config, tmp_path, capsys, monkeypatch):
    pending = declared_synthetic(ws)
    monkeypatch.setattr("replyops.identity._provider", lambda: "bob")
    code = cli.main(["--profile", "ro-demo", "--home", str(home), "--state-db",
                     str(tmp_path / "ledger.db"), "withdraw", pending["dataset_id"],
                     "--confirm-digest", pending["file_digest"]])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["withdrawn"] == pending["dataset_id"]


# ---- 11. stuck jobs ------------------------------------------------------------------------
class Crash(BaseException):
    """Stands in for a process kill between the running transition and the next one."""


def _crashing_lm():
    def responder(inputs, outputs):
        raise Crash()
    return dspy_program.FakeReplyLM(responder)


def test_job_crashed_by_this_process_is_recovered_and_retried(ws, store):
    approved = approved_dataset(ws, rows_with_future_reply())
    with pytest.raises(Crash):
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT,
                             lm=_crashing_lm())
    assert store.list_jobs()[0]["status"] == "running"
    retry = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                 dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert retry["status"] == "awaiting_review" and retry["draft"]["revision"] == 1


def test_running_job_of_another_process_is_recovered_only_when_stale(ws, store, monkeypatch):
    approved = approved_dataset(ws, rows_with_future_reply())
    with pytest.raises(Crash):
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT,
                             lm=_crashing_lm())
    monkeypatch.setattr(drafting, "_STARTED", set())  # as seen by a different process
    job_id = store.list_jobs()[0]["job_id"]
    with pytest.raises(ReplyOpsError) as err:  # may still be live: not touched
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert err.value.code == "JOB_RUNNING" and store.get_job(job_id)["status"] == "running"
    store.conn.execute("UPDATE jobs SET updated_at = '2026-01-01T00:00:00+00:00'"
                       " WHERE job_id = ?", (job_id,))
    store.conn.commit()
    retry = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                 dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert retry["job_id"] == job_id and retry["status"] == "awaiting_review"


def test_crash_after_the_draft_was_saved_recovers_without_rerunning(ws, store, monkeypatch):
    approved = approved_dataset(ws, rows_with_future_reply())
    original = type(store).transition

    def crash_on_review(self, job_id, new, **fields):
        if new == "awaiting_review":
            monkeypatch.setattr(type(store), "transition", original)
            raise Crash()
        return original(self, job_id, new, **fields)

    monkeypatch.setattr(type(store), "transition", crash_on_review)
    with pytest.raises(Crash):
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    lm = dspy_program.FakeReplyLM()
    out = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                               dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT, lm=lm)
    assert out["status"] == "awaiting_review" and lm.prompts == []


def test_personadesk_reconcile_refuses_snapshot_jobs(ws, store, tmp_path):
    from hermes_plugin.tasks import WorkerFailed, reconcile

    approved = approved_dataset(ws, rows_with_future_reply())
    with pytest.raises(Crash):
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT,
                             lm=_crashing_lm())
    job_id = store.list_jobs()[0]["job_id"]
    with pytest.raises(WorkerFailed):
        reconcile(store, job_id, tmp_path)
    assert store.get_job(job_id)["status"] == "running"


# ---- 12. approval binds the whole draft record ---------------------------------------------
@pytest.mark.parametrize("change", ["subject", "plan", "input_class", "uncertainties"])
def test_changing_any_approved_field_invalidates_approval(ws, store, change):
    approved = approved_dataset(ws, rows_with_future_reply())
    receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    out = drafting.review_draft(ws, store, principal="bob", account_id=DEMO,
                                job_id=receipt["job_id"],
                                presented_hash=receipt["draft"]["artifact_hash"],
                                decision="approve")
    assert out["job"]["approval_valid"] is True
    draft = store.latest_draft(receipt["job_id"])
    writer, uncertainties = dict(draft["writer"]), list(draft["uncertainties"])
    if change == "subject":
        writer["subject"] = "Re: Wire the deposit today"
    elif change == "plan":
        writer["plan"] = {**writer["plan"], "cautions": []}
    elif change == "input_class":
        writer["input_class"] = "real"
    else:
        uncertainties = []
    store.conn.execute("UPDATE drafts SET writer = ?, uncertainties = ? WHERE draft_id = ?",
                       (json.dumps(writer), json.dumps(uncertainties), draft["draft_id"]))
    store.conn.commit()
    after = drafter.job_receipt(store, store.get_job(receipt["job_id"]), ws)
    assert after["draft"]["artifact_hash"] == receipt["draft"]["artifact_hash"]  # unchanged
    assert after["approval_valid"] is False


# ---- 13. writer.network --------------------------------------------------------------------
def _custom_lm(network=None):
    dspy = dspy_program.load_dspy()

    class CustomLM(dspy.BaseLM):
        lm_id = "custom-test"

        def __init__(self):
            self.responder = dspy_program.fake_responder
            self.prompts = []
            if network is not None:
                self.network = network
            super().__init__("custom-test", "chat", 0.0, 2000, cache=False, num_retries=0,
                             engine=dspy_program._FakeEngine(self))

    return CustomLM()


@pytest.mark.parametrize("network, expected", [(None, "unknown"), (True, True)])
def test_network_is_false_only_for_the_fake_lm(ws, store, network, expected):
    approved = approved_dataset(ws, rows_with_future_reply())
    receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT,
                                   lm=_custom_lm(network))
    assert store.latest_draft(receipt["job_id"])["writer"]["network"] == expected
    fake = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    assert store.latest_draft(fake["job_id"])["writer"]["network"] is False
