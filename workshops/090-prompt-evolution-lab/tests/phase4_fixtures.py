# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Shared Phase 4 fixtures: learning consent, converted development and sealed-test data, and
scripted offline LMs.

``scripted_lm`` is an *instruction-sensitive* fake (tests only): its writer output improves
with the number of :data:`replyops.optimizer.EDITS` sentences in the writer instructions, so
GEPA can find a candidate and the independent evaluator can measure a gain under the frozen
rubric. It exists to exercise the release gates; it is not a model and proves nothing about
draft quality. The shipped fake LM ignores instructions.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from conftest import DEMO, OWNER, import_csv
from phase3_fixtures import approve, real_import, split_and_convert

from replyops import conversion, dspy_program, optimizer

# A second fictional "real" export (different threads, senders and wording) for a second,
# fresh sealed-test holdout.
SECOND = [
    ("ezra.quill@client.replyops.test", "Shipment for order 55120",
     "Hello,\n\nWhere is shipment 55120 right now? The courier page shows nothing.\n\n"
     "Best regards,\nEzra Quill", "Let me look into the shipment.", 3),
    ("noor.vance@client.replyops.test", "Billing for invoice 7781",
     "Hi,\n\nWas invoice 7781 charged twice on our card?\n\nThanks, Noor",
     "I will check the billing.", 6),
    ("ivo.marlow@client.replyops.test", "Calendar slot for review",
     "Dear team,\n\nWould Wednesday morning be available for the quarterly review call?\n\n"
     "Sincerely,\nIvo Marlow", "Wednesday is fine.", 9),
    ("lena.brook@client.replyops.test", "Certificate request",
     "Hello,\n\nCould you share the certificate paperwork for our audit file?\n\nLena",
     "I will find it.", 12),
    ("otto.renn@client.replyops.test", "Broken lid complaint",
     "The lid was broken when it arrived and I am frustrated.\n\nOtto Renn",
     "Apologies, checking now.", 15),
    ("yara.swift@client.replyops.test", "Weekend hours",
     "Do you open on Saturday afternoons?\n\nYara", "Until two.", 18),
]


def second_rows() -> list[dict[str, str]]:
    rows = []
    for n, (sender, subject, body, reply, day) in enumerate(SECOND, start=1):
        root = f"<sec{n}@mailbox.replyops.test>"
        rows.append({"Message-ID": root, "From": sender, "To": OWNER,
                     "Date": f"2026-11-{day:02d}T09:00:00+00:00", "Subject": subject,
                     "Body": body})
        rows.append({"Message-ID": f"<sec{n}r@mailbox.replyops.test>", "In-Reply-To": root,
                     "From": OWNER, "To": sender, "Date": f"2026-11-{day:02d}T11:00:00+00:00",
                     "Subject": "Re: " + subject, "Body": reply})
    return rows


def grant_learning_consent(config, value: bool = True) -> None:
    path = config / "accounts.json"
    accounts = json.loads(path.read_text(encoding="utf-8"))
    accounts["accounts"][DEMO]["learning_consent"] = value
    path.write_text(json.dumps(accounts), encoding="utf-8")


def learning_data(ws) -> SimpleNamespace:
    """alice splits and converts development data (bob approves); bob converts the sealed
    test scope (dave approves)."""
    source = real_import(ws)
    dev = approve(ws, split_and_convert(ws, source))
    sealed = conversion.convert(ws, principal="bob", account_id=DEMO, import_id=source,
                                scope="sealed_test")
    sealed_ok = approve(ws, sealed, principal="dave")
    return SimpleNamespace(source=source, dev=dev["dataset_id"],
                           dev_snapshot=dev["snapshot"]["snapshot_id"],
                           sealed=sealed_ok["dataset_id"],
                           sealed_snapshot=sealed_ok["snapshot"]["snapshot_id"])


def second_sealed(ws) -> str:
    _, receipt = import_csv(ws, second_rows())
    source = receipt["dataset_id"]
    conversion.assign_split(ws, principal="alice", account_id=DEMO, import_id=source)
    sealed = conversion.convert(ws, principal="bob", account_id=DEMO, import_id=source,
                                scope="sealed_test")
    return approve(ws, sealed, principal="dave")["dataset_id"]


SCRIPTED_BODY = (
    "Dear there,\nHello,\nHi there,\n\nThank you for your message. Sorry for the trouble: "
    "the current status update follows, I will send the document, and regarding the invoice "
    "payment and the time slot I am checking. Which reference do you use?{closing}")
CLOSINGS = "\n\nKind regards, Best regards, Cheers"


def scripted_responder(inputs, outputs, system):
    """Fake writer whose body improves under the frozen rubric with optimizer edits in the
    writer instructions: one edit covers every rubric behaviour and greeting; a second adds
    the tone-matching closings (style 4/4)."""
    answer = dspy_program.fake_responder(inputs, outputs)
    if "disposition" in outputs:
        return answer
    edits = sum(1 for _, text in optimizer.EDITS if text in system)
    if edits:
        body = SCRIPTED_BODY.format(closing=CLOSINGS if edits >= 2 else "")
        reply = json.loads(answer["reply"])  # the writer's JSON reply contract
        answer = {**answer, "reply": json.dumps({**reply, "body": body})}
    return answer


def scripted_lm():
    return dspy_program.FakeReplyLM(scripted_responder, sees_instructions=True)
