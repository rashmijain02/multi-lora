"""Gate-curated reply-training pairs in Workshop 2's two-field JSONL format.

One received Inbox item becomes ``{"conversation": str, "reply": str}`` when the gate admitted it
for drafting and its owner really replied. The format and validity rules follow Workshop 2
(``workshops/020-email-reply``), reimplemented here because workshops are independent projects:

* ``util/data.py`` ``validate_pair_fields``: both fields non-empty strings after ``strip()``;
  ``empty`` when either has no words; ``target_in_conversation`` when the reply has at least
  eight words and appears verbatim (word sequence) in the conversation.
* ``util/data.py`` ``load_pairs``: ``duplicate`` when the (conversation words, reply words) pair
  was seen before.
* ``util/data.py`` ``words`` / ``contains_text`` / ``QUOTE_START`` / ``quote_text``: word
  tokenization, quoted-history separators, and the signature/disclaimer cut-off.
* ``docs/020-email-reply/README.md``: the conversation is the visible thread preceding the
  reply, rendered newest message first as ``-----Original Message-----`` header blocks
  (From / Sent / To / Subject), and the reply is the authored body only, without trailing quoted
  history.

The curation is neurosymbolic: only mail the gate routed ``drafting`` can become training data, so
protected, bulk, automated, spoofed, over-limit, and human-only mail never does. The corpus text is
LLM-generated (Sinabis Oil, CC BY 4.0) and the gate's sender authentication is simulated.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKSHOP = Path(__file__).resolve().parents[2]
TRAINING_ROOT = WORKSHOP / "artifacts" / "training"
MAX_ANCESTORS = 5
LABEL = ("Corpus text is LLM-generated synthetic data (Sinabis Oil - Synthetic Email Dataset, "
         "CC BY 4.0); the gate's sender authentication is simulated.")
EXCLUSIONS = {
    "gate_not_drafting": "the gate did not admit this message for drafting",
    "no_owner_reply": "the owner never replied to this message (no Sent message whose "
                      "In-Reply-To is its Message-ID)",
    "empty": "the conversation or the cleaned reply has no words (Workshop 2 rule)",
    "target_in_conversation": "the reply (8+ words) already appears verbatim in the "
                              "conversation (Workshop 2 rule)",
    "duplicate": "the same conversation and reply were already exported (Workshop 2 rule)",
}

# Workshop 2, util/data.py
QUOTE_START = re.compile(
    r"(?im)^\s*(?:-{2,}\s*(?:original message|forwarded by).*|on .+ wrote:)\s*$")
SIG_CUT = re.compile(
    r"(?im)^[ \t]*(?:--[ \t]*$|confidentiality notice\b|this (?:e-mail|email) (?:and|is "
    r"intended)\b)")
# Corpus-specific separators and disclaimers in the four corpus languages (localized forms of
# the same markers; see corpus._QUOTE_RE and mailboxes._HISTORY_RE).
HISTORY = re.compile(r"(?m)^\s*(?:-{5,}|_{5,}|>)")
DISCLAIMER = re.compile(
    r"(?im)^[ \t]*(?:this (?:e-?mail|message) (?:and|is|may)\b|diese (?:e-?mail|nachricht)\b|"
    r"ce (?:courriel|message|mail)\b|questa (?:e-?mail|mail|comunicazione)\b|"
    r"confidential\b|vertraulich\b)")


def words(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[\w@.-]+", text.casefold()))


def contains_text(text: tuple[str, ...], excerpt: tuple[str, ...]) -> bool:
    return bool(excerpt) and f" {' '.join(excerpt)} " in f" {' '.join(text)} "


def validate_pair_fields(row: object) -> str | None:
    """Workshop 2's rule set; returns None when valid, else the reason code."""
    if not isinstance(row, dict) or any(
            not isinstance(row.get(key), str) for key in ("conversation", "reply")):
        return "malformed"
    quoted, answer = words(row["conversation"].strip()), words(row["reply"].strip())
    if not quoted or not answer:
        return "empty"
    if len(answer) >= 8 and contains_text(quoted, answer):
        return "target_in_conversation"
    return None


def strip_history(body: str) -> tuple[str, str]:
    """(own text, quoted history) split at the first history separator."""
    body = body or ""
    cuts = [m.start() for rx in (QUOTE_START, HISTORY) for m in [rx.search(body)] if m]
    if not cuts:
        return body, ""
    at = min(cuts)
    return body[:at], body[at:]


def clean_reply(body: str, sender_name: str = "") -> dict:
    """The authored reply text, with quoted history and the signature block removed."""
    from .viewer import _CLOSINGS

    own, history = strip_history(body)
    lines = own.splitlines()
    cut = None
    names = {sender_name.strip().casefold()} if sender_name.strip() else set()
    if "," in sender_name:
        last, first = (p.strip() for p in sender_name.split(",", 1))
        names.add(f"{first} {last}".casefold())
    for i in range(len(lines) - 1, max(-1, len(lines) - 15), -1):
        if lines[i].strip().casefold() in names:
            cut = i
            break
    if cut is None:
        m = SIG_CUT.search(own) or DISCLAIMER.search(own)
        if m:
            cut = own[:m.start()].count("\n")
    if cut is not None:
        j = cut - 1
        while j >= 0 and not lines[j].strip():
            j -= 1
        if j >= 0 and len(lines[j].strip()) <= 40 and _CLOSINGS.match(lines[j]):
            cut = j
    text = "\n".join(lines[:cut] if cut is not None else lines).strip()
    signature = "\n".join(lines[cut:]).strip() if cut is not None else ""
    return {"text": text, "signature": signature, "quoted_history": history.strip()}


