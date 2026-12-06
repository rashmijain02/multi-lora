# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Source-family split manifests, assigned before any abstraction or generation.

PROPOSAL.md section 4 and SYNTHETIC_DATA.md section 3 step 2:

* **Families.** Threads of one real import are grouped into source families: a thread is one
  family, and threads that share a normalized 12-token span (near-duplicates, re-sent
  templates, quoted copies) are merged. Spans that occur in more than a fifth of all threads
  (with at least 10 threads) are treated as boilerplate such as a shared footer and do not
  merge families on their own, but only while such frequent spans cover at most 30% of the
  tokens of every message containing them. Threads with identical or near-identical bodies
  (at least 12 tokens, word 5-shingle Jaccard >= 0.8) and threads with the same subject of at
  least three words (after stripping ``Re:``/``Fwd:`` prefixes) are always merged, however
  often they occur. Every derivative inherits its family's split.
* **Time split.** Families are ordered by their first message and assigned to ``train``,
  ``validation`` and sealed ``test`` in that order (default 60/20/20). A family whose messages
  continue past the start of a later partition is ``quarantined`` (spans a boundary) and is
  never converted.
* **Lineage across imports.** ``prior`` (from the account-level lineage index, see
  :func:`replyops.conversion.assign_split`) gives the splits a thread already received in
  another import of the same account. Such a family inherits that split; it is quarantined
  when the inherited splits disagree, when it was quarantined before, or when the inherited
  split breaks time order. New families are then placed between the inherited ones (never in
  an earlier partition than an older inherited family, never in a later one than a newer
  one), or quarantined when no partition fits.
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
import math
import re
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
# A frequent span is exempt (boilerplate) only while frequent spans cover at most this share
# of the tokens of every message that contains it.
BOILERPLATE_MAX_COVERAGE = 0.3
NEAR_DUPLICATE_SHINGLE = 5
NEAR_DUPLICATE_JACCARD = 0.8
SUBJECT_MIN_TOKENS = 3
_SUBJECT_PREFIX = re.compile(r"^\s*(?:(?:re|fwd?|aw|wg|sv|tr)\s*(?:\[\d+\])?\s*:\s*)+",
                             re.IGNORECASE)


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


def normalized_subject(subject: str) -> str:
    """Subject without ``Re:``/``Fwd:``-style prefixes, as normalized tokens."""
    return " ".join(tokens(_SUBJECT_PREFIX.sub("", subject)))


def _near_duplicate_pairs(bodies: list[tuple[str, list[str]]]) -> list[tuple[str, str]]:
    """Thread pairs whose bodies are identical or have a word 5-shingle Jaccard of at least
    ``NEAR_DUPLICATE_JACCARD``. Exact for that threshold (prefix filtering: two sets with
    Jaccard >= t share an element of their rarest ``|s| - ceil(t|s|) + 1`` shingles)."""
    sets: list[tuple[str, set[tuple[str, ...]]]] = []
    for thread_id, seq in bodies:
        shingles = {tuple(seq[i:i + NEAR_DUPLICATE_SHINGLE])
                    for i in range(len(seq) - NEAR_DUPLICATE_SHINGLE + 1)}
        if shingles:
            sets.append((thread_id, shingles))
    frequency: dict[tuple[str, ...], int] = {}
    for _, shingles in sets:
        for shingle in shingles:
            frequency[shingle] = frequency.get(shingle, 0) + 1
    index: dict[tuple[str, ...], list[int]] = {}
    pairs: set[tuple[str, str]] = set()
    for n, (thread_id, shingles) in enumerate(sets):
        ordered = sorted(shingles, key=lambda g: (frequency[g], g))
        prefix = ordered[:len(ordered) - math.ceil(NEAR_DUPLICATE_JACCARD * len(ordered)) + 1]
        candidates = {m for g in prefix for m in index.get(g, ())}
        for m in candidates:
            other_thread, other = sets[m]
            if other_thread != thread_id and len(shingles & other) / len(
                    shingles | other) >= NEAR_DUPLICATE_JACCARD:
                pairs.add((min(thread_id, other_thread), max(thread_id, other_thread)))
        for g in prefix:
            index.setdefault(g, []).append(n)
    return sorted(pairs)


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

    def union(members: Any) -> None:
        first, *rest = sorted(members)
        for other in rest:
            parent[find(other)] = find(first)

    span_threads: dict[tuple[str, ...], set[str]] = {}
    message_spans: list[tuple[list[str], list[tuple[str, ...]]]] = []
    bodies: list[tuple[str, list[str]]] = []
    for thread_id, messages in threads.items():
        for message in messages:
            seq = tokens(message.body_text)
            spans = [tuple(seq[i:i + SPAN_TOKENS]) for i in range(len(seq) - SPAN_TOKENS + 1)]
            for span in spans:
                span_threads.setdefault(span, set()).add(thread_id)
            message_spans.append((seq, spans))
            if len(seq) >= SPAN_TOKENS:
                bodies.append((thread_id, seq))
    limit = (max(2, int(len(threads) * BOILERPLATE_SHARE))
             if len(threads) >= BOILERPLATE_MIN_THREADS else len(threads))
    frequent = {span for span, members in span_threads.items() if len(members) > limit}
    # A frequent span stays exempt only if it is a small part of every message containing it;
    # a message that is mostly "boilerplate" (a re-sent template) merges through it.
    not_exempt: set[tuple[str, ...]] = set()
    for seq, spans in message_spans:
        covered: set[int] = set()
        mine = set()
        for i, span in enumerate(spans):
            if span in frequent:
                covered.update(range(i, i + SPAN_TOKENS))
                mine.add(span)
        if mine and len(covered) > BOILERPLATE_MAX_COVERAGE * len(seq):
            not_exempt |= mine
    for span, members in span_threads.items():
        if len(members) > 1 and (len(members) <= limit or span in not_exempt):
            union(members)
    for pair in _near_duplicate_pairs(bodies):
        union(pair)
    subject_threads: dict[str, set[str]] = {}
    for thread_id, messages in threads.items():
        for message in messages:
            subject = normalized_subject(message.subject)
            if len(subject.split()) >= SUBJECT_MIN_TOKENS:
                subject_threads.setdefault(subject, set()).add(thread_id)
    for members in subject_threads.values():
        if len(members) > 1:
            union(members)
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


