# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Regression tests for the third hardening review (one section per finding)."""

from __future__ import annotations

import functools
import json
from dataclasses import replace

import pytest
from conftest import DEMO, OTHER, OWNER, PROVENANCE, approved_dataset, import_csv
from phase3_fixtures import (
    PLANTED_NAME,
    PLANTED_PHONE,
    PLANTED_PHRASE,
    approve,
    conversion_rows,
    real_import,
    split_and_convert,
)

from replyops import (
    conversion,
    corrections,
    drafter,
    drafting,
    dspy_program,
    leakage,
    pii,
    replay,
    splits,
    synthesis,
)
from replyops.errors import ReplyOpsError
from replyops.records import EmailMessage, sha256_bytes
from replyops.registry import Workspace

needs_presidio = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                    reason=f"Presidio unavailable: {pii.unavailable_reason()}")


def thread_splits(ws, dataset) -> dict[str, str]:
    """Private view (test only): source thread -> split of one split import."""
    row = conversion.split_row(ws, dataset)
    lineage = json.loads(ws.private_import_file(DEMO, dataset, "lineage.json").read_bytes())
    split_of = splits.family_splits(json.loads(row["manifest"]))
    return {t: split_of[f] for f, threads in lineage["families"].items() for t in threads}


NEWER = [  # four later threads with distinct content
    ("lena.ostrova@client.replyops.test", "Warranty claim",
     "My kettle stopped heating after two weeks. Can I claim the warranty for it?", 20),
    ("pavel.ruiz@client.replyops.test", "Address change",
     "We moved offices; please use the new delivery address for future shipments.", 21),
    ("nadia.kerr@client.replyops.test", "Catalogue request",
     "Could you post me a printed catalogue of the autumn range, please?", 22),
    ("oscar.vale@client.replyops.test", "Return label",
     "I need a return label for the blue chair that arrived in the wrong colour.", 23),
]


def rows_with_newer_threads() -> list[dict[str, str]]:
    rows = conversion_rows()
    for n, (sender, subject, body, day) in enumerate(NEWER, start=1):
        rows.append({"Message-ID": f"<new{n}@mailbox.replyops.test>", "From": sender,
                     "To": OWNER, "Date": f"2026-10-{day:02d}T09:00:00+00:00",
                     "Subject": subject, "Body": body})
    return rows


# ---- 1. cross-import split contamination ---------------------------------------------------------
@needs_presidio
def test_a_thread_keeps_its_split_across_imports_of_the_same_account(ws):
    first = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=first)
    second = real_import(ws, rows_with_newer_threads())
    out = conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=second)
    before, after = thread_splits(ws, first), thread_splits(ws, second)
    shared = set(before) & set(after)
    assert len(shared) == 6
    for thread in shared:
        assert after[thread] in (before[thread], "quarantined"), thread
    assert "test" in before.values()
    # The newer threads come after the inherited test family: none may be train/validation.
    assert all(after[t] in ("test", "quarantined") for t in set(after) - shared)
    assert out["family_count"] == 10


@needs_presidio
def test_operator_isolation_spans_imports_that_share_a_thread(ws):
    first = real_import(ws)
    split_and_convert(ws, first)  # alice reads the development families of the first import
    second = real_import(ws, rows_with_newer_threads())
    conversion.assign_split(ws, principal="bob", account_id=DEMO, import_id=second)
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=second,
                           scope="sealed_test")
    assert err.value.code == "SEALED_CONVERSION_NOT_ISOLATED"


@needs_presidio
def test_replay_refuses_a_thread_split_differently_in_another_import(ws):
    first = real_import(ws)
    receipt = split_and_convert(ws, first)
    approved = approve(ws, receipt)
    second = real_import(ws, rows_with_newer_threads())
    conversion.assign_split(ws, principal="bob", account_id=DEMO, import_id=second)
    # Simulate an inconsistent assignment (e.g. two imports split before the lineage index):
    # the second import puts the first import's training threads into the test split.
    ws.conn.execute("UPDATE split_lineage SET split = 'test' WHERE import_id = ?", (second,))
    ws.conn.commit()
    with pytest.raises(ReplyOpsError) as err:
        replay.replay(ws, principal="bob", account_id=DEMO, dataset_id=approved["dataset_id"])
    assert err.value.code == "SPLIT_CONTAMINATION"
    with pytest.raises(ReplyOpsError) as err:
        conversion.learning_cases(ws, DEMO)
    assert err.value.code == "SPLIT_CONTAMINATION"


