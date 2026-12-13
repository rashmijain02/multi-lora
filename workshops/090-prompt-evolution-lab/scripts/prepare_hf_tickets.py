# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Prepare the Hugging Face support-ticket CSV as a ReplyOps import (helpdesk domain).

Reads ``aa_dataset-tickets-multi-lang-5-2-50-version.csv`` (CC-BY-NC-4.0, downloaded into the
git-ignored ``artifacts/datasets/hf-support-tickets/``), keeps English rows with a non-empty
answer and known queue/type/priority, draws a seeded sample of N tickets and writes into
``artifacts/hf-helpdesk/`` (git-ignored):

* ``tickets.csv``: each ticket as a 2-message thread, the customer email (inbound) and the
  agent answer as the owner's reply 1-4 hours later. Message and thread IDs are deterministic
  (``<ticket-NNNNN-q|a@helpdesk.replyops.test>``), addresses are fictional on reserved
  ``.test`` domains, literal ``\\n`` escapes are unescaped and empty subjects get the neutral
  fallback :data:`FALLBACK_SUBJECT`. Tickets are evenly spaced in sample order
  (``--spacing-hours`` apart), so ReplyOps' time-based split is a split by sample position.
* ``mapping.json``: the field mapping (same contract as ``fixtures/demo-mapping.json``).
* ``labels.json``: ``replyops.helpdesk_labels/1``, keyed by the customer message ID, with
  queue, ticket type, priority and tags as enums only. A tag is kept only if it occurs at
  least ``--min-tag-count`` times in the filtered corpus and is in the frozen allowlist
  ``replyops.helpdesk.TAGS``. Import mappings cannot carry metadata, so this file is given to
  ``replyops convert --labels``.
* ``provenance.json``: source URL, file name, SHA-256, license, filters, seed and N.

The prepared tickets are imported **without a declaration (real input)**: the dataset card
says the tickets are generated, but their origin is unconfirmed. Usage, from
``workshops/090-prompt-evolution-lab``::

    uv run python scripts/prepare_hf_tickets.py --sample 300 --seed 20261205

Nothing here reads the network.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
import sys
from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

LAB = Path(__file__).resolve().parents[1]
if str(LAB) not in sys.path:
    sys.path.insert(0, str(LAB))

from replyops import helpdesk  # noqa: E402

DATASET_DIR = LAB / "artifacts" / "datasets" / "hf-support-tickets"
DEFAULT_FILE = "aa_dataset-tickets-multi-lang-5-2-50-version.csv"
OUT_DIR = LAB / "artifacts" / "hf-helpdesk"
SOURCE_URL = "https://huggingface.co/buckets/s2pidape/customer-support-tickets-bucket"
EXPECTED_SHA256 = "f187c090e59581c2bbf3aa1377c8db4dd647464ecf2ae51bf8966e42e0ed6bc0"
LICENSE = "CC-BY-NC-4.0"
FALLBACK_SUBJECT = "Support request"  # two tokens: never merges families by subject
OWNER = "support@helpdesk.replyops.test"
ID_DOMAIN = "helpdesk.replyops.test"
CUSTOMER_DOMAIN = "customers.replyops.test"
START = "2026-01-05T09:00:00+00:00"
COLUMNS = ["Message-ID", "In-Reply-To", "From", "To", "Cc", "Date", "Subject", "Body"]
MAPPING = {
    "format": "csv",
    "fields": {"message_id": "Message-ID", "in_reply_to": "In-Reply-To", "from": "From",
               "to": "To", "cc": "Cc", "sent_at": "Date", "subject": "Subject",
               "body": "Body"},
    "encoding": "utf-8",
}
TAG_COLUMNS = tuple(f"tag_{n}" for n in range(1, 9))


def unescape(text: str) -> str:
    """Literal ``\\r\\n``/``\\n`` escape sequences become newlines; outer whitespace trimmed."""
    return text.replace("\\r\\n", "\n").replace("\\n", "\n").strip()


def eligible(rows: Iterable[dict[str, str]]) -> tuple[list[dict[str, str]], dict[str, int]]:
    """English rows with a non-empty answer and an allowlisted queue, type and priority."""
    out: list[dict[str, str]] = []
    stats = Counter()
    for row in rows:
        stats["rows_read"] += 1
        if (row.get("language") or "").strip() != "en":
            stats["dropped_language"] += 1
            continue
        if not unescape(row.get("answer") or "") or not unescape(row.get("body") or ""):
            stats["dropped_empty_text"] += 1
            continue
        if (row.get("queue") not in helpdesk.QUEUES or row.get("type") not in
                helpdesk.TICKET_TYPES or row.get("priority") not in helpdesk.PRIORITIES):
            stats["dropped_unknown_label"] += 1
            continue
        out.append(row)
    stats["eligible"] = len(out)
    return out, dict(stats)


def tag_allowlist(rows: list[dict[str, str]], min_count: int) -> list[str]:
    """Allowlisted tag enums that occur at least ``min_count`` times in ``rows``."""
    counts = Counter(helpdesk.tag_enum(row[c]) for row in rows for c in TAG_COLUMNS
                     if (row.get(c) or "").strip())
    return [t for t in helpdesk.TAGS if counts.get(t, 0) >= min_count]


