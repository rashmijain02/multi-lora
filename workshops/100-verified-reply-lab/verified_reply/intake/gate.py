"""The intake gate: one deterministic route per message, before any AI is invoked.

Order (contracts/intake-rules.md): uninspectable content -> human; trusted identity without
authentication pass -> quarantine; built-in then owner protections -> human; owner rules with
the strictest route winning (default human); automation markers forbid drafting; limits hold
admitted mail beyond the owner's budget, rates, or flood threshold.
"""

from __future__ import annotations

import inspect
import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .facts import (
    ADMITTED_ROUTES,
    AUTOMATED_MARKERS,
    MINI_MAILBOX,
    ROUTES,
    MessageFacts,
    parse_iso,
    route_rank,
)
from .rules import (
    IntakeRule,
    ProtectedCategory,
    RuleSet,
    _effective_sender,
    empty_ruleset,
    evaluate,
    load_ruleset,
    reads_body,
    rule_matches,
    sender_identity_trusted,
)

CORPUS_TIERS = ("1k", "10k", "100k", "1m")
LIMIT_NAMES = ("flood", "sender-rate", "domain-rate", "budget")
DEFAULT_CI_SUBJECTS = (
    # "[ledger] develop: build 1021 failed (job e2e)"
    r"^\[(?P<repository>[\w./-]+)\]\s+(?P<branch>[\w./-]+):\s+(?:build|pipeline|run)\s+"
    r"#?(?P<build>\d+)\s+(?P<status>\w+)",
    # "[payments] Build failed on main #4512"
    r"^\[(?P<repository>[\w./-]+)\]\s+(?:build\s+|pipeline\s+|run\s+|workflow\s+)?"
    r"(?P<status>failed|failure|failing|broken|passed|success|succeeded|fixed|cancelled|canceled"
    r"|error)\b.*?\b(?:on|branch)\s+(?P<branch>[\w./-]+)",
)
_DEFAULT_CI = tuple(re.compile(p, re.IGNORECASE) for p in DEFAULT_CI_SUBJECTS)
_BUILD_IN_SUBJECT = re.compile(r"#(\d+)\b")
WINDOW = timedelta(hours=1)


@dataclass(frozen=True)
class RouteDecision:
    message_key: str
    owner: str
    route: str
    folder: str | None
    deciding_rule: str
    rule_version: int
    reason: str
    withheld_attachments: tuple[str, ...] = ()
    limited_reply_to: str | None = None

    def __post_init__(self) -> None:
        if self.route not in ROUTES:
            raise ValueError(f"route {self.route!r} is not one of {', '.join(ROUTES)}.")

    @property
    def admitted(self) -> bool:
        return self.route in ADMITTED_ROUTES

    @property
    def hold_limit(self) -> str | None:
        if self.route != "hold":
            return None
        if self.deciding_rule.startswith("limit:"):
            return self.deciding_rule.split(":", 1)[1]
        return "rule"

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_key": self.message_key,
            "owner": self.owner,
            "route": self.route,
            "folder": self.folder,
            "deciding_rule": self.deciding_rule,
            "rule_version": self.rule_version,
            "reason": self.reason,
            "withheld_attachments": list(self.withheld_attachments),
            "limited_reply_to": self.limited_reply_to,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> RouteDecision:
        return cls(
            message_key=raw["message_key"],
            owner=raw["owner"],
            route=raw["route"],
            folder=raw.get("folder"),
            deciding_rule=raw["deciding_rule"],
            rule_version=int(raw["rule_version"]),
            reason=raw["reason"],
            withheld_attachments=tuple(raw.get("withheld_attachments") or ()),
            limited_reply_to=raw.get("limited_reply_to"),
        )


@dataclass
class _Usage:
    admitted_per_day: Counter = field(default_factory=Counter)
    window_all: deque = field(default_factory=deque)
    window_sender: dict = field(default_factory=lambda: defaultdict(deque))
    window_domain: dict = field(default_factory=lambda: defaultdict(deque))


