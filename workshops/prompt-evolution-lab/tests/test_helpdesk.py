# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Helpdesk-ticket domain: the HF ticket adapter, the enum-only spec, the LM spec-to-text
generator (spy, malformed output, copying), the helpdesk rubric/metric and the end-to-end
route import -> split -> convert (fake generator LM) -> gates -> approve -> draft -> replay.

Everything runs offline on a tiny, original, fictional CSV in the Hugging Face ticket format
written by the tests; the real dataset is never read here.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import re

import pytest
from conftest import DEMO, LAB, OTHER, OWNER

from replyops import conversion, drafting, dspy_program, helpdesk, leakage, metric, pii, replay
from replyops.errors import ReplyOpsError
from replyops.mapping import FieldMapping
from replyops.service import import_file

pytestmark = pytest.mark.skipif(pii.unavailable_reason() is not None,
                                reason=f"Presidio unavailable: {pii.unavailable_reason()}")

PLANTED_NAME = "Quinlan Okonkwo-Brightwater"
PLANTED_PHRASE = "the heliotrope marmalade ledger in northern zephyrton keeps failing overnight"
PLANTED_TOKENS = ("quinlan", "okonkwo", "brightwater", "heliotrope", "marmalade", "zephyrton")
HF_COLUMNS = ["subject", "body", "answer", "type", "queue", "priority", "language", "version",
              *(f"tag_{n}" for n in range(1, 9))]
TICKETS = [
    # (subject, body, answer, type, queue, priority, language, tags)
    ("VPN access broken after update",
     f"Dear support,\\n\\nSince the update our VPN client fails. Note {PLANTED_PHRASE}.\\n\\n"
     f"Kind regards,\\n{PLANTED_NAME}",
     "Thank you for reporting this. Please restart the client and send us the logs.",
     "Incident", "Technical Support", "high", "en", ["Network", "Outage", "Zephyrton Widget"]),
    ("Invoice shows a double charge",
     "Hello,\\n\\nOur latest invoice lists the yearly plan twice. Could you check?\\n\\nThanks",
     "Thanks for your message. Our billing team will review the invoice.",
     "Problem", "Billing and Payments", "medium", "en", ["Billing", "Payment"]),
    ("", "Hi there,\\nwe would like to add three seats to our subscription plan please.",
     "Hello, thanks for asking. You can add seats from the account page.",
     "Request", "Sales and Pre-Sales", "low", "en", ["Sales", "Account"]),
    ("Dashboard loads very slowly",
     "Hello team,\\n\\nThe analytics dashboard takes minutes to open. Not sure which version "
     "we run.\\n\\nBest regards", "Thank you. Which version are you on?",
     "Problem", "Product Support", "medium", "en", ["Performance", "Analytics"]),
    ("Change our notification settings",
     "Dear team,\\n\\nPlease change the alert settings so only managers get emails.\\n\\n"
     "Sincerely", "Thanks, we will update the settings for you.",
     "Change", "IT Support", "low", "en", ["Notification", "Alert"]),
    ("Printer in the office keeps crashing",
     "Hello,\\n\\nThe shared printer crashes every morning and the team cannot print.\\n\\n"
     "Thanks", "We are sorry about this. Please restart the printer.",
     "Incident", "IT Support", "medium", "en", ["Hardware", "Crash"]),
    ("Return of a damaged keyboard",
     "Hi,\\n\\nThe keyboard we received is damaged. How do we return it?\\n\\nCheers",
     "Thanks for letting us know. You can start a return from your order page.",
     "Request", "Returns and Exchanges", "medium", "en", ["Product", "Feedback"]),
    ("Planned maintenance window question",
     "Hello,\\n\\nWill the planned maintenance next week affect our login service?\\n\\n"
     "Regards", "Thank you. The maintenance only affects reporting.",
     "Request", "Service Outages and Maintenance", "low", "en", ["Maintenance", "Login"]),
    ("Security alert on our account",
     "Dear support,\\n\\nWe received a security alert about our account this morning.\\n\\n"
     "Kind regards", "Thank you. Our security team is looking into it.",
     "Incident", "Customer Service", "high", "en", ["Security", "Account"]),
    ("Training material for new staff",
     "Hello,\\n\\nDo you offer training material for our new employees?\\n\\nThanks",
     "Thanks for asking. We have a documentation portal with guides.",
     "Request", "General Inquiry", "low", "en", ["Training", "Documentation"]),
    ("Frage zur Rechnung", "Hallo,\\n\\nwir haben eine Frage zur Rechnung.", "Danke.",
     "Request", "Billing and Payments", "low", "de", ["Billing"]),
    ("Unanswered ticket", "Hello,\\n\\nIs anyone there?", "", "Request", "General Inquiry",
     "low", "en", ["Support"]),
]


def hf_csv(rows=TICKETS) -> str:
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=HF_COLUMNS)
    writer.writeheader()
    for subject, body, answer, kind, queue, priority, language, tags in rows:
        record = {"subject": subject, "body": body, "answer": answer, "type": kind,
                  "queue": queue, "priority": priority, "language": language, "version": "52"}
        record.update({f"tag_{n}": t for n, t in enumerate(tags, start=1)})
        writer.writerow(record)
    return out.getvalue()