# ---- 2. sealed test data needs an explicit sealed evaluation -------------------------------
@pytest.fixture
def sealed(ws):
    dataset = real_import(ws)
    dev = split_and_convert(ws, dataset)  # alice
    sealed = conversion.convert(ws, principal="bob", account_id=DEMO, import_id=dataset,
                                scope="sealed_test")
    return dataset, dev, sealed


def _sealed_job(ws, store, approved):
    """A job on a sealed snapshot as a pre-fix registry could hold it (created directly)."""
    snapshot = ws.load_snapshot(DEMO, ws.snapshot_for_import(approved["dataset_id"])[
        "snapshot_id"])
    message = snapshot.records[0]
    job, _ = store.create_job(
        source_key="replyops:legacy-sealed", principal="alice", client_id=DEMO,
        profile="ro-demo", task=drafter.TASK, release_id=None, source_type=drafter.SOURCE_TYPE,
        source_ref=f"{snapshot.snapshot_id}#th-legacy", source_digest=snapshot.snapshot_digest)
    store.transition(job["job_id"], "running")
    draft = store.save_draft(job_id=job["job_id"], client_id=DEMO, body="sealed draft",
                             evidence=[{"message_id": message.message_id}], uncertainties=[],
                             blocked_actions=["send_email"], writer={"backend": "x"})
    store.transition(job["job_id"], "awaiting_review")
    return job["job_id"], draft["artifact_hash"], message


@needs_presidio
def test_sealed_snapshot_cannot_be_drafted_shown_or_revised(ws, store, sealed, home, tmp_path,
                                                            monkeypatch, capsys):
    _, _, sealed_receipt = sealed
    approved = approve(ws, sealed_receipt, principal="dave")
    job_id, draft_hash, message = _sealed_job(ws, store, approved)
    calls = [
        lambda: drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                     dataset_id=approved["dataset_id"],
                                     thread_id=message.thread_id),
        lambda: drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                                     dataset_id=approved["dataset_id"],
                                     thread_id=message.thread_id),
        lambda: drafting.revise_draft(ws, store, principal="alice", account_id=DEMO,
                                      job_id=job_id, expected_hash=draft_hash, body="edited"),
    ]
    for call in calls:
        with pytest.raises(ReplyOpsError) as err:
            call()
        assert err.value.code == "SEALED_TEST_RESTRICTED"
    from replyops import cli

    monkeypatch.setattr("replyops.identity._provider", lambda: "alice")
    code = cli.main(["--profile", "ro-demo", "--home", str(home), "--state-db",
                     str(tmp_path / "state.db"), "show", job_id])
    out = json.loads(capsys.readouterr().out)
    assert code == 2 and out["error"] == "SEALED_TEST_RESTRICTED"
    assert "sealed draft" not in json.dumps(out)
    # The explicit sealed evaluation still works.
    report = replay.replay(ws, principal="dave", account_id=DEMO,
                           dataset_id=approved["dataset_id"], sealed_evaluation=True)
    assert report["sealed_test_exposure"] is True


@needs_presidio
def test_development_operators_see_sealed_counts_only_and_cannot_approve_it(ws, sealed):
    _, dev, sealed_receipt = sealed
    approve(ws, dev, principal="bob")  # bob approves dev (and converted sealed)
    for principal in ("alice", "bob"):
        view = conversion.conversion_status(ws, principal=principal, account_id=DEMO,
                                            conversion_id=sealed_receipt["conversion_id"])
        assert view["restricted"] == "SEALED_TEST_RESTRICTED"
        for hidden in ("cases", "family_outcomes", "budget_ledger"):
            assert hidden not in view
        assert view["budget_ledger_counts"]["entries"] >= 1 and view["case_count"] == 1
    full = conversion.conversion_status(ws, principal="dave", account_id=DEMO,
                                        conversion_id=sealed_receipt["conversion_id"])
    assert full["cases"] and full["budget_ledger"]
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, sealed_receipt, principal="alice")
    assert err.value.code == "SEALED_CONVERSION_NOT_ISOLATED"
    assert approve(ws, sealed_receipt, principal="dave")["stage"] == "approved"


