"""Parse RFC 5322 ``.eml`` files of the mini-mailbox into message facts (no model involved)."""

from __future__ import annotations

import email
import re
from email import policy
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from .facts import (
    LANGS,
    MINI_MAILBOX,
    ORG_KINDS,
    Attachment,
    FactsError,
    MessageFacts,
    domain_of,
    external_count,
    iso_utc,
    normalize_address,
)
from .orgs import Orgs, load_orgs

NO_REPLY = re.compile(r"(?:^|[._+-])(?:no-?reply|do-?not-?reply|mailer-daemon)(?:$|[._+-])")
HISTORY_SEPARATORS = re.compile(
    r"^\s*(?:-{2,}\s*(?:original message|forwarded message|ursprüngliche nachricht|"
    r"weitergeleitete nachricht|message d'origine|message transféré|messaggio originale|"
    r"messaggio inoltrato)\s*-{2,}"
    r"|on .{1,200} wrote:|am .{1,200} schrieb .{0,200}:|le .{1,200} a écrit\s*:"
    r"|il .{1,200} ha scritto\s*:)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
QUOTE_LINE = re.compile(r"^>", re.MULTILINE)
_TAG = re.compile(r"<[^>]+>")


def _addresses(msg: EmailMessage, name: str) -> list[tuple[str, str]]:
    values = msg.get_all(name, [])
    return [(display, normalize_address(addr)) for display, addr in getaddresses(
        [str(value) for value in values]) if addr]


def attachment_type(filename: str, content_type: str) -> str:
    name = (filename or "").lower()
    ctype = (content_type or "").lower()
    if name.endswith(".pdf") or ctype == "application/pdf":
        return "pdf"
    if name.endswith(".docx") or "wordprocessingml" in ctype:
        return "docx"
    if name.endswith(".xlsx") or "spreadsheetml" in ctype:
        return "xlsx"
    if name.endswith(".ics") or ctype == "text/calendar":
        return "ics"
    return "other"


def _auth_result(msg: EmailMessage) -> str:
    results = []
    for header in msg.get_all("Authentication-Results", []):
        found = re.search(r"\bdmarc\s*=\s*([a-z]+)", str(header), re.IGNORECASE)
        if found:
            value = found.group(1).lower()
            results.append(value if value in ("pass", "none") else "fail")
    if not results:
        return "none"
    if "fail" in results:
        return "fail"
    return "pass" if all(r == "pass" for r in results) else "none"


def _decode(part: EmailMessage) -> str:
    try:
        content = part.get_content()
    except (LookupError, ValueError):
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", errors="replace")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")
    return content if isinstance(content, str) else str(content)