def _place_inherited(families: list[dict[str, Any]]) -> int:
    """Fit new families between inherited ones; quarantine what cannot keep time order.
    Returns the number of conflicts (families quarantined because of inheritance)."""
    def rank(f: dict[str, Any]) -> int | None:
        return SPLITS.index(f["split"]) if f["split"] in SPLITS else None

    conflicts = 0
    inherited = [f for f in families if f["inherited"] and rank(f) is not None]
    # Inherited families out of time order with each other (possible when they come from
    # different imports) are quarantined: a later family may not sit in an earlier partition.
    bad: set[int] = set()
    for a in inherited:
        for b in inherited:
            if a["first"] < b["first"] and rank(a) > rank(b):
                bad |= {id(a), id(b)}
    for f in inherited:
        if id(f) in bad:
            f["split"] = "quarantined"
            conflicts += 1
    anchors = [f for f in inherited if id(f) not in bad]
    for f in families:
        if f["inherited"]:
            continue
        floor = max((rank(a) for a in anchors if a["first"] <= f["first"]), default=0)
        ceiling = min((rank(a) for a in anchors if a["first"] >= f["first"]),
                      default=len(SPLITS) - 1)
        if floor > ceiling:
            f["split"] = "quarantined"
            conflicts += 1
        else:
            f["split"] = SPLITS[min(max(rank(f), floor), ceiling)]
    return conflicts


def assign_splits(records: list[EmailMessage], fractions: tuple[float, float, float],
                  recipe_digest: str, import_id: str, key: bytes,
                  prior: dict[str, set[str]] | None = None
                  ) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(manifest, private_lineage)``. The manifest holds no source content.
    Deterministic: the same records, fractions, key and ``prior`` give the same manifest.

    ``prior`` maps a thread ID to the splits its threads/messages already received in other
    imports of the account (empty or ``None`` for a first import)."""
    prior = prior or {}
    by_thread: dict[str, list[EmailMessage]] = {}
    for record in records:
        by_thread.setdefault(record.thread_id, []).append(record)
    families = []
    for thread_ids in group_families(records):
        members = [m for t in thread_ids for m in by_thread[t]]
        times = sorted(_instant(m.sent_at) for m in members)
        families.append({"family": family_handle(key, thread_ids), "threads": thread_ids,
                         "first": times[0], "last": times[-1], "messages": len(members),
                         "inherited": set().union(*(prior.get(t, set()) for t in thread_ids))})
    families.sort(key=lambda f: (f["first"], f["family"]))
    fresh = [f for f in families if not f["inherited"]]
    sizes = _counts(len(fresh), fractions) if fresh else (0, 0, 0)
    splits: list[str] = []
    for name, size in zip(SPLITS, sizes, strict=True):
        splits.extend([name] * size)
    for family, split in zip(fresh, splits, strict=True):
        family["split"] = split
    inherited_count = conflicts = 0
    for family in families:
        if family["inherited"]:
            inherited_count += 1
            only = sorted(family["inherited"])
            family["split"] = only[0] if len(only) == 1 else "quarantined"
            conflicts += len(only) > 1
    if inherited_count:
        conflicts += _place_inherited(families)
    # A family that is still active when a later partition begins spans the boundary.
    assigned = [f["split"] for f in families]
    for i, family in enumerate(families):
        if assigned[i] not in SPLITS:
            continue
        later = [f["first"] for f, split in zip(families[i + 1:], assigned[i + 1:], strict=True)
                 if split in SPLITS and SPLITS.index(split) > SPLITS.index(assigned[i])]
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
    if inherited_count:
        manifest["lineage"] = {"inherited": inherited_count, "conflicts": conflicts}
    lineage = {"schema": "replyops.lineage/1", "import_id": import_id, "key": key.hex(),
               "families": {f["family"]: f["threads"] for f in families}}
    return manifest, lineage


def manifest_digest(manifest: dict[str, Any]) -> str:
    return digest_json(manifest)


def family_splits(manifest: dict[str, Any]) -> dict[str, str]:
    return {f["family"]: f["split"] for f in manifest["families"]}
