# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Phase 3 conversion: quarantined real input -> approved synthetic dataset.

The mandatory pipeline of SYNTHETIC_DATA.md section 3, run by an authorized operator inside the
private conversion boundary:

1. ``assign_split``: source families and a time-ordered train/validation/sealed-test split,
   assigned before anything is abstracted or generated (:mod:`replyops.splits`). Immutable.
2. ``convert``: for one scope (``development`` = train + validation families, or
   ``sealed_test`` = test families only, in a separate run by a different operator), read only
   that scope's source records, abstract each family into an allowlisted scenario spec
   (:mod:`replyops.synthesis`), generate a fictional case with the template + Faker generator
   (no LM), and run every gate on every attempt:

   * ``structure``: chronology, linkage, recipient scope, rubric obligations, prohibited claims;
   * ``identifiers``: reserved domains and the identifier/secret detectors, plus Presidio
     high-risk entities (Presidio is required; there is no regex-only fallback);
   * ``protected_strings``, ``copying``, ``distinctiveness``: :mod:`replyops.leakage` against
     the in-scope source records;
   * ``splits``: the case inherits its family's split, the split is in scope, and no fictional
     world (names, addresses, domain) is shared with another family.

   Attempts are capped (two per scenario, ``ceil(N / 0.8)`` in total, recorded in the budget
   ledger). Accepted cases become a *candidate* dataset (``class_source = 'converted'``,
   ``pending_approval``); nothing is approved automatically.
3. ``approve_conversion``: a different authorized operator confirms the candidate's records
   digest. Every file digest, the split manifest, the frozen recipe and every gate are checked
   again before an immutable snapshot (messages, case metadata, hidden reference replies) is
   written. A reduced (incomplete) dataset needs an explicit ``accept_incomplete``.

The helpdesk domain (:mod:`replyops.helpdesk`, ``split --domain helpdesk``) replaces steps
2's abstraction and generator only: an enum-only spec from the ticket labels, and a fictional
case written by an injected generator LM from that spec alone; malformed LM output fails the
attempt (``LM_OUTPUT_INVALID``). Every gate, the budget and the approval are the same.

No gate can be skipped: there is no flag for it. Reports and receipts carry handles, codes and
counts only, never source or generated text. Quarantined real corrections are converted the
same way (:func:`convert_correction`) into pending synthetic feedback.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import helpdesk, leakage, pii, splits, synthesis
from .errors import ReplyOpsError
from .paths import private_mkdir, restrict_file
from .records import (
    EmailMessage,
    canonical_json,
    digest_json,
    dump_records,
    fold_text,
    normalize_text,
    records_digest,
    sha256_bytes,
)
from .registry import Workspace, atomic_write, now
from .validation import record_findings

SCOPES = {"development": ("train", "validation"), "sealed_test": ("test",)}
MAX_ATTEMPTS_PER_SCENARIO = 2
ACCEPTANCE_ASSUMPTION = 0.8
GATES = ("structure", "identifiers", "protected_strings", "copying", "distinctiveness",
         "splits")
GATE_OF = {"EXACT_DUPLICATE": "copying", "SOURCE_SPAN_COPIED": "copying",
           "SOURCE_SHINGLE_OVERLAP": "copying", "PROTECTED_STRING_SURVIVED": "protected_strings",
           "RARE_SOURCE_TOKEN": "distinctiveness"}
REPORT_SCHEMA = "replyops.conversion_report/1"
NOTE = ("Gates are heuristic (regular expressions, Presidio, n-gram overlap); a pass is not "
        "proof of anonymity. Results on converted data are synthetic-only evidence.")
Generator = Callable[..., synthesis.GeneratedCase]
# Conversion domains. The split freezes one domain's recipe digest (for helpdesk including the
# generator LM name, which the manifest also records as ``generator_lm``); convert and approval
# derive the domain from that digest (an unknown digest is RECIPE_CHANGED).
DOMAINS = ("email", "helpdesk")


def recipe_digest_for(domain: str, generator_lm: str | None = None) -> str:
    if domain == "email":
        return synthesis.recipe_digest()
    if domain == "helpdesk":
        return helpdesk.recipe_digest(generator_lm)
    raise ReplyOpsError("INVALID_DOMAIN", f"domain must be one of {list(DOMAINS)}.")


def domain_for_digest(digest: str, manifest: dict[str, Any] | None = None) -> str | None:
    """``email``, ``helpdesk``, ``helpdesk-unfrozen`` (a helpdesk split made before the
    generator LM was frozen with the split) or ``None`` (unknown: RECIPE_CHANGED)."""
    if digest == synthesis.recipe_digest():
        return "email"
    frozen = (manifest or {}).get("generator_lm")
    if isinstance(frozen, str) and digest == helpdesk.recipe_digest(frozen):
        return "helpdesk"
    if digest == helpdesk.recipe_digest(None):
        return "helpdesk-unfrozen"
    return None


UNFROZEN_MESSAGE = ("This helpdesk split predates the frozen generator LM, so it cannot be "
                    "converted or approved. Purge the import, import it again and split it "
                    "with --domain helpdesk --generator-lm <name>.")


def _vocabulary(domain: str) -> frozenset[str]:
    return helpdesk.vocabulary() if domain == "helpdesk" else synthesis.template_vocabulary()


def attempt_budget(planned_cases: int) -> int:
    """SYNTHETIC_DATA.md section 6: ``ceil(N / 0.8)`` attempts for N accepted cases."""
    return math.ceil(planned_cases / ACCEPTANCE_ASSUMPTION)


def _deny(ws: Workspace, principal: str, account_id: str, action: str, subject: str | None,
          code: str, message: str, details: dict[str, Any] | None = None) -> ReplyOpsError:
    ws.audit(principal, account_id, action, subject, "denied", code)
    return ReplyOpsError(code, message, details)


# ---- split manifests ---------------------------------------------------------------------
def split_row(ws: Workspace, import_id: str) -> dict[str, Any] | None:
    row = ws.conn.execute("SELECT * FROM split_manifests WHERE import_id = ?",
                          (import_id,)).fetchone()
    return dict(row) if row else None


def split_view(row: dict[str, Any]) -> dict[str, Any]:
    manifest = json.loads(row["manifest"])
    extra = {"generator_lm": manifest["generator_lm"]} if "generator_lm" in manifest else {}
    return {**extra, "dataset_id": row["import_id"], "manifest_digest": row["manifest_digest"],
            "recipe_digest": row["recipe_digest"], "created_by": row["created_by"],
            "created_at": row["created_at"], "family_count": manifest["family_count"],
            "counts": manifest["counts"], "fractions": manifest["fractions"],
            "families": manifest["families"]}


def require_conversion_unlocked(ws: Workspace, principal: str, account_id: str, action: str,
                                subject: str | None) -> None:
    """Real-input conversion lock (owner decision 2026-12-05): until per-operator credentials
    exist, only accounts marked ``fictional_demo`` (fixture data) may convert real/default
    input. The flag lives in the pinned authorization config, so flipping it needs a re-pin."""
    if not ws.accounts.get(account_id).fictional_demo:
        raise _deny(ws, principal, account_id, action, subject, "REAL_CONVERSION_LOCKED",
                    "Converting real input is locked until per-operator credentials exist; "
                    "only accounts marked fictional_demo (repository fixtures) may convert.")


def _real_source(ws: Workspace, principal: str, account_id: str, action: str,
                 import_id: str) -> dict[str, Any]:
    require_conversion_unlocked(ws, principal, account_id, action, import_id)
    try:
        item = ws.get_import(import_id, account_id)
    except ReplyOpsError as exc:
        raise _deny(ws, principal, account_id, action, import_id, exc.code, str(exc)) from None
    # A withdrawn converted dataset is re-classified real, but it is not a source import: its
    # private records are gone and it already derives from another import.
    if (item["input_class"] != "real" or item["stage"] != "quarantined"
            or item["class_source"] == "converted"):
        raise _deny(ws, principal, account_id, action, import_id, "NOT_REAL_QUARANTINED",
                    "Only a quarantined real import is split and converted.")
    return item


def stored_account_secret(ws: Workspace, account_id: str) -> bytes:
    """A random 32-byte secret per account, created once in the private store (owner-only)."""
    path = ws.private_import_file(account_id, "keys", "family.key")
    if not path.is_file():
        # Published with an atomic link (like Workspace.handle_key): concurrent first users
        # cannot replace each other's secret; the loser reads the winner's.
        private_mkdir(path.parent, ws.home)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-key-")
        try:
            restrict_file(Path(tmp))  # 0600, or 0660 in a group-shared home
            with os.fdopen(fd, "wb") as handle:
                handle.write(secrets.token_bytes(32))
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
        finally:
            Path(tmp).unlink(missing_ok=True)
    data = path.read_bytes()
    if len(data) != 32:
        raise ReplyOpsError("FAMILY_KEY_INVALID", "The private family key is damaged.")
    return data