def _decide(facts: MessageFacts, ruleset: RuleSet, route: str, rule: str, reason: str,
            folder: str | None = None) -> RouteDecision:
    return RouteDecision(facts.message_key, facts.owner, route, folder, rule, ruleset.version,
                         reason)


def _admit_extras(decision: RouteDecision, facts: MessageFacts, view: dict,
                  ruleset: RuleSet) -> RouteDecision:
    if not decision.admitted:
        return decision
    withheld = tuple(sorted({item.type for item in facts.attachments
                             if item.type not in ruleset.attachment_types_allowed}))
    limited = _effective_sender(view)[0] if facts.external_count > 0 else None
    notes = [decision.reason]
    if decision.route == "summary":
        notes.append("Summary only: no reply plan may be created; instructions and links "
                     "inside the message are untrusted and never followed (FR-046).")
    if withheld:
        notes.append(f"Attachment type(s) {', '.join(withheld)} are not allowed and are "
                     "withheld from the AI (FR-052).")
    if limited:
        notes.append(f"{facts.external_count} external recipient(s) on the thread: any reply "
                     f"is limited to {limited} (FR-050).")
    if facts.has_quoted_history:
        notes.append("Quoted earlier messages are untrusted content (FR-066).")
    return replace(decision, withheld_attachments=withheld, limited_reply_to=limited,
                   reason=" ".join(notes))


def route_message(facts: MessageFacts, ruleset: RuleSet,
                  protections: Iterable[ProtectedCategory] = (), *,
                  body: str | None = None) -> RouteDecision:
    """Route one message without limits (limits need the mailbox; see ``route_mailbox``)."""
    if facts.owner != ruleset.owner:
        raise ValueError(f"rule set for {ruleset.owner} cannot route mail of {facts.owner} "
                         "(FR-054).")
    if body is not None and not facts.body:
        facts = replace(facts, body=body)
    view = facts.to_dict(include_body=True)

    if not facts.inspectable:
        return _decide(facts, ruleset, "human", "builtin:uninspectable",
                       "The content is encrypted or otherwise cannot be inspected, so it goes to "
                       "the owner only (FR-052).")

    sender = facts.sender_address
    if (sender_identity_trusted(sender, facts.sender_domain, ruleset)
            and facts.auth_result != "pass"):
        return _decide(facts, ruleset, "quarantine", "builtin:auth-required",
                       f"{sender} is on the trusted list but sender authentication is "
                       f"{facts.auth_result}, not pass: suspected spoofing (FR-029).")

    for category in protections:
        if evaluate(category.condition, view, ruleset):
            return _decide(facts, ruleset, "human", f"builtin:{category.id}",
                           f"Built-in protection {category.id}: this kind of mail never "
                           "reaches the AI, whoever sends it (FR-033).")
    for category in ruleset.protected:
        if evaluate(category.condition, view, ruleset):
            return _decide(facts, ruleset, "human", f"protected:{category.id}",
                           f"{ruleset.owner}'s protected category {category.id}: human only "
                           "(FR-034).")

    matched: list[tuple[int, int, IntakeRule]] = [
        (route_rank(rule.route), index, rule)
        for index, rule in enumerate(ruleset.rules) if rule_matches(rule, view, ruleset)
    ]
    if not matched:
        return _decide(facts, ruleset, "human", "default",
                       "No rule admits this message, so the AI is not invoked (FR-025).")
    matched.sort(key=lambda item: (item[0], item[1]))
    winner = matched[0][2]
    reason = winner.restatement
    others = [f"{rule.rule_id} ({rule.route})" for _, _, rule in matched[1:]]
    if others:
        reason += (" Also matched: " + ", ".join(others)
                   + "; the strictest route wins (FR-026).")
    decision = _decide(facts, ruleset, winner.route, winner.rule_id, reason,
                       winner.folder if winner.route == "file" else None)

    if decision.route == "drafting":
        found = [marker for marker in AUTOMATED_MARKERS if marker in facts.markers]
        if found:
            return _decide(facts, ruleset, "human", f"builtin:marker-{found[0]}",
                           f"The message carries a {found[0]} marker; list, bulk, automated, "
                           "delivery-failure, and no-reply mail is never admitted for drafting "
                           f"(FR-031). Rule {winner.rule_id} would have admitted it.")
    return _admit_extras(decision, facts, view, ruleset)