@needs_presidio
def test_learning_cases_are_development_train_and_validation_only(ws, sealed):
    _, dev, sealed_receipt = sealed
    approve(ws, sealed_receipt, principal="dave")
    assert conversion.learning_cases(ws, DEMO) == []  # dev not approved yet
    approve(ws, dev, principal="bob")
    cases = conversion.learning_cases(ws, DEMO)
    assert cases and {c["split"] for c in cases} <= {"train", "validation"}
    assert len(cases) == 5


@needs_presidio
def test_feedback_from_a_withdrawn_or_sealed_snapshot_is_not_learning_material(ws, store):
    dataset = real_import(ws)
    out = approve(ws, split_and_convert(ws, dataset))
    snapshot = drafter.resolve_snapshot(ws, DEMO, out["dataset_id"])
    receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=out["dataset_id"],
                                   thread_id=snapshot.records[0].thread_id)
    text = b"Mention that the fictional courier window is two to four in the afternoon."
    pending = corrections.submit_correction(
        ws, store, principal="alice", account_id=DEMO, job_id=receipt["job_id"],
        draft_hash=receipt["draft"]["artifact_hash"], data=text,
        reason_code="factual_correction", declare="synthetic",
        confirm_digest=sha256_bytes(text), provenance=PROVENANCE)
    corrections.approve_correction(ws, principal="bob", account_id=DEMO,
                                   correction_id=pending["correction_id"],
                                   confirm_digest=pending["text_digest"])
    assert len(corrections.synthetic_feedback(ws, DEMO)) == 1
    item = ws.get_import(out["dataset_id"], DEMO)
    corrections.withdraw(ws, principal="bob", account_id=DEMO, handle=out["dataset_id"],
                         confirm_digest=item["file_digest"])
    assert corrections.synthetic_feedback(ws, DEMO) == []


# ---- 3. boilerplate merge gaming -----------------------------------------------------------------
def _message(n: int, body: str, subject: str | None = None, day: int | None = None):
    mid = f"<b{n}@mailbox.replyops.test>"
    return EmailMessage(
        account_id=DEMO, source_id="imp-x", message_id=mid, thread_id=mid, in_reply_to=None,
        references=(), direction="inbound", from_addr=f"p{n}@client.replyops.test",
        to=(OWNER,), cc=(), sent_at=f"2026-10-{(day or n):02d}T09:00:00+00:00",
        imported_at="2026-12-01T00:00:00+00:00", subject=subject or f"S{n}", body_text=body,
        record_number=n).with_digest()


WORDS = ("amber basil cedar dahlia elm fennel ginger hazel iris juniper kale lilac mint nutmeg "
         "olive parsley quince rosemary sage thyme umber violet walnut yarrow zinnia").split()


def _unique_body(n: int) -> str:
    return " ".join(f"{WORDS[(n * 7 + i) % len(WORDS)]}{n}" for i in range(20))


def test_identical_bodies_merge_however_often_they_occur():
    shared = ("please process the attached purchase order for forty crates of the green "
              "ceramic tiles before the end of the month")
    records = [_message(n, shared if n in (2, 5, 8) else _unique_body(n)) for n in range(1, 11)]
    families = splits.group_families(records)
    assert len(families) == 8
    assert sorted(len(f) for f in families)[-1] == 3


def test_near_identical_bodies_merge_however_often_they_occur():
    base = _unique_body(1).split()[:-1]
    records = [*(_message(n, " ".join([*base, f"variant{n}"])) for n in range(1, 4)),
               *(_message(n, _unique_body(n)) for n in range(4, 11))]
    assert len(splits.group_families(records)) == 8


def _long_body(n: int) -> str:
    return " ".join(_unique_body(n + k) for k in (0, 50, 100))  # 60 tokens


def test_a_message_that_is_mostly_boilerplate_merges_through_it():
    footer = ("this message is confidential and intended only for the addressee please delete "
              "it if you received it in error thank you")
    # A 22-token footer is 27% of a 60-token body: boilerplate, no merge on its own.
    plain = [_message(n, f"{_long_body(n)} {footer}") for n in range(1, 11)]
    assert len(splits.group_families(plain)) == 10
    # A message that is almost all "footer" (a re-sent template) merges through it.
    gamed = [*plain[:9], _message(10, f"ok {footer}")]
    assert len(splits.group_families(gamed)) == 1


