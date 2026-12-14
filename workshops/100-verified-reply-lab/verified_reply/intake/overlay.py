"""Overlay: hand-written scenario messages injected into corpus mailboxes (FR-060, research R14).

Templates (``fixtures/overlay/templates/*.json``, schema ``overlay-template/1``) carry the headers,
body, and expected route of each message. Injection is deterministic: each template gets an anchor
date spread evenly across each mapped owner's active window (inside the tier's window), and its
messages follow at their fixed offsets, so
the same tier always yields the same overlay. Every injected message is marked as overlay and
keeps the expected route written with its template.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from typing import Any

WORKSHOP = Path(__file__).resolve().parents[2]
TEMPLATES = WORKSHOP / "fixtures" / "overlay" / "templates"
SCHEMA = "overlay-template/1"
_PLACEHOLDER = re.compile(r"\{(owner_address|owner_name|owner_first|owner_id|internal_domain|"
                          r"date)\}")


class OverlayError(ValueError):
    """An overlay template is invalid."""


LANGS = ("en", "de", "fr", "it")


def template_id(template: dict) -> str:
    return str(template.get("template_id") or template.get("id"))


def load_templates(root: Path | None = None) -> list[dict]:
    base = root or TEMPLATES
    out = []
    for path in sorted(base.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("schema") != SCHEMA:
            raise OverlayError(f"{path.name}: schema must be {SCHEMA}")
        raw.setdefault("template_id", path.stem)
        out.append(raw)
    return out


def _fill(value: Any, ctx: dict[str, str]) -> Any:
    if isinstance(value, str):
        return _PLACEHOLDER.sub(lambda m: ctx.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [_fill(v, ctx) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, ctx) for k, v in value.items()}
    return value


def _expected(msg: dict, template: dict) -> dict:
    exp = msg.get("expected") or {}
    if exp.get("route") is None:
        raise OverlayError(f"template {template_id(template)}: message {msg.get('id')} needs an "
                           "expected route")
    return {"route": exp["route"], "folder": exp.get("folder"), "reason": exp.get("reason", "")}


def _localized(value: Any, lang: str) -> tuple[str, str]:
    """Pick the message language; returns (text, language actually used)."""
    if isinstance(value, dict):
        if lang in value:
            return value[lang], lang
        first = next(iter(value))
        return value[first], first
    return str(value or ""), lang


def _email(msg: dict, date: datetime, ctx: dict[str, str], lang: str) -> EmailMessage:
    """Render one template message; header placeholders use a quoted display name."""
    header_ctx = {**ctx, "owner_name": '"' + ctx["owner_name"].replace('"', "") + '"'}
    headers = _fill(dict(msg.get("headers") or {}), header_ctx)
    subject, used = _localized(_fill(msg.get("subject", ""), ctx), lang)
    body, _ = _localized(_fill(msg.get("body", ""), ctx), used)
    em = EmailMessage(policy=policy.default)
    headers.setdefault("To", header_ctx["owner_name"] + f" <{ctx['owner_address']}>")
    for name, value in headers.items():
        if name.lower() not in ("date", "subject", "content-language"):
            em[name] = value
    em["Subject"] = subject
    em["Date"] = format_datetime(date)
    if "Message-ID" not in em:
        em["Message-ID"] = f"<{ctx['key_slug']}@overlay.vrl.invalid>"
    em.set_content(body, charset="utf-8")
    if msg.get("mime") == "delivery-status":
        em.add_attachment("Reporting-MTA: dns; mx.example\nAction: failed\nStatus: 5.1.1\n",
                          filename="details.txt")
        em.set_type("multipart/report")
        em.set_param("report-type", "delivery-status")
    for att in msg.get("attachments") or []:
        maintype, _, subtype = att.get("content_type", "application/octet-stream").partition("/")
        em.add_attachment(str(att.get("content", "placeholder")).encode("utf-8"),
                          maintype=maintype, subtype=subtype or "octet-stream",
                          filename=att.get("filename", "file"))
    # set_content drops Content-* headers, so the language is stamped last.
    em["Content-Language"] = used
    return em


def _anchor(window: tuple[datetime, datetime], i: int, n: int) -> datetime:
    start, end = window
    span = max((end - start).total_seconds(), 3600.0)
    return (start + timedelta(seconds=span * (i + 1) / (n + 1))).replace(microsecond=0)


def inject(
    tier: str,
    persons: list[dict],
    story: dict[str, str | None],
    *,
    orgs: Any = None,
    templates: Iterable[dict] | None = None,
    state_root: Path | None = None,
    internal_domain: str = "sinabis-oil.com",
) -> dict:
    """Build overlay messages for every mapped owner and record their expectations.

    Template ``t`` (sorted by id) is anchored at ``t+1`` / ``n+1`` of each owner's active window
    (inside the tier's window, so mail never arrives outside the owner's employment); each
    message adds its ``date_offset_minutes``. Languages rotate over en/de/fr/it per owner and
    message, so every language appears; expected routes do not depend on language.
    """
    from .eml import parse_message
    from .mailboxes import tier_state_dir

    templates = sorted(load_templates() if templates is None else templates, key=template_id)
    by_id = {p["person_id"]: p for p in persons}
    owners = [(role, by_id[pid]) for role, pid in story.items() if pid]
    dates = [p["active_from"] for p in persons] + [p["active_to"] for p in persons]
    if not dates:
        raise OverlayError("no mailbox owners to inject overlay into")
    window = (datetime.fromisoformat(min(dates).replace("Z", "+00:00")),
              datetime.fromisoformat(max(dates).replace("Z", "+00:00")))
    injected = []
    expected: dict[str, dict] = {}
    records = []
    for ti, template in enumerate(templates):
        tid = template_id(template)
        for oi, (_role, person) in enumerate(owners):
            own = (datetime.fromisoformat(person["active_from"].replace("Z", "+00:00")),
                   datetime.fromisoformat(person["active_to"].replace("Z", "+00:00")))
            anchor = _anchor(own, ti, len(templates))
            for mi, msg in enumerate(template.get("messages") or []):
                mid = re.sub(r"[^a-z0-9_.-]", "-", str(msg.get("id") or f"{tid}-{mi + 1:02d}")
                             .lower())
                key = f"{tier}:{person['person_id']}:ov-{mid}"
                name = person.get("display_name") or person["person_id"]
                first = name.split(",")[-1].strip().split(" ")[0] if name else ""
                date = anchor + timedelta(minutes=float(msg.get("date_offset_minutes", 0)))
                ctx = {"owner_address": person["address"], "owner_name": name,
                       "owner_first": first, "owner_id": person["person_id"],
                       "internal_domain": internal_domain,
                       "date": date.strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "key_slug": re.sub(r"[^a-z0-9.-]", "-", key.lower())}
                em = _email(msg, date.astimezone(UTC), ctx, LANGS[(oi + mi + ti) % len(LANGS)])
                em["X-VRL-Scenario"] = template.get("scenario") or tid
                em["X-VRL-Overlay"] = tid
                facts, body = parse_message(em, owner=person["person_id"], key=key,
                                            folder="Inbox", orgs=orgs, source="overlay")
                exp = {**_expected(msg, template), "source": "overlay", "template": tid}
                expected[key] = exp
                fdict = facts.to_dict()
                injected.append({"facts": fdict, "body": body})
                records.append({"facts": fdict, "body": body, "expected": exp,
                                "header": _header(em, body)})
    state = tier_state_dir(tier, state_root)
    state.mkdir(parents=True, exist_ok=True)
    (state / "overlay.json").write_text(json.dumps({
        "schema": "overlay-injected/1", "tier": tier,
        "note": "Hand-written overlay messages with expected routes written with the template.",
        "messages": records,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (state / "overlay-expected-routes.json").write_text(json.dumps({
        "schema": "expected-routes/1", "source": "overlay-templates", "messages": expected,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"count": len(injected), "templates": [template_id(t) for t in templates],
            "owners": [p["person_id"] for _, p in owners],
            "window": [window[0].isoformat(), window[1].isoformat()], "messages": injected}


def _header(em: EmailMessage, body: str) -> dict:
    from email.utils import getaddresses, parsedate_to_datetime

    def addrs(name: str) -> list[tuple[str, str]]:
        return [(n, a.lower()) for n, a in getaddresses([str(v) for v in em.get_all(name, [])])]

    frm = addrs("From")
    return {
        "from": frm[0][1] if frm else "", "from_name": frm[0][0] if frm else "",
        "to": addrs("To"), "cc": addrs("Cc"), "subject": str(em.get("Subject", "")),
        "date": parsedate_to_datetime(str(em["Date"])).astimezone(UTC).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "message_id": str(em.get("Message-ID", "")).strip("<>"),
        "in_reply_to": str(em.get("In-Reply-To", "")).strip("<>") or None,
        "lang": str(em.get("Content-Language", "en")),
        "extra_headers": {k: str(v) for k, v in em.items()
                          if k.lower() not in ("from", "to", "cc", "subject", "date",
                                               "message-id", "in-reply-to", "content-type",
                                               "content-transfer-encoding", "mime-version",
                                               "content-language")},
    }


def load_injected(tier: str, state_root: Path | None = None) -> list[dict]:
    from .mailboxes import tier_state_dir

    path = tier_state_dir(tier, state_root) / "overlay.json"
    if not path.exists():
        return []
    out = []
    for rec in json.loads(path.read_text(encoding="utf-8"))["messages"]:
        rec["headers"] = rec["header"].pop("extra_headers", {})
        out.append(rec)
    return out


def expectations(tier: str, state_root: Path | None = None) -> dict[str, dict]:
    """Overlay expectations as ``{message_key: {route, folder, reason, source}}``."""
    from .mailboxes import tier_state_dir

    path = tier_state_dir(tier, state_root) / "overlay-expected-routes.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))["messages"]


expected_routes = expectations