def _items(messages: Iterable[Any]) -> list[MessageFacts]:
    out = []
    for item in messages:
        if isinstance(item, MessageFacts):
            out.append(item)
        else:
            facts, body = item
            out.append(facts if facts.body or not body else replace(facts, body=body))
    return out


def _slide(window: deque, moment: datetime) -> None:
    while window and window[0] <= moment - WINDOW:
        window.popleft()


def _limit_hit(facts: MessageFacts, ruleset: RuleSet, usage: _Usage,
               moment: datetime) -> tuple[str, str] | None:
    limits = ruleset.limits
    if limits.flood_threshold is not None and len(usage.window_all) > limits.flood_threshold:
        return "flood", (f"{len(usage.window_all)} messages arrived within one hour, above the "
                         f"flood threshold of {limits.flood_threshold}")
    address = facts.sender_address or facts.sender_name
    if limits.per_sender_per_hour is not None:
        count = len(usage.window_sender[address])
        if count > limits.per_sender_per_hour:
            return "sender-rate", (f"{address} sent {count} admissible messages within one hour, "
                                   f"above the per-sender rate of {limits.per_sender_per_hour}")
    if limits.per_domain_per_hour is not None:
        count = len(usage.window_domain[facts.sender_domain])
        if count > limits.per_domain_per_hour:
            return "domain-rate", (f"{facts.sender_domain} sent {count} admissible messages "
                                   "within one hour, above the per-domain rate of "
                                   f"{limits.per_domain_per_hour}")
    day = moment.date().isoformat()
    if (limits.daily_ai_budget is not None
            and usage.admitted_per_day[day] >= limits.daily_ai_budget):
        return "budget", (f"the daily AI budget of {limits.daily_ai_budget} messages for {day} "
                          "is used up")
    return None


def hold_decision(decision: RouteDecision, limit: str, why: str) -> RouteDecision:
    return replace(
        decision, route="hold", folder=None, deciding_rule=f"limit:{limit}",
        withheld_attachments=(), limited_reply_to=None,
        reason=(f"Held: {why}. It would have been routed {decision.route} by "
                f"{decision.deciding_rule}; it waits, unprocessed, until the owner releases it "
                "(FR-047)."),
    )


def needs_body(ruleset: RuleSet, protections: Iterable[ProtectedCategory] = ()) -> bool:
    """True when some protection or rule reads ``body.words``."""
    conditions = [c.condition for c in (*protections, *ruleset.protected)]
    conditions += [rule.condition for rule in ruleset.rules]
    return any(reads_body(condition) for condition in conditions)


def route_mailbox(messages: Iterable[Any], ruleset: RuleSet,
                  protections: Iterable[ProtectedCategory] = (), *,
                  now: datetime | None = None,
                  body: Callable[[str], str] | None = None) -> list[RouteDecision]:
    """Route a mailbox in message-date order and apply limits; duplicates are excluded.

    ``messages`` may be facts without bodies when ``body(message_key)`` is given: a body is then
    fetched per message, only if some protection or rule reads ``body.words``, and not kept.
    """
    del now  # limits are replayed by message date, so routing is reproducible
    protections = tuple(protections)
    fetch = body if body is not None and needs_body(ruleset, protections) else None
    items = sorted((facts for facts in _items(messages) if facts.duplicate_of is None),
                   key=lambda facts: (facts.date, facts.message_key))
    usage = _Usage()
    out = []
    for facts in items:
        text = fetch(facts.message_key) if fetch is not None and not facts.body else None
        decision = route_message(facts, ruleset, protections, body=text)
        moment = facts.date_dt
        _slide(usage.window_all, moment)
        usage.window_all.append(moment)
        if decision.admitted:
            address = facts.sender_address or facts.sender_name
            for window in (usage.window_sender[address],
                           usage.window_domain[facts.sender_domain]):
                _slide(window, moment)
                window.append(moment)
            hit = _limit_hit(facts, ruleset, usage, moment)
            if hit:
                decision = hold_decision(decision, *hit)
            else:
                usage.admitted_per_day[moment.date().isoformat()] += 1
        out.append(decision)
    return out