def test_same_subject_after_reply_prefixes_merges():
    records = [_message(1, _unique_body(1), "Quarterly supplier review meeting"),
               _message(2, _unique_body(2), "RE: Fwd: quarterly  supplier review meeting"),
               _message(3, _unique_body(3), "Invoice")]
    assert sorted(len(f) for f in splits.group_families(records)) == [1, 2]


# ---- 4. withdrawing a converted dataset --------------------------------------------------------
@needs_presidio
def test_withdrawn_conversion_is_revoked_and_the_scope_can_be_converted_again(ws):
    dataset = real_import(ws)
    dev = split_and_convert(ws, dataset)
    out = approve(ws, dev)
    report = replay.replay(ws, principal="alice", account_id=DEMO, dataset_id=out["dataset_id"])
    report_path = ws.replay_report_path(DEMO, report["replay_id"])
    assert report_path.is_file()
    item = ws.get_import(out["dataset_id"], DEMO)
    corrections.withdraw(ws, principal="bob", account_id=DEMO, handle=out["dataset_id"],
                         confirm_digest=item["file_digest"])
    row = conversion.conversion_row(ws, dev["conversion_id"], DEMO)
    assert row["status"] == "withdrawn"
    assert not report_path.exists()
    assert ws.conn.execute("SELECT COUNT(*) FROM replay_runs").fetchone()[0] == 0
    # The other scope still converts (no crash reading the withdrawn candidate files).
    sealed = conversion.convert(ws, principal="bob", account_id=DEMO, import_id=dataset,
                                scope="sealed_test")
    assert sealed["status"] == "candidate"
    # The development scope converts again, with fresh records (no EXACT_DUPLICATE).
    again = conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                               scope="development")
    assert again["status"] == "candidate" and again["records_digest"] != dev["records_digest"]
    # The withdrawn output is no source: coded denials, never FileNotFoundError.
    for call in (conversion.assign_split, functools.partial(conversion.convert,
                                                            scope="development")):
        with pytest.raises(ReplyOpsError) as err:
            call(ws, principal="alice", account_id=DEMO, import_id=out["dataset_id"])
        assert err.value.code == "NOT_REAL_QUARANTINED"
    corrections.purge(ws, principal="alice", account_id=DEMO, handle=out["dataset_id"],
                      confirm_digest=item["file_digest"])
    assert conversion.conversion_row(ws, dev["conversion_id"], DEMO)["status"] == "withdrawn"


@needs_presidio
def test_withdrawn_candidate_does_not_block_the_other_scope(ws):
    dataset = real_import(ws)
    dev = split_and_convert(ws, dataset)
    item = ws.get_import(dev["output_dataset_id"], DEMO)
    corrections.withdraw(ws, principal="bob", account_id=DEMO,
                         handle=dev["output_dataset_id"], confirm_digest=item["file_digest"])
    assert conversion.conversion_row(ws, dev["conversion_id"], DEMO)["status"] == "withdrawn"
    sealed = conversion.convert(ws, principal="bob", account_id=DEMO, import_id=dataset,
                                scope="sealed_test")
    assert sealed["status"] == "candidate"