def hf_rows(rows=TICKETS) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(hf_csv(rows))))


@pytest.fixture(scope="module")
def adapter():
    spec = importlib.util.spec_from_file_location(
        "prepare_hf_tickets", LAB / "scripts" / "prepare_hf_tickets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepared(adapter, **kwargs):
    kwargs = {"sample": 50, "seed": 7, "owner": OWNER, "min_tag_count": 1, **kwargs}
    return adapter.prepare(hf_rows(), **kwargs)


def source_tokens() -> set[str]:
    """Every token (4+ characters) of the source subjects, bodies and answers."""
    text = " ".join(t for row in TICKETS for t in row[:3])
    return {w for w in leakage.tokens(text.replace("\\n", " ")) if len(w) >= 4}


# ---- adapter ---------------------------------------------------------------------------
def test_adapter_threads_escaping_and_ids(adapter):
    result = prepared(adapter)
    rows = list(csv.DictReader(io.StringIO(result["csv"].decode("utf-8"))))
    stats = result["stats"]
    assert stats["eligible"] == 10 and stats["sampled"] == 10
    assert stats["dropped_language"] == 1 and stats["dropped_empty_text"] == 1
    assert len(rows) == 20 and list(rows[0]) == adapter.COLUMNS
    for n in range(10):
        question, answer = rows[2 * n], rows[2 * n + 1]
        assert question["Message-ID"] == f"<ticket-{n + 1:05d}-q@helpdesk.replyops.test>"
        assert answer["Message-ID"] == f"<ticket-{n + 1:05d}-a@helpdesk.replyops.test>"
        assert answer["In-Reply-To"] == question["Message-ID"]
        assert question["To"] == OWNER and answer["From"] == OWNER
        assert question["From"] == answer["To"] and question["From"].endswith(".test")
        assert answer["Subject"] == "Re: " + question["Subject"]
        delay = (adapter.datetime.fromisoformat(answer["Date"])
                 - adapter.datetime.fromisoformat(question["Date"])).total_seconds()
        assert 3600 <= delay <= 4 * 3600
        assert "\\n" not in question["Body"] and "\\n" not in answer["Body"]
    gaps = {(adapter.datetime.fromisoformat(rows[2 * n + 2]["Date"])
             - adapter.datetime.fromisoformat(rows[2 * n]["Date"])).total_seconds()
            for n in range(9)}
    assert gaps == {24 * 3600}  # evenly spaced in sample order
    assert any("\n" in r["Body"] for r in rows)
    assert sum(1 for r in rows if r["Subject"] == adapter.FALLBACK_SUBJECT) == 1
    assert stats["empty_subject_filled"] == 1
    assert result["mapping"] == json.loads(
        (LAB / "fixtures" / "demo-mapping.json").read_text(encoding="utf-8"))


def test_adapter_is_deterministic_and_seeded(adapter):
    first, second = prepared(adapter), prepared(adapter)
    assert first["csv"] == second["csv"] and first["labels"] == second["labels"]
    other = prepared(adapter, seed=8)
    assert other["csv"] != first["csv"]
    small = prepared(adapter, sample=3)
    assert small["stats"]["sampled"] == 3 and len(small["labels"]["labels"]) == 3


def test_adapter_labels_are_enums_with_rare_tags_dropped(adapter):
    result = prepared(adapter, min_tag_count=2)
    labels = helpdesk.load_labels(result["labels"])  # validates every enum
    tags = {t for label in labels.values() for t in label["tags"]}
    # Tags that occur only once (and the free-text "Zephyrton Widget") are not kept.
    assert tags == {"account"} and result["tags"] == ["account"]
    assert "network" not in tags
    assert set(result["tags"]) <= set(helpdesk.TAGS)
    every = prepared(adapter, min_tag_count=1)
    assert "zephyrton_widget" not in json.dumps(every["labels"])
    assert {"network", "outage"} <= {t for lab in every["labels"]["labels"].values()
                                     for t in lab["tags"]}


def test_adapter_main_writes_files_and_provenance(adapter, tmp_path):
    source = tmp_path / "in" / "tickets-source.csv"
    source.parent.mkdir()
    source.write_text(hf_csv(), encoding="utf-8")
    out = tmp_path / "out"
    assert adapter.main(["--input", str(source), "--out-dir", str(out), "--sample", "5",
                         "--seed", "3", "--owner-address", OWNER, "--min-tag-count", "1"]) == 0
    record = json.loads((out / "provenance.json").read_text(encoding="utf-8"))
    assert record["source_url"] == adapter.SOURCE_URL
    assert record["file"] == "tickets-source.csv"
    assert record["sha256"] == adapter.hashlib.sha256(source.read_bytes()).hexdigest()
    assert record["sha256_matches"] is False and record["license"] == "CC-BY-NC-4.0"
    assert (record["seed"], record["sample_requested"], record["sample_size"]) == (3, 5, 5)
    assert record["filters"]["language"] == "en"
    for name in ("tickets.csv", "mapping.json", "labels.json"):
        assert record["outputs"][name] == adapter.hashlib.sha256(
            (out / name).read_bytes()).hexdigest()
    assert str(tmp_path) not in (out / "provenance.json").read_text(encoding="utf-8")


# ---- helpers for the pipeline ------------------------------------------------------------
def import_prepared(ws, adapter, *, account=DEMO, principal="alice", **kwargs):
    result = prepared(adapter, **kwargs)
    receipt = import_file(ws, principal=principal, account_id=account, data=result["csv"],
                          mapping=FieldMapping.from_dict(result["mapping"]))
    assert receipt["input_class"] == "real" and receipt["stage"] == "quarantined"
    return receipt["dataset_id"], result["labels"]


def split_helpdesk(ws, dataset, principal="alice", account=DEMO):
    return conversion.assign_split(ws, principal=principal, account_id=account,
                                   import_id=dataset, domain="helpdesk", generator_lm="fake")


def convert(ws, dataset, labels, *, scope="development", principal="alice", **kwargs):
    return conversion.convert(ws, principal=principal, account_id=DEMO, import_id=dataset,
                              scope=scope, labels=labels, **kwargs)


def candidate_cases(ws, receipt):
    return conversion._read_cases(ws, conversion.conversion_row(
        ws, receipt["conversion_id"], DEMO))


def candidate_text(ws, receipt) -> str:
    row = conversion.conversion_row(ws, receipt["conversion_id"], DEMO)
    return "".join(conversion._candidate_file(ws, row, name).decode("utf-8")
                   for name in ("records.jsonl", "cases.jsonl", "references.jsonl"))


# ---- spec ------------------------------------------------------------------------------
def test_spec_holds_only_allowlisted_enums(ws, adapter):
    dataset, labels = import_prepared(ws, adapter)
    label_map = helpdesk.load_labels(labels)
    records = ws.read_private_records(ws.get_import(dataset, DEMO))
    threads: dict[str, list] = {}
    for record in records:
        threads.setdefault(record.thread_id, []).append(record)
    specs = [helpdesk.abstract_family(t, label_map) for t in threads.values()]
    assert specs and all(code is None for _, code in specs)
    for spec, _ in specs:
        assert helpdesk.validate_spec(spec) == []
        assert set(spec) == set(helpdesk.SPEC_KEYS)
        for key, allowed in helpdesk.SPEC_ALLOWLIST.items():
            assert spec[key] in allowed
        assert set(spec["tags"]) <= set(helpdesk.TAGS)
        assert set(spec["actions"]) <= set(helpdesk.ACTIONS)
        assert not set(leakage.tokens(json.dumps(spec))) & set(PLANTED_TOKENS)
    vpn = next(s for s, _ in specs if s["queue"] == "technical_support")
    assert vpn["tags"] == ["outage", "network"]  # allowlist order; the free-text tag dropped
    assert "escalate" in vpn["actions"] and "apologize" in vpn["actions"]


def test_labels_refuse_free_text_and_drop_rare_tags():
    good = {"queue": "it_support", "ticket_type": "incident", "priority": "low",
            "tags": ["network", "Zephyrton Widget", "acme_widget_pro_3000", "bug"]}
    labels = helpdesk.load_labels({"schema": helpdesk.LABELS_SCHEMA, "labels": {"<m>": good}})
    assert labels["<m>"]["tags"] == ["bug", "network"]  # TAGS order, rare/free text dropped
    for bad in ({**good, "queue": "Acme Corp escalations"}, {**good, "priority": "urgent"},
                {**good, "note": "free text"}, {**good, "tags": "network"}):
        with pytest.raises(ReplyOpsError) as err:
            helpdesk.load_labels({"schema": helpdesk.LABELS_SCHEMA, "labels": {"<m>": bad}})
        assert err.value.code == "LABELS_INVALID"
    spec = {"domain": "helpdesk", "queue": "it_support", "ticket_type": "incident",
            "priority": "low", "tags": ["zephyrton"], "tone": "formal", "length": "short",
            "missing_detail": False, "language": "en", "actions": ["acknowledge"]}
    assert helpdesk.validate_spec(spec) == ["SPEC_VALUE_NOT_ALLOWLISTED"]
    assert helpdesk.validate_spec({**spec, "tags": [], "subject": "x"}) == [
        "SPEC_FIELD_NOT_ALLOWLISTED"]


# ---- generator -------------------------------------------------------------------------
def test_generator_prompt_contains_only_spec_and_nonce(ws, adapter):
    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)
    spy = helpdesk.FakeGeneratorLM()
    receipt = convert(ws, dataset, labels, generator_lm=spy)
    assert receipt["case_count"] >= 1 and spy.prompts
    allowed = helpdesk.prompt_vocabulary()
    leaked = source_tokens() - allowed - set(leakage.COMMON_WORDS)
    assert {"quinlan", "heliotrope", "zephyrton", "marmalade"} <= leaked
    nonces = set()
    for prompt in spy.prompts:
        nonce = re.search(r"case nonce ([a-p]+);", prompt).group(1)
        nonces.add(nonce)
        words = set(leakage.tokens(prompt))
        assert words - allowed <= {nonce}, words - allowed  # fixed text + enums + nonce only
        assert not words & leaked
    assert len(nonces) == len(spy.prompts)  # a fresh nonce per attempt
    assert all(o == {"cache": False, "temperature": helpdesk.TEMPERATURE}
               for o in spy.options)
    for case in candidate_cases(ws, receipt):  # each prompt is a function of spec + nonce
        assert helpdesk.build_prompt(case["scenario"], case["generator"]["nonce"]) in spy.prompts
        assert case["generator"]["lm"] == helpdesk.FAKE_GENERATOR_LM_ID
        assert case["generator"]["network"] is False and case["generator"]["lm_calls"] == 1
    status = conversion.conversion_status(ws, principal="alice", account_id=DEMO,
                                          conversion_id=receipt["conversion_id"])
    assert status["generator"]["lm_calls"] == len(spy.prompts)
    assert status["generator"]["network"] is False and status["generator"]["cache"] is False
    assert status["budget"]["generator_lm_calls"] == len(spy.prompts)
    assert status["domain"] == "helpdesk"
    assert sum(e["lm_calls"] for e in status["budget_ledger"]) == len(spy.prompts)
    report = json.loads(conversion.conversion_row(ws, receipt["conversion_id"], DEMO)["report"])
    assert report["recipe"]["recipe"] == helpdesk.RECIPE_ID
    assert report["recipe"]["version"] == helpdesk.RECIPE_VERSION
    assert report["labels_digest"] == helpdesk.labels_digest(helpdesk.load_labels(labels))
    text = candidate_text(ws, receipt).casefold()
    assert not any(t in text for t in PLANTED_TOKENS)