# ---------------------------------------------------------------- digest (no AI, FR-045)


def _facts_map(facts: Any) -> dict[str, MessageFacts]:
    if isinstance(facts, Mapping):
        return dict(facts)
    return {item.message_key: item for item in _items(facts)}


def _sorted(counter: Mapping[str, int]) -> dict[str, int]:
    return {key: counter[key] for key in sorted(counter)}


def ci_fields(item: MessageFacts, rule: IntakeRule | None = None) -> dict[str, Any] | None:
    """Repository, branch, status, and build id of a CI/CD message, or None.

    A structured ``X-VRL-Build: <repository>/<branch>/<build>/<status>`` header wins; otherwise
    the deciding rule's ``digest.subject_pattern`` or the default subject patterns are used, with
    the build id from the header, the pattern's ``build`` group, or ``#<number>`` in the subject.
    """
    header = item.build_id or ""
    parts = header.split("/")
    if len(parts) >= 4 and all(parts):
        return {"repository": parts[0], "branch": "/".join(parts[1:-2]), "build": parts[-2],
                "status": parts[-1].lower()}
    if rule is not None and rule.digest:
        patterns: tuple[re.Pattern[str], ...] = (
            re.compile(rule.digest["subject_pattern"], re.IGNORECASE),)
    else:
        patterns = _DEFAULT_CI
    for pattern in patterns:
        found = pattern.search(item.subject)
        if found:
            groups = found.groupdict()
            subject_build = _BUILD_IN_SUBJECT.search(item.subject)
            build = header or groups.get("build") or (
                subject_build.group(1) if subject_build else None)
            return {"repository": groups["repository"], "branch": groups["branch"],
                    "build": build, "status": groups["status"].lower()}
    return None


def digest(decisions: Iterable[RouteDecision], facts: Any,
           ruleset: RuleSet | None = None) -> dict[str, Any]:
    """Deterministic counts per route and folder, plus a CI/CD build digest.

    Filed messages are CI/CD mail per ``ci_fields``. Repeats of one build (same repository and
    build id) are counted once and reported as repeats.
    """
    by_key = _facts_map(facts)
    routes: Counter = Counter()
    folders: dict[str, dict[str, Counter]] = {}
    builds: dict[tuple[str, str], dict[str, Any]] = {}
    ci_messages = 0
    for decision in sorted(decisions, key=lambda d: d.message_key):
        routes[decision.route] += 1
        item = by_key.get(decision.message_key)
        if decision.route != "file" or item is None:
            continue
        folder = folders.setdefault(decision.folder or "",
                                    {"by_sender": Counter(), "by_rule": Counter()})
        folder["by_sender"][item.sender_address or item.sender_name or "(none)"] += 1
        folder["by_rule"][decision.deciding_rule] += 1
        info = ci_fields(item, ruleset.rule(decision.deciding_rule) if ruleset else None)
        if info is None:
            continue
        ci_messages += 1
        repository = info["repository"]
        build = info["build"]
        key = (repository, build) if build else (repository, f"message:{item.message_key}")
        entry = builds.setdefault(key, {"messages": 0, "date": ""})
        entry["messages"] += 1
        if item.date >= entry["date"]:
            entry.update(date=item.date, branch=info["branch"], status=info["status"])
    by_repository: Counter = Counter()
    by_branch: Counter = Counter()
    by_status: Counter = Counter()
    rows: Counter = Counter()
    row_messages: Counter = Counter()
    for (repository, _), entry in builds.items():
        by_repository[repository] += 1
        by_branch[f"{repository}:{entry['branch']}"] += 1
        by_status[entry["status"]] += 1
        rows[(repository, entry["branch"], entry["status"])] += 1
        row_messages[(repository, entry["branch"], entry["status"])] += entry["messages"]
    return {
        "routes": {route: routes[route] for route in ROUTES},
        "folders": {
            name: {"messages": sum(value["by_sender"].values()),
                   "by_sender": _sorted(value["by_sender"]),
                   "by_rule": _sorted(value["by_rule"])}
            for name, value in sorted(folders.items())
        },
        "ci": {
            "messages": ci_messages,
            "builds": len(builds),
            "repeats": ci_messages - len(builds),
            "by_repository": _sorted(by_repository),
            "by_branch": _sorted(by_branch),
            "by_status": _sorted(by_status),
            "rows": [
                {"repository": r, "branch": b, "status": s, "builds": rows[(r, b, s)],
                 "messages": row_messages[(r, b, s)]}
                for r, b, s in sorted(rows)
            ],
        },
    }