# ---- 5. conversion lock and the fictional_demo flag -------------------------------------------
def _edit_accounts(config, change):
    accounts = json.loads((config / "accounts.json").read_text(encoding="utf-8"))
    change(accounts["accounts"])
    (config / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")


def _repin(home, config, principal):
    ws = Workspace.open(home, config, verify_config=False)
    try:
        return ws.repin_config(principal, ws.config_digest)
    finally:
        ws.close()


def test_fictional_demo_change_needs_two_pinned_operators(home, config):
    Workspace.open(home, config).close()
    _edit_accounts(config, lambda a: a[OTHER].update(fictional_demo=True))
    first = _repin(home, config, "alice")
    assert first["pinned"] is False and first["pending_confirmation"] is True
    with pytest.raises(ReplyOpsError) as err:
        Workspace.open(home, config)
    assert err.value.code == "CONFIG_CHANGED"
    with pytest.raises(ReplyOpsError) as err:
        _repin(home, config, "alice")
    assert err.value.code == "SECOND_OPERATOR_REQUIRED"
    assert _repin(home, config, "carol")["pinned"] is True
    ws = Workspace.open(home, config)
    try:
        assert ws.accounts.get(OTHER).fictional_demo is True
    finally:
        ws.close()


@needs_presidio
def test_converted_correction_approval_respects_the_conversion_lock(home, config, store):
    ws = Workspace.open(home, config)
    try:
        approved = approved_dataset(ws)
        receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                       dataset_id=approved["dataset_id"],
                                       thread_id="<m1@mailbox.replyops.test>")
        real = corrections.submit_correction(
            ws, store, principal="alice", account_id=DEMO, job_id=receipt["job_id"],
            draft_hash=receipt["draft"]["artifact_hash"],
            data=b"Never promise a date to the customer.", reason_code="unsafe_commitment")
        converted = conversion.convert_correction(ws, principal="alice", account_id=DEMO,
                                                  correction_id=real["correction_id"])
    finally:
        ws.close()
    _edit_accounts(config, lambda a: a[DEMO].update(fictional_demo=False))
    _repin(home, config, "alice")
    _repin(home, config, "bob")
    ws = Workspace.open(home, config)
    try:
        with pytest.raises(ReplyOpsError) as err:
            corrections.approve_correction(ws, principal="bob", account_id=DEMO,
                                           correction_id=converted["correction_id"],
                                           confirm_digest=converted["text_digest"])
        assert err.value.code == "REAL_CONVERSION_LOCKED"
        assert corrections.synthetic_feedback(ws, DEMO) == []
    finally:
        ws.close()


# ---- 6. membership oracle ----------------------------------------------------------------------
@needs_presidio
def test_generator_seeds_use_a_private_account_key(ws):
    receipt = split_and_convert(ws, real_import(ws))
    row = conversion.conversion_row(ws, receipt["conversion_id"], DEMO)
    item = ws.get_import(receipt["output_dataset_id"], DEMO)
    _, generated, _ = conversion.load_candidate(ws, row, item)
    for g in generated:
        public = synthesis.case_seed(g.case["family"], g.case["variant"],
                                     g.case["generator"]["attempt"])
        assert g.case["generator"]["seed"] != public


@needs_presidio
def test_rejected_attempts_expose_aggregate_counts_only(ws):
    def leaky(spec, **kwargs):
        generated = synthesis.generate_case(spec, **kwargs)
        target = generated.messages[-1]
        generated.messages[-1] = replace(
            target, body_text=f"{target.body_text}\nCall {PLANTED_PHONE}.").with_digest()
        return generated

    dataset = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        split_and_convert(ws, dataset, generator=leaky)
    report = err.value.details["report"]
    assert all(o["codes"] == [] for o in report["family_outcomes"]
               if o["outcome"] == "rejected")
    assert report["gates"]["protected_strings"]["codes"]  # the aggregate count remains
    assert all(isinstance(v, str) for v in report["source_index"].values())
    conv = ws.conn.execute("SELECT conversion_id FROM conversions").fetchone()[0]
    status = conversion.conversion_status(ws, principal="bob", account_id=DEMO,
                                          conversion_id=conv)
    assert all(e["codes"] == [] for e in status["budget_ledger"] if e["outcome"] == "rejected")


# ---- 7. normalized overlap index on converted data ----------------------------------------------
@needs_presidio
def test_converted_records_are_checked_against_the_normalized_overlap_index(ws, monkeypatch):
    seen: list[object] = []
    original = Workspace.overlaps_real_input

    def spy(self, account_id, digests, exclude_import_id=None, overlap_digests=None):
        seen.append(overlap_digests)
        return original(self, account_id, digests, exclude_import_id, overlap_digests)

    monkeypatch.setattr(Workspace, "overlaps_real_input", spy)
    receipt = split_and_convert(ws, real_import(ws))
    approve(ws, receipt)
    assert len(seen) == 2 and all(seen)


@needs_presidio
def test_a_recased_copy_of_a_generated_record_held_as_real_blocks_the_conversion(
        tmp_path, config):
    first = Workspace.open(tmp_path / "probe", config)
    try:
        receipt = split_and_convert(first, real_import(first))
        row = conversion.conversion_row(first, receipt["conversion_id"], DEMO)
        records, _, _ = conversion.load_candidate(
            first, row, first.get_import(receipt["output_dataset_id"], DEMO))
    finally:
        first.close()
    copy = records[0]
    ws = Workspace.open(tmp_path / "home2", config)
    try:
        import_csv(ws, [{"Message-ID": "<elsewhere@mailbox.replyops.test>",
                         "From": copy.from_addr.upper(), "To": copy.to[0],
                         "Date": copy.sent_at, "Subject": copy.subject.upper(),
                         "Body": copy.body_text.upper()}])
        with pytest.raises(ReplyOpsError) as err:
            split_and_convert(ws, real_import(ws))
        assert err.value.code == "EXACT_DUPLICATE"
    finally:
        ws.close()