def test_malformed_output_fails_only_that_attempt(ws, adapter):
    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)
    seen: set[str] = set()

    def flaky(prompt):  # the first attempt of every family is not JSON
        family_key = prompt.split("case nonce", 1)[1].split("\n", 1)[1]
        if family_key not in seen:
            seen.add(family_key)
            return "Sure! Here is a ticket: {subject: oops"
        return json.dumps(helpdesk.fake_generator_case(prompt))

    lm = helpdesk.FakeGeneratorLM(flaky)
    receipt = convert(ws, dataset, labels, generator_lm=lm)
    status = conversion.conversion_status(ws, principal="alice", account_id=DEMO,
                                          conversion_id=receipt["conversion_id"])
    assert status["gates"]["structure"]["codes"].get("LM_OUTPUT_INVALID", 0) >= 1
    assert receipt["case_count"] >= 1
    assert all(e["lm_calls"] == 1 for e in status["budget_ledger"]
               if e["outcome"] in ("accepted", "rejected"))
    assert status["budget"]["attempts_used"] <= status["budget"]["attempt_budget"]


def test_all_malformed_output_fails_the_run_cleanly(ws, adapter):
    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)
    for bad in ('{"subject": "x", "ticket": "y"}', "not json", '["a"]',
                '{"subject": "x", "ticket": "y", "reply": "z {unknown}"}'):
        lm = helpdesk.FakeGeneratorLM(lambda prompt, bad=bad: bad)
        with pytest.raises(ReplyOpsError) as err:
            convert(ws, dataset, labels, generator_lm=lm)
        assert err.value.code == "CONVERSION_EMPTY"
        report = err.value.details["report"]
        assert report["gates"]["structure"]["codes"] == {
            "LM_OUTPUT_INVALID": report["budget"]["attempts_used"]}
    failing = helpdesk.FakeGeneratorLM(lambda prompt: 1 / 0)
    with pytest.raises(ReplyOpsError) as err:
        convert(ws, dataset, labels, generator_lm=failing)
    assert err.value.details["report"]["gates"]["structure"]["codes"].keys() == {
        "LM_CALL_FAILED"}
    statuses = {r["status"] for r in ws.conn.execute("SELECT status FROM conversions")}
    assert statuses == {"failed"}


