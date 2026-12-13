# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Shared Phase 3 fixtures: a fictional "real" export with several source families.

The content is original and fictional, but it is imported without a declaration, so ReplyOps
treats it as real. Planted identifiers (names, phone numbers, a rare phrase) let the gates prove
that nothing from the source survives conversion.
"""

from __future__ import annotations

from conftest import DEMO, OWNER, import_csv

PLANTED_NAME = "Quinlan Okonkwo-Brightwater"
PLANTED_PHONE = "+44 7911 123456"
PLANTED_PHRASE = ("the heliotrope ledger reconciliation for the marmalade warehouse in "
                  "northern zephyrton must finish before the equinox audit")

THREADS = [
    # (sender, subject, inbound body, outbound reply body, day)
    ("rowan.pike@harbor-supplies.test", "Delivery window for order 88231",
     "Hi,\n\nCould you confirm the delivery window for order 88231? Our dock in Zephyrton is "
     "only staffed until 4pm.\n\nThanks,\nRowan Pike", "Checking with the warehouse now.", 1),
    ("mira.solberg@client.replyops.test", "Invoice 4471 payment",
     f"Hello,\n\nHas invoice 4471 been paid? Please call me on {PLANTED_PHONE}.\n\n"
     f"Kind regards,\n{PLANTED_NAME}", "I will check with accounts.", 4),
    ("tamsin.hale@client.replyops.test", "Meeting next week",
     "Hey, are you available for a call next week to review the Larkspur rollout? Cheers, "
     "Tamsin", "Tuesday works for me.", 7),
    ("odile.marsh@client.replyops.test", "Contract copy",
     f"Dear team,\n\nPlease send me a copy of the signed contract. Note that {PLANTED_PHRASE}."
     "\n\nSincerely,\nOdile Marsh", "Sending it shortly.", 10),
    ("bram.fenwick@client.replyops.test", "Damaged parcel",
     "The parcel arrived damaged and the frame is broken. This is unacceptable.\n\nBram Fenwick",
     "Sorry to hear that, looking into it.", 13),
    ("ines.calloway@client.replyops.test", "Question",
     "What are your opening hours on public holidays?\n\nInes", "We close at noon.", 16),
]


def conversion_rows() -> list[dict[str, str]]:
    rows = []
    for n, (sender, subject, body, reply, day) in enumerate(THREADS, start=1):
        root = f"<src{n}@mailbox.replyops.test>"
        rows.append({"Message-ID": root, "From": sender, "To": OWNER,
                     "Date": f"2026-10-{day:02d}T09:00:00+00:00", "Subject": subject,
                     "Body": body})
        rows.append({"Message-ID": f"<src{n}r@mailbox.replyops.test>", "In-Reply-To": root,
                     "From": OWNER, "To": sender, "Date": f"2026-10-{day:02d}T11:00:00+00:00",
                     "Subject": "Re: " + subject, "Body": reply})
    # A later message after the reply: converted cases get a follow-up after the hidden answer.
    rows.append({"Message-ID": "<src1f@mailbox.replyops.test>",
                 "In-Reply-To": "<src1r@mailbox.replyops.test>", "From": THREADS[0][0],
                 "To": OWNER, "Date": "2026-10-01T15:00:00+00:00",
                 "Subject": "Re: " + THREADS[0][1], "Body": "Thanks, noted."})
    return rows


def real_import(ws, rows=None):
    _, receipt = import_csv(ws, rows if rows is not None else conversion_rows())
    assert receipt["input_class"] == "real" and receipt["stage"] == "quarantined"
    return receipt["dataset_id"]


def split_and_convert(ws, dataset_id, *, scope="development", principal="alice", **kwargs):
    from replyops import conversion

    if conversion.split_row(ws, dataset_id) is None:
        conversion.assign_split(ws, principal=principal, account_id=DEMO, import_id=dataset_id)
    return conversion.convert(ws, principal=principal, account_id=DEMO, import_id=dataset_id,
                              scope=scope, **kwargs)


def approve(ws, receipt, *, principal="bob", accept_incomplete=True):
    from replyops import conversion

    return conversion.approve_conversion(
        ws, principal=principal, account_id=DEMO, conversion_id=receipt["conversion_id"],
        confirm_digest=receipt["records_digest"], accept_incomplete=accept_incomplete)
