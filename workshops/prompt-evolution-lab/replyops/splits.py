# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Source-family split manifests, assigned before any abstraction or generation.

PROPOSAL.md section 4 and SYNTHETIC_DATA.md section 3 step 2:

* **Families.** Threads of one real import are grouped into source families: a thread is one
  family, and threads that share a normalized 12-token span (near-duplicates, re-sent
  templates, quoted copies) are merged. Spans that occur in more than a fifth of all threads
  (with at least 10 threads) are treated as boilerplate such as a shared footer and do not
  merge families on their own. Every derivative inherits its family's split.
* **Time split.** Families are ordered by their first message and assigned to ``train``,
  ``validation`` and sealed ``test`` in that order (default 60/20/20). A family whose messages
  continue past the start of a later partition is ``quarantined`` (spans a boundary) and is
  never converted.
* **Opaque handles.** A family is named ``fam-<hmac>``: an HMAC-SHA256 over its thread IDs
  with a per-import key derived from a private per-account secret (see
  :func:`replyops.conversion.family_key`), so the same import in the same registry always
  gets the same handles, and therefore the same generator seeds and the same candidates.
  The key and the family -> thread mapping (private lineage)
  stay in the private store; the manifest holds only handles, splits and counts, and its
  digest is recorded in the registry.
* **Frozen recipe.** The manifest records the generator recipe digest current at split time.
  Both the development and the sealed-test conversion must use exactly that recipe, so the
  recipe that prepares sealed test data is frozen before any test source is read.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime
from typing import Any

from .leakage import SPAN_TOKENS, tokens
from .records import EmailMessage, canonical_json, digest_json

SPLITS = ("train", "validation", "test")
LEARNING_SPLITS = ("train", "validation")
DEFAULT_FRACTIONS = (0.6, 0.2, 0.2)
MANIFEST_SCHEMA = "replyops.split_manifest/1"
BOILERPLATE_SHARE = 0.2
BOILERPLATE_MIN_THREADS = 10


def parse_fractions(value: str | None) -> tuple[float, float, float]:
    if value is None:
        return DEFAULT_FRACTIONS
    try:
        parts = tuple(float(p) for p in value.split(","))
    except ValueError:
        raise ValueError("fractions must be three numbers: train,validation,test.") from None
    if len(parts) != 3 or any(p < 0 for p in parts) or abs(sum(parts) - 1.0) > 1e-6:
        raise ValueError("fractions must be three non-negative numbers that sum to 1.")
    return parts  # type: ignore[return-value]


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


def group_families(records: list[EmailMessage]) -> list[list[str]]:
    """Connected thread groups (sorted thread IDs per family)."""
    threads: dict[str, list[EmailMessage]] = {}
    for record in records:
        threads.setdefault(record.thread_id, []).append(record)
    parent = {t: t for t in threads}

    def find(t: str) -> str:
        while parent[t] != t:
            parent[t] = parent[parent[t]]
            t = parent[t]
        return t

    span_threads: dict[tuple[str, ...], set[str]] = {}
    for thread_id, messages in threads.items():
        for message in messages:
            seq = tokens(message.body_text)
            for i in range(len(seq) - SPAN_TOKENS + 1):
                span_threads.setdefault(tuple(seq[i:i + SPAN_TOKENS]), set()).add(thread_id)
    limit = (max(2, int(len(threads) * BOILERPLATE_SHARE))
             if len(threads) >= BOILERPLATE_MIN_THREADS else len(threads))
    for members in span_threads.values():
        if 1 < len(members) <= limit:
            first, *rest = sorted(members)
            for other in rest:
                parent[find(other)] = find(first)
    groups: dict[str, list[str]] = {}
    for thread_id in threads:
        groups.setdefault(find(thread_id), []).append(thread_id)
    return [sorted(g) for g in groups.values()]


def family_handle(key: bytes, thread_ids: list[str]) -> str:
    mac = hmac.new(key, canonical_json(sorted(thread_ids)).encode("utf-8"), hashlib.sha256)
    return "fam-" + mac.hexdigest()[:16]


def _counts(n: int, fractions: tuple[float, float, float]) -> tuple[int, int, int]:
    if n < 3:
        return n, 0, 0  # too few families for any holdout: everything is train
    test = max(1, round(n * fractions[2])) if fractions[2] > 0 else 0
    validation = max(1, round(n * fractions[1])) if fractions[1] > 0 else 0
    train = n - test - validation
    if train < 1:
        raise ValueError("fractions leave no training family.")
    return train, validation, test


def assign_splits(records: list[EmailMessage], fractions: tuple[float, float, float],
                  recipe_digest: str, import_id: str,
                  key: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(manifest, private_lineage)``. The manifest holds no source content.
    Deterministic: the same records, fractions and key give the same manifest."""
    by_thread: dict[str, list[EmailMessage]] = {}
    for record in records:
        by_thread.setdefault(record.thread_id, []).append(record)
    families = []
    for thread_ids in group_families(records):
        members = [m for t in thread_ids for m in by_thread[t]]
        times = sorted(_instant(m.sent_at) for m in members)
        families.append({"family": family_handle(key, thread_ids), "threads": thread_ids,
                         "first": times[0], "last": times[-1], "messages": len(members)})
    families.sort(key=lambda f: (f["first"], f["family"]))
    sizes = _counts(len(families), fractions)
    splits: list[str] = []
    for name, size in zip(SPLITS, sizes, strict=True):
        splits.extend([name] * size)
    for family, split in zip(families, splits, strict=True):
        family["split"] = split
    # A family that is still active when a later partition begins spans the boundary.
    for i, family in enumerate(families):
        later = [f["first"] for f in families[i + 1:] if SPLITS.index(f["split"]) > SPLITS.index(
            family["split"])]
        if later and family["last"] >= min(later):
            family["split"] = "quarantined"
    counts = {name: sum(1 for f in families if f["split"] == name)
              for name in (*SPLITS, "quarantined")}
    manifest = {
        "schema": MANIFEST_SCHEMA, "import_id": import_id, "recipe_digest": recipe_digest,
        "fractions": list(fractions), "family_count": len(families), "counts": counts,
        "families": [{"family": f["family"], "split": f["split"], "order": i,
                      "threads": len(f["threads"]), "messages": f["messages"]}
                     for i, f in enumerate(families)],
    }
    lineage = {"schema": "replyops.lineage/1", "import_id": import_id, "key": key.hex(),
               "families": {f["family"]: f["threads"] for f in families}}
    return manifest, lineage


def manifest_digest(manifest: dict[str, Any]) -> str:
    return digest_json(manifest)


def family_splits(manifest: dict[str, Any]) -> dict[str, str]:
    return {f["family"]: f["split"] for f in manifest["families"]}
