"""Stratified sample and the human labelling tool (research R13; FR-061).

The sample is drawn with a fixed, recorded seed from the mapped owners' received corpus mail,
stratified by owner x organization kind x language x single/thread/meeting. Labels are written
only by a human through ``vrl intake label``; this module never imports the gate and never shows
a route the gate chose. Until messages are labelled, evaluation reports them as unlabelled.
"""

from __future__ import annotations

import json
import random
import textwrap
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKSHOP = Path(__file__).resolve().parents[2]
LABELS_DIR = WORKSHOP / "fixtures" / "labels"
DEFAULT_SEED = 20261213
DEFAULT_SIZE = 800
ROUTE_KEYS = {"q": "quarantine", "h": "human", "o": "hold", "f": "file", "s": "summary",
              "d": "drafting"}


class LabelError(RuntimeError):
    """Missing prerequisite (exit 2); the message names the repair."""


def labels_path(tier: str, root: Path | None = None) -> Path:
    return (root or LABELS_DIR) / f"sinabis-{tier}.json"


def kind_of(facts: Mapping[str, Any]) -> str:
    if "calendar" in (facts.get("markers") or []):
        return "meeting"
    return "single" if int((facts.get("thread") or {}).get("size") or 1) <= 1 else "thread"


def stratum(facts: Mapping[str, Any]) -> str:
    return "|".join((facts.get("owner") or "", (facts.get("sender") or {}).get("org_kind") or "",
                     facts.get("lang") or "", kind_of(facts)))


def draw_sample(
    items: Iterable[Mapping[str, Any]],
    owners: Iterable[str],
    *,
    size: int = DEFAULT_SIZE,
    seed: int = DEFAULT_SEED,
) -> dict:
    """Seeded proportional stratified sample (at least one message per stratum)."""
    wanted = set(owners)
    strata: dict[str, list[str]] = defaultdict(list)
    for f in items:
        if (f.get("owner") in wanted and f.get("source") == "corpus"
                and f.get("folder", "Inbox") == "Inbox" and not f.get("duplicate_of")):
            strata[stratum(f)].append(f["message_key"])
    population = sum(len(v) for v in strata.values())
    rng = random.Random(seed)
    chosen: list[str] = []
    rows = []
    for name in sorted(strata):
        keys = sorted(strata[name])
        if population <= size:
            take = len(keys)
        else:
            take = max(1, round(len(keys) * size / population))
        picked = sorted(rng.sample(keys, min(take, len(keys))))
        chosen.extend(picked)
        rows.append({"stratum": name, "population": len(keys), "sampled": len(picked)})
    return {"seed": seed, "target_size": size, "population": population,
            "strata": rows, "message_keys": chosen}


def load_labels(tier: str, root: Path | None = None) -> dict:
    path = labels_path(tier, root)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def expectations(tier: str, root: Path | None = None) -> dict[str, dict]:
    """Hand-written labels as ``{message_key: {route, folder, reason, source}}``."""
    data = load_labels(tier, root)
    return {key: {"route": lab["expected_route"], "folder": lab.get("folder"),
                  "reason": lab.get("reason", ""), "source": "labelled-sample"}
            for key, lab in (data.get("labels") or {}).items()}


def render(facts: Mapping[str, Any], body: str, *, width: int = 100, max_lines: int = 40) -> str:
    """What the labeller sees: facts and text, never the gate's route."""
    sender = facts.get("sender") or {}
    rec = facts.get("recipients") or {}
    auth = facts.get("auth") or {}
    lines = [
        f"key: {facts['message_key']}   owner: {facts.get('owner')}   lang: {facts.get('lang')}"
        f"   date: {facts.get('date')}",
        f"from: {sender.get('name', '')} <{sender.get('address') or 'no address'}>   org kind: "
        f"{sender.get('org_kind')}   auth: {auth.get('result')}"
        f"{' (simulated)' if auth.get('simulated') else ''}",
        f"to: {', '.join(rec.get('to') or [])}   cc: {', '.join(rec.get('cc') or [])}   "
        f"recipients: {rec.get('count')} (external {rec.get('external_count')})",
        f"markers: {', '.join(facts.get('markers') or []) or 'none'}   thread: "
        f"{(facts.get('thread') or {}).get('position')}/{(facts.get('thread') or {}).get('size')}"
        f"   attachments: {', '.join(a['type'] for a in facts.get('attachments') or []) or 'none'}",
        f"subject: {facts.get('subject', '')}",
        "-" * min(width, 80),
    ]
    text = []
    for para in (body or "").splitlines():
        text.extend(textwrap.wrap(para, width) or [""])
    if len(text) > max_lines:
        text = text[:max_lines] + [f"... ({len(text) - max_lines} more lines)"]
    return "\n".join(lines + text)


def label_session(
    tier: str,
    sample: dict,
    fetch: Callable[[str], tuple[Mapping[str, Any], str]],
    *,
    labelled_by: str,
    revision: str,
    attribution: str,
    ai_assisted: bool = False,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    root: Path | None = None,
    limit: int | None = None,
) -> dict:
    """Interactive loop: show each unlabelled sampled message and record the human's label.

    Answers: q quarantine, h human, o hold, f file (asks for a folder), s summary, d drafting,
    k skip, x save and stop. The file is saved after every label.
    """
    if not labelled_by.strip():
        raise LabelError("labels need the labeller's name; pass --as NAME")
    path = labels_path(tier, root)
    data = load_labels(tier, root) or {
        "schema": "corpus-labels/1",
        "tier": tier,
        "revision": revision,
        "attribution": attribution,
        "seed": sample["seed"],
        "strata": sample["strata"],
        "message_keys": sample["message_keys"],
        "note": "Expected routes written by humans with `vrl intake label`; IDs and routes only, "
                "no message text.",
        "labels": {},
    }
    if data.get("seed") != sample["seed"] or data.get("message_keys") != sample["message_keys"]:
        raise LabelError(f"{path} was drawn from a different sample; keep it or move it aside")
    labels = data["labels"]
    todo = [k for k in data["message_keys"] if k not in labels]
    done = 0
    out(f"{len(labels)} of {len(data['message_keys'])} labelled; {len(todo)} to go. "
        "Answer q/h/o/f/s/d (quarantine, human, hold, file, summary, drafting), k skip, x stop.")
    for key in todo:
        if limit is not None and done >= limit:
            break
        facts, body = fetch(key)
        out("\n" + render(facts, body))
        answer = ask("expected route> ").strip().lower()
        if answer == "x":
            break
        if answer not in ROUTE_KEYS:
            continue
        route = ROUTE_KEYS[answer]
        folder = ask("folder> ").strip() if route == "file" else None
        reason = ask("reason> ").strip()
        labels[key] = {"message_key": key, "expected_route": route, "folder": folder or None,
                       "reason": reason, "labelled_by": labelled_by.strip(),
                       "labelled_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "ai_assisted": bool(ai_assisted)}
        done += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"labelled_now": done, "labelled_total": len(labels),
            "sample_size": len(data["message_keys"]), "path": str(path)}


expected_routes = expectations