# Test seam (like ``identity.use_principal_provider``): tests pin a fixed secret so that runs
# are reproducible across fresh runtime homes.
account_secret = stored_account_secret


def family_key(ws: Workspace, account_id: str, records_digest: str) -> bytes:
    """Per-import HMAC key: deterministic for the same records in the same registry, and
    unlinkable without the private account secret."""
    return hmac.new(account_secret(ws, account_id),
                    f"replyops.family-key/1:{records_digest}".encode(), hashlib.sha256).digest()


def case_seed_key(ws: Workspace, account_id: str, generation: int = 0) -> bytes:
    """Private per-account key mixed into every generator seed: a family handle (visible in
    reports) is not enough to regenerate a candidate, so rejected attempts cannot be
    regenerated outside the registry. Deterministic per registry (and per pinned secret).
    ``generation`` counts withdrawn earlier conversions of the same source and scope, so a
    re-conversion does not regenerate the withdrawn (now real-history) records."""
    label = b"replyops.case-seed/1" + (f":{generation}".encode() if generation else b"")
    return hmac.new(account_secret(ws, account_id), label, hashlib.sha256).digest()


# ---- account-level lineage index -----------------------------------------------------------
def _lineage_secret(ws: Workspace, account_id: str) -> bytes:
    return hmac.new(account_secret(ws, account_id), b"replyops.lineage-key/1",
                    hashlib.sha256).digest()


def _normalized_id(value: str) -> str:
    return fold_text(value).strip("<> ")


def lineage_keys(ws: Workspace, account_id: str,
                 records: Iterable[EmailMessage]) -> dict[str, set[str]]:
    """``{thread_id: keys}``: keyed HMACs of the thread's normalized thread ID, every
    normalized Message-ID in it and every record's overlap digest. Thread and Message-IDs share
    one namespace, so a thread named by its root Message-ID in one export matches the same
    message in another; the overlap digest matches a re-identified copy of a record."""
    key = _lineage_secret(ws, account_id)

    def mac(kind: str, value: str) -> str:
        return hmac.new(key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()

    out: dict[str, set[str]] = {}
    for record in records:
        keys = out.setdefault(record.thread_id, set())
        keys.add(mac("id", _normalized_id(record.thread_id)))
        keys.add(mac("id", _normalized_id(record.message_id)))
        keys.add(mac("record", record.overlap_digest()))
    return out


def _chunks(values: Iterable[str], size: int = 500) -> Iterable[list[str]]:
    unique = sorted(set(values))
    for start in range(0, len(unique), size):
        yield unique[start:start + size]


def _marks(chunk: list[str]) -> str:
    return ", ".join("?" * len(chunk))


def _index_lineage(ws: Workspace, account_id: str, import_id: str, manifest: dict[str, Any],
                   families: dict[str, list[str]], thread_keys: dict[str, set[str]]) -> None:
    """Record every key of every family with its split (no commit)."""
    split_of = splits.family_splits(manifest)
    ws.conn.executemany(
        "INSERT OR IGNORE INTO split_lineage (account_id, lineage_key, import_id, family, split)"
        " VALUES (?, ?, ?, ?, ?)",
        [(account_id, k, import_id, family, split_of[family])
         for family, threads in families.items() for t in threads
         for k in thread_keys.get(t, ())])
    ws.conn.execute("INSERT OR IGNORE INTO lineage_indexed_imports (import_id) VALUES (?)",
                    (import_id,))


def ensure_lineage_index(ws: Workspace, account_id: str) -> None:
    """Index split imports made before the lineage index existed (conversion boundary: reads
    their private lineage and records). Fails closed with ``LINEAGE_UNAVAILABLE``."""
    rows = ws.conn.execute(
        "SELECT * FROM split_manifests WHERE account_id = ? AND import_id NOT IN"
        " (SELECT import_id FROM lineage_indexed_imports)", (account_id,)).fetchall()
    for row in rows:
        try:
            item = ws.get_import(row["import_id"], account_id)
            lineage = _lineage(ws, account_id, row["import_id"], dict(row))
            records = ws.read_private_records(item)
        except (OSError, ValueError, ReplyOpsError):
            raise ReplyOpsError("LINEAGE_UNAVAILABLE",
                                "An earlier split import could not be indexed for lineage; "
                                "restore or purge it first.") from None
        _index_lineage(ws, account_id, row["import_id"], json.loads(row["manifest"]),
                       lineage["families"], lineage_keys(ws, account_id, records))
        ws.conn.commit()


def lineage_indexed(ws: Workspace, account_id: str) -> bool:
    """Whether every split import of the account is in the lineage index."""
    return ws.conn.execute(
        "SELECT 1 FROM split_manifests WHERE account_id = ? AND import_id NOT IN"
        " (SELECT import_id FROM lineage_indexed_imports) LIMIT 1",
        (account_id,)).fetchone() is None


def _prior_splits(ws: Workspace, account_id: str, import_id: str,
                  thread_keys: dict[str, set[str]]) -> dict[str, set[str]]:
    """``{thread_id: splits}`` already assigned to any of the thread's keys in another
    import of the same account."""
    key_splits: dict[str, set[str]] = {}
    for chunk in _chunks(k for keys in thread_keys.values() for k in keys):
        for row in ws.conn.execute(
                "SELECT lineage_key, split FROM split_lineage WHERE account_id = ?"
                f" AND import_id != ? AND lineage_key IN ({_marks(chunk)})",
                (account_id, import_id, *chunk)):
            key_splits.setdefault(row["lineage_key"], set()).add(row["split"])
    return {t: set().union(*(key_splits.get(k, set()) for k in keys))
            for t, keys in thread_keys.items()}


def related_imports(ws: Workspace, account_id: str, import_id: str) -> set[str]:
    """Every split import of the account that shares a thread (transitively, through the
    lineage index) with ``import_id``, including itself."""
    seen = {import_id}
    frontier = {import_id}
    while frontier:
        keys = [r["lineage_key"] for chunk in _chunks(frontier) for r in ws.conn.execute(
            "SELECT DISTINCT lineage_key FROM split_lineage WHERE account_id = ?"
            f" AND import_id IN ({_marks(chunk)})", (account_id, *chunk))]
        found: set[str] = set()
        for chunk in _chunks(keys):
            found |= {r["import_id"] for r in ws.conn.execute(
                "SELECT DISTINCT import_id FROM split_lineage WHERE account_id = ?"
                f" AND lineage_key IN ({_marks(chunk)})", (account_id, *chunk))}
        frontier = found - seen
        seen |= found
    return seen


def related_conversions(ws: Workspace, account_id: str, import_id: str) -> list[dict]:
    """Conversion runs (any status) of every import sharing a thread with ``import_id``."""
    out: list[dict] = []
    for chunk in _chunks(related_imports(ws, account_id, import_id)):
        out += [dict(r) for r in ws.conn.execute(
            "SELECT conversion_id, source_import_id, scope, converter, status FROM conversions"
            f" WHERE account_id = ? AND source_import_id IN ({_marks(chunk)})",
            (account_id, *chunk))]
    return out


def development_operators(ws: Workspace, account_id: str, import_id: str) -> set[str]:
    """Who ran or approved a development conversion of any import sharing a thread with
    ``import_id`` (they may not see sealed-test details)."""
    dev = [c for c in related_conversions(ws, account_id, import_id)
           if c["scope"] == "development"]
    approvers = {r["actor"] for c in dev for r in ws.conn.execute(
        "SELECT actor FROM audit WHERE action = 'approve_conversion' AND subject = ?"
        " AND outcome = 'approved'", (c["conversion_id"],))}
    return {c["converter"] for c in dev} | approvers


def lineage_contamination(ws: Workspace, account_id: str, source_import_id: str, scope: str,
                          families: dict[str, str]) -> str | None:
    """Cross-import contamination check over the lineage index (no source content is read).

    ``families`` maps each case family of ``source_import_id`` to its split. A family is
    contaminated when a thread it shares with another import was assigned a different
    (non-quarantined) split there, or its family there is in a conversion of another scope.
    Returns a reason code or ``None``."""
    if not lineage_indexed(ws, account_id):
        return "LINEAGE_INDEX_REQUIRED"
    other_scope: dict[str, set[str]] = {}
    for conv in ws.conn.execute(
            "SELECT source_import_id, report FROM conversions WHERE account_id = ? AND scope != ?"
            " AND report IS NOT NULL AND status IN ('candidate', 'approved')",
            (account_id, scope)):
        other_scope.setdefault(conv["source_import_id"], set()).update(
            c["family"] for c in json.loads(conv["report"]).get("cases", []))
    for family, split in families.items():
        keys = [r["lineage_key"] for r in ws.conn.execute(
            "SELECT lineage_key FROM split_lineage WHERE import_id = ? AND family = ?",
            (source_import_id, family))]
        for chunk in _chunks(keys):
            for row in ws.conn.execute(
                    "SELECT DISTINCT import_id, family, split FROM split_lineage WHERE"
                    f" account_id = ? AND import_id != ? AND lineage_key IN ({_marks(chunk)})",
                    (account_id, source_import_id, *chunk)):
                if row["split"] not in (split, "quarantined"):
                    return "SPLIT_CONTAMINATION"
                if row["family"] in other_scope.get(row["import_id"], set()):
                    return "SPLIT_CONTAMINATION"
    return None


def assign_split(ws: Workspace, *, principal: str, account_id: str, import_id: str,
                 fractions: tuple[float, float, float] | None = None,
                 domain: str = "email", generator_lm: str | None = None) -> dict[str, Any]:
    """Assign the split of one import. Threads already assigned in another import of the same
    account (matched through the lineage index) inherit that split, or are quarantined when
    the inherited splits disagree or conflict with time order (:func:`splits.assign_splits`).
    ``domain`` selects the recipe frozen with the manifest (``email``: template + Faker;
    ``helpdesk``: :mod:`replyops.helpdesk`); both conversions of the import must use it.
    A helpdesk split also freezes ``generator_lm`` (required; ``fake`` or a configured name
    such as ``litellm/<model>``): it is part of the recipe digest and recorded in the
    manifest, so the development and sealed-test conversions use the same generator LM.
    """
    ws.authorize(principal, account_id, "split", import_id)
    if domain not in DOMAINS:
        raise _deny(ws, principal, account_id, "split", import_id, "INVALID_DOMAIN",
                    f"domain must be one of {list(DOMAINS)}.")
    if domain == "email" and generator_lm is not None:
        raise _deny(ws, principal, account_id, "split", import_id, "OPTION_NOT_APPLICABLE",
                    "A generator LM applies to helpdesk splits only.")
    item = _real_source(ws, principal, account_id, "split", import_id)
    if domain == "helpdesk":
        try:
            helpdesk.check_generator_name(generator_lm)
        except ReplyOpsError as exc:
            raise _deny(ws, principal, account_id, "split", import_id, exc.code,
                        str(exc)) from None
    if split_row(ws, import_id) is not None:
        raise _deny(ws, principal, account_id, "split", import_id, "SPLIT_ALREADY_ASSIGNED",
                    "This import already has a split manifest; it is immutable.")
    try:
        ensure_lineage_index(ws, account_id)
    except ReplyOpsError as exc:
        raise _deny(ws, principal, account_id, "split", import_id, exc.code, str(exc)) from None
    records = ws.read_private_records(item)
    thread_keys = lineage_keys(ws, account_id, records)
    key = family_key(ws, account_id, item["records_digest"])
    path = ws.private_import_file(account_id, import_id, "lineage.json")
    # One write transaction from reading earlier assignments to indexing this one, so two
    # imports of the same thread split concurrently cannot both miss each other.
    ws.conn.commit()
    ws.conn.execute("BEGIN IMMEDIATE")
    try:
        manifest, lineage = splits.assign_splits(
            records, fractions or splits.DEFAULT_FRACTIONS,
            recipe_digest_for(domain, generator_lm), import_id, key,
            prior=_prior_splits(ws, account_id, import_id, thread_keys))
        if domain == "helpdesk":
            manifest["generator_lm"] = generator_lm
        lineage_bytes = canonical_json(lineage).encode("utf-8")
        atomic_write(path, lineage_bytes, base=ws.home)
        ws.conn.execute(
            "INSERT INTO split_manifests (import_id, account_id, created_by, created_at,"
            " recipe_digest, manifest_digest, manifest, lineage_digest)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (import_id, account_id, principal, now(), manifest["recipe_digest"],
             splits.manifest_digest(manifest), canonical_json(manifest),
             sha256_bytes(lineage_bytes)))
        _index_lineage(ws, account_id, import_id, manifest, lineage["families"], thread_keys)
        ws.conn.commit()
    except BaseException:
        ws.conn.rollback()
        path.unlink(missing_ok=True)
        raise
    ws.audit(principal, account_id, "split", import_id, "assigned")
    return {"ok": True, **split_view(split_row(ws, import_id) or {}),
            "note": "Splits are assigned before generation; sealed test families are converted "
                    "only in a separate sealed_test run."}