def _addr_line(entries: Iterable[tuple[str, str]]) -> str:
    return "; ".join(f"{n} <{a}>" if n and a else (a or n) for n, a in entries)


def message_block(header: dict) -> str:
    """One Workshop 2 conversation block; the body without its own quoted history."""
    sender = header.get("from") or ""
    name = header.get("from_name") or ""
    frm = f"{name} <{sender}>" if name and sender else (sender or name)
    own, _ = strip_history(header.get("body") or "")
    return ("-----Original Message-----\n"
            f"From: {frm}\nSent: {header.get('date', '')}\n"
            f"To: {_addr_line(header.get('to') or [])}\n"
            + (f"Cc: {_addr_line(header['cc'])}\n" if header.get("cc") else "")
            + f"Subject: {header.get('subject', '')}\n\n{own.strip()}")


def conversation_text(received: dict, ancestors: list[dict]) -> str:
    """Newest first (Workshop 2 README): the received email, then its ancestors."""
    return "\n\n".join(message_block(h) for h in [received, *reversed(ancestors)])


def build_pair(
    received: dict,
    *,
    ancestors: list[dict],
    reply: dict | None,
    decision: dict | None,
    message_key: str,
    owner: str,
    reply_key: str | None = None,
    source_revision: str | None = None,
) -> dict:
    """Build the training example for one received Inbox item (or say why it is excluded).

    ``received``, ``ancestors`` (oldest first, at most five), and ``reply`` are header dicts as
    ``viewer.corpus_header`` returns them (with ``body``).
    """
    meta = {"message_key": message_key, "owner": owner, "reply_message_key": reply_key,
            "thread_depth": len(ancestors) + 1, "lang": received.get("lang"),
            "gate_route": (decision or {}).get("route"),
            "gate_rule": (decision or {}).get("deciding_rule"),
            "rule_version": (decision or {}).get("rule_version"),
            "source_revision": source_revision, "label": LABEL}
    out: dict[str, Any] = {"eligible": False, "exclusion": None, "record": None, "meta": meta,
                           "conversation_messages": [*ancestors, received], "reply": None}

    def exclude(code: str, reason: str | None = None) -> dict:
        out["exclusion"] = {"code": code, "reason": reason or EXCLUSIONS[code]}
        return out

    if decision is None or decision.get("route") != "drafting":
        route = (decision or {}).get("route") or "no decision"
        why = (decision or {}).get("reason") or EXCLUSIONS["gate_not_drafting"]
        return exclude("gate_not_drafting", f"gate route {route}: {why}")
    if reply is None:
        return exclude("no_owner_reply")
    cleaned = clean_reply(reply.get("body") or "", reply.get("from_name") or "")
    out["reply"] = {**reply, "cleaned": cleaned}
    record = {"conversation": conversation_text(received, ancestors).strip(),
              "reply": cleaned["text"].strip()}
    reason = validate_pair_fields(record)
    if reason == "malformed":
        return exclude("empty")
    if reason:
        return exclude(reason)
    out["eligible"] = True
    out["record"] = record
    return out


def dedup_key(record: dict) -> bytes:
    raw = " ".join(words(record["conversation"])) + "\x00" + " ".join(words(record["reply"]))
    return hashlib.sha256(raw.encode("utf-8")).digest()


def jsonl_line(record: dict) -> str:
    return json.dumps({"conversation": record["conversation"], "reply": record["reply"]},
                      ensure_ascii=False)


def output_path(tier: str, root: Path | None = None, scrub: str = "none") -> Path:
    name = "reply-pairs.jsonl" if scrub == "none" else f"reply-pairs.{scrub}.jsonl"
    return (root or TRAINING_ROOT) / tier / name


SCRUB_MODES = ("none", "placeholders", "fake")