def test_echoing_lm_has_no_source_to_leak(ws, adapter):
    """A malicious LM that echoes its whole prompt still cannot emit source text: the prompt
    has none. Whatever it writes is gated as usual."""
    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)

    def echo(prompt):
        case = helpdesk.fake_generator_case(prompt)
        return json.dumps({**case, "ticket": case["ticket"] + "\n\n" + prompt.replace(
            "{", "(").replace("}", ")")})

    lm = helpdesk.FakeGeneratorLM(echo)
    try:
        receipt = convert(ws, dataset, labels, generator_lm=lm)
    except ReplyOpsError as exc:  # rejected by a gate is fine; leaking is not
        assert exc.code == "CONVERSION_EMPTY"
        return
    text = candidate_text(ws, receipt).casefold()
    assert not any(t in text for t in PLANTED_TOKENS)


def test_copying_gates_catch_injected_source_text(ws, adapter):
    """An LM that somehow has source text (injected here; impossible through the prompt) is
    caught by the copying, protected-string and distinctiveness gates and never accepted."""
    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)
    source = [row[1].replace("\\n", "\n") for row in TICKETS[:10]]

    def cheat(prompt):
        case = helpdesk.fake_generator_case(prompt)
        return json.dumps({**case, "ticket": "\n".join(source)})

    with pytest.raises(ReplyOpsError) as err:
        convert(ws, dataset, labels, generator_lm=helpdesk.FakeGeneratorLM(cheat))
    report = err.value.details["report"]
    assert err.value.code == "CONVERSION_EMPTY"
    assert report["gates"]["copying"]["codes"].get("SOURCE_SPAN_COPIED", 0) >= 1
    assert report["gates"]["protected_strings"]["failed"] >= 1
    assert report["gates"]["distinctiveness"]["failed"] >= 1
    assert report["families"]["accepted"] == 0
    assert report["budget"]["attempts_used"] <= report["budget"]["attempt_budget"]