def parse_message(msg: EmailMessage, *, owner: str, key: str, folder: str = "Inbox",
                  orgs: Orgs | None = None, source: str = "mini") -> tuple[MessageFacts, str]:
    orgs = orgs or load_orgs()
    for header in ("From", "Date", "Message-ID"):
        if msg.get(header) is None:
            raise FactsError(f"{key}: missing required header {header}.")
    senders = _addresses(msg, "From")
    sender_name, sender_address = senders[0] if senders else ("", "")
    if not senders:
        sender_name = str(msg.get("From", "")).strip()
    sender_domain = domain_of(sender_address)
    to = [addr for _, addr in _addresses(msg, "To")]
    cc = [addr for _, addr in _addresses(msg, "Cc")]
    try:
        date = iso_utc(parsedate_to_datetime(str(msg["Date"])))
    except (TypeError, ValueError) as exc:
        raise FactsError(f"{key}: unparsable Date header.") from exc

    lang = str(msg.get("Content-Language", "en")).strip().lower()[:2] or "en"
    if lang not in LANGS:
        raise FactsError(f"{key}: Content-Language {lang!r} must be one of {', '.join(LANGS)}.")

    markers: set[str] = set()
    if msg.get("List-Id") is not None or msg.get("List-Unsubscribe") is not None:
        markers.add("list")
    if str(msg.get("Precedence", "")).strip().lower() in ("bulk", "list", "junk"):
        markers.add("bulk")
    auto = str(msg.get("Auto-Submitted", "")).strip().lower()
    if auto == "auto-replied":
        markers.add("auto-reply")
    elif auto and auto != "no":
        markers.add("auto-submitted")
    if NO_REPLY.search(sender_address.split("@", 1)[0]):
        markers.add("no-reply")

    ctype = msg.get_content_type()
    inspectable = str(msg.get("X-VRL-Inspectable", "true")).strip().lower() != "false"
    if ctype in ("multipart/encrypted", "application/pkcs7-mime", "application/x-pkcs7-mime"):
        inspectable = False
    if ctype == "multipart/report" and msg.get_param("report-type") == "delivery-status":
        markers.add("delivery-failure")

    texts: list[str] = []
    html: list[str] = []
    attachments: list[Attachment] = []
    calendar_method = None
    for part in msg.walk():
        part_type = part.get_content_type()
        if part.is_multipart():
            continue
        if part_type == "message/delivery-status":
            markers.add("delivery-failure")
            continue
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        if part_type == "text/calendar":
            markers.add("calendar")
            content = _decode(part)
            method = part.get_param("method") or ""
            found = re.search(r"^METHOD:\s*(\w+)", content, re.MULTILINE | re.IGNORECASE)
            method = (found.group(1) if found else str(method)).upper()
            if method in ("REQUEST", "REPLY", "CANCEL"):
                calendar_method = method
        if filename or disposition == "attachment":
            payload = part.get_payload(decode=True) or b""
            attachments.append(Attachment(attachment_type(filename or "", part_type),
                                          len(payload)))
            continue
        if part_type == "text/plain":
            texts.append(_decode(part))
        elif part_type == "text/html":
            html.append(_TAG.sub(" ", _decode(part)))
    body = "\n".join(texts) if texts else "\n".join(html)
    body = body.replace("\r\n", "\n")

    references = str(msg.get("References", "")).split()
    in_reply_to = str(msg.get("In-Reply-To", "")).strip() or None
    position = len(references) + 1 if references else (2 if in_reply_to else 1)

    forwarded = msg.get("X-VRL-Forwarded-From")
    forwarded_from = None
    if forwarded:
        parsed = getaddresses([str(forwarded)])
        forwarded_from = normalize_address(parsed[0][1]) if parsed and parsed[0][1] else None

    org_kind = orgs.kind(sender_domain)
    override = str(msg.get("X-VRL-Org-Kind", "")).strip().lower()
    if override in ORG_KINDS:
        org_kind = override

    build = str(msg.get("X-VRL-Build", "")).strip() or None
    subject = str(msg.get("Subject", "")).strip()

    facts = MessageFacts(
        message_key=key,
        owner=owner,
        source=source,
        date=date,
        folder=folder,
        scenario=str(msg.get("X-VRL-Scenario", "")).strip() or None,
        lang=lang,
        subject=subject,
        sender_address=sender_address,
        sender_name=str(sender_name or ""),
        sender_domain=sender_domain,
        sender_org_kind=org_kind,
        recipients_to=tuple(to),
        recipients_cc=tuple(cc),
        recipients_count=len(to) + len(cc),
        external_count=external_count(to + cc, sender_domain, orgs),
        auth_result=_auth_result(msg),
        auth_simulated=False,
        markers=frozenset(markers),
        thread_position=position,
        thread_size=position,
        in_reply_to=in_reply_to,
        calendar_method=calendar_method,
        has_quoted_history=bool(QUOTE_LINE.search(body) or HISTORY_SEPARATORS.search(body)),
        forwarded_from=forwarded_from,
        attachments=tuple(attachments),
        inspectable=inspectable,
        size_chars=len(body),
        size_words=len(body.split()),
        build_id=build,
        body=body,
    )
    return facts, body


def parse_eml_bytes(data: bytes, *, owner: str, key: str, folder: str = "Inbox",
                    orgs: Orgs | None = None, source: str = "mini") -> tuple[MessageFacts, str]:
    msg = email.message_from_bytes(data, policy=policy.default)
    return parse_message(msg, owner=owner, key=key, folder=folder, orgs=orgs, source=source)


def facts_from_eml(path: Path, *, owner: str, key: str,
                   orgs: Orgs | None = None) -> tuple[MessageFacts, str]:
    path = Path(path)
    return parse_eml_bytes(path.read_bytes(), owner=owner, key=key, folder=path.parent.name,
                           orgs=orgs)


def mini_owners(root: Path | None = None) -> list[str]:
    base = Path(root) if root else MINI_MAILBOX
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir() if p.is_dir() and any(p.glob("*/*.eml")))


def load_mini_mailbox(owner: str | None = None, *,
                      root: Path | None = None) -> list[tuple[MessageFacts, str]]:
    base = Path(root) if root else MINI_MAILBOX
    owners = [owner] if owner else mini_owners(base)
    orgs = load_orgs()
    out = []
    for name in owners:
        for path in sorted((base / name).glob("*/*.eml")):
            out.append(facts_from_eml(path, owner=name, key=f"mini:{name}:{path.stem}",
                                      orgs=orgs))
    return out
