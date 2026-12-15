"""PII scrubbing for Workshop 10 data through the shared library ``packages/synthdata``.

This module is only the adapter. It builds the corpus dictionary (every name and address in the
corpus From/To/Cc, the mailbox owners, and the organizations in
``policies/intake/organizations.json``) and picks the detectors. Then it calls ``synthdata`` to
produce two outputs side by side for a conversation: typed placeholders (``{PERSON_1}``) and
consistent fake values. The leakage gate runs on both. The design follows Workshop 9's
pipeline (``docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md``); see ``packages/synthdata``.

``synthdata`` is an optional extra (``uv sync --extra privacy``). Everything is imported lazily, so
the viewer and the CLI keep working without it and report the install hint instead.
Original values stay inside this process: they are shown only in the loopback viewer and never
written to exported files or manifests.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from collections import Counter
from typing import Any

from .trainpairs import clean_reply, conversation_text, jsonl_line, validate_pair_fields

INSTALL_HINT = "privacy extra not installed: uv sync --extra privacy"
SEED = "vrl-privacy-v1"
MODES = ("placeholders", "fake")
COVERAGE_NOTE = ("Presidio (English spaCy model) runs on English messages only. Messages in "
                 "other languages are scrubbed by the corpus dictionary and pattern detectors "
                 "alone, so unknown names there can be missed.")


def status() -> dict:
    try:
        import synthdata  # noqa: F401
        from synthdata import presidio
        from synthdata.render import faker_available
    except ImportError:
        return {"available": False, "reason": INSTALL_HINT, "presidio": None, "faker": False}
    reason = presidio.unavailable_reason()
    return {"available": True, "reason": None, "faker": faker_available(),
            "presidio": {"available": reason is None, "reason": reason, "languages": ["en"]}}


class PrivacyUnavailable(RuntimeError):
    pass


def _brands(names: list[str]) -> list[str]:
    """Leading words shared by several organization names (a group brand such as a holding)."""
    first = Counter(n.split()[0] for n in names if n.split())
    return sorted(w for w, k in first.items() if k >= 2 and len(w) >= 5 and w[0].isupper())


TEAM_SUFFIXES = frozenset({"team", "office", "desk", "support", "helpdesk", "service",
                           "services", "department", "admin"})


def _fold(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(ch))


class _RoleNames:
    """Corpus display names that are job titles or team mailboxes, not people.

    The corpus puts role lines ("Project Controls Lead", "Analyste cybersecurite") and team
    names ("IT Security Team") in some name fields. As PERSON dictionary entries they make the
    scrubber replace ordinary words such as "lead", so they are left out. The role vocabulary is
    the generator's own ``ROLE_LABELS`` (en/de/fr/it), read through ``mailboxes``.
    """

    def __init__(self) -> None:
        from .mailboxes import _role_index

        self.labels = {_fold(k) for k in _role_index()}
        self.words = {w for label in self.labels
                      for w in re.split(r"[\s:/-]+", label) if w}

    def __call__(self, name: str) -> bool:
        tokens = [t for t in re.split(r"[\s,]+", _fold(name)) if t]
        if sum(ch.isalpha() for ch in name) < 3 or not tokens:
            return True
        if _fold(name).strip() in self.labels or tokens[-1] in TEAM_SUFFIXES:
            return True
        return all(t in self.words for t in tokens)


class Scrubber:
    """Corpus dictionary + detectors, built once per viewer (read-only on the viewer index)."""

    def __init__(self, viewer: Any, *, use_presidio: bool = True) -> None:
        st = status()
        if not st["available"]:
            raise PrivacyUnavailable(INSTALL_HINT)
        from synthdata import DictEntry, DictionaryDetector, PatternDetector

        from .orgs import DEFAULT_PATH

        started = time.perf_counter()
        is_role = _RoleNames()
        entries = []
        named = set()
        self.skipped_role_names = 0
        for addr, name in viewer.idx.execute("SELECT address, name FROM people"):
            pid = None
            if name and is_role(name):
                self.skipped_role_names += 1
            elif name:
                # Keyed by name, so one person with several addresses stays one entity.
                pid = "name:" + " ".join(name.casefold().replace(",", " , ").split())
                if pid not in named:
                    named.add(pid)
                    entries.append(DictEntry("PERSON", name, canonical_id=pid))
            entries.append(DictEntry("EMAIL", addr, canonical_id=addr, owner=pid))
        for (name,) in viewer.idx.execute("SELECT name FROM people_name_only"):
            if is_role(name):
                self.skipped_role_names += 1
                continue
            pid = "name:" + " ".join(name.casefold().replace(",", " , ").split())
            if len(name.replace(",", " ").split()) >= 2 and pid not in named:
                named.add(pid)
                entries.append(DictEntry("PERSON", name, canonical_id=pid))
        orgs = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))["organizations"]
        for org in orgs:
            entries.append(DictEntry("ORG", org["name"], canonical_id=org["domain"]))
            entries.append(DictEntry("DOMAIN", org["domain"], canonical_id=org["domain"],
                                     owner=org["domain"]))
        for brand in _brands([o["name"] for o in orgs]):
            entries.append(DictEntry("ORG", brand, canonical_id="brand:" + brand.lower()))
        self.dictionary = DictionaryDetector(entries)
        self.patterns = PatternDetector()
        self.presidio = None
        if use_presidio and st["presidio"]["available"]:
            from synthdata.presidio import PresidioDetector

            self.presidio = PresidioDetector()
        self.entries = len(entries)
        self.build_seconds = round(time.perf_counter() - started, 2)

    @property
    def body_detectors(self) -> list:
        return [self.dictionary, self.patterns] + ([self.presidio] if self.presidio else [])

    @property
    def header_detectors(self) -> list:
        return [self.dictionary, self.patterns]

    # ------------------------------------------------------------------ one conversation

    def scrub(self, messages: list[dict], reply: dict | None, *, scope_key: str,
              build_record: bool = True) -> dict:
        """Scrub a thread (``messages`` oldest first, the received email last) and its reply.

        Returns, per mode, scrubbed header dicts, the scrubbed JSONL record (when ``reply`` is
        given), highlight values, and the leakage verdict; plus the entity table (with originals,
        for the local viewer only) and counts.
        """
        from synthdata import EntityMap, FakeRenderer, build_index, check, detect
        from synthdata import fake as render_fake
        from synthdata import placeholders as render_placeholders

        t0 = time.perf_counter()
        emap = EntityMap(scope_key)
        allmsgs = [*messages, *([reply] if reply else [])]
        # Headers first, so participants are known (and numbered) before the bodies.
        header_fields: list[tuple[int, str, int | None, str]] = []
        for mi, h in enumerate(allmsgs):
            header_fields.append((mi, "from_name", None, h.get("from_name") or ""))
            header_fields.append((mi, "from", None, h.get("from") or ""))
            for kind in ("to", "cc"):
                for ri, (name, addr) in enumerate(h.get(kind) or []):
                    header_fields.append((mi, f"{kind}_name", ri, name or ""))
                    header_fields.append((mi, kind, ri, addr or ""))
        hdet = detect([f[3] for f in header_fields], self.header_detectors, entity_map=emap,
                      langs=[allmsgs[f[0]].get("lang") for f in header_fields])
        body_texts, body_langs = [], []
        for h in allmsgs:
            body_texts += [h.get("subject") or "", h.get("body") or ""]
            body_langs += [h.get("lang"), h.get("lang")]
        bdet = detect(body_texts, self.body_detectors, entity_map=emap, langs=body_langs)
        renderer = FakeRenderer(emap, seed=SEED)
        outputs: dict[str, Any] = {}
        for mode in MODES:
            def render(text, spans, _mode=mode):
                if _mode == "placeholders":
                    return render_placeholders(text, spans, emap)
                return render_fake(text, spans, emap, renderer=renderer)

            marks: set[str] = set()
            scrubbed = [dict(h, to=[list(x) for x in h.get("to") or []],
                             cc=[list(x) for x in h.get("cc") or []]) for h in allmsgs]
            for (mi, field, ri, text), spans in zip(header_fields, hdet.spans, strict=True):
                r = render(text, spans)
                marks |= {r.text[x.start:x.end] for x in r.replacements}
                if ri is None:
                    scrubbed[mi][field] = r.text
                else:
                    kind, part = (field.split("_")[0], 0 if field.endswith("_name") else 1)
                    scrubbed[mi][kind][ri][part] = r.text
            for mi in range(len(allmsgs)):
                for fi, field in enumerate(("subject", "body")):
                    k = mi * 2 + fi
                    r = render(body_texts[k], bdet.spans[k])
                    marks |= {r.text[x.start:x.end] for x in r.replacements}
                    scrubbed[mi][field] = r.text
            for h in scrubbed:
                h["to"] = [tuple(x) for x in h["to"]]
                h["cc"] = [tuple(x) for x in h["cc"]]
            out: dict[str, Any] = {"messages": scrubbed[:len(messages)],
                                   "reply": scrubbed[len(messages)] if reply else None,
                                   "marks": sorted(m for m in marks if m)}
            if reply is not None and build_record:
                cleaned = clean_reply(out["reply"]["body"], out["reply"].get("from_name") or "")
                record = {"conversation": conversation_text(scrubbed[len(messages) - 1],
                                                            scrubbed[:len(messages) - 1]).strip(),
                          "reply": cleaned["text"].strip()}
                out["record"] = record
                out["record_invalid"] = validate_pair_fields(record)
                out["reply_cleaned"] = cleaned["text"]
            outputs[mode] = out
        index = build_index([*body_texts, *(f[3] for f in header_fields)], entity_map=emap)
        fakes = renderer.fakes()
        leak = {}
        for mode in MODES:
            o = outputs[mode]
            texts = [f"{h.get('from_name')} {h.get('from')} "
                     + " ".join(f"{n} {a}" for n, a in [*h["to"], *h["cc"]])
                     + f"\n{h.get('subject')}\n{h.get('body')}"
                     for h in [*o["messages"], *([o["reply"]] if o["reply"] else [])]]
            if o.get("record"):
                texts += [o["record"]["conversation"], o["record"]["reply"]]
            ignore = list(fakes.values()) + o["marks"] if mode == "fake" else []
            res = check(texts, index, ignore=ignore)
            codes = dict(res.codes)
            if self.presidio is not None:
                from synthdata.presidio import high_risk_codes

                en = [t for t, h in zip(texts, [*o["messages"], *([o["reply"]] if o["reply"]
                                                               else [])], strict=False)
                      if (h.get("lang") or "en") == "en"]
                if o.get("record") and (allmsgs[-1].get("lang") or "en") == "en":
                    en += [o["record"]["conversation"], o["record"]["reply"]]
                codes.update(high_risk_codes(en, ignore=set(ignore)))
            leak[mode] = {"passed": not codes, "codes": codes, "by_type": res.by_type}
        langs = Counter((h.get("lang") or "en") for h in allmsgs)
        return {
            "scope_key": scope_key, "outputs": outputs, "leakage": leak,
            "entities": emap.table(include_originals=True, fakes=fakes),
            "counts_by_type": emap.counts_by_type(), "entity_map": emap,
            "stats": dict(emap.stats), "languages": dict(langs),
            "presidio_used": self.presidio is not None,
            "presidio_covered_messages": sum(n for lang, n in langs.items() if lang == "en")
            if self.presidio else 0,
            "coverage_note": COVERAGE_NOTE,
            "seconds": round(time.perf_counter() - t0, 3),
        }


def jsonl(record: dict | None) -> str | None:
    return jsonl_line(record) if record else None


def leak_codes(result: dict, mode: str) -> list[str]:
    return sorted(result["leakage"][mode]["codes"])


def has_original(text: str, originals: list[str]) -> bool:
    """True if any original value (3+ chars) appears verbatim (used by tests and the export)."""
    return any(o and len(o) >= 3 and re.search(re.escape(o), text) for o in originals)
