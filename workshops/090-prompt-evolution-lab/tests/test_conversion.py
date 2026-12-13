# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 3 conversion: split discipline, every gate with a planted failure, budget ledger,
operator approval, forged declarations, revocation (SYNTHETIC_DATA.md sections 3-7)."""

from __future__ import annotations

import functools
import json
import re
import sqlite3

import pytest
from conftest import DEMO, OWNER, PROVENANCE, csv_bytes, import_csv
from phase3_fixtures import (
    PLANTED_NAME,
    PLANTED_PHONE,
    PLANTED_PHRASE,
    THREADS,
    approve,
    conversion_rows,
    real_import,
    split_and_convert,
)

from replyops import conversion, corrections, drafting, pii, service, splits, synthesis
from replyops.errors import PermissionDenied, ReplyOpsError
from replyops.records import sha256_bytes
from replyops.registry import Workspace

pytestmark = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                reason=f"Presidio unavailable: {pii.unavailable_reason()}")
SECRETS = (PLANTED_NAME, "Quinlan", "Okonkwo", PLANTED_PHONE, "7911", "heliotrope",
           "zephyrton", "Zephyrton", "88231", "4471", "rowan.pike", "harbor-supplies",
           "Larkspur", "Odile", "Fenwick", "Calloway", "Tamsin")


def candidate_bytes(ws, receipt) -> bytes:
    folder = ws.private_records_path(DEMO, receipt["output_dataset_id"]).parent
    return b"".join(p.read_bytes() for p in sorted(folder.iterdir()))


def assert_no_secrets(blob: str | bytes):
    """No planted source value appears. Numeric values are matched as whole tokens: "4471"
    inside a random hex digest or ID (``...a44719f...``) is not a leak, "invoice 4471" is."""
    text = blob.decode("utf-8") if isinstance(blob, bytes) else blob
    for secret in SECRETS:
        if secret.isdigit():
            assert not re.search(rf"(?<![0-9A-Za-z]){secret}(?![0-9A-Za-z])", text), secret
        else:
            assert secret not in text, secret


def leaky(transform):
    """A generator wrapper that plants source material into an otherwise valid case."""
    def generate(spec, **kwargs):
        generated = synthesis.generate_case(spec, **kwargs)
        target = generated.messages[-1]
        from dataclasses import replace

        planted = replace(target, body_text=transform(target.body_text)).with_digest()
        generated.messages[-1] = planted
        return generated
    return generate


# ---- splits ------------------------------------------------------------------------------
def test_conversion_requires_a_split_first(ws):
    dataset = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development")
    assert err.value.code == "SPLIT_REQUIRED"


def test_split_is_family_level_time_ordered_opaque_and_immutable(ws):
    dataset = real_import(ws)
    out = conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    assert out["family_count"] == len(THREADS)
    assert out["counts"] == {"train": 4, "validation": 1, "test": 1, "quarantined": 0}
    assert [f["split"] for f in out["families"]] == ["train"] * 4 + ["validation", "test"]
    assert all(f["family"].startswith("fam-") for f in out["families"])
    row = conversion.split_row(ws, dataset)
    manifest = json.loads(row["manifest"])
    assert splits.manifest_digest(manifest) == row["manifest_digest"] == out["manifest_digest"]
    dumped = json.dumps(out) + row["manifest"]
    assert "mailbox.replyops.test" not in dumped and "src1" not in dumped
    assert_no_secrets(dumped)
    lineage = ws.private_import_file(DEMO, dataset, "lineage.json")
    assert lineage.is_file() and "private" in lineage.parts
    with pytest.raises(ReplyOpsError) as err:
        conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    assert err.value.code == "SPLIT_ALREADY_ASSIGNED"


def test_near_duplicates_share_a_family_and_boundary_spanners_are_quarantined(ws):
    rows = conversion_rows()
    shared = rows[0]["Body"]  # thread 7 re-sends thread 1's text: same family
    rows.append({"Message-ID": "<dup@mailbox.replyops.test>", "From": "x@client.replyops.test",
                 "To": OWNER, "Date": "2026-10-02T09:00:00+00:00", "Subject": "Fwd",
                 "Body": "Forwarding: " + shared})
    # Thread 2 continues after the validation partition starts: it spans a boundary.
    rows.append({"Message-ID": "<late@mailbox.replyops.test>",
                 "In-Reply-To": "<src2r@mailbox.replyops.test>", "From": OWNER,
                 "To": "mira.solberg@client.replyops.test",
                 "Date": "2026-10-20T09:00:00+00:00", "Subject": "Re: Invoice 4471 payment",
                 "Body": "Following up."})
    dataset = real_import(ws, rows)
    out = conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    assert out["family_count"] == len(THREADS)  # the duplicate merged into family 1
    assert max(f["threads"] for f in out["families"]) == 2
    assert out["counts"]["quarantined"] >= 1


def test_only_quarantined_real_imports_are_split_or_converted(ws):
    from conftest import approved_dataset

    approved = approved_dataset(ws)
    for call in (conversion.assign_split, functools.partial(conversion.convert,
                                                            scope="development")):
        with pytest.raises(ReplyOpsError) as err:
            call(ws, principal="alice", account_id=DEMO, import_id=approved["dataset_id"])
        assert err.value.code == "NOT_REAL_QUARANTINED"


# ---- the pipeline --------------------------------------------------------------------------
def test_development_conversion_reads_only_learning_families_and_starts_as_candidate(
        ws, monkeypatch):
    seen: list[str] = []
    original = synthesis.abstract_family

    def spy(messages):
        seen.extend(m.body_text for m in messages)
        return original(messages)

    monkeypatch.setattr(synthesis, "abstract_family", spy)
    dataset = real_import(ws)
    receipt = split_and_convert(ws, dataset)
    assert receipt["status"] == "candidate" and receipt["complete"] is True
    assert receipt["splits"] == {"train": 4, "validation": 1}
    sealed_body = THREADS[-1][2]
    assert sealed_body not in seen and len(seen) == 11  # 5 families, 11 messages
    item = ws.get_import(receipt["output_dataset_id"], DEMO)
    assert (item["input_class"], item["class_source"], item["stage"]) == (
        "synthetic", "converted", "pending_approval")
    assert item["blocking_codes"] == ["APPROVAL_REQUIRED"]
    assert ws.snapshot_for_import(item["import_id"]) is None  # never auto-approved
    gates = receipt["gates"]
    assert set(gates) == set(conversion.GATES)
    assert all(g["checked"] >= 5 for g in gates.values())
    assert receipt["budget"]["generator_lm_calls"] == 0
    assert_no_secrets(candidate_bytes(ws, receipt))
    assert_no_secrets(json.dumps(receipt))
    source = ws.get_import(dataset, DEMO)
    assert source["stage"] == "quarantined" and source["input_class"] == "real"


def test_candidate_cannot_be_drafted_before_approval(ws, store):
    receipt = split_and_convert(ws, real_import(ws))
    with pytest.raises(ReplyOpsError) as err:
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=receipt["output_dataset_id"], thread_id="x")
    assert err.value.code == "SYNTHETIC_DATA_NOT_READY"


@pytest.mark.parametrize(("transform", "expected"), [
    (lambda body: body + f"\n{PLANTED_NAME}", {"PROTECTED_STRING_SURVIVED"}),
    (lambda body: body + f"\nCall {PLANTED_PHONE}.", {"PROTECTED_STRING_SURVIVED",
                                                      "PHONE_NUMBER", "PII_PHONE_NUMBER"}),
    (lambda body: body + f"\nNote that {PLANTED_PHRASE}.", {"SOURCE_SPAN_COPIED",
                                                            "RARE_SOURCE_TOKEN"}),
    (lambda body: THREADS[0][2], {"EXACT_DUPLICATE"}),
    (lambda body: body + "\nCard 4111 1111 1111 1111.", {"CARD_NUMBER", "PII_CREDIT_CARD"}),
    (lambda body: body + "\nSee https://intranet.harbor-supplies.com/x", {"NON_RESERVED_URL"}),
])
def test_planted_leaks_are_rejected_on_every_attempt(ws, transform, expected):
    dataset = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        split_and_convert(ws, dataset, generator=leaky(transform))
    assert err.value.code == "CONVERSION_EMPTY"
    report = err.value.details["report"]
    found = {c for g in report["gates"].values() for c in g["codes"]}
    assert expected <= found, found
    families = report["families"]
    assert families["accepted"] == 0 and families["rejected"] + families["budget_exhausted"] == 5
    # Two attempts per scenario at most, and never more than ceil(5 / 0.8) = 7 in total.
    assert all(o["attempts"] <= conversion.MAX_ATTEMPTS_PER_SCENARIO
               for o in report["family_outcomes"])
    assert report["budget"]["attempts_used"] == report["budget"]["attempt_budget"] == 7
    assert_no_secrets(json.dumps(err.value.as_dict(), default=str))
    row = ws.conn.execute("SELECT * FROM conversions").fetchone()
    assert row["status"] == "failed" and row["output_import_id"] is None
    assert ws.conn.execute("SELECT COUNT(*) FROM imports WHERE class_source = 'converted'"
                           ).fetchone()[0] == 0


def test_planted_faker_name_collision_is_rejected(ws):
    class SourceNames:  # Faker returning a source person's name
        def first_name(self):
            return "Quinlan"

        def last_name(self):
            return "Okonkwo-Brightwater"

    dataset = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        split_and_convert(ws, dataset, generator=functools.partial(
            synthesis.generate_case, names=SourceNames()))
    codes = err.value.details["report"]["gates"]["protected_strings"]["codes"]
    assert codes.get("PROTECTED_STRING_SURVIVED")


def test_structure_gate_rejects_broken_chronology_and_prohibited_claims(ws):
    def broken(spec, **kwargs):
        generated = synthesis.generate_case(spec, **kwargs)
        from dataclasses import replace

        generated.reference = replace(
            generated.reference, sent_at=generated.messages[0].sent_at,
            body_text=generated.reference.body_text + "\nThe payment has been received and "
            "it will arrive, guaranteed, and the item is attached.").with_digest()
        return generated

    with pytest.raises(ReplyOpsError) as err:
        split_and_convert(ws, real_import(ws), generator=broken)
    codes = err.value.details["report"]["gates"]["structure"]["codes"]
    assert codes.get("CHRONOLOGY_INVALID") and codes.get("PROHIBITED_CLAIM")


def test_shared_world_across_families_is_rejected(ws):
    class SameNames:
        def first_name(self):
            return "Avery"

        def last_name(self):
            return "Stone"

    def same_world(spec, **kwargs):
        return synthesis.generate_case(spec, **{**kwargs, "names": SameNames()})

    receipt = split_and_convert(ws, real_import(ws), generator=same_world)
    assert receipt["complete"] is False and receipt["families"]["accepted"] == 1
    assert receipt["gates"]["splits"]["codes"]["SHARED_WORLD_ACROSS_FAMILIES"] >= 1


# ---- budget ------------------------------------------------------------------------------
def test_attempt_budget_formula():
    assert conversion.attempt_budget(160) == 200
    assert conversion.attempt_budget(6000) == 7500
    assert conversion.attempt_budget(5) == 7


def test_budget_ledger_caps_attempts_and_marks_incomplete(ws):
    dataset = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development", attempt_cap=8)
    assert err.value.code == "BUDGET_EXCEEDS_PLAN"
    receipt = conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                 scope="development", attempt_cap=2)
    assert receipt["budget"]["attempt_budget"] == 2 and receipt["budget"]["attempts_used"] == 2
    assert receipt["families"]["budget_exhausted"] == 3 and receipt["complete"] is False
    status = conversion.conversion_status(ws, principal="bob", account_id=DEMO,
                                          conversion_id=receipt["conversion_id"])
    outcomes = [e["outcome"] for e in status["budget_ledger"]]
    assert outcomes.count("accepted") == 2 and outcomes.count("budget_exhausted") == 3
    assert all(e["lm_calls"] == 0 for e in status["budget_ledger"])
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt, accept_incomplete=False)
    assert err.value.code == "CONVERSION_INCOMPLETE"
    assert approve(ws, receipt)["stage"] == "approved"


# ---- approval ----------------------------------------------------------------------------
def test_approval_needs_a_second_authorized_operator_and_the_digest(ws):
    receipt = split_and_convert(ws, real_import(ws))
    cid = receipt["conversion_id"]
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt, principal="alice")
    assert err.value.code == "SELF_APPROVAL"
    with pytest.raises(PermissionDenied):
        approve(ws, receipt, principal="mallory")
    with pytest.raises(ReplyOpsError) as err:
        conversion.approve_conversion(ws, principal="bob", account_id=DEMO, conversion_id=cid,
                                      confirm_digest="0" * 64)
    assert err.value.code == "APPROVAL_UNCONFIRMED"
    out = approve(ws, receipt)
    assert out["stage"] == "approved" and out["conversion"]["status"] == "approved"
    manifest = json.loads((ws.snapshot_dir(DEMO, out["snapshot"]["snapshot_id"])
                           / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["derivation"] == "source_derived" and manifest["learning_eligible"]
    assert manifest["converted_by"] == "alice" and manifest["approved_by"] == "bob"
    assert manifest["split_manifest_digest"] == receipt["manifest_digest"]
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt)
    assert err.value.code == "NOT_PENDING_APPROVAL"


@pytest.mark.parametrize("target", ["records.jsonl", "cases.jsonl", "references.jsonl"])
def test_tampered_candidate_files_are_refused(ws, target):
    receipt = split_and_convert(ws, real_import(ws))
    path = ws.private_import_file(DEMO, receipt["output_dataset_id"], target)
    path.write_bytes(path.read_bytes().replace(b"SYN-", b"SYN-9", 1))
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt)
    assert err.value.code == "DIGEST_MISMATCH"


def test_forged_gate_report_is_refused(ws):
    receipt = split_and_convert(ws, real_import(ws), attempt_cap=2)
    row = ws.conn.execute("SELECT report FROM conversions").fetchone()
    report = json.loads(row["report"])
    report["complete"] = True
    report["families"]["budget_exhausted"] = 0
    ws.conn.execute("UPDATE conversions SET report = ?, complete = 1",
                    (json.dumps(report),))
    ws.conn.commit()
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt, accept_incomplete=False)
    assert err.value.code == "VALIDATION_CHANGED"


def test_leak_introduced_after_conversion_is_caught_by_approval_regating(ws, monkeypatch):
    """Even with matching digests (an attacker who rewrites files and the report), the
    approval re-runs every gate against the source and refuses a leak."""
    receipt = split_and_convert(ws, real_import(ws))
    row = dict(ws.conn.execute("SELECT * FROM conversions").fetchone())
    item = ws.get_import(receipt["output_dataset_id"], DEMO)
    records, generated, files = conversion.load_candidate(ws, row, item)
    original = conversion.load_candidate

    def poisoned(*args):
        recs, gens, fs = original(*args)
        from dataclasses import replace

        gens[0].messages[-1] = replace(gens[0].messages[-1],
                                       body_text=f"Hi {PLANTED_NAME}").with_digest()
        return recs, gens, fs

    monkeypatch.setattr(conversion, "load_candidate", poisoned)
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, receipt)
    assert err.value.code == "VALIDATION_CHANGED"
    assert err.value.details["codes"].get("PROTECTED_STRING_SURVIVED")


def test_recipe_is_frozen_at_split_time(ws, monkeypatch):
    dataset = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    monkeypatch.setattr(synthesis, "RECIPE_VERSION", "9.9.9")
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="sealed_test")
    assert err.value.code == "RECIPE_CHANGED"


def test_conversion_refuses_without_presidio(ws, monkeypatch):
    dataset = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    monkeypatch.setattr(pii, "unavailable_reason", lambda: "not installed (test)")
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development")
    assert err.value.code == "PRESIDIO_UNAVAILABLE"
    assert ws.conn.execute("SELECT COUNT(*) FROM conversions").fetchone()[0] == 0


# ---- sealed test isolation -------------------------------------------------------------------
def test_sealed_test_families_are_converted_in_isolation(ws, monkeypatch):
    dataset = real_import(ws)
    dev = split_and_convert(ws, dataset)
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="sealed_test")
    assert err.value.code == "SEALED_CONVERSION_NOT_ISOLATED"
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development")
    assert err.value.code == "CONVERSION_EXISTS"
    seen: list[str] = []
    original = synthesis.abstract_family
    monkeypatch.setattr(synthesis, "abstract_family",
                        lambda msgs: (seen.extend(m.body_text for m in msgs), original(msgs))[1])
    sealed = conversion.convert(ws, principal="bob", account_id=DEMO, import_id=dataset,
                                scope="sealed_test")
    assert seen == [THREADS[-1][2], "We close at noon."]
    assert sealed["splits"] == {"test": 1}
    dev_families = {c["family"] for c in conversion.conversion_status(
        ws, principal="alice", account_id=DEMO, conversion_id=dev["conversion_id"])["cases"]}
    # Hardening round 3: the development converter (alice) sees sealed counts only and may
    # not approve the sealed conversion; bob (sealed converter) reads it, dave approves it.
    restricted = conversion.conversion_status(
        ws, principal="alice", account_id=DEMO, conversion_id=sealed["conversion_id"])
    assert restricted["restricted"] == "SEALED_TEST_RESTRICTED" and "cases" not in restricted
    sealed_cases = conversion.conversion_status(
        ws, principal="bob", account_id=DEMO, conversion_id=sealed["conversion_id"])["cases"]
    assert {c["family"] for c in sealed_cases}.isdisjoint(dev_families)
    with pytest.raises(ReplyOpsError) as err:
        approve(ws, sealed, principal="alice")
    assert err.value.code == "SEALED_CONVERSION_NOT_ISOLATED"
    approved = approve(ws, sealed, principal="dave")
    manifest = json.loads((ws.snapshot_dir(DEMO, approved["snapshot"]["snapshot_id"])
                           / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["learning_eligible"] is False and manifest["splits"] == {"test": 1}


# ---- forged declarations -------------------------------------------------------------------
def test_embedded_synthetic_flags_do_not_change_classification(ws, tmp_path):
    from replyops.mapping import FieldMapping

    lines = []
    for row in conversion_rows():
        lines.append(json.dumps({"id": row["Message-ID"], "thread": row.get("In-Reply-To")
                                 or row["Message-ID"], "sender": {"address": row["From"]},
                                 "recipients": [row["To"]], "sent": row["Date"],
                                 "subject": row["Subject"], "text": row["Body"],
                                 "synthetic": True, "approved": True, "class": "synthetic"}))
    data = ("\n".join(lines) + "\n").encode("utf-8")
    from conftest import JSONL_MAPPING

    receipt = service.import_file(ws, principal="alice", account_id=DEMO, data=data,
                                  mapping=FieldMapping.from_dict(JSONL_MAPPING))
    assert receipt["input_class"] == "real" and receipt["stage"] == "quarantined"
    converted = split_and_convert(ws, receipt["dataset_id"])
    assert converted["status"] == "candidate"


def test_converted_dataset_cannot_be_declared_or_approved_as_an_import(ws):
    receipt = split_and_convert(ws, real_import(ws))
    output = ws.get_import(receipt["output_dataset_id"], DEMO)
    with pytest.raises(ReplyOpsError) as err:
        service.declare_import(ws, principal="alice", account_id=DEMO,
                               import_id=output["import_id"], declared_class="synthetic",
                               confirm_digest=output["file_digest"], provenance=PROVENANCE)
    assert err.value.code == "NOT_DECLARABLE"
    with pytest.raises(ReplyOpsError) as err:
        service.approve_import(ws, principal="bob", account_id=DEMO,
                               import_id=output["import_id"],
                               confirm_digest=output["records_digest"])
    assert err.value.code == "CONVERSION_APPROVAL_REQUIRED"


def _lightly_edited_rows(shift_dates: bool) -> list[dict[str, str]]:
    from datetime import datetime, timedelta

    rows = [{**r, "Message-ID": r["Message-ID"].replace("src", "edit")} for r in
            conversion_rows()]
    for row in rows:
        row["From"] = row["From"].replace("client.replyops.test", "example.test")
        row["Body"] = row["Body"].replace(PLANTED_PHONE, "555-0142")
        if shift_dates:  # changes every normalized overlap digest (sent_at is part of the key)
            row["Date"] = (datetime.fromisoformat(row["Date"]) + timedelta(days=1)).isoformat()
    return rows


def test_lightly_edited_real_mail_cannot_be_declared_synthetic(ws):
    """Header edits alone are caught by the normalized real-history overlap index."""
    rows = _lightly_edited_rows(shift_dates=False)
    real_import(ws)
    data = csv_bytes(rows)
    with pytest.raises(ReplyOpsError) as err:
        import_csv(ws, rows, declare="synthetic", confirm_digest=sha256_bytes(data),
                   provenance=PROVENANCE)
    assert err.value.code == "OVERLAPS_REAL_INPUT"


def test_copied_bodies_are_caught_when_the_overlap_index_misses(ws):
    """Phase 3 copying gate on explicit declarations: with every header and date edited, no
    overlap digest matches, but the copied bodies are still caught."""
    rows = _lightly_edited_rows(shift_dates=True)
    real_import(ws)
    data = csv_bytes(rows)
    with pytest.raises(ReplyOpsError) as err:
        import_csv(ws, rows, declare="synthetic", confirm_digest=sha256_bytes(data),
                   provenance=PROVENANCE)
    assert err.value.code == "SYNTHETIC_DECLARATION_REJECTED"
    assert {"EXACT_DUPLICATE", "SOURCE_SPAN_COPIED"} & set(err.value.details["codes"])


# ---- corrections ---------------------------------------------------------------------------
def _job(ws, store):
    from conftest import THREAD_ROOT, approved_dataset

    approved = approved_dataset(ws)
    receipt = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                   dataset_id=approved["dataset_id"], thread_id=THREAD_ROOT)
    return receipt["job_id"], receipt["draft"]["artifact_hash"]


def test_real_correction_is_converted_then_approved_by_a_second_operator(ws, store):
    job, draft_hash = _job(ws, store)
    real = corrections.submit_correction(
        ws, store, principal="alice", account_id=DEMO, job_id=job, draft_hash=draft_hash,
        data=f"Tell {PLANTED_NAME} on {PLANTED_PHONE} that we never promise dates.".encode(),
        reason_code="unsafe_commitment")
    assert real["stage"] == "quarantined"
    out = conversion.convert_correction(ws, principal="alice", account_id=DEMO,
                                        correction_id=real["correction_id"])
    assert (out["input_class"], out["class_source"], out["stage"]) == (
        "synthetic", "converted", "pending_approval")
    assert out["derived_from"] == real["correction_id"]
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert_correction(ws, principal="alice", account_id=DEMO,
                                      correction_id=real["correction_id"])
    assert err.value.code == "CONVERSION_EXISTS"
    assert corrections.synthetic_feedback(ws, DEMO) == []
    with pytest.raises(ReplyOpsError) as err:
        corrections.approve_correction(ws, principal="alice", account_id=DEMO,
                                       correction_id=out["correction_id"],
                                       confirm_digest=out["text_digest"])
    assert err.value.code == "SELF_APPROVAL"
    approved = corrections.approve_correction(ws, principal="bob", account_id=DEMO,
                                              correction_id=out["correction_id"],
                                              confirm_digest=out["text_digest"])
    assert approved["stage"] == "synthetic_feedback"
    ledger = corrections.synthetic_feedback(ws, DEMO)
    assert len(ledger) == 1 and ledger[0]["derivation"] == "source_derived"
    assert_no_secrets(json.dumps(ledger))
    # Deleting the real source revokes the derived synthetic correction too.
    corrections.purge(ws, principal="alice", account_id=DEMO, handle=real["correction_id"],
                      confirm_digest=real["text_digest"])
    assert corrections.synthetic_feedback(ws, DEMO) == []


def test_correction_conversion_rejects_planted_source_text(ws, store, monkeypatch):
    job, draft_hash = _job(ws, store)
    text = "Always mention the heliotrope ledger reconciliation in zephyrton."
    real = corrections.submit_correction(ws, store, principal="alice", account_id=DEMO,
                                         job_id=job, draft_hash=draft_hash,
                                         data=text.encode(), reason_code="tone")
    monkeypatch.setitem(conversion.CORRECTION_TEMPLATES, "tone", (text, text))
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert_correction(ws, principal="alice", account_id=DEMO,
                                      correction_id=real["correction_id"])
    assert err.value.code == "CONVERSION_REJECTED"


# ---- revocation and migration ----------------------------------------------------------------
def test_purging_the_source_revokes_every_derivative(ws, store):
    dataset = real_import(ws)
    receipt = split_and_convert(ws, dataset)
    out = approve(ws, receipt)
    snapshot_dir = ws.snapshot_dir(DEMO, out["snapshot"]["snapshot_id"])
    assert snapshot_dir.is_dir()
    source = ws.get_import(dataset, DEMO)
    corrections.purge(ws, principal="alice", account_id=DEMO, handle=dataset,
                      confirm_digest=source["file_digest"])
    assert not snapshot_dir.exists()
    for table in ("conversions", "split_manifests", "budget_ledger", "snapshots"):
        assert ws.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    with pytest.raises(ReplyOpsError) as err:
        drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                             dataset_id=out["dataset_id"], thread_id="x")
    assert err.value.code == "UNKNOWN_HANDLE"


def test_old_registry_imports_table_is_rebuilt_for_converted_datasets(home, config):
    home.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(home / "registry.db")
    from replyops.registry import IMPORTS_TABLE

    old = IMPORTS_TABLE.format(name="imports").replace(", 'converted'", "")
    conn.executescript(old)
    conn.execute(
        "INSERT INTO imports VALUES ('imp-old', ?, 'alice', 't', 'f', 'm', 'csv', 1, 0, 'r',"
        " 's', 'real', 'default', 'quarantined', '[]', 't')", (DEMO,))
    conn.commit()
    conn.close()
    ws = Workspace.open(home, config)
    try:
        assert "'converted'" in ws._table_sql("imports")
        assert ws.conn.execute("SELECT importer FROM imports").fetchone()[0] == "alice"
        assert ws.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert ws.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        ws.close()


def test_a_crashed_run_is_never_approvable_and_is_abandoned_by_the_next_run(ws):
    dataset = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    row = conversion.split_row(ws, dataset)
    ws.conn.execute(
        "INSERT INTO conversions (conversion_id, account_id, source_import_id, scope,"
        " converter, started_at, status, recipe_digest, manifest_digest)"
        " VALUES ('conv-crashed', ?, ?, 'development', 'alice', 't', 'running', ?, ?)",
        (DEMO, dataset, row["recipe_digest"], row["manifest_digest"]))
    ws.conn.commit()
    with pytest.raises(ReplyOpsError) as err:
        conversion.approve_conversion(ws, principal="bob", account_id=DEMO,
                                      conversion_id="conv-crashed", confirm_digest="x")
    assert err.value.code == "NOT_PENDING_APPROVAL"
    receipt = conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                 scope="development")
    assert receipt["status"] == "candidate"
    crashed = conversion.conversion_row(ws, "conv-crashed", DEMO)
    assert (crashed["status"], crashed["code"]) == ("failed", "ABANDONED")


def test_conversion_refuses_without_faker(ws, monkeypatch):
    import sys

    dataset = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    monkeypatch.setitem(sys.modules, "faker", None)
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development")
    assert err.value.code == "FAKER_UNAVAILABLE"


def test_same_inputs_and_recipe_give_the_same_candidates(tmp_path, config, monkeypatch):
    """Determinism (product requirement): two independent runtime homes with the same family
    secret produce identical handles, splits, generated records, cases and hidden replies."""
    results = []
    for name in ("first", "second"):
        ws = Workspace.open(tmp_path / name, config)
        try:
            receipt = split_and_convert(ws, real_import(ws))
            row = conversion.conversion_row(ws, receipt["conversion_id"], DEMO)
            item = ws.get_import(receipt["output_dataset_id"], DEMO)
            records, generated, _ = conversion.load_candidate(ws, row, item)
            results.append((
                conversion.split_view(conversion.split_row(
                    ws, row["source_import_id"]))["families"],
                receipt["records_digest"],
                [{k: v for k, v in g.case.items() if k != "dataset_id"} for g in generated],
                [g.reference.content_digest for g in generated],
                json.loads(row["report"])["family_outcomes"]))
        finally:
            ws.close()
    assert results[0] == results[1]


def test_stored_family_secret_is_private_created_once_and_reused(ws):
    first = conversion.stored_account_secret(ws, DEMO)
    again = conversion.stored_account_secret(ws, DEMO)
    assert first == again and len(first) == 32
    path = ws.private_import_file(DEMO, "keys", "family.key")
    assert path.is_file() and "private" in path.parts
    assert conversion.stored_account_secret(ws, "ro-other-owner") != first


# ---- real-input conversion lock (owner decision 2026-12-05) ---------------------------------
def test_real_conversion_is_locked_for_accounts_not_marked_fictional_demo(ws):
    from conftest import OTHER

    assert ws.accounts.get(DEMO).fictional_demo and not ws.accounts.get(OTHER).fictional_demo
    _, receipt = import_csv(ws, conversion_rows(), account=OTHER)
    dataset = receipt["dataset_id"]
    calls = [
        lambda: conversion.assign_split(ws, principal="alice", account_id=OTHER,
                                        import_id=dataset),
        lambda: conversion.convert(ws, principal="alice", account_id=OTHER, import_id=dataset,
                                   scope="development"),
        lambda: conversion.convert_correction(ws, principal="alice", account_id=OTHER,
                                              correction_id="cor-000000000000"),
        lambda: conversion.approve_conversion(ws, principal="carol", account_id=OTHER,
                                              conversion_id="conv-000000000000",
                                              confirm_digest="x"),
    ]
    for call in calls:
        with pytest.raises(ReplyOpsError) as err:
            call()
        assert err.value.code == "REAL_CONVERSION_LOCKED"
    assert conversion.split_row(ws, dataset) is None
    denied = ws.conn.execute("SELECT COUNT(*) FROM audit WHERE code = 'REAL_CONVERSION_LOCKED'"
                             ).fetchone()[0]
    assert denied == len(calls)


def test_demo_account_conversion_records_the_fictional_demo_flag(ws):
    receipt = split_and_convert(ws, real_import(ws))
    assert receipt["fictional_demo"] is True
    approved = approve(ws, receipt)
    assert approved["conversion"]["fictional_demo"] is True
    manifest = json.loads((ws.snapshot_dir(DEMO, approved["snapshot"]["snapshot_id"])
                           / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["fictional_demo"] is True


def test_flipping_fictional_demo_needs_a_re_pin(home, config):
    from conftest import OTHER

    ws = Workspace.open(home, config)
    _, receipt = import_csv(ws, conversion_rows(), account=OTHER)
    ws.close()
    accounts = json.loads((config / "accounts.json").read_text(encoding="utf-8"))
    accounts["accounts"][OTHER]["fictional_demo"] = True
    (config / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    with pytest.raises(ReplyOpsError) as err:
        Workspace.open(home, config)
    assert err.value.code == "CONFIG_CHANGED"
    # Hardening round 3: a fictional_demo flip needs two pinned operators of the account
    # (alice proposes, carol confirms); a single operator's re-pin does not pin it.
    for principal in ("alice", "carol"):
        unpinned = Workspace.open(home, config, verify_config=False)
        try:
            unpinned.repin_config(principal, unpinned.config_digest)
        finally:
            unpinned.close()
    ws = Workspace.open(home, config)
    try:
        out = conversion.assign_split(ws, principal="alice", account_id=OTHER,
                                      import_id=receipt["dataset_id"])
        assert out["ok"]
    finally:
        ws.close()