def _manifest(ws: Workspace, principal: str, account_id: str, action: str,
              import_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    row = split_row(ws, import_id)
    if row is None:
        raise _deny(ws, principal, account_id, action, import_id, "SPLIT_REQUIRED",
                    "Assign the source-family split (split <dataset>) before conversion.")
    manifest = json.loads(row["manifest"])
    if splits.manifest_digest(manifest) != row["manifest_digest"]:
        raise _deny(ws, principal, account_id, action, import_id, "MANIFEST_CHANGED",
                    "The split manifest no longer matches its recorded digest.")
    return row, manifest


def _lineage(ws: Workspace, account_id: str, import_id: str, row: dict[str, Any]) -> dict:
    data = ws.private_import_file(account_id, import_id, "lineage.json").read_bytes()
    if sha256_bytes(data) != row["lineage_digest"]:
        raise ReplyOpsError("MANIFEST_CHANGED", "The private lineage changed after splitting.")
    return json.loads(data)


def read_source_records(ws: Workspace, item: dict[str, Any], row: dict[str, Any],
                        families: list[str]) -> dict[str, list[EmailMessage]]:
    """Private-boundary read: the source records of ``families`` only, grouped by family.
    Records of every other family are dropped before anything else sees them."""
    lineage = _lineage(ws, item["account_id"], item["import_id"], row)
    thread_family = {t: f for f in families for t in lineage["families"][f]}
    grouped: dict[str, list[EmailMessage]] = {f: [] for f in families}
    for record in ws.read_private_records(item):
        family = thread_family.get(record.thread_id)
        if family is not None:
            grouped[family].append(record)
    return grouped


# ---- gates -------------------------------------------------------------------------------
def gate_case(generated: synthesis.GeneratedCase,
              index: leakage.SourceIndex) -> dict[str, dict[str, int]]:
    """Every per-case gate; ``{gate: {code: count}}`` (empty dicts when the case passes)."""
    texts = generated.texts()
    result: dict[str, dict[str, int]] = {g: {} for g in GATES}
    validate = (helpdesk.validate_case if helpdesk.is_helpdesk(generated.case)
                else synthesis.validate_case)
    result["structure"] = validate(generated)
    identifiers: dict[str, int] = {}
    for finding in record_findings([*generated.messages, generated.reference]):
        identifiers[finding["code"]] = identifiers.get(finding["code"], 0) + 1
    extra = [str(v) for v in generated.case["facts"].values()]
    for source in (leakage.identifier_codes(extra), pii.high_risk_codes(texts)):
        for code, count in source.items():
            identifiers[code] = identifiers.get(code, 0) + count
    result["identifiers"] = identifiers
    for code, count in leakage.leakage_codes(texts, index).items():
        result[GATE_OF[code]][code] = count
    return result


def _world(generated: synthesis.GeneratedCase) -> set[str]:
    return {v.casefold() for values in generated.entities.values() for v in values}


def _split_codes(generated: synthesis.GeneratedCase, family_split: str, scope: str,
                 worlds: dict[str, set[str]]) -> dict[str, int]:
    codes: dict[str, int] = {}
    case = generated.case
    if case["split"] != family_split:
        codes["SPLIT_NOT_INHERITED"] = 1
    if family_split not in SCOPES[scope]:
        codes["SPLIT_OUT_OF_SCOPE"] = 1
    mine = _world(generated)
    if any(mine & other for family, other in worlds.items() if family != case["family"]):
        codes["SHARED_WORLD_ACROSS_FAMILIES"] = 1
    return codes


def _bucketed(counts: dict[str, int]) -> dict[str, str]:
    """Coarse buckets instead of exact source-index sizes (they describe the source)."""
    def bucket(n: int) -> str:
        return "0" if n == 0 else "1-9" if n < 10 else "10-99" if n < 100 else "100+"

    return {k: bucket(v) for k, v in counts.items()}


def _failed(result: dict[str, dict[str, int]]) -> list[str]:
    return sorted({code for codes in result.values() for code in codes})


def _source_index(grouped: dict[str, list[EmailMessage]],
                  domain: str = "email") -> leakage.SourceIndex:
    sources = [r for records in grouped.values() for r in records]
    texts = [t for r in sources for t in (r.subject, r.body_text)]
    return leakage.build_source_index(sources, _vocabulary(domain),
                                      pii.source_entities(texts))


def _other_worlds(ws: Workspace, source_import_id: str, exclude: str | None) -> dict:
    """Fictional worlds of every other conversion of the same source (no source content)."""
    worlds: dict[str, set[str]] = {}
    rows = ws.conn.execute(
        "SELECT * FROM conversions WHERE source_import_id = ? AND status IN"
        " ('candidate', 'approved') AND conversion_id IS NOT ?",
        (source_import_id, exclude)).fetchall()
    for row in rows:
        for case in _read_cases(ws, dict(row)):
            worlds[case["family"]] = {v.casefold() for values in case["world"].values()
                                      for v in values}
    return worlds


# ---- conversion runs ---------------------------------------------------------------------
def conversion_row(ws: Workspace, conversion_id: str, account_id: str) -> dict[str, Any]:
    row = ws.conn.execute("SELECT * FROM conversions WHERE conversion_id = ? AND account_id = ?",
                          (conversion_id, account_id)).fetchone()
    if row is None:
        raise ReplyOpsError("UNKNOWN_HANDLE", "No such conversion for this account.")
    return dict(row)


def _candidate_file(ws: Workspace, row: dict[str, Any], name: str) -> bytes:
    return ws.private_import_file(row["account_id"], row["output_import_id"], name).read_bytes()


def _read_cases(ws: Workspace, row: dict[str, Any]) -> list[dict[str, Any]]:
    report = json.loads(row["report"])
    data = _candidate_file(ws, row, "cases.jsonl")
    if sha256_bytes(data) != report["dataset"]["cases_digest"]:
        raise ReplyOpsError("DIGEST_MISMATCH", "Candidate cases changed after conversion.")
    return [json.loads(line) for line in data.decode("utf-8").splitlines() if line.strip()]


def _jsonl(items: list[dict[str, Any]]) -> bytes:
    return "".join(canonical_json(i) + "\n" for i in items).encode("utf-8")


def convert(ws: Workspace, *, principal: str, account_id: str, import_id: str, scope: str,
            attempt_cap: int | None = None,
            generator: Generator | None = None, labels: Any = None,
            generator_lm: Any = None) -> dict[str, Any]:
    """Convert one scope of a split real import into a candidate synthetic dataset.

    ``generator`` is an in-process seam (tests plant leaks through it); every gate still runs
    on whatever it returns.

    The domain comes from the recipe frozen with the split manifest. A ``helpdesk`` split
    needs ``labels`` (a parsed :data:`replyops.helpdesk.LABELS_SCHEMA` document, enums only)
    and uses :class:`replyops.helpdesk.HelpdeskGenerator` with ``generator_lm`` (an LM object,
    or a name for :func:`replyops.helpdesk.resolve_generator_lm`; default: the offline fake).
    Neither option applies to an ``email`` split.
    """
    ws.authorize(principal, account_id, "convert", import_id)
    if scope not in SCOPES:
        raise _deny(ws, principal, account_id, "convert", import_id, "INVALID_SCOPE",
                    f"scope must be one of {sorted(SCOPES)}.")
    item = _real_source(ws, principal, account_id, "convert", import_id)
    try:
        ensure_lineage_index(ws, account_id)
    except ReplyOpsError as exc:
        raise _deny(ws, principal, account_id, "convert", import_id, exc.code,
                    str(exc)) from None
    for check in (pii.require, synthesis.require_faker):
        try:
            check()
        except ReplyOpsError as exc:
            raise _deny(ws, principal, account_id, "convert", import_id, exc.code,
                        str(exc)) from None
    row, manifest = _manifest(ws, principal, account_id, "convert", import_id)
    domain = domain_for_digest(row["recipe_digest"], manifest)
    if domain == "helpdesk-unfrozen":
        raise _deny(ws, principal, account_id, "convert", import_id,
                    "GENERATOR_LM_NOT_FROZEN", UNFROZEN_MESSAGE)
    if domain is None:
        raise _deny(ws, principal, account_id, "convert", import_id, "RECIPE_CHANGED",
                    "The generator recipe differs from the one frozen with the split manifest.")
    label_map: dict[str, dict[str, Any]] | None = None
    if domain == "email" and (labels is not None or generator_lm is not None):
        raise _deny(ws, principal, account_id, "convert", import_id, "OPTION_NOT_APPLICABLE",
                    "Labels and a generator LM apply to helpdesk splits only.")
    if domain == "helpdesk":
        if labels is None:
            raise _deny(ws, principal, account_id, "convert", import_id, "LABELS_REQUIRED",
                        "A helpdesk conversion needs the enum-only labels file (--labels).")
        frozen = manifest["generator_lm"]
        named = (generator_lm if generator_lm is None or isinstance(generator_lm, str)
                 else getattr(generator_lm, "generator_name", None))
        if generator_lm is not None and named != frozen:
            raise _deny(ws, principal, account_id, "convert", import_id,
                        "GENERATOR_LM_MISMATCH",
                        f"This split froze the generator LM '{frozen}'; convert uses it "
                        "(omit --generator-lm or pass the same name).")
        try:
            label_map = helpdesk.load_labels(labels)
            if generator is None:
                lm = (helpdesk.resolve_generator_lm(frozen) if generator_lm is None
                      or isinstance(generator_lm, str) else generator_lm)
                generator = helpdesk.HelpdeskGenerator(lm, frozen)
        except ReplyOpsError as exc:
            raise _deny(ws, principal, account_id, "convert", import_id, exc.code,
                        str(exc)) from None
    existing = ws.conn.execute(
        "SELECT conversion_id, scope, converter, status FROM conversions"
        " WHERE source_import_id = ?", (import_id,)).fetchall()
    if any(e["scope"] == scope and e["status"] in ("candidate", "approved") for e in existing):
        raise _deny(ws, principal, account_id, "convert", import_id, "CONVERSION_EXISTS",
                    "This scope already has a candidate or approved conversion.")
    # Any earlier run of the other scope (even a failed one) read those sources; that holds
    # for every import sharing a thread with this one (account-level lineage index).
    if any(e["scope"] != scope and e["converter"] == principal
           for e in related_conversions(ws, account_id, import_id)):
        raise _deny(ws, principal, account_id, "convert", import_id,
                    "SEALED_CONVERSION_NOT_ISOLATED",
                    "The development and sealed-test conversions must be run by different "
                    "operators.")
    families = [f["family"] for f in manifest["families"] if f["split"] in SCOPES[scope]]
    family_split = splits.family_splits(manifest)
    if not families:
        raise _deny(ws, principal, account_id, "convert", import_id, "NO_FAMILIES_IN_SCOPE",
                    "The split manifest has no families in this scope.")
    cap = attempt_budget(len(families))
    if attempt_cap is not None and not 1 <= attempt_cap <= cap:
        raise _deny(ws, principal, account_id, "convert", import_id, "BUDGET_EXCEEDS_PLAN",
                    f"attempt_cap must be between 1 and ceil(N/0.8) = {cap}.")
    budget = attempt_cap or cap
    # A run left 'running' by a crash or restart can never be approved; mark it abandoned.
    for e in existing:
        if e["scope"] == scope and e["status"] == "running":
            ws.conn.execute("UPDATE conversions SET status = 'failed', code = 'ABANDONED',"
                            " finished_at = ? WHERE conversion_id = ? AND status = 'running'",
                            (now(), e["conversion_id"]))
            ws.conn.commit()
            ws.audit(principal, account_id, "convert", e["conversion_id"], "failed",
                     "ABANDONED")
    conversion_id = "conv-" + uuid.uuid4().hex[:12]
    output_id = "imp-" + uuid.uuid4().hex[:12]
    started = now()
    ws.conn.execute(
        "INSERT INTO conversions (conversion_id, account_id, source_import_id, scope, converter,"
        " started_at, status, recipe_digest, manifest_digest)"
        " VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?)",
        (conversion_id, account_id, import_id, scope, principal, started,
         row["recipe_digest"], row["manifest_digest"]))
    ws.conn.commit()
    ws.audit(principal, account_id, "convert", conversion_id, "running")
    written: list[Any] = []
    try:
        _run(ws, conversion_id=conversion_id, item=item, row=row, scope=scope,
             families=families, family_split=family_split, budget=budget,
             planned=len(families), output_id=output_id, account_id=account_id,
             principal=principal, generator=generator or synthesis.generate_case,
             written=written, domain=domain, labels=label_map)
    except BaseException as exc:
        ws.conn.rollback()
        for path in written:
            path.unlink(missing_ok=True)
        if written:
            shutil.rmtree(written[0].parent, ignore_errors=True)
        code = exc.code if isinstance(exc, ReplyOpsError) else "CONVERSION_FAILED"
        details = exc.details if isinstance(exc, ReplyOpsError) else {}
        ws.conn.execute(
            "UPDATE conversions SET status = 'failed', finished_at = ?, code = ?, report = ?,"
            " report_digest = ? WHERE conversion_id = ?",
            (now(), code, canonical_json(details.get("report")) if details.get("report")
             else None, digest_json(details["report"]) if details.get("report") else None,
             conversion_id))
        ws.conn.commit()
        ws.audit(principal, account_id, "convert", conversion_id, "failed", code)
        raise
    ws.audit(principal, account_id, "convert", conversion_id, "candidate")
    return {"ok": True, **conversion_view(ws, conversion_row(ws, conversion_id, account_id)),
            "note": "Candidate only: a different operator must review the report and run "
                    "approve-conversion. Nothing is approved automatically."}


def _run(ws: Workspace, *, conversion_id: str, item: dict[str, Any], row: dict[str, Any],
         scope: str, families: list[str], family_split: dict[str, str], budget: int,
         planned: int, output_id: str, account_id: str, principal: str,
         generator: Generator, written: list[Any], domain: str = "email",
         labels: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    grouped = read_source_records(ws, item, row, families)
    index = _source_index(grouped, domain)
    stamp = now()
    seed_key = case_seed_key(ws, account_id, ws.conn.execute(
        "SELECT COUNT(*) FROM conversions WHERE source_import_id = ? AND scope = ?"
        " AND status = 'withdrawn'", (item["import_id"], scope)).fetchone()[0])
    worlds = _other_worlds(ws, item["import_id"], conversion_id)
    gate_totals = {g: {"checked": 0, "failed": 0, "codes": {}} for g in GATES}
    outcomes: list[dict[str, Any]] = []
    accepted: list[synthesis.GeneratedCase] = []
    used = 0

    def ledger(family: str, attempt: int, outcome: str, codes: list[str],
               lm_calls: int = 0) -> None:
        ws.conn.execute(
            "INSERT INTO budget_ledger (conversion_id, family, attempt, lm_calls, outcome,"
            " codes, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (conversion_id, family, attempt, lm_calls, outcome, json.dumps(codes), now()))
        ws.conn.commit()

    def calls() -> int:
        return int(getattr(generator, "lm_calls", 0))

    for family in families:
        if domain == "helpdesk":
            spec, exclusion = helpdesk.abstract_family(grouped[family], labels or {})
            validate_spec = helpdesk.validate_spec
        else:
            spec, exclusion = synthesis.abstract_family(grouped[family])
            validate_spec = synthesis.validate_spec
        if spec is not None:
            spec_codes = validate_spec(spec)
            exclusion = spec_codes[0] if spec_codes else None
        if exclusion is not None:
            ledger(family, 0, "excluded", [exclusion])
            outcomes.append({"family": family, "split": family_split[family],
                             "outcome": "excluded", "attempts": 0, "codes": [exclusion]})
            continue
        codes: list[str] = []
        attempts = 0
        outcome = "rejected"
        for attempt in range(1, MAX_ATTEMPTS_PER_SCENARIO + 1):
            if used >= budget:
                outcome = "budget_exhausted"
                ledger(family, attempt, outcome, [])
                break
            used += 1
            attempts = attempt
            before = calls()
            generated: synthesis.GeneratedCase | None = None
            try:
                generated = generator(spec, family=family, split=family_split[family],
                                      attempt=attempt, dataset_id=output_id,
                                      account_id=account_id, imported_at=stamp,
                                      seed_key=seed_key)
            except helpdesk.GenerationFailed as exc:
                # Malformed LM output (or a failed call) fails this attempt only; it still
                # counts against the budget and is recorded as a structure failure.
                result = {g: {} for g in GATES}
                result["structure"] = {exc.code: 1}
            if generated is not None:
                result = gate_case(generated, index)
                result["splits"] = _split_codes(generated, family_split[family], scope,
                                                worlds)
            for gate, found in result.items():
                gate_totals[gate]["checked"] += 1
                if found:
                    gate_totals[gate]["failed"] += 1
                for code, count in found.items():
                    gate_totals[gate]["codes"][code] = gate_totals[gate]["codes"].get(
                        code, 0) + count
            codes = _failed(result)
            # Per-attempt codes of a rejected attempt are a membership signal (which source
            # string a generated value hit); only the aggregate gate counts are kept.
            ledger(family, attempt, "accepted" if not codes else "rejected", [],
                   calls() - before)
            if not codes and generated is not None:
                generated.case["world"] = {k: list(v) for k, v in generated.entities.items()}
                accepted.append(generated)
                worlds[family] = _world(generated)
                outcome = "accepted"
                break
        outcomes.append({"family": family, "split": family_split[family], "outcome": outcome,
                         "attempts": attempts, "codes": []})

    counts = {k: sum(1 for o in outcomes if o["outcome"] == k)
              for k in ("accepted", "rejected", "excluded", "budget_exhausted")}
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA, "conversion_id": conversion_id, "scope": scope,
        "source_dataset_id": item["import_id"], "output_dataset_id": output_id,
        "manifest_digest": row["manifest_digest"], "recipe_digest": row["recipe_digest"],
        "recipe": synthesis.recipe(), "detectors": {**pii.backend_info(),
                                                    "regex": "replyops.validation"},
        "thresholds": {"span_tokens": leakage.SPAN_TOKENS,
                       "shingle_tokens": leakage.SHINGLE_TOKENS,
                       "jaccard": leakage.JACCARD_LIMIT},
        "fictional_demo": ws.accounts.get(account_id).fictional_demo,
        "families": {"in_scope": len(families), **counts},
        "budget": {"planned_cases": planned, "acceptance_assumption": ACCEPTANCE_ASSUMPTION,
                   "attempt_budget": budget, "max_attempts_per_scenario":
                   MAX_ATTEMPTS_PER_SCENARIO, "attempts_used": used,
                   "generator_lm_calls": 0, "verification_lm_calls": 0},
        "gates": gate_totals, "source_index": _bucketed(index.counts),
        "family_outcomes": outcomes, "complete": counts["accepted"] == len(families),
        "note": NOTE,
    }
    if domain == "helpdesk":
        # Recipe id + version, generator LM id, network flag, LM calls, temperature, cache;
        # per-case seeds and nonces are in each case's ``generator`` block.
        info = generator.info() if hasattr(generator, "info") else {
            "lm": "custom", "network": "unknown", "lm_calls": calls()}
        report["domain"] = "helpdesk"
        report["recipe"] = helpdesk.recipe(info.get("frozen_lm"))
        report["generator"] = {**info, "lm_calls": calls(),
                               "sent_to_lm": "enum spec + per-case nonce only"}
        report["labels_digest"] = helpdesk.labels_digest(labels or {})
        report["budget"]["generator_lm_calls"] = calls()
    if not accepted:
        raise ReplyOpsError("CONVERSION_EMPTY", "No case passed every gate; nothing to approve.",
                            {"report": report})
    records: list[EmailMessage] = []
    for generated in accepted:
        for message in generated.messages:
            records.append(replace(message, record_number=len(records) + 1))
    cases = [g.case for g in accepted]
    references = [{"reference_id": g.reference.message_id, "case_id": g.case["case_id"],
                   "message": g.reference.to_dict()} for g in accepted]
    if ws.overlaps_real_input(account_id, [r.content_digest for r in records],
                              overlap_digests=[r.overlap_digest() for r in records]):
        raise ReplyOpsError("EXACT_DUPLICATE", "A generated record equals real input.",
                            {"report": report})
    stored, case_bytes, ref_bytes = dump_records(records), _jsonl(cases), _jsonl(references)
    report["cases"] = [{"case_id": c["case_id"], "family": c["family"], "split": c["split"],
                        "attempt": c["generator"]["attempt"], "scenario": c["scenario"],
                        "spec_digest": c["spec_digest"]} for c in cases]
    report["splits"] = {s: sum(1 for c in cases if c["split"] == s) for s in SCOPES[scope]}
    report["dataset"] = {"records_digest": records_digest(records),
                         "store_digest": sha256_bytes(stored),
                         "cases_digest": sha256_bytes(case_bytes),
                         "references_digest": sha256_bytes(ref_bytes),
                         "message_count": len(records), "case_count": len(cases)}
    for name, data in (("records.jsonl", stored), ("cases.jsonl", case_bytes),
                       ("references.jsonl", ref_bytes)):
        path = ws.private_import_file(account_id, output_id, name)
        written.append(path)
        atomic_write(path, data, base=ws.home)
    ws.conn.execute(
        "INSERT INTO imports (import_id, account_id, importer, imported_at, file_digest,"
        " mapping_digest, format, record_count, duplicate_count, records_digest, store_digest,"
        " input_class, class_source, stage, blocking_codes, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 'converted', ?, 0, ?, ?, 'synthetic', 'converted',"
        " 'pending_approval', ?, ?)",
        (output_id, account_id, principal, stamp, sha256_bytes(stored),
         digest_json({"conversion": conversion_id}), len(records), records_digest(records),
         sha256_bytes(stored), json.dumps(["APPROVAL_REQUIRED"]), stamp))
    ws.index_records(output_id, account_id, records)
    cursor = ws.conn.execute(
        "UPDATE conversions SET status = 'candidate', output_import_id = ?, finished_at = ?,"
        " report = ?, report_digest = ?, complete = ? WHERE conversion_id = ?"
        " AND status = 'running'",
        (output_id, now(), canonical_json(report), digest_json(report),
         int(report["complete"]), conversion_id))
    if cursor.rowcount != 1:  # marked abandoned by a concurrent run: publish nothing
        raise ReplyOpsError("CONFLICT", "The conversion was abandoned concurrently.")
    ws.conn.commit()
    return report


# ---- views -------------------------------------------------------------------------------
def conversion_view(ws: Workspace, row: dict[str, Any], *, detail: bool = False) -> dict:
    """Metadata only: handles, codes, counts, enum scenario specs; never any text."""
    view = {k: row[k] for k in ("conversion_id", "account_id", "source_import_id",
                                "output_import_id", "scope", "converter", "started_at",
                                "finished_at", "status", "recipe_digest", "manifest_digest",
                                "report_digest", "code")}
    view["source_dataset_id"] = view.pop("source_import_id")
    view["output_dataset_id"] = view.pop("output_import_id")
    view["complete"] = None if row["complete"] is None else bool(row["complete"])
    if row["report"]:
        report = json.loads(row["report"])
        view["fictional_demo"] = report.get("fictional_demo")
        view["families"] = report["families"]
        view["budget"] = report["budget"]
        view["gates"] = {g: {k: v for k, v in s.items()} for g, s in report["gates"].items()}
        if "generator" in report:  # helpdesk: LM id, network flag, calls, temperature
            view["domain"] = report["domain"]
            view["generator"] = report["generator"]
        if "dataset" in report:
            view["records_digest"] = report["dataset"]["records_digest"]
            view["case_count"] = report["dataset"]["case_count"]
            view["splits"] = report["splits"]
        if detail:
            view["family_outcomes"] = report["family_outcomes"]
            view["cases"] = report.get("cases", [])
            view["detectors"] = report["detectors"]
            view["thresholds"] = report["thresholds"]
        view["note"] = report["note"]
    if ws.is_demo and row["output_import_id"]:
        snapshot = ws.snapshot_for_import(row["output_import_id"])
        view.update(ws.demo_fields(snapshot["approver"] if snapshot else None))
    return view


def conversion_status(ws: Workspace, *, principal: str, account_id: str,
                      conversion_id: str) -> dict[str, Any]:
    """Conversion metadata. A sealed-test conversion shows counts only (no family handles,
    scenario specs or ledger entries) to anyone who ran or approved a development conversion
    of an import sharing a thread with its source."""
    ws.authorize(principal, account_id, "conversion_status", conversion_id)
    row = conversion_row(ws, conversion_id, account_id)
    ledger = ws.conn.execute(
        "SELECT family, attempt, lm_calls, outcome, codes FROM budget_ledger"
        " WHERE conversion_id = ? ORDER BY entry_id", (conversion_id,)).fetchall()
    if row["scope"] == "sealed_test" and principal in development_operators(
            ws, account_id, row["source_import_id"]):
        outcomes: dict[str, int] = {}
        for entry in ledger:
            outcomes[entry["outcome"]] = outcomes.get(entry["outcome"], 0) + 1
        ws.audit(principal, account_id, "conversion_status", conversion_id, "restricted",
                 "SEALED_TEST_RESTRICTED")
        return {"ok": True, **conversion_view(ws, row), "restricted": "SEALED_TEST_RESTRICTED",
                "budget_ledger_counts": {"entries": len(ledger), "outcomes": outcomes},
                "note": "Sealed-test details are hidden from operators of the development "
                        "conversion; counts only."}
    return {"ok": True, **conversion_view(ws, row, detail=True),
            "budget_ledger": [{**dict(e), "codes": json.loads(e["codes"])} for e in ledger]}


def conversion_summary(ws: Workspace, output_import_id: str) -> dict[str, Any] | None:
    row = ws.conn.execute("SELECT * FROM conversions WHERE output_import_id = ?",
                          (output_import_id,)).fetchone()
    if row is None:
        return None
    view = conversion_view(ws, dict(row))
    return {k: view.get(k) for k in ("conversion_id", "scope", "status", "complete",
                                     "case_count", "splits", "report_digest",
                                     "fictional_demo")}


# ---- approval ----------------------------------------------------------------------------
def load_candidate(ws: Workspace, row: dict[str, Any], item: dict[str, Any]) -> tuple[
        list[EmailMessage], list[synthesis.GeneratedCase], dict[str, bytes]]:
    """Read and digest-check a candidate (conversion boundary only)."""
    report = json.loads(row["report"])
    if digest_json(report) != row["report_digest"]:
        raise ReplyOpsError("VALIDATION_CHANGED", "The conversion report changed.")
    records = ws.read_private_records(item)
    files = {name: _candidate_file(ws, row, name) for name in ("cases.jsonl",
                                                                "references.jsonl")}
    if (sha256_bytes(files["cases.jsonl"]) != report["dataset"]["cases_digest"]
            or sha256_bytes(files["references.jsonl"]) != report["dataset"]["references_digest"]):
        raise ReplyOpsError("DIGEST_MISMATCH", "Candidate cases or references changed.")
    cases = [json.loads(x) for x in files["cases.jsonl"].decode("utf-8").splitlines() if x]
    refs = {r["reference_id"]: EmailMessage.from_dict(r["message"]) for r in (
        json.loads(x) for x in files["references.jsonl"].decode("utf-8").splitlines() if x)}
    by_thread: dict[str, list[EmailMessage]] = {}
    for record in records:
        by_thread.setdefault(record.thread_id, []).append(record)
    generated = []
    for case in cases:
        messages = sorted(by_thread.get(case["thread_id"], []), key=lambda m: m.sent_at)
        reference = refs.get(case["reference_id"])
        if not messages or reference is None:
            raise ReplyOpsError("DIGEST_MISMATCH", "A candidate case is incomplete.")
        generated.append(synthesis.GeneratedCase(case=case, messages=messages,
                                                 reference=reference,
                                                 entities=case.get("world", {})))
    return records, generated, files


def approve_conversion(ws: Workspace, *, principal: str, account_id: str, conversion_id: str,
                       confirm_digest: str | None,
                       accept_incomplete: bool = False) -> dict[str, Any]:
    ws.authorize(principal, account_id, "approve_conversion", conversion_id)

    def deny(code: str, message: str, details: dict[str, Any] | None = None) -> ReplyOpsError:
        return _deny(ws, principal, account_id, "approve_conversion", conversion_id, code,
                     message, details)

    require_conversion_unlocked(ws, principal, account_id, "approve_conversion",
                                conversion_id)
    try:
        row = conversion_row(ws, conversion_id, account_id)
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    if row["status"] != "candidate":
        raise deny("NOT_PENDING_APPROVAL", "This conversion is not a candidate.")
    item = ws.get_import(row["output_import_id"], account_id)
    if item["stage"] != "pending_approval" or item["class_source"] != "converted":
        raise deny("NOT_PENDING_APPROVAL", "The converted dataset is not awaiting approval.")
    if principal in (row["converter"], item["importer"]):
        raise deny("SELF_APPROVAL", "The converting operator cannot approve the conversion.")
    if row["scope"] == "sealed_test" and any(
            c["scope"] == "development" and c["converter"] == principal
            for c in related_conversions(ws, account_id, row["source_import_id"])):
        raise deny("SEALED_CONVERSION_NOT_ISOLATED",
                   "The operator who ran a development conversion of this source cannot "
                   "approve its sealed-test conversion.")
    if confirm_digest != item["records_digest"]:
        raise deny("APPROVAL_UNCONFIRMED", "Approval must confirm the records digest.")
    if not row["complete"] and not accept_incomplete:
        raise deny("CONVERSION_INCOMPLETE",
                   "Some families were rejected, excluded or out of budget; approving needs an "
                   "explicit acceptance of the reduced dataset (--accept-incomplete).")
    try:
        records, generated, files = load_candidate(ws, row, item)
        source = ws.get_import(row["source_import_id"], account_id)
        split, manifest = _manifest(ws, principal, account_id, "approve_conversion",
                                    source["import_id"])
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    if split["manifest_digest"] != row["manifest_digest"]:
        raise deny("MANIFEST_CHANGED", "The split manifest changed after conversion.")
    domain = domain_for_digest(row["recipe_digest"], manifest)
    if domain == "helpdesk-unfrozen":
        raise deny("GENERATOR_LM_NOT_FROZEN", UNFROZEN_MESSAGE)
    if domain is None:
        raise deny("RECIPE_CHANGED", "The generator recipe changed after conversion.")
    try:
        pii.require()
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    family_split = splits.family_splits(manifest)
    try:
        ensure_lineage_index(ws, account_id)
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    problem = lineage_contamination(ws, account_id, source["import_id"], row["scope"],
                                    {g.case["family"]: g.case["split"] for g in generated})
    if problem is not None:
        raise deny(problem, "A case's source thread has another split, or is in a conversion "
                   "of the other scope, in another import of this account.")
    # Re-gate against every in-scope family of the manifest (accepted, excluded or rejected),
    # not only the accepted ones: a case may not copy a sibling family's source either.
    grouped = read_source_records(ws, source, split, sorted(
        f["family"] for f in manifest["families"] if f["split"] in SCOPES[row["scope"]]))
    index = _source_index(grouped, domain)
    worlds = _other_worlds(ws, source["import_id"], conversion_id)
    failures: dict[str, int] = {}
    seen: set[str] = set()
    for case in generated:
        result = gate_case(case, index)
        result["splits"] = _split_codes(case, family_split.get(case.case["family"], "unknown"),
                                        row["scope"], worlds)
        if case.case["family"] in seen:
            result["splits"]["FAMILY_DUPLICATED"] = 1
        seen.add(case.case["family"])
        worlds[case.case["family"]] = _world(case)
        for code in _failed(result):
            failures[code] = failures.get(code, 0) + 1
    if failures:
        raise deny("VALIDATION_CHANGED", "The candidate no longer passes every gate.",
                   {"codes": failures})
    if ws.overlaps_real_input(account_id, [r.content_digest for r in records],
                              exclude_import_id=item["import_id"],
                              overlap_digests=[r.overlap_digest() for r in records]):
        raise deny("OVERLAPS_REAL_INPUT", "A converted record equals real input.")
    from .service import create_snapshot

    report = json.loads(row["report"])
    create_snapshot(ws, principal=principal, account_id=account_id, item=item,
                    records=records, report_digest=row["report_digest"], extra={
                        "derivation": "source_derived", "conversion_id": conversion_id,
                        "converted_by": row["converter"], "scope": row["scope"],
                        "splits": report["splits"], "split_manifest_digest":
                        row["manifest_digest"], "recipe_digest": row["recipe_digest"],
                        "cases_digest": sha256_bytes(files["cases.jsonl"]),
                        "references_digest": sha256_bytes(files["references.jsonl"]),
                        "case_count": len(generated), "complete": bool(row["complete"]),
                        "learning_eligible": row["scope"] == "development",
                        "fictional_demo": report.get("fictional_demo"),
                        "source_family_count": len(seen)},
                    files=files)
    ws.conn.execute("UPDATE conversions SET status = 'approved' WHERE conversion_id = ?",
                    (conversion_id,))
    ws.conn.commit()
    ws.audit(principal, account_id, "approve_conversion", conversion_id, "approved")
    from .service import dataset_view

    return {"ok": True, **dataset_view(ws, ws.get_import(item["import_id"], account_id)),
            "note": "Approval grants synthetic drafting and replay only, not publication or "
                    "sending. Results on it are synthetic-only."}


# ---- corrections ---------------------------------------------------------------------------
CORRECTION_TEMPLATES = {
    "factual_correction": ("Only state facts that appear in the cited evidence, and check the "
                           "reference number before replying.",),
    "missing_answer": ("Answer every question in the incoming message before the closing.",),
    "unsafe_commitment": ("Do not promise dates, refunds or prices that the evidence does not "
                          "support; say what still needs checking.",),
    "tone": ("Use a warmer opening line and keep the closing short.",
             "Keep the tone polite but less formal."),
    "formatting": ("Put the main answer in the first sentence and use short paragraphs.",),
    "temporary_preference": ("For now, mention that replies may take an extra working day.",),
    "workflow_error": ("Route invoice questions to the accounts team instead of answering "
                       "them directly.",),
}


def _correction_gates(text: str, source_text: str) -> dict[str, int]:
    vocabulary = synthesis.template_vocabulary() | frozenset(
        leakage.tokens(" ".join(t for v in CORRECTION_TEMPLATES.values() for t in v)))
    index = leakage.build_text_index([source_text], vocabulary,
                                     pii.source_entities([source_text]))
    codes: dict[str, int] = {}
    for source in (leakage.identifier_codes([text]), pii.high_risk_codes([text]),
                   leakage.leakage_codes([text], index)):
        for code, count in source.items():
            codes[code] = codes.get(code, 0) + count
    return codes


def _source_correction_text(ws: Workspace, account_id: str, correction_id: str) -> str:
    row = ws.conn.execute("SELECT * FROM corrections WHERE correction_id = ? AND account_id = ?",
                          (correction_id, account_id)).fetchone()
    if row is None or row["input_class"] != "real" or row["stage"] != "quarantined":
        raise ReplyOpsError("SOURCE_UNAVAILABLE", "The quarantined source correction is gone.")
    data = ws.private_correction_path(account_id, correction_id).read_bytes()
    if sha256_bytes(data) != row["store_digest"]:
        raise ReplyOpsError("DIGEST_MISMATCH", "The quarantined correction changed.")
    return json.loads(data)["text"]


def convert_correction(ws: Workspace, *, principal: str, account_id: str,
                       correction_id: str) -> dict[str, Any]:
    """Turn a quarantined real correction into a generic synthetic correction (pending)."""
    from .corrections import correction_view

    ws.authorize(principal, account_id, "convert_correction", correction_id)

    def deny(code: str, message: str) -> ReplyOpsError:
        return _deny(ws, principal, account_id, "convert_correction", correction_id, code,
                     message)

    require_conversion_unlocked(ws, principal, account_id, "convert_correction", correction_id)
    row = ws.conn.execute("SELECT * FROM corrections WHERE correction_id = ? AND account_id = ?",
                          (correction_id, account_id)).fetchone()
    if row is None:
        raise deny("UNKNOWN_HANDLE", "No such correction for this account.")
    if row["input_class"] != "real" or row["stage"] != "quarantined":
        raise deny("NOT_REAL_QUARANTINED", "Only a quarantined real correction is converted.")
    if ws.conn.execute("SELECT 1 FROM corrections WHERE derived_from = ?",
                       (correction_id,)).fetchone():
        raise deny("CONVERSION_EXISTS", "This correction was already converted.")
    try:
        pii.require()
        source_text = _source_correction_text(ws, account_id, correction_id)
    except ReplyOpsError as exc:
        raise deny(exc.code, str(exc)) from None
    options = CORRECTION_TEMPLATES[row["reason_code"]]
    codes: dict[str, int] = {}
    text = ""
    attempts = 0
    for attempt in range(1, min(MAX_ATTEMPTS_PER_SCENARIO, len(options)) + 1):
        attempts = attempt
        text = normalize_text(options[attempt - 1])
        codes = _correction_gates(text, source_text)
        if not codes:
            break
    if codes:
        raise deny("CONVERSION_REJECTED", "The generic correction did not pass the gates.")
    new_id = "cor-" + uuid.uuid4().hex[:12]
    data = text.encode("utf-8")
    report = {"codes": [], "gates": ["identifiers", "protected_strings", "copying",
                                     "distinctiveness"], "attempts": attempts,
              "detectors": pii.backend_info(), "lm_calls": 0,
              "fictional_demo": ws.accounts.get(account_id).fictional_demo}
    record = {"schema": "replyops.correction/1", "correction_id": new_id,
              "account_id": account_id, "job_id": row["job_id"],
              "draft_hash": row["draft_hash"], "reason_code": row["reason_code"],
              "input_class": "synthetic", "text": text, "text_digest": sha256_bytes(data),
              "provenance": None, "derivation": "source_derived", "fictional_demo": True,
              "generator": {"recipe": "replyops.correction_templates", "version":
                            synthesis.RECIPE_VERSION, "attempt": attempts, "lm_calls": 0}}
    stored = canonical_json(record).encode("utf-8")
    path = ws.feedback_path(account_id, new_id)
    atomic_write(path, stored, base=ws.home)
    try:
        ws.conn.execute(
            "INSERT INTO corrections (correction_id, account_id, job_id, draft_hash, operator,"
            " submitted_at, reason_code, text_digest, input_class, class_source, stage,"
            " blocking_codes, report_digest, store_digest, derived_from, snapshot_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'synthetic', 'converted', 'pending_approval',"
            " ?, ?, ?, ?, ?)",
            (new_id, account_id, row["job_id"], row["draft_hash"], principal, now(),
             row["reason_code"], sha256_bytes(data), json.dumps(["APPROVAL_REQUIRED"]),
             digest_json({"codes": []}), sha256_bytes(stored), correction_id,
             row["snapshot_id"]))
        ws.conn.commit()
    except BaseException:
        ws.conn.rollback()
        path.unlink(missing_ok=True)
        raise
    ws.audit(principal, account_id, "convert_correction", new_id, "pending_approval")
    out = dict(ws.conn.execute("SELECT * FROM corrections WHERE correction_id = ?",
                               (new_id,)).fetchone())
    return {"ok": True, **correction_view(out), "derived_from": correction_id,
            "gate_report": report,
            "note": "Generic synthetic correction; a different operator must approve it "
                    "(approve-correction) before it enters the synthetic feedback ledger."}


def verify_converted_correction(ws: Workspace, row: dict[str, Any],
                                record: dict[str, Any]) -> list[str]:
    """Re-run the correction gates for approval (fails closed if the source is gone)."""
    try:
        source_text = _source_correction_text(ws, row["account_id"], row["derived_from"])
    except (OSError, ReplyOpsError):
        return ["SOURCE_UNAVAILABLE"]
    return sorted(_correction_gates(record.get("text", ""), source_text))


# ---- learning material ----------------------------------------------------------------------
def learning_eligible_snapshot(ws: Workspace, account_id: str, snapshot_id: str | None) -> bool:
    """Whether material drafted from ``snapshot_id`` may feed learning: an intact approved
    snapshot of an approved declared synthetic dataset, or of an approved *development*
    conversion whose manifest says ``learning_eligible``. Sealed-test, candidate, withdrawn,
    purged or unknown snapshots are not (fail closed)."""
    if not snapshot_id:
        return False
    row = ws.conn.execute(
        "SELECT s.*, i.input_class, i.stage, i.class_source FROM snapshots s"
        " JOIN imports i ON i.import_id = s.import_id"
        " WHERE s.snapshot_id = ? AND s.account_id = ?", (snapshot_id, account_id)).fetchone()
    if row is None or row["input_class"] != "synthetic" or row["stage"] != "approved":
        return False
    if ws.snapshot_problem(dict(row)) is not None:
        return False
    if row["class_source"] != "converted":
        return row["class_source"] == "explicit"
    conversion = ws.conn.execute("SELECT scope, status FROM conversions WHERE"
                                 " output_import_id = ?", (row["import_id"],)).fetchone()
    if conversion is None or (conversion["scope"], conversion["status"]) != (
            "development", "approved"):
        return False
    directory = ws.snapshot_dir(account_id, snapshot_id)
    return json.loads((directory / "manifest.json").read_bytes()).get("learning_eligible") is True


def _learning_sources(ws: Workspace, account_id: str) -> Iterable[tuple[Any, list[dict]]]:
    """``(snapshot, learning cases)`` per approved, non-withdrawn development conversion with an
    intact, learning-eligible snapshot, after the cross-import lineage contamination check.
    Sealed-test conversions are never selected (``scope = 'development'``)."""
    for conv in ws.conn.execute(
            "SELECT * FROM conversions WHERE account_id = ? AND scope = 'development'"
            " AND status = 'approved' ORDER BY conversion_id", (account_id,)).fetchall():
        snapshot_row = ws.snapshot_for_import(conv["output_import_id"])
        if snapshot_row is None or not learning_eligible_snapshot(
                ws, account_id, snapshot_row["snapshot_id"]):
            continue
        snapshot = ws.load_snapshot(account_id, snapshot_row["snapshot_id"])
        cases = [json.loads(x) for x in load_snapshot_extra(
            ws, snapshot, "cases.jsonl", "cases_digest").decode("utf-8").splitlines() if x]
        cases = [c for c in cases if c["split"] in splits.LEARNING_SPLITS]
        problem = lineage_contamination(ws, account_id, conv["source_import_id"], "development",
                                        {c["family"]: c["split"] for c in cases})
        if problem is not None:
            raise ReplyOpsError(problem, "A learning case's source thread is assigned to "
                                "another split elsewhere; nothing is returned.")
        yield snapshot, cases


def learning_cases(ws: Workspace, account_id: str) -> list[dict[str, Any]]:
    """The single read path for converted learning cases (what Phase 4 may optimize on):
    train/validation cases of approved, non-withdrawn development conversions with an intact,
    learning-eligible snapshot, after the cross-import lineage contamination check. Sealed
    test cases never appear here."""
    out: list[dict[str, Any]] = []
    for _snapshot, cases in _learning_sources(ws, account_id):
        out += cases
    return out


@dataclass(frozen=True)
class LearningExample:
    """One learning case with what the Phase 4 optimizer needs to run and score it: the
    approved development snapshot (for the point-in-time context) and the case's hidden
    synthetic reference reply (read only by the metric, never put in a prompt)."""

    case: dict[str, Any]
    snapshot: Any
    reference: EmailMessage


def learning_examples(ws: Workspace, account_id: str) -> list[LearningExample]:
    """:func:`learning_cases` with their snapshots and hidden references: the same selection
    (same function underneath), so the optimizer has no other route to converted data."""
    out: list[LearningExample] = []
    for snapshot, cases in _learning_sources(ws, account_id):
        references = {r["reference_id"]: EmailMessage.from_dict(r["message"]) for r in (
            json.loads(x) for x in load_snapshot_extra(
                ws, snapshot, "references.jsonl", "references_digest"
            ).decode("utf-8").splitlines() if x)}
        out += [LearningExample(case=c, snapshot=snapshot, reference=references[c["reference_id"]])
                for c in cases]
    return out


def load_snapshot_extra(ws: Workspace, snapshot: Any, name: str, digest_key: str) -> bytes:
    """A digest-checked extra snapshot file (``cases.jsonl``/``references.jsonl``)."""
    directory = ws.snapshot_dir(snapshot.account_id, snapshot.snapshot_id)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    row = ws.conn.execute("SELECT manifest_digest FROM snapshots WHERE snapshot_id = ?",
                          (snapshot.snapshot_id,)).fetchone()
    if row is None or sha256_bytes((directory / "manifest.json").read_bytes()) != row[
            "manifest_digest"]:
        raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY", "Snapshot manifest changed.")
    if digest_key not in manifest:
        raise ReplyOpsError("REPLAY_CASES_MISSING",
                            "Replay needs a converted dataset with case metadata and hidden "
                            "reference replies.")
    data = (directory / name).read_bytes()
    if sha256_bytes(data) != manifest[digest_key]:
        raise ReplyOpsError("SYNTHETIC_DATA_NOT_READY", f"Snapshot {name} changed.")
    return data


def snapshot_manifest(ws: Workspace, snapshot: Any) -> dict[str, Any]:
    directory = ws.snapshot_dir(snapshot.account_id, snapshot.snapshot_id)
    return json.loads((directory / "manifest.json").read_bytes())