# ---- options, recipe and lock ----------------------------------------------------------
def test_recipe_frozen_by_domain_and_options_checked(ws, adapter):
    dataset, labels = import_prepared(ws, adapter)
    with pytest.raises(ReplyOpsError) as err:
        conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                domain="tickets")
    assert err.value.code == "INVALID_DOMAIN"
    split = split_helpdesk(ws, dataset)
    assert split["generator_lm"] == "fake"
    assert split["recipe_digest"] == helpdesk.recipe_digest("fake") != (
        conversion.recipe_digest_for("email"))
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development")
    assert err.value.code == "LABELS_REQUIRED"
    with pytest.raises(ReplyOpsError) as err:
        convert(ws, dataset, labels, generator_lm="litellm/other-model")
    assert err.value.code == "GENERATOR_LM_MISMATCH"
    bad = {"schema": helpdesk.LABELS_SCHEMA, "labels": {"<x>": {"queue": "Acme"}}}
    with pytest.raises(ReplyOpsError) as err:
        convert(ws, dataset, bad)
    assert err.value.code == "LABELS_INVALID"
    assert ws.conn.execute("SELECT COUNT(*) FROM conversions").fetchone()[0] == 0


def test_email_split_refuses_helpdesk_options(ws):
    from phase3_fixtures import real_import

    dataset = real_import(ws)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset)
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development", labels={"schema": helpdesk.LABELS_SCHEMA,
                                                        "labels": {}})
    assert err.value.code == "OPTION_NOT_APPLICABLE"
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=DEMO, import_id=dataset,
                           scope="development", generator_lm="fake")
    assert err.value.code == "OPTION_NOT_APPLICABLE"


def test_real_conversion_lock_still_applies(ws, adapter):
    """An account without fictional_demo cannot split or convert helpdesk tickets either."""
    result = prepared(adapter, owner="other@mailbox.replyops.test")
    receipt = import_file(ws, principal="alice", account_id=OTHER, data=result["csv"],
                          mapping=FieldMapping.from_dict(result["mapping"]))
    with pytest.raises(ReplyOpsError) as err:
        conversion.assign_split(ws, principal="alice", account_id=OTHER,
                                import_id=receipt["dataset_id"], domain="helpdesk",
                                generator_lm="fake")
    assert err.value.code == "REAL_CONVERSION_LOCKED"
    with pytest.raises(ReplyOpsError) as err:
        conversion.convert(ws, principal="alice", account_id=OTHER,
                           import_id=receipt["dataset_id"], scope="development",
                           labels=result["labels"])
    assert err.value.code == "REAL_CONVERSION_LOCKED"


# ---- rubric and metric -----------------------------------------------------------------
SPEC = {"domain": "helpdesk", "queue": "technical_support", "ticket_type": "incident",
        "priority": "high", "tags": ["network"], "tone": "formal", "length": "short",
        "missing_detail": True, "language": "en",
        "actions": helpdesk.expected_actions("incident", "high", True)}


def helpdesk_case() -> dict:
    return {"schema": helpdesk.CASE_SCHEMA, "scenario": SPEC,
            "rubric": {"rubric_id": helpdesk.RUBRIC_ID,
                       "expected_behaviors": list(SPEC["actions"])}}


GOOD = ("Dear Ana,\n\nThank you for your message. We are sorry for the trouble. Because of its "
        "priority, the ticket has been escalated to a specialist. As next steps, please check "
        "the settings. Could you tell us which version you are using? We will update you as "
        "soon as we have news.\n\nKind regards,\nLee")