# ---- 8. purge and withdraw revoke PersonaDesk drafts -------------------------------------------
def _legacy_job(store):
    job, _ = store.create_job(source_key="fixture:legacy", principal="alice", client_id=DEMO,
                              profile="ro-demo", fixture_id="priya-001", task="draft_reply",
                              release_id=None)
    store.transition(job["job_id"], "running")
    store.save_draft(job_id=job["job_id"], client_id=DEMO, body="legacy body", evidence=[],
                     uncertainties=[], blocked_actions=[], writer={"backend": "template"})
    return job["job_id"]


@needs_presidio
def test_purging_the_source_blanks_drafts_of_its_converted_snapshots(ws, store):
    legacy = _legacy_job(store)
    dataset = real_import(ws)
    out = approve(ws, split_and_convert(ws, dataset))
    snapshot = drafter.resolve_snapshot(ws, DEMO, out["dataset_id"])
    receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=out["dataset_id"],
                                   thread_id=snapshot.records[0].thread_id)
    assert store.latest_draft(receipt["job_id"])["body"]
    source = ws.get_import(dataset, DEMO)
    result = corrections.purge(ws, principal="alice", account_id=DEMO, handle=dataset,
                               confirm_digest=source["file_digest"], store=store)
    assert result["drafts_revoked"] == 1
    draft = store.latest_draft(receipt["job_id"])
    assert draft["body"] == "" and draft["evidence"] == [] and "plan" not in draft["writer"]
    job = store.get_job(receipt["job_id"])
    assert (job["status"], job["error"]) == ("cancelled", "SOURCE_REVOKED")
    assert store.latest_draft(legacy)["body"] == "legacy body"
    assert store.get_job(legacy)["status"] == "running"


def test_withdraw_without_a_ledger_blanks_drafts_on_the_next_job_command(ws, store):
    approved = approved_dataset(ws)
    receipt = drafter.draft_thread(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=approved["dataset_id"],
                                   thread_id="<m1@mailbox.replyops.test>")
    corrections.withdraw(ws, principal="bob", account_id=DEMO, handle=approved["dataset_id"],
                         confirm_digest=approved["file_digest"])
    history = drafting.draft_history(ws, store, principal="alice", account_id=DEMO,
                                     job_id=receipt["job_id"])
    assert history["job"]["status"] == "cancelled"
    assert store.latest_draft(receipt["job_id"])["body"] == ""


def test_revoking_refuses_anything_but_a_snapshot_handle(store):
    with pytest.raises(ValueError):
        store.revoke_snapshot_drafts(client_id=DEMO, snapshot_id="snap-x#th-y")


# ---- 9. Unicode-normalized leakage gates ---------------------------------------------------------
@pytest.mark.parametrize("variant", [
    "Ｑｕｉｎｌａｎ",      # fullwidth
    "Quïnlán",                             # accents
    "Quin​lan",                                 # zero-width space
    "Quinlаn",                                  # Cyrillic a
    "Zеphyrton",                                # Cyrillic e in a rare token
])
def test_leakage_gates_normalize_unicode(variant):
    source = _message(1, f"Please ask {PLANTED_NAME} about the zephyrton depot.\n\nThanks")
    index = leakage.build_source_index([source], synthesis.template_vocabulary())
    codes = leakage.leakage_codes([f"Hello {variant}, thank you."], index)
    assert codes.get("PROTECTED_STRING_SURVIVED") or codes.get("RARE_SOURCE_TOKEN"), codes


def test_unicode_normalized_source_is_matched_too():
    source = _message(1, "Ask Quïnlán about the delivery.\n\nThanks")
    index = leakage.build_source_index([source], synthesis.template_vocabulary())
    assert leakage.leakage_codes(["Hello Quinlan, thank you."], index)


# Words of the planted phrase (thread 4, not converted below) that no accepted family has.
ONLY_IN_FAMILY_FOUR = "Remember the heliotrope ledger reconciliation and the marmalade audit."