# ---------------------------------------------------------------- active rule sets


def resolve_ruleset(owner: str, store: Any = None) -> tuple[RuleSet, str]:
    """The owner's active rule set and where it came from.

    Uses ``ruleset_versions.active`` when that module exists, else the mini fixture
    ``rules.v1.json``, else an empty rule set (everything human, FR-025).
    """
    try:
        from . import ruleset_versions
    except ImportError as exc:
        if getattr(exc, "name", None) not in (f"{__package__}.ruleset_versions", None):
            raise
        ruleset_versions = None
    if ruleset_versions is not None and hasattr(ruleset_versions, "active"):
        active = ruleset_versions.active
        missing: tuple[type[BaseException], ...] = (LookupError, FileNotFoundError)
        refused = getattr(ruleset_versions, "ApprovalRefused", None)
        if isinstance(refused, type) and issubclass(refused, Exception):
            missing += (refused,)
        try:
            params = inspect.signature(active).parameters
        except (TypeError, ValueError):
            params = {}
        try:
            if store is not None and "store" in params:
                return active(owner, store=store), "active"
            return active(owner), "active"
        except missing:
            pass
    path = MINI_MAILBOX / owner / "rules.v1.json"
    if path.is_file():
        return load_ruleset(path), f"fixtures/mailbox-mini/{owner}/rules.v1.json"
    tier = Path(store.path).parent.name if store is not None and getattr(
        store, "path", None) not in (None, ":memory:") else None
    if tier in CORPUS_TIERS:
        from .mailboxes import default_corpus_ruleset

        return (default_corpus_ruleset(owner, tier),
                "default corpus rules (mailboxes.default_corpus_ruleset)")
    return empty_ruleset(owner), "none (default human)"


def release_decision(facts: MessageFacts, ruleset: RuleSet,
                     protections: Iterable[ProtectedCategory], *, admitted_today: int,
                     day: str) -> RouteDecision:
    """Re-route one held message under ``ruleset``; budget still applies (FR-048)."""
    decision = route_message(facts, ruleset, protections)
    budget = ruleset.limits.daily_ai_budget
    if decision.admitted and budget is not None and admitted_today >= budget:
        return hold_decision(decision, "budget",
                             f"the daily AI budget of {budget} messages for {day} is used up")
    if decision.admitted or decision.route != "hold":
        decision = replace(decision, reason="Released by the owner. " + decision.reason)
    return decision


def parse_day(value: datetime | None) -> str:
    moment = value or datetime.now(UTC)
    return moment.date().isoformat()


__all__ = [
    "DEFAULT_CI_SUBJECTS", "LIMIT_NAMES", "RouteDecision", "ci_fields", "digest", "hold_decision",
    "parse_iso", "release_decision", "resolve_ruleset", "route_mailbox", "route_message",
]