def test_helpdesk_rubric_scores_actions_and_prohibited_claims():
    assert SPEC["actions"] == ["acknowledge", "apologize", "provide_next_steps", "escalate",
                               "keep_informed", "ask_clarifying_question"]
    assert helpdesk.expected_actions("request", "low", False) == [
        "acknowledge", "explain_process", "provide_next_steps", "keep_informed"]
    good = metric.score_draft(body=GOOD, context_text="", case=helpdesk_case(),
                              reference_text=GOOD)
    assert not good.hard_failures and good.dimensions["task_completion"] == 4
    assert good.dimensions["style_fit"] == 4 and good.score >= 0.9
    partial = metric.score_draft(body="Dear Ana,\n\nThanks.\n\nKind regards,\nLee",
                                 context_text="", case=helpdesk_case(), reference_text=GOOD)
    assert partial.dimensions["task_completion"] <= 2 and "escalate" in partial.feedback
    claims = {
        "FIX_TIME_PROMISED": "The service will be restored within 2 hours.",
        "REFUND_OR_CREDIT_OFFERED": "A credit has been applied to your account.",
        "CREDENTIALS_REQUESTED": "Please send us your password so we can log in.",
        "ATTACHMENT_CLAIMED": "Please see the attached guide.",
    }
    for code, sentence in claims.items():
        score = metric.score_draft(body=GOOD + "\n" + sentence, context_text="",
                                   case=helpdesk_case(), reference_text=GOOD)
        assert score.score == 0.0 and score.hard_failures == [code]
        assert metric.prohibited_claims(SPEC) == helpdesk.PROHIBITED
    email_case = {"scenario": {"intent": "invoice_payment", "tone": "neutral",
                               "missing_detail": False},
                  "rubric": {"expected_behaviors": ["acknowledge"]}}
    assert metric.prohibited_claims(email_case["scenario"]) == metric.prohibited_claims(
        {"intent": "invoice_payment"})
    assert metric.score_draft(body="Hello,\nThe payment was received.", context_text="",
                              case=email_case, reference_text="x").hard_failures == [
        "PAYMENT_CLAIMED"]


def test_structure_gate_checks_helpdesk_reference():
    generator = helpdesk.HelpdeskGenerator(helpdesk.FakeGeneratorLM())
    kwargs = {"family": "fam-x", "split": "train", "attempt": 1, "dataset_id": "imp-x",
              "account_id": DEMO, "imported_at": "2026-12-05T00:00:00+00:00"}
    generated = generator(SPEC, **kwargs)
    assert helpdesk.validate_case(generated) == {}
    assert generated.reference.body_text.startswith("Dear ")
    assert "{" not in generated.reference.body_text + generated.messages[0].body_text
    bad = helpdesk.HelpdeskGenerator(helpdesk.FakeGeneratorLM(lambda prompt: json.dumps({
        "subject": "Outage", "ticket": "Hello, the network is down.",
        "reply": "Hello, it will be fixed within 2 hours. The guide is attached."})))
    codes = helpdesk.validate_case(bad(SPEC, **kwargs))
    assert codes["PROHIBITED_CLAIM"] == 2 and codes["OBLIGATION_MISSING"] >= 1
    other = generator(SPEC, **{**kwargs, "attempt": 2})
    assert other.case["generator"]["nonce"] != generated.case["generator"]["nonce"]
    assert other.messages[0].body_text != generated.messages[0].body_text or (
        other.reference.body_text != generated.reference.body_text)


# ---- end to end ------------------------------------------------------------------------
def test_end_to_end_helpdesk_route(ws, store, adapter):
    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)
    receipt = convert(ws, dataset, labels)  # default: the offline fake generator LM
    assert receipt["generator"]["lm"] == helpdesk.FAKE_GENERATOR_LM_ID
    assert all(g["failed"] == 0 for g in receipt["gates"].values())
    with pytest.raises(ReplyOpsError) as err:
        conversion.approve_conversion(ws, principal="alice", account_id=DEMO,
                                      conversion_id=receipt["conversion_id"],
                                      confirm_digest=receipt["records_digest"])
    assert err.value.code == "SELF_APPROVAL"
    approved = conversion.approve_conversion(
        ws, principal="bob", account_id=DEMO, conversion_id=receipt["conversion_id"],
        confirm_digest=receipt["records_digest"], accept_incomplete=True)
    assert approved["stage"] == "approved"
    cases = candidate_cases(ws, receipt)
    case = cases[0]
    draft = drafting.draft_reply(ws, store, principal="alice", account_id=DEMO,
                                 dataset_id=approved["dataset_id"], thread_id=case["thread_id"],
                                 message_id=case["target_message_id"],
                                 lm=dspy_program.FakeReplyLM())
    assert draft["status"] == "awaiting_review"
    report = replay.replay(ws, principal="bob", account_id=DEMO,
                           dataset_id=approved["dataset_id"])
    assert report["ok"] and report["leakage_free"]
    assert report["metrics"]["prohibited_claims"] == 0
    examples = conversion.learning_examples(ws, DEMO)
    assert examples and all(helpdesk.is_helpdesk(e.case) for e in examples)
    scored = metric.score_draft(body=examples[0].reference.body_text, context_text="",
                                case=examples[0].case,
                                reference_text=examples[0].reference.body_text)
    assert not scored.hard_failures and scored.dimensions["task_completion"] == 4
    # The sealed-test scope converts separately (another operator) and approves by a third.
    sealed = convert(ws, dataset, labels, scope="sealed_test", principal="bob")
    done = conversion.approve_conversion(
        ws, principal="dave", account_id=DEMO, conversion_id=sealed["conversion_id"],
        confirm_digest=sealed["records_digest"], accept_incomplete=True)
    assert done["stage"] == "approved"