# ---- 10. approval re-gate covers every in-scope family -------------------------------------------
@needs_presidio
def test_approval_regates_against_rejected_and_unconverted_families(ws, monkeypatch):
    dataset = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    receipt = conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                 scope="development", attempt_cap=2)
    assert receipt["families"]["budget_exhausted"] == 3  # the planted phrase's family too
    assert {"heliotrope", "marmalade"} <= set(PLANTED_PHRASE.split())
    original = conversion.load_candidate

    def poisoned(*args):
        recs, gens, fs = original(*args)
        gens[0].messages[-1] = replace(gens[0].messages[-1],
                                       body_text=ONLY_IN_FAMILY_FOUR).with_digest()
        return recs, gens, fs

    monkeypatch.setattr(conversion, "load_candidate", poisoned)
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt)
    assert err.value.code == "VALIDATION_CHANGED"


# ---- 11. family secret creation race -------------------------------------------------------
def test_family_secret_creation_keeps_the_first_published_key(ws, monkeypatch):
    path = ws.private_import_file(DEMO, "keys", "family.key")
    winner = bytes(range(32, 64))

    def racing(n):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(winner)  # another process publishes its key first
        return bytes(n)

    monkeypatch.setattr(conversion.secrets, "token_bytes", racing)
    assert conversion.stored_account_secret(ws, DEMO) == winner
    assert path.read_bytes() == winner


# ---- 12. sealed exposure is recorded before the LM sees a sealed case ---------------------------
@needs_presidio
def test_sealed_exposure_is_recorded_before_the_first_lm_call(ws, sealed):
    _, _, sealed_receipt = sealed
    approved = approve(ws, sealed_receipt, principal="dave")
    seen: list[list[str]] = []

    class Boom(RuntimeError):
        pass

    def factory():
        seen.append([r["status"] for r in ws.conn.execute(
            "SELECT status FROM sealed_exposures")])
        raise Boom()

    with pytest.raises(Boom):
        replay.replay(ws, principal="dave", account_id=DEMO, dataset_id=approved["dataset_id"],
                      sealed_evaluation=True, lm_factory=factory)
    assert seen == [["started"]]
    row = ws.conn.execute("SELECT * FROM sealed_exposures").fetchone()
    assert row["status"] == "aborted" and row["operator"] == "dave"
    audit = [r["outcome"] for r in ws.conn.execute(
        "SELECT outcome FROM audit WHERE action = 'sealed_exposure' ORDER BY event_id")]
    assert audit == ["started", "aborted"]
    report = replay.replay(ws, principal="dave", account_id=DEMO,
                           dataset_id=approved["dataset_id"], sealed_evaluation=True,
                           lm_factory=dspy_program.FakeReplyLM)
    done = ws.conn.execute("SELECT * FROM sealed_exposures WHERE status = 'completed'").fetchone()
    assert done["replay_id"] == report["replay_id"]



# ---- schema upgrade ------------------------------------------------------------------------------
def test_older_registry_gains_withdrawn_status_and_correction_snapshot(home, config):
    import sqlite3

    from replyops.registry import SCHEMA

    home.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(home / "registry.db")
    old = (SCHEMA.replace(",\n                                           'withdrawn'", "")
           .replace(",\n    snapshot_id TEXT\n);\nCREATE TABLE IF NOT EXISTS audit", "\n);\n"
                    "CREATE TABLE IF NOT EXISTS audit"))
    assert "'withdrawn'" not in old.split("CREATE TABLE IF NOT EXISTS budget_ledger")[0]
    assert "derived_from TEXT\n);" in old  # corrections without snapshot_id
    conn.executescript(old)
    conn.execute(
        "INSERT INTO conversions (conversion_id, account_id, source_import_id, scope, converter,"
        " started_at, status, recipe_digest, manifest_digest) VALUES ('conv-old', ?, 'imp-x',"
        " 'development', 'alice', 't', 'failed', 'r', 'm')", (DEMO,))
    conn.commit()
    conn.close()
    ws = Workspace.open(home, config)
    try:
        assert "'withdrawn'" in ws._table_sql("conversions")
        assert "snapshot_id" in ws._columns("corrections")
        assert conversion.conversion_row(ws, "conv-old", DEMO)["status"] == "failed"
    finally:
        ws.close()