def prepare(rows: Iterable[dict[str, str]], *, sample: int = 300, seed: int = 20261205,
            owner: str = OWNER, min_tag_count: int = helpdesk.MIN_TAG_COUNT,
            start: str = START, spacing_hours: int = 24) -> dict[str, Any]:
    """Pure preparation: returns ``{"csv": bytes, "mapping": dict, "labels": dict,
    "stats": dict, "tags": list}``. Deterministic for the same input and arguments."""
    if sample < 1 or spacing_hours < 5:
        raise ValueError("sample must be >= 1 and spacing_hours >= 5 (replies come 1-4h later).")
    pool, stats = eligible(rows)
    tags = tag_allowlist(pool, min_tag_count)
    picked = random.Random(seed).sample(pool, min(sample, len(pool)))
    begin = datetime.fromisoformat(start)
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    labels: dict[str, dict[str, Any]] = {}
    for n, row in enumerate(picked, start=1):
        rng = random.Random(f"{seed}:{n}")
        question = f"<ticket-{n:05d}-q@{ID_DOMAIN}>"
        answer = f"<ticket-{n:05d}-a@{ID_DOMAIN}>"
        customer = f"customer-{n:05d}@{CUSTOMER_DOMAIN}"
        asked = begin + timedelta(hours=spacing_hours * (n - 1))
        replied = asked + timedelta(minutes=rng.randint(60, 240))
        subject = " ".join(unescape(row.get("subject") or "").split()) or FALLBACK_SUBJECT
        writer.writerow({"Message-ID": question, "In-Reply-To": "", "From": customer,
                         "To": owner, "Cc": "", "Date": asked.isoformat(), "Subject": subject,
                         "Body": unescape(row["body"])})
        writer.writerow({"Message-ID": answer, "In-Reply-To": question, "From": owner,
                         "To": customer, "Cc": "", "Date": replied.isoformat(),
                         "Subject": "Re: " + subject, "Body": unescape(row["answer"])})
        row_tags = [helpdesk.tag_enum(row[c]) for c in TAG_COLUMNS if (row.get(c) or "").strip()]
        labels[question] = {"queue": helpdesk.QUEUES[row["queue"]],
                            "ticket_type": helpdesk.TICKET_TYPES[row["type"]],
                            "priority": helpdesk.PRIORITIES[row["priority"]],
                            "tags": [t for t in tags if t in set(row_tags)][:helpdesk.MAX_TAGS]}
    mapping = dict(MAPPING)
    if 2 * len(picked) > 5_000:
        mapping["max_records"] = 2 * len(picked)
    stats = {**stats, "sampled": len(picked), "empty_subject_filled": sum(
        1 for row in picked if not unescape(row.get("subject") or ""))}
    return {"csv": out.getvalue().encode("utf-8"), "mapping": mapping,
            "labels": {"schema": helpdesk.LABELS_SCHEMA, "labels": labels}, "stats": stats,
            "tags": tags}


def _json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def provenance(*, file_name: str, file_sha256: str, prepared: dict[str, Any], sample: int,
               seed: int, min_tag_count: int, spacing_hours: int,
               outputs: dict[str, bytes]) -> dict[str, Any]:
    return {
        "schema": "replyops.dataset_provenance/1",
        "source_url": SOURCE_URL, "file": file_name, "sha256": file_sha256,
        "sha256_expected": EXPECTED_SHA256, "sha256_matches": file_sha256 == EXPECTED_SHA256,
        "license": LICENSE,
        "license_note": "Non-commercial use only (CC BY-NC 4.0); keep attribution. The prepared "
                        "files are git-ignored and must not be committed or published.",
        "origin": "The dataset card says the tickets are generated and contain no PII; the "
                  "origin is unconfirmed, so ReplyOps imports them as real input (default).",
        "filters": {"language": "en", "non_empty_body_and_answer": True,
                    "allowlisted_queue_type_priority": True},
        "seed": seed, "sample_requested": sample, "sample_size": prepared["stats"]["sampled"],
        "stats": prepared["stats"], "min_tag_count": min_tag_count,
        "tag_allowlist": prepared["tags"],
        "transform": {"thread": "customer inbound, then the answer as the owner's reply "
                                "1-4 hours later",
                      "escapes": "literal \\n unescaped",
                      "empty_subject": FALLBACK_SUBJECT,
                      "addresses": "fictional, reserved .test domains",
                      "dates": f"evenly spaced, {spacing_hours}h apart in sample order "
                               "(the time split is a split by sample position)"},
        "outputs": {name: hashlib.sha256(data).hexdigest() for name, data in outputs.items()},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--input", type=Path, default=DATASET_DIR / DEFAULT_FILE)
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--sample", type=int, default=300)
    parser.add_argument("--seed", type=int, default=20261205)
    parser.add_argument("--owner-address", default=OWNER,
                        help="The ReplyOps account's owned address (the agent side)")
    parser.add_argument("--min-tag-count", type=int, default=helpdesk.MIN_TAG_COUNT)
    parser.add_argument("--spacing-hours", type=int, default=24)
    args = parser.parse_args(argv)
    data = args.input.read_bytes()
    file_sha256 = hashlib.sha256(data).hexdigest()
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    prepared = prepare(rows, sample=args.sample, seed=args.seed, owner=args.owner_address,
                       min_tag_count=args.min_tag_count, spacing_hours=args.spacing_hours)
    outputs = {"tickets.csv": prepared["csv"], "mapping.json": _json(prepared["mapping"]),
               "labels.json": _json(prepared["labels"])}
    record = provenance(file_name=args.input.name, file_sha256=file_sha256, prepared=prepared,
                        sample=args.sample, seed=args.seed, min_tag_count=args.min_tag_count,
                        spacing_hours=args.spacing_hours, outputs=outputs)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for name, blob in {**outputs, "provenance.json": _json(record)}.items():
        (args.out_dir / name).write_bytes(blob)
    print(json.dumps({"ok": True, "out_dir": args.out_dir.name, "sampled":
                      prepared["stats"]["sampled"], "sha256_matches": record["sha256_matches"],
                      "tags": len(prepared["tags"])}, indent=2))
    if not record["sha256_matches"]:
        print("warning: the input's SHA-256 differs from the pinned dataset file",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