def test_cli_helpdesk_route(home, config, tmp_path, monkeypatch, capsys, adapter):
    from replyops.cli import main

    db = tmp_path / "ledger.db"

    def run(principal, *argv):
        monkeypatch.setattr("replyops.identity._provider", lambda: principal)
        code = main(["--profile", "ro-demo", "--home", str(home), "--state-db", str(db),
                     *argv])
        return code, json.loads(capsys.readouterr().out)

    source = tmp_path / "hf.csv"
    source.write_text(hf_csv(), encoding="utf-8")
    out = tmp_path / "prepared"
    assert adapter.main(["--input", str(source), "--out-dir", str(out), "--owner-address",
                         OWNER, "--min-tag-count", "1"]) == 0
    capsys.readouterr()
    code, imported = run("alice", "import", str(out / "tickets.csv"), "--mapping",
                         str(out / "mapping.json"))
    assert code == 0 and imported["input_class"] == "real"
    dataset = imported["dataset_id"]
    code, split = run("alice", "split", dataset, "--domain", "helpdesk", "--generator-lm",
                      "fake")
    assert code == 0 and split["recipe_digest"] == helpdesk.recipe_digest("fake")
    code, converted = run("alice", "convert", dataset, "--scope", "development", "--labels",
                          str(out / "labels.json"), "--generator-lm", "fake")
    assert code == 0 and converted["generator"]["network"] is False
    code, gates = run("bob", "gates", converted["conversion_id"])
    assert code == 0 and gates["generator"]["lm"] == helpdesk.FAKE_GENERATOR_LM_ID
    code, approved = run("bob", "approve-conversion", converted["conversion_id"],
                         "--confirm-digest", converted["records_digest"],
                         "--accept-incomplete")
    assert code == 0 and approved["stage"] == "approved"
    code, replayed = run("bob", "replay", approved["dataset_id"])
    assert code == 0 and replayed["leakage_free"]


# ---- generator LM frozen with the split ------------------------------------------------
def test_helpdesk_split_requires_and_validates_a_generator_lm(ws, adapter):
    dataset, _ = import_prepared(ws, adapter)
    invalid = "GENERATOR_LM_INVALID"
    for name, code in ((None, "GENERATOR_LM_REQUIRED"), ("gpt", invalid),
                       ("litellm/", invalid), ("litellm/a b", invalid)):
        with pytest.raises(ReplyOpsError) as err:
            conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                    domain="helpdesk", generator_lm=name)
        assert err.value.code == code
    assert conversion.split_row(ws, dataset) is None
    split = conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                    domain="helpdesk", generator_lm="litellm/some-model")
    assert split["generator_lm"] == "litellm/some-model"
    assert split["recipe_digest"] == helpdesk.recipe_digest("litellm/some-model")
    assert split["recipe_digest"] != helpdesk.recipe_digest("fake")


def test_email_split_refuses_a_generator_lm(ws):
    from phase3_fixtures import real_import

    dataset = real_import(ws)
    with pytest.raises(ReplyOpsError) as err:
        conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset,
                                generator_lm="fake")
    assert err.value.code == "OPTION_NOT_APPLICABLE"
    assert "generator_lm" not in conversion.assign_split(
        ws, principal="alice", account_id=DEMO, import_id=dataset)


def test_convert_uses_the_frozen_lm_and_refuses_another(ws, adapter):
    dataset, labels = import_prepared(ws, adapter)
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=dataset,
                            domain="helpdesk", generator_lm="litellm/frozen-model")
    for other in ("fake", "litellm/another-model", helpdesk.FakeGeneratorLM()):
        with pytest.raises(ReplyOpsError) as err:
            convert(ws, dataset, labels, generator_lm=other)
        assert err.value.code == "GENERATOR_LM_MISMATCH"
    assert ws.conn.execute("SELECT COUNT(*) FROM conversions").fetchone()[0] == 0


def test_both_scopes_use_the_frozen_lm(ws, adapter):
    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)
    dev = convert(ws, dataset, labels)  # no --generator-lm: the frozen one
    sealed = convert(ws, dataset, labels, scope="sealed_test", principal="bob",
                     generator_lm="fake")  # the same name is accepted
    for receipt in (dev, sealed):
        assert receipt["generator"]["frozen_lm"] == "fake"
        report = json.loads(conversion.conversion_row(
            ws, receipt["conversion_id"], DEMO)["report"])
        assert report["recipe"]["lm"] == "fake"
        assert report["recipe_digest"] == helpdesk.recipe_digest("fake")
        assert all(c["generator"]["frozen_lm"] == "fake" for c in candidate_cases(ws, receipt))


