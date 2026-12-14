"""Message facts: the only thing the intake gate reads when it routes a message.

Facts are derived deterministically from headers and structure (never from a model). Bodies are
kept apart from facts in the store; ``MessageFacts.body`` exists only so that ``body.words``
rules can be evaluated in memory and is excluded from ``to_dict()`` unless asked for.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKSHOP = Path(__file__).resolve().parents[2]
MINI_MAILBOX = WORKSHOP / "fixtures" / "mailbox-mini"

ROUTES = ("quarantine", "human", "hold", "file", "summary", "drafting")  # strictest first
ADMITTED_ROUTES = ("drafting", "summary")
MARKERS = (
    "list", "bulk", "auto-submitted", "auto-reply", "delivery-failure", "no-reply", "calendar",
)
AUTOMATED_MARKERS = MARKERS[:-1]
LANGS = ("en", "de", "fr", "it")
ORG_KINDS = ("internal", "group", "supplier", "authority", "customer", "external-unknown")
AUTH_RESULTS = ("pass", "fail", "none")
SOURCES = ("corpus", "overlay", "mini")
ATTACHMENT_TYPES = ("pdf", "docx", "xlsx", "ics", "other")
CALENDAR_METHODS = ("REQUEST", "REPLY", "CANCEL")
KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,127}$")


class FactsError(ValueError):
    """A message facts record does not match its schema."""


def route_rank(route: str) -> int:
    """Lower is stricter."""
    return ROUTES.index(route)


def iso_utc(value: str | datetime) -> str:
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value).strip())
        except ValueError as exc:
            raise FactsError(f"date {value!r} is not ISO 8601.") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass(frozen=True)
class Attachment:
    type: str
    bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "bytes": self.bytes}


@dataclass(frozen=True)
class MessageFacts:
    message_key: str
    owner: str
    source: str
    date: str
    folder: str = "Inbox"
    scenario: str | None = None
    lang: str = "en"
    subject: str = ""
    sender_address: str = ""
    sender_name: str = ""
    sender_domain: str = ""
    sender_org_kind: str = "external-unknown"
    recipients_to: tuple[str, ...] = ()
    recipients_cc: tuple[str, ...] = ()
    recipients_count: int = 0
    external_count: int = 0
    auth_result: str = "none"
    auth_simulated: bool = False
    markers: frozenset[str] = frozenset()
    thread_position: int = 1
    thread_size: int = 1
    in_reply_to: str | None = None
    calendar_method: str | None = None
    has_quoted_history: bool = False
    forwarded_from: str | None = None
    attachments: tuple[Attachment, ...] = ()
    inspectable: bool = True
    size_chars: int = 0
    size_words: int = 0
    duplicate_of: str | None = None
    build_id: str | None = None
    body: str = field(default="", repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.message_key, str) or not KEY_PATTERN.match(self.message_key):
            raise FactsError(f"message_key {self.message_key!r} must match {KEY_PATTERN.pattern}.")
        if not isinstance(self.owner, str) or not KEY_PATTERN.match(self.owner):
            raise FactsError(f"owner {self.owner!r} is not a valid id.")
        _choice(self.source, SOURCES, "source")
        _choice(self.lang, LANGS, "lang")
        _choice(self.sender_org_kind, ORG_KINDS, "sender.org_kind")
        _choice(self.auth_result, AUTH_RESULTS, "auth.result")
        if self.calendar_method is not None:
            _choice(self.calendar_method, CALENDAR_METHODS, "calendar.method")
        object.__setattr__(self, "date", iso_utc(self.date))
        object.__setattr__(self, "markers", frozenset(self.markers))
        unknown = self.markers - set(MARKERS)
        if unknown:
            raise FactsError(f"unknown marker(s): {', '.join(sorted(unknown))}.")
        if self.source == "corpus" and not self.auth_simulated:
            raise FactsError("corpus auth results must be labelled simulated (research R7).")
        if self.source == "overlay" and not self.scenario:
            raise FactsError("overlay messages must carry a scenario.")
        for item in self.attachments:
            if not isinstance(item, Attachment):
                raise FactsError("attachments must be Attachment records.")
            _choice(item.type, ATTACHMENT_TYPES, "attachment type")
        for name in ("recipients_count", "external_count", "thread_position", "thread_size",
                     "size_chars", "size_words"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise FactsError(f"{name} must be a non-negative integer.")
        if self.duplicate_of == self.message_key:
            raise FactsError("a message cannot duplicate itself.")

    @property
    def date_dt(self) -> datetime:
        return parse_iso(self.date)

    @property
    def is_admissible_source(self) -> bool:
        return self.duplicate_of is None

    def to_dict(self, *, include_body: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "message_key": self.message_key,
            "owner": self.owner,
            "folder": self.folder,
            "source": self.source,
            "scenario": self.scenario,
            "date": self.date,
            "lang": self.lang,
            "subject": self.subject,
            "sender": {
                "address": self.sender_address,
                "name": self.sender_name,
                "domain": self.sender_domain,
                "org_kind": self.sender_org_kind,
            },
            "recipients": {
                "to": list(self.recipients_to),
                "cc": list(self.recipients_cc),
                "count": self.recipients_count,
                "external_count": self.external_count,
            },
            "auth": {"result": self.auth_result, "simulated": self.auth_simulated},
            "markers": sorted(self.markers),
            "thread": {"position": self.thread_position, "size": self.thread_size},
            "in_reply_to": self.in_reply_to,
            "calendar": {"method": self.calendar_method},
            "has_quoted_history": self.has_quoted_history,
            "forwarded_from": self.forwarded_from,
            "attachments": [item.to_dict() for item in self.attachments],
            "inspectable": self.inspectable,
            "size": {"chars": self.size_chars, "words": self.size_words},
            "duplicate_of": self.duplicate_of,
            "build_id": self.build_id,
        }
        if include_body:
            out["body"] = self.body
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, body: str = "") -> MessageFacts:
        """Strict inverse of ``to_dict``: unknown fields are rejected; most fields default."""
        if not isinstance(raw, dict):
            raise FactsError("message facts must be a JSON object.")
        _keys(raw, _TOP_KEYS, "message facts")
        for name in ("message_key", "owner", "source", "date"):
            if name not in raw:
                raise FactsError(f"message facts are missing {name}.")
        sender = _keys(raw.get("sender", {}), {"address", "name", "domain", "org_kind"}, "sender")
        rec = _keys(raw.get("recipients", {}), {"to", "cc", "count", "external_count"},
                    "recipients")
        auth = _keys(raw.get("auth", {}), {"result", "simulated"}, "auth")
        thread = _keys(raw.get("thread", {}), {"position", "size"}, "thread")
        calendar = _keys(raw.get("calendar") or {}, {"method"}, "calendar")
        size = _keys(raw.get("size", {}), {"chars", "words"}, "size")
        attachments = []
        for item in raw.get("attachments", []):
            item = _keys(item, {"type", "bytes"}, "attachment")
            attachments.append(Attachment(str(item.get("type", "other")),
                                          int(item.get("bytes", 0))))
        address = normalize_address(sender.get("address", ""))
        to = tuple(normalize_address(a) for a in rec.get("to", []))
        cc = tuple(normalize_address(a) for a in rec.get("cc", []))
        body = raw.get("body", body) or ""
        return cls(
            message_key=raw["message_key"],
            owner=raw["owner"],
            source=raw["source"],
            date=raw["date"],
            folder=raw.get("folder") or "Inbox",
            scenario=raw.get("scenario"),
            lang=raw.get("lang") or "en",
            subject=raw.get("subject") or "",
            sender_address=address,
            sender_name=sender.get("name") or "",
            sender_domain=(sender.get("domain") or domain_of(address)).lower().rstrip("."),
            sender_org_kind=sender.get("org_kind") or "external-unknown",
            recipients_to=to,
            recipients_cc=cc,
            recipients_count=int(rec.get("count", len(to) + len(cc))),
            external_count=int(rec.get("external_count", 0)),
            auth_result=auth.get("result") or "none",
            auth_simulated=bool(auth.get("simulated", False)),
            markers=frozenset(raw.get("markers", [])),
            thread_position=int(thread.get("position", 1)),
            thread_size=int(thread.get("size", 1)),
            in_reply_to=raw.get("in_reply_to"),
            calendar_method=calendar.get("method"),
            has_quoted_history=bool(raw.get("has_quoted_history", False)),
            forwarded_from=(normalize_address(raw["forwarded_from"])
                            if raw.get("forwarded_from") else None),
            attachments=tuple(attachments),
            inspectable=bool(raw.get("inspectable", True)),
            size_chars=int(size.get("chars", len(body))),
            size_words=int(size.get("words", len(body.split()))),
            duplicate_of=raw.get("duplicate_of"),
            build_id=raw.get("build_id"),
            body=body,
        )


_TOP_KEYS = {
    "message_key", "owner", "folder", "source", "scenario", "date", "lang", "subject", "sender",
    "recipients", "auth", "markers", "thread", "in_reply_to", "calendar", "has_quoted_history",
    "forwarded_from", "attachments", "inspectable", "size", "duplicate_of", "build_id", "body",
}


def _keys(raw: Any, allowed: set[str], where: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FactsError(f"{where} must be an object.")
    unknown = sorted(raw.keys() - allowed)
    if unknown:
        raise FactsError(f"{where} has unknown field(s): {', '.join(unknown)}.")
    return raw


def _choice(value: Any, allowed: tuple[str, ...], label: str) -> None:
    if value not in allowed:
        raise FactsError(f"{label} {value!r} must be one of {', '.join(allowed)}.")


def normalize_address(value: str | None) -> str:
    """Lower-case and trim; plus tags are kept, so ``a+x@d`` never equals ``a@d``."""
    return (value or "").strip().lower().rstrip(".")


def domain_of(address: str) -> str:
    if "@" not in address:
        return ""
    return address.rsplit("@", 1)[1].strip().lower().rstrip(".")


def get_path(facts: dict[str, Any], path: str) -> Any:
    value: Any = facts
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def external_count(recipients: list[str] | tuple[str, ...], sender_domain: str, orgs) -> int:
    """Recipients outside the owner's organization and outside the sender's own domain."""
    count = 0
    for address in recipients:
        domain = domain_of(address)
        if not domain or domain == sender_domain:
            continue
        if orgs.kind(domain) != "internal":
            count += 1
    return count


def facts_from_eml(path: Path, *, owner: str, key: str, orgs=None):
    from .eml import facts_from_eml as _parse

    return _parse(path, owner=owner, key=key, orgs=orgs)


def load_mini_mailbox(owner: str | None = None, root: Path | None = None):
    from .eml import load_mini_mailbox as _load

    return _load(owner, root=root)