def export(
    viewer: Any,
    *,
    owner: str | None = None,
    lang: str | None = None,
    limit: int | None = None,
    out_path: Path | None = None,
    progress: Callable[[str], None] = print,
    scrub: str = "none",
    scrubber: Any = None,
) -> dict:
    """Stream every received Inbox item in dataset order and write the eligible pairs.

    With ``scrub`` set to ``placeholders`` or ``fake``, each eligible pair is scrubbed through
    ``privacy.Scrubber`` (the shared ``synthdata`` library); pairs whose output fails the
    leakage gate are counted under ``pii_leak`` (per code as ``pii_leak:<CODE>``) and never
    written. Original values never reach the output files or the manifest.
    """
    import time

    if scrub not in SCRUB_MODES:
        raise ValueError(f"scrub must be one of {', '.join(SCRUB_MODES)}")
    tally = leak_codes = None
    if scrub != "none":
        from synthdata.report import Tally

        from . import privacy

        scrubber = scrubber or privacy.Scrubber(viewer)
        tally, leak_codes = Tally(), Counter()
    started = time.perf_counter()
    path = out_path or output_path(viewer.tier, scrub=scrub)
    path.parent.mkdir(parents=True, exist_ok=True)
    by_code: Counter = Counter()
    by_route: Counter = Counter()
    by_lang: Counter = Counter()
    eligible_by_lang: Counter = Counter()
    excluded_by_lang: dict[str, Counter] = {}
    seen: set[bytes] = set()
    digest = hashlib.sha256()
    examined = written = 0
    tmp = path.with_name(path.name + ".part")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        for item in viewer.iter_inbox(owner=owner, lang=lang):
            examined += 1
            by_route[item["route"] or "no decision"] += 1
            by_lang[item["lang"] or ""] += 1
            code = None
            if item["route"] != "drafting":
                code = "gate_not_drafting"
            else:
                pair = viewer.training_for(item, fetch_reason=False)
                record = pair.get("record")
                if pair["eligible"] and scrub != "none":
                    reply = {k: v for k, v in pair["reply"].items() if k != "cleaned"}
                    res = scrubber.scrub(pair["conversation_messages"], reply,
                                         scope_key=item["message_key"])
                    out = res["outputs"][scrub]
                    codes = res["leakage"][scrub]["codes"]
                    tally.add_scope(res["entity_map"], codes)
                    record = out.get("record")
                    if codes:
                        pair = {"eligible": False, "exclusion": {"code": "pii_leak"}}
                        leak_codes.update(f"pii_leak:{c}" for c in codes)
                    elif out.get("record_invalid"):
                        pair = {"eligible": False, "exclusion": {
                            "code": f"scrubbed_{out['record_invalid']}"}}
                if not pair["eligible"]:
                    code = pair["exclusion"]["code"]
                else:
                    key = dedup_key(record)
                    if key in seen:
                        code = "duplicate"
                    else:
                        seen.add(key)
                        line = jsonl_line(record) + "\n"
                        fh.write(line)
                        digest.update(line.encode("utf-8"))
                        written += 1
                        eligible_by_lang[item["lang"] or ""] += 1
            if code:
                by_code[code] += 1
                excluded_by_lang.setdefault(item["lang"] or "", Counter())[code] += 1
            if examined % 100_000 == 0:
                progress(f"  {examined:,} inbox items examined, {written:,} pairs "
                         f"({time.perf_counter() - started:.0f} s)")
            if limit is not None and written >= limit:
                break
    tmp.replace(path)
    manifest = {
        "schema": "reply-pairs-manifest/1", "tier": viewer.tier,
        "dataset": viewer.manifest.get("dataset"),
        "source_revision": viewer.manifest.get("revision"),
        "attribution": viewer.manifest.get("attribution"), "label": LABEL,
        "format": "Workshop 2 two-field JSONL {conversation, reply}",
        "order": "dataset row order, then owner (deterministic, no seed)",
        "filters": {"owner": owner, "lang": lang, "limit": limit},
        "complete": limit is None or written < limit,
        "counts": {"inbox_items_examined": examined, "pairs": written,
                   "excluded": sum(by_code.values())},
        "exclusions_by_code": dict(sorted(by_code.items())),
        "inbox_by_gate_route": dict(sorted(by_route.items())),
        "inbox_by_language": dict(sorted(by_lang.items())),
        "pairs_by_language": dict(sorted(eligible_by_lang.items())),
        "exclusions_by_language": {k: dict(sorted(v.items()))
                                   for k, v in sorted(excluded_by_lang.items())},
        "jsonl": path.name, "jsonl_sha256": digest.hexdigest(),
        "scrub": scrub,
        "privacy": _privacy_manifest(scrubber, tally, leak_codes) if scrub != "none" else None,
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "seconds": round(time.perf_counter() - started, 1),
    }
    manifest_path = path.with_name(path.name.removesuffix(".jsonl") + ".manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                             encoding="utf-8")
    manifest["manifest_path"] = manifest_path
    return manifest


def _privacy_manifest(scrubber: Any, tally: Any, leak_codes: Counter) -> dict:
    """Counts, codes, and versions only (no original values)."""
    from synthdata.report import detector_versions, presidio_status

    from .privacy import COVERAGE_NOTE

    return {"library": "synthdata (packages/synthdata)", "seed": "vrl-privacy-v1",
            "detectors": ["dictionary (corpus names, addresses, organizations)", "pattern"]
            + (["presidio (English only)"] if scrubber.presidio else []),
            "dictionary_entries": scrubber.entries, "presidio": presidio_status(),
            "versions": detector_versions(), "coverage_note": COVERAGE_NOTE,
            "pairs_scrubbed": tally.scopes, **{k: v for k, v in tally.as_dict().items()
                                               if k != "scopes"},
            "excluded_by_leak_code": dict(sorted(leak_codes.items()))}