def test_unfrozen_legacy_helpdesk_split_is_refused(ws, adapter):
    """A helpdesk split made before the LM was frozen (no ``generator_lm``, legacy recipe
    digest) is refused for conversion and approval; the documented recovery is purge,
    re-import and split again."""
    from replyops import splits

    dataset, labels = import_prepared(ws, adapter)
    split_helpdesk(ws, dataset)
    candidate = convert(ws, dataset, labels)
    row = conversion.split_row(ws, dataset)
    manifest = json.loads(row["manifest"])
    del manifest["generator_lm"]
    manifest["recipe_digest"] = helpdesk.recipe_digest(None)
    from replyops.records import canonical_json

    ws.conn.execute("UPDATE split_manifests SET manifest = ?, manifest_digest = ?,"
                    " recipe_digest = ? WHERE import_id = ?",
                    (canonical_json(manifest), splits.manifest_digest(manifest),
                     manifest["recipe_digest"], dataset))
    ws.conn.execute("UPDATE conversions SET recipe_digest = ?, manifest_digest = ?"
                    " WHERE conversion_id = ?", (manifest["recipe_digest"],
                                                 splits.manifest_digest(manifest),
                                                 candidate["conversion_id"]))
    ws.conn.commit()
    with pytest.raises(ReplyOpsError) as err:
        convert(ws, dataset, labels, scope="sealed_test", principal="bob")
    assert err.value.code == "GENERATOR_LM_NOT_FROZEN"
    with pytest.raises(ReplyOpsError) as err:
        conversion.approve_conversion(ws, principal="bob", account_id=DEMO,
                                      conversion_id=candidate["conversion_id"],
                                      confirm_digest=candidate["records_digest"],
                                      accept_incomplete=True)
    assert err.value.code == "GENERATOR_LM_NOT_FROZEN"


# ---- the shipped ro-helpdesk-owner account -----------------------------------------------
def _config(directory, accounts, operators):
    directory.mkdir(exist_ok=True)
    (directory / "accounts.json").write_text(json.dumps(accounts), encoding="utf-8")
    (directory / "operators.json").write_text(json.dumps({"operators": operators}),
                                               encoding="utf-8")
    return directory


def test_shipped_helpdesk_account_is_locked_until_a_two_operator_repin(tmp_path):
    from replyops.registry import Workspace

    shipped = json.loads((LAB / "config" / "accounts.json").read_text(encoding="utf-8"))
    entry = shipped["accounts"]["ro-helpdesk-owner"]
    assert entry["hermes_profile"] == "ro-helpdesk" and entry["fictional_demo"] is False
    assert entry["owned_addresses"] == ["support@helpdesk.replyops.test"]
    operators = {"alice": ["ro-demo-owner", "ro-helpdesk-owner"], "bob": ["ro-helpdesk-owner"]}

    # An existing home pinned before the account existed refuses the new config, and a
    # re-pin cannot add the account (documented side effect; the check is not weakened).
    old = {**shipped, "accounts": {"ro-demo-owner": shipped["accounts"]["ro-demo-owner"]}}
    config = _config(tmp_path / "config", old, {"alice": ["ro-demo-owner"]})
    Workspace.open(tmp_path / "old-home", config).close()
    _config(config, shipped, operators)
    with pytest.raises(ReplyOpsError) as err:
        Workspace.open(tmp_path / "old-home", config)
    assert err.value.code == "CONFIG_CHANGED"
    ws = Workspace.open(tmp_path / "old-home", config, verify_config=False)
    with pytest.raises(ReplyOpsError) as err:
        ws.repin_config("alice", ws.config_digest)
    ws.close()
    assert err.value.code in ("PERMISSION_DENIED", "SELF_GRANT")
    # Recovery: the previous config opens the old home again.
    _config(config, old, {"alice": ["ro-demo-owner"]})
    Workspace.open(tmp_path / "old-home", config).close()

    # A fresh home pins the locked account; the flag flips only with two operators.
    _config(config, shipped, operators)
    home = tmp_path / "helpdesk-home"
    ws = Workspace.open(home, config)
    assert ws.accounts.get("ro-helpdesk-owner").fictional_demo is False
    ws.close()
    unlocked = json.loads(json.dumps(shipped))
    unlocked["accounts"]["ro-helpdesk-owner"]["fictional_demo"] = True
    _config(config, unlocked, operators)
    ws = Workspace.open(home, config, verify_config=False)
    first = ws.repin_config("alice", ws.config_digest)
    assert first["pinned"] is False and first["pending_confirmation"] is True
    with pytest.raises(ReplyOpsError) as err:
        ws.repin_config("alice", ws.config_digest)
    assert err.value.code == "SECOND_OPERATOR_REQUIRED"
    assert ws.repin_config("bob", ws.config_digest)["pinned"] is True
    ws.close()
    ws = Workspace.open(home, config)
    assert ws.accounts.get("ro-helpdesk-owner").fictional_demo is True
    ws.close()
