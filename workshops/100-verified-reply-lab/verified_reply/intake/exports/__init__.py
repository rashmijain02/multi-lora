"""Mail-client filter exports and imports (research R11, FR-042..FR-044, SC-018).

Admitted mail (``drafting`` or ``summary``) is exported as filters that move it to one
**AI-Eligible** folder or label; nothing else is exported, so mail no filter matches stays in
the Inbox for the gate and the owner. Every target is compiled through one small intermediate
form, ``Clause``, and simulated with that target's documented matching:

* positive tests (sender, words, headers) are read at their broadest documented meaning
  (Gmail ``from:`` and Outlook ``senderContains`` are substring tests);
* negative tests (exclusions) are read at their narrowest (Gmail ``doesNotHaveTheWord`` is a
  whole-word test).

The safety check parses the written file back with the target's importer and requires that
no message of the mailbox reaches AI-Eligible unless the gate admits it.
"""

from __future__ import annotations

import email
import email.policy
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

AI_ELIGIBLE = "AI-Eligible"
ADMITTED = ("drafting", "summary")
TARGETS = ("gmail", "outlook", "sieve")
WORKSHOP = Path(__file__).resolve().parents[3]
MINI_DIR = WORKSHOP / "fixtures" / "mailbox-mini"
MAX_CLAUSES = 64
MAX_IMPORT_BYTES = 1024 * 1024
_ID = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")

MARKER_HEADERS: dict[str, list[tuple[str, str]]] = {
    "list": [("List-Id", ""), ("List-Unsubscribe", "")],
    "bulk": [("Precedence", "bulk"), ("Precedence", "list")],
    "auto-submitted": [("Auto-Submitted", "auto-generated")],
    "auto-reply": [("Auto-Submitted", "auto-replied")],
    "delivery-failure": [("Content-Type", "report-type=delivery-status")],
}
DRAFTING_FORBIDDEN = ("list", "bulk", "auto-submitted", "auto-reply", "delivery-failure")
SENDER_LEAVES = ("sender.address", "sender.domain", "sender.org_kind", "sender.trusted")


@dataclass(frozen=True)
class WordTest:
    scope: str  # subject | body | text (subject or body)
    terms: tuple[str, ...]


@dataclass(frozen=True)
class HeaderTest:
    name: str | None  # None: any header line (Outlook headerContains)
    values: tuple[str, ...]  # any of; "" means the header exists


@dataclass
class Clause:
    rule_id: str
    route: str = "drafting"
    folder: str = AI_ELIGIBLE
    senders: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    subdomain_of: list[str] = field(default_factory=list)
    sender_contains: list[str] = field(default_factory=list)
    words: list[WordTest] = field(default_factory=list)
    header_require: list[HeaderTest] = field(default_factory=list)
    exclude_senders: list[str] = field(default_factory=list)
    exclude_domains: list[str] = field(default_factory=list)
    exclude_words: list[WordTest] = field(default_factory=list)
    exclude_headers: list[HeaderTest] = field(default_factory=list)
    anchored: bool = False

    def has_anchor(self) -> bool:
        return bool(self.senders or self.domains or self.subdomain_of or self.sender_contains)


@dataclass(frozen=True)
class MessageView:
    """What a mail client can see of one message: headers, subject, and body text."""

    key: str
    address: str
    from_header: str
    subject: str
    body: str
    headers: tuple[tuple[str, str], ...]

    @property
    def domain(self) -> str:
        return self.address.rpartition("@")[2]


# ---------------------------------------------------------------- message views


def _get(obj: Any, path: str, default: Any = None) -> Any:
    for part in path.split("."):
        if isinstance(obj, dict):
            obj = obj.get(part, default)
        else:
            obj = getattr(obj, part, default)
        if obj is None:
            return default
    return obj


def facts_dict(facts: Any) -> dict:
    return facts.to_dict() if hasattr(facts, "to_dict") else dict(facts)


def mini_eml_path(key: str) -> Path | None:
    parts = key.split(":")
    if len(parts) != 3 or parts[0] != "mini" or not all(_ID.match(p) for p in parts[1:]):
        return None
    for path in sorted((MINI_DIR / parts[1]).glob(f"*/{parts[2]}.eml")):
        if path.is_file():
            return path
    return None


def _view_from_eml(key: str, path: Path, address: str, body: str) -> MessageView:
    message = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    headers = tuple((name, str(value)) for name, value in message.items())
    return MessageView(key=key, address=address.lower(), from_header=str(message.get("From", "")),
                       subject=str(message.get("Subject", "")), body=body, headers=headers)


def _synthetic_view(key: str, data: dict, body: str) -> MessageView:
    address = str(_get(data, "sender.address", "") or "").lower()
    name = str(_get(data, "sender.name", "") or "")
    from_header = f'"{name}" <{address}>' if name else f"<{address}>"
    subject = str(data.get("subject") or "")
    headers: list[tuple[str, str]] = [("From", from_header), ("Subject", subject)]
    auth = _get(data, "auth.result", "none")
    if auth in ("pass", "fail"):
        headers.append(("Authentication-Results", f"mx.example; dmarc={auth}"))
    for marker in data.get("markers") or ():
        headers.extend((name, value or "yes") for name, value in MARKER_HEADERS.get(marker, ()))
    return MessageView(key=key, address=address, from_header=from_header, subject=subject,
                       body=body, headers=tuple(headers))


def message_view(facts: Any, body: str) -> MessageView:
    data = facts_dict(facts)
    key = str(data.get("message_key"))
    path = mini_eml_path(key)
    if path is not None:
        return _view_from_eml(key, path, str(_get(data, "sender.address", "") or ""), body)
    return _synthetic_view(key, data, body)


# ---------------------------------------------------------------- target semantics


def _contains_any(text: str, terms: Iterable[str]) -> bool:
    low = text.lower()
    return any(term.lower() in low for term in terms if term)


def _word_any(text: str, terms: Iterable[str]) -> bool:
    low = text.lower()
    for term in terms:
        if term and re.search(r"(?<!\w)" + re.escape(term.lower()) + r"(?!\w)", low):
            return True
    return False


def _scope_text(view: MessageView, scope: str) -> str:
    if scope == "subject":
        return view.subject
    if scope == "body":
        return view.body
    return f"{view.subject}\n{view.body}"


def _header_test(view: MessageView, test: HeaderTest) -> bool:
    for name, value in view.headers:
        if test.name is None:
            if _contains_any(f"{name}: {value}", test.values):
                return True
        elif name.lower() == test.name.lower():
            if any(v == "" for v in test.values) or _contains_any(value, test.values):
                return True
    return False


def matches(target: str, clause: Clause, view: MessageView) -> bool:
    """Does ``clause`` file ``view`` under the documented semantics of ``target``?"""
    if clause.anchored and not clause.has_anchor():
        return False
    if clause.has_anchor():
        from_text = f"{view.from_header} {view.address}"
        if target == "gmail":
            hit = _contains_any(from_text, clause.senders + clause.sender_contains)
        else:
            hit = (view.address in {s.lower() for s in clause.senders}
                   or _contains_any(from_text, clause.sender_contains)
                   or view.domain in {d.lower() for d in clause.domains}
                   or any(view.domain.endswith("." + d.lower()) for d in clause.subdomain_of))
        if not hit:
            return False
    for test in clause.words:
        if not _contains_any(_scope_text(view, test.scope), test.terms):
            return False
    for test in clause.header_require:
        if not _header_test(view, test):
            return False
    if view.address in {s.lower() for s in clause.exclude_senders}:
        return False
    if view.domain in {d.lower() for d in clause.exclude_domains}:
        return False
    negative = _word_any if target == "gmail" else _contains_any
    for test in clause.exclude_words:
        if negative(_scope_text(view, test.scope), test.terms):
            return False
    return not any(_header_test(view, test) for test in clause.exclude_headers)


def ai_eligible(target: str, clauses: Sequence[Clause], view: MessageView) -> bool:
    """The first matching clause decides the folder (Outlook stops, Sieve stops, Gmail labels)."""
    for clause in clauses:
        if matches(target, clause, view):
            if clause.folder == AI_ELIGIBLE:
                return True
            if target != "gmail":
                return False
    return False


# ---------------------------------------------------------------- condition -> clauses


def _dnf(condition: dict, negate: bool = False) -> list[list[tuple[bool, dict]]]:
    if not isinstance(condition, dict) or len(condition) != 1:
        raise ValueError("A condition must be an object with exactly one key.")
    (key, value), = condition.items()
    if key == "not":
        return _dnf(value, not negate)
    if key in ("all", "any"):
        children = [_dnf(child, negate) for child in value]
        conjunctive = (key == "all") != negate
        if conjunctive:
            result: list[list[tuple[bool, dict]]] = [[]]
            for child in children:
                result = [a + b for a in result for b in child]
                if len(result) > MAX_CLAUSES:
                    raise ValueError(f"The condition expands to more than {MAX_CLAUSES} clauses.")
            return result
        return [conj for child in children for conj in child]
    return [[(negate, condition)]]


def _terms(value: dict) -> tuple[str, ...]:
    any_of = value.get("any_of", {}) if isinstance(value, dict) else {}
    if isinstance(any_of, dict):
        return tuple(sorted({t for terms in any_of.values() for t in terms}))
    return tuple(any_of)


def _collect_words(condition: Any, out: set[str]) -> None:
    if isinstance(condition, dict):
        for key, value in condition.items():
            if key in ("subject.words", "body.words"):
                out.update(_terms(value))
            else:
                _collect_words(value, out)
    elif isinstance(condition, list):
        for item in condition:
            _collect_words(item, out)


def protection_terms(ruleset: Any, protections: Iterable[Any]) -> tuple[str, ...]:
    words: set[str] = set()
    for category in (*tuple(protections or ()), *tuple(getattr(ruleset, "protected", ()) or ())):
        _collect_words(getattr(category, "condition", None) or _get(category, "condition"), words)
    return tuple(sorted(words))


@dataclass
class Mailbox:
    """The owner's messages with the gate's (limit-free) verdicts and client views."""

    facts: list[dict]
    views: list[MessageView]
    admitted: set[str]

    def addresses(self, predicate: Callable[[dict], bool]) -> list[str]:
        found = {str(_get(f, "sender.address", "") or "").lower() for f in self.facts
                 if predicate(f)}
        return sorted(a for a in found if a)


def build_mailbox(messages: Sequence[tuple[Any, str]], ruleset: Any,
                  protections: Sequence[Any]) -> Mailbox:
    from ..gate import route_message

    facts, views, admitted = [], [], set()
    for item, body in messages:
        data = facts_dict(item)
        if data.get("duplicate_of"):
            continue
        facts.append(data)
        views.append(message_view(item, body))
        if route_message(item, ruleset, protections, body=body).route in ADMITTED:
            admitted.add(str(data["message_key"]))
    return Mailbox(facts=facts, views=views, admitted=admitted)


@dataclass
class Notes:
    exact: set[str] = field(default_factory=set)
    approximated: dict[tuple[str, str], str] = field(default_factory=dict)
    omitted: dict[str, str] = field(default_factory=dict)

    def approx(self, rule_id: str, approximation: str, why: str) -> None:
        self.approximated.setdefault((rule_id, approximation), why)


_CAN = {  # what each target expresses natively
    "gmail": {"domain": False, "header": False, "exclude_sender": False},
    "outlook": {"domain": False, "header": True, "exclude_sender": True},
    "sieve": {"domain": True, "header": True, "exclude_sender": True},
}


def _compile_clause(target: str, rule: Any, literals: list[tuple[bool, dict]], ruleset: Any,
                    mailbox: Mailbox, notes: Notes) -> Clause | None:
    from ..rules import domain_matches, evaluate

    can = _CAN[target]
    rid = rule.rule_id
    clause = Clause(rule_id=rid, route=rule.route)
    sender_leaves: list[dict] = []
    dropped: list[str] = []
    for negated, leaf in literals:
        (key, value), = leaf.items()
        if key in SENDER_LEAVES and not negated:
            sender_leaves.append(leaf)
        elif key == "sender.address" and negated and can["exclude_sender"]:
            addresses = [value["is"]] if "is" in value else list(value.get("in", ()))
            clause.exclude_senders.extend(a.lower() for a in addresses)
        elif key in ("subject.words", "body.words"):
            test = WordTest("subject" if key == "subject.words" else "body", _terms(value))
            if negated:
                if target == "gmail":
                    test = replace(test, scope="text")
                clause.exclude_words.append(test)
            else:
                if target == "outlook" and any(w.scope == test.scope for w in clause.words):
                    dropped.append(f"{key} (second word test; Outlook has one per field)")
                    continue
                clause.words.append(test)
                notes.approx(rid, f"{key} as a substring test without the language scope",
                             "Mail clients test substrings and do not know the message language;"
                             " this can match more than the gate, so the safety check prunes it.")
        elif key == "auth.result" and not negated and value.get("is") == "pass" and can["header"]:
            name = "Authentication-Results" if target == "sieve" else None
            clause.header_require.append(HeaderTest(name, ("dmarc=pass",)))
            notes.approx(rid, "auth.result as a header test for dmarc=pass",
                         "Header text can be forged unless the receiving server strips it.")
        elif key == "marker" and can["header"] and value.get("absent") in MARKER_HEADERS \
                and not negated:
            for name, header_value in MARKER_HEADERS[value["absent"]]:
                clause.exclude_headers.append(
                    HeaderTest(name if target == "sieve" else None,
                               (header_value or "",) if target == "sieve"
                               else (f"{name}: {header_value}" if header_value else f"{name}:",)))
        elif key == "marker" and not negated and value.get("present"):
            if not can["header"] or value["present"] not in MARKER_HEADERS:
                notes.omitted.setdefault(rid, f"{target} cannot test the {value['present']!r} "
                                              "marker, so the admit clause is not exported.")
                return None
            name, header_value = MARKER_HEADERS[value["present"]][0]
            clause.header_require.append(
                HeaderTest(name if target == "sieve" else None,
                           (header_value,) if target == "sieve" else (f"{name}:",)))
            notes.approx(rid, f"marker {value['present']} as the {name} header",
                         "Only the first header that signals this marker is tested (stricter).")
        else:
            dropped.append(("not " if negated else "") + key)

    if sender_leaves:
        only = sender_leaves[0] if len(sender_leaves) == 1 else None
        okey = next(iter(only)) if only else None
        if okey == "sender.address":
            value = only[okey]
            addresses = [value["is"]] if "is" in value else list(value.get("in", ()))
            clause.senders.extend(a.lower() for a in addresses)
        elif okey == "sender.domain" and can["domain"]:
            value = only[okey]
            clause.domains.append(value["is"].lower())
            if value.get("include_subdomains"):
                clause.subdomain_of.append(value["is"].lower())
        elif okey == "sender.trusted" and _get(only[okey], "is") is True:
            clause.senders.extend(sorted(a.lower() for a in ruleset.trusted_addresses))
            for trusted in ruleset.trusted_domains:
                if can["domain"]:
                    clause.domains.append(trusted.domain.lower())
                    if trusted.include_subdomains:
                        clause.subdomain_of.append(trusted.domain.lower())
                else:
                    observed = mailbox.addresses(
                        lambda f, t=trusted: domain_matches(
                            str(_get(f, "sender.domain", "") or ""), t))
                    clause.senders.extend(observed)
                    notes.approx(rid, f"trusted domain {trusted.domain} as {len(observed)} "
                                 "exact addresses observed in the mailbox",
                                 f"{target} matches sender domains as substrings, which would "
                                 "admit lookalike domains; enumerating observed addresses is "
                                 "stricter (new addresses in the domain stay in the Inbox).")
        else:
            observed = mailbox.addresses(
                lambda f: all(evaluate(leaf, f, ruleset) for leaf in sender_leaves))
            clause.senders.extend(observed)
            what = ", ".join(next(iter(leaf)) for leaf in sender_leaves)
            notes.approx(rid, f"{what} as {len(observed)} exact addresses observed in the mailbox",
                         f"{target} cannot express {what} exactly; enumerating observed "
                         "addresses is stricter.")
        clause.anchored = True
        if not clause.has_anchor():
            notes.omitted.setdefault(rid, "No observed sender satisfies the sender condition, "
                                          "so nothing is exported for it.")
            return None

    if dropped:
        if not clause.has_anchor():
            notes.omitted.setdefault(
                rid, f"{target} cannot express {', '.join(sorted(set(dropped)))} and the rule has "
                     "no sender test to narrow it, so it is not exported.")
            return None
        clause.anchored = True
        notes.approx(rid, f"{', '.join(sorted(set(dropped)))} not expressible in {target}",
                     "Dropping a test could admit more, so senders the gate would not admit are "
                     "removed by the safety check (stricter).")
    return clause


def _add_gate_checks(target: str, clause: Clause, ruleset: Any, terms: tuple[str, ...],
                     notes: Notes) -> None:
    from ..rules import domain_matches

    can = _CAN[target]
    if terms:
        clause.exclude_words.append(WordTest("text", terms))
    if can["header"]:
        if clause.route == "drafting":
            for marker in DRAFTING_FORBIDDEN:
                for name, value in MARKER_HEADERS[marker]:
                    test = HeaderTest(name, (value,)) if target == "sieve" else \
                        HeaderTest(None, (f"{name}: {value}" if value else f"{name}:",))
                    if test not in clause.exclude_headers:
                        clause.exclude_headers.append(test)
        trusted_domains = list(ruleset.trusted_domains)
        in_trusted = any(
            domain_matches(a.rpartition("@")[2], t) for a in clause.senders for t in trusted_domains
        ) or any(d == t.domain.lower() or d.endswith("." + t.domain.lower())
                 for d in clause.domains + clause.subdomain_of for t in trusted_domains)
        auth = HeaderTest("Authentication-Results" if target == "sieve" else None, ("dmarc=pass",))
        if in_trusted and auth not in clause.header_require:
            clause.header_require.append(auth)
    if target == "outlook" and len(clause.header_require) > 1:
        # Graph has one headerContains predicate whose values are OR-ed; keep only the first.
        clause.header_require = clause.header_require[:1]
        clause.anchored = True
        notes.approx(clause.rule_id, "only the first header test is kept",
                     "Outlook has one headerContains predicate; the safety check removes senders "
                     "that the dropped header test would have excluded.")


def compile_ruleset(target: str, ruleset: Any, mailbox: Mailbox,
                    protections: Sequence[Any]) -> tuple[list[Clause], Notes]:
    if target not in TARGETS:
        raise ValueError(f"Unknown target {target!r}; choose one of {', '.join(TARGETS)}.")
    notes = Notes()
    terms = protection_terms(ruleset, protections)
    clauses: list[Clause] = []
    for rule in ruleset.rules:
        if rule.route not in ADMITTED:
            notes.omitted[rule.rule_id] = (
                f"Route {rule.route!r} is not exported: only AI-Eligible admission is exported, "
                "and mail no filter matches stays in the Inbox for the gate and the owner.")
            continue
        try:
            conjunctions = _dnf(rule.condition)
        except ValueError as exc:
            notes.omitted[rule.rule_id] = str(exc)
            continue
        compiled = []
        for literals in conjunctions:
            clause = _compile_clause(target, rule, literals, ruleset, mailbox, notes)
            if clause is not None:
                _add_gate_checks(target, clause, ruleset, terms, notes)
                compiled.append(clause)
        if compiled:
            notes.omitted.pop(rule.rule_id, None)
            clauses.extend(compiled)
    _gate_level_notes(target, notes, terms)
    return clauses, notes


def _gate_level_notes(target: str, notes: Notes, terms: tuple[str, ...]) -> None:
    if terms:
        notes.approx("builtin:protections", "protected-category words excluded from every filter",
                     "Protection conditions also use markers and senders; messages they would "
                     "still catch are removed by the safety check.")
    if target == "gmail":
        notes.omitted["builtin:auth-required"] = (
            "Gmail filters cannot test authentication results; a forged From of an exported "
            "address would be labelled AI-Eligible. Senders with failed authentication in the "
            "mailbox are removed by the safety check, and the gate still quarantines them.")
        notes.omitted["builtin:automated-mail"] = (
            "Gmail filters cannot test List-Id, Precedence, or Auto-Submitted; senders of "
            "automated mail the gate keeps from drafting are removed by the safety check.")
    else:
        notes.approx("builtin:auth-required", "dmarc=pass header test for trusted domains",
                     "Header tests are forgeable unless the receiving server strips them.")
        notes.approx("builtin:automated-mail", "List-Id, Precedence, Auto-Submitted, and "
                     "delivery-status header exclusions on drafting filters",
                     "No-reply and calendar markers are not expressible; the safety check "
                     "removes senders that still leak.")
    notes.omitted["builtin:inspectable"] = (
        f"{target} cannot detect encrypted or opaque content; the safety check removes senders "
        "of such mail.")
    notes.omitted["limits"] = (
        "Budgets and rate limits are not expressible in mail-client filters; the gate on the "
        "host still holds excess mail before the AI sees it.")


# ---------------------------------------------------------------- safety refinement


def _hits(target: str, senders: Sequence[str], view: MessageView) -> set[str]:
    from_text = f"{view.from_header} {view.address}".lower()
    if target == "gmail":
        return {s for s in senders if s in from_text}
    return {s for s in senders if s == view.address}


def refine(target: str, clauses: list[Clause], mailbox: Mailbox, notes: Notes) -> list[Clause]:
    """Shrink clauses until no mailbox message reaches AI-Eligible that the gate keeps out.

    Exact-address lists lose the leaking addresses; domain tests keep their meaning and gain
    exact sender exclusions where the target has them; otherwise the clause is dropped.
    """
    result: list[Clause] = []
    for original in clauses:
        clause: Clause | None = original
        removed: set[str] = set()
        excluded: set[str] = set()
        while clause is not None:
            leaks = [v for v in mailbox.views
                     if v.key not in mailbox.admitted and matches(target, clause, v)]
            if not leaks:
                break
            hits = set().union(*(_hits(target, clause.senders, v) for v in leaks))
            if hits:
                removed |= hits
                clause = replace(clause, senders=[s for s in clause.senders if s not in hits],
                                 anchored=True)
                if not clause.has_anchor():
                    clause = None
                continue
            addresses = {v.address for v in leaks if v.address}
            if _CAN[target]["exclude_sender"] and all(v.address for v in leaks):
                excluded |= addresses
                clause = replace(clause, exclude_senders=sorted(
                    set(clause.exclude_senders) | addresses))
                continue
            clause = None
        rid = original.rule_id
        if removed:
            notes.approx(rid, f"removed {len(removed)} sender(s) whose mailbox messages would "
                         "reach AI-Eligible although the gate keeps them from the AI",
                         "Stricter by construction: " + ", ".join(sorted(removed)[:10]))
        if excluded:
            notes.approx(rid, f"excluded {len(excluded)} exact sender(s) from the domain test",
                         "The gate keeps some of their mail from the AI; stricter by "
                         "construction: " + ", ".join(sorted(excluded)[:10]))
        if clause is not None:
            result.append(clause)
    kept = {c.rule_id for c in result}
    for clause in clauses:
        if clause.rule_id not in kept:
            notes.omitted.setdefault(clause.rule_id, "Every sender of this rule had mailbox "
                                     "messages the gate keeps from the AI under the target's "
                                     "matching, so nothing safe remained to export.")
    return result

def safety_check(target: str, clauses: Sequence[Clause], mailbox: Mailbox) -> dict:
    eligible = [v.key for v in mailbox.views if ai_eligible(target, clauses, v)]
    extra = sorted(k for k in eligible if k not in mailbox.admitted)
    missed = sorted(k for k in mailbox.admitted if k not in set(eligible))
    return {"extra_ai_eligible": len(extra), "checked_messages": len(mailbox.views),
            "ai_eligible": len(eligible), "gate_admitted": len(mailbox.admitted),
            "missed_ai_eligible": len(missed), "extra_keys": extra[:20],
            "label": "simulated"}


# ---------------------------------------------------------------- import to rules


def _target_module(target: str) -> Any:
    if target == "gmail":
        from . import gmail as module
    elif target == "outlook":
        from . import outlook as module
    elif target == "sieve":
        from . import sieve as module
    else:
        raise ValueError(f"Unknown target {target!r}; choose one of {', '.join(TARGETS)}.")
    return module


def render(target: str, clauses: Sequence[Clause], *, owner: str, version: int) -> str:
    return _target_module(target).render(clauses, owner=owner, version=version)


def parse(target: str, text: str) -> list[Clause]:
    if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise ValueError(f"Filter files larger than {MAX_IMPORT_BYTES} bytes are refused.")
    return _target_module(target).parse(text)


def _words_leaf(test: WordTest) -> dict:
    terms = {"en": list(test.terms)}
    if test.scope == "subject":
        return {"subject.words": {"any_of": terms}}
    if test.scope == "body":
        return {"body.words": {"any_of": terms}}
    return {"any": [{"subject.words": {"any_of": terms}}, {"body.words": {"any_of": terms}}]}


def _header_leaf(test: HeaderTest) -> tuple[dict | None, bool]:
    """The rule leaf for a header test, and whether it matches exactly the same messages.

    When not exact, the leaf matches more messages than the header test (for example
    ``exists List-Id`` becomes the ``list`` marker, which also covers List-Unsubscribe).
    """
    values = [v.lower() for v in test.values]
    name = (test.name or "").lower()
    if any("dmarc=pass" in v for v in values) and name in ("", "authentication-results"):
        return {"auth.result": {"is": "pass"}}, True
    for marker, headers in MARKER_HEADERS.items():
        for header, header_value in headers:
            low = header.lower()
            if name == low or any(v.startswith(f"{low}:") for v in values):
                spelled = f"{low}: {header_value.lower()}" if header_value else f"{low}:"
                exact = len(headers) == 1 and (
                    values == [header_value.lower()] if name else values == [spelled])
                return {"marker": {"present": marker}}, exact
    return None, False


def clauses_to_rules(target: str, clauses: Sequence[Clause]) -> tuple[list[dict], list[str]]:
    """Turn parsed filter clauses into proposed ``intake-rule/1`` dicts plus import notes."""
    grouped: dict[str, list[tuple[Clause, dict]]] = {}
    notes: list[str] = []
    for index, clause in enumerate(clauses, start=1):
        rid = clause.rule_id if _ID.match(clause.rule_id or "") else f"import-{target}-{index}"
        parts: list[dict] = []
        anchors: list[dict] = []
        if clause.senders:
            anchors.append({"sender.address": {"in": sorted(set(clause.senders))}})
            if target == "gmail":
                notes.append(f"{rid}: Gmail from: is a substring search; imported as exact "
                             "addresses (stricter).")
        for domain in clause.domains:
            anchors.append({"sender.domain": {"is": domain, "include_subdomains": False}})
        for domain in clause.subdomain_of:
            anchors.append({"sender.domain": {"is": domain, "include_subdomains": True}})
            notes.append(f"{rid}: '*.{domain}' imported as {domain} including subdomains, which "
                         "also covers the domain itself; check the preview.")
        for fragment in clause.sender_contains:
            domain = fragment.lstrip("@").lower()
            if "@" not in domain and "." in domain:
                anchors.append({"sender.domain": {"is": domain, "include_subdomains": False}})
                notes.append(f"{rid}: sender substring {fragment!r} imported as the exact domain "
                             f"{domain} (stricter: lookalikes no longer match).")
            elif "@" in domain:
                anchors.append({"sender.address": {"is": domain}})
                notes.append(f"{rid}: sender substring {fragment!r} imported as an exact address.")
            else:
                notes.append(f"{rid}: sender substring {fragment!r} cannot be imported; the "
                             "clause is skipped (stricter).")
                anchors = []
                break
        if (clause.sender_contains or clause.anchored) and not anchors:
            continue
        if len(anchors) == 1:
            parts.append(anchors[0])
        elif anchors:
            parts.append({"any": anchors})
        for test in clause.words:
            parts.append(_words_leaf(test))
        if clause.words:
            notes.append(f"{rid}: word tests imported as whole-word English terms; add other "
                         "languages explicitly (FR-065).")
        admit = clause.folder == AI_ELIGIBLE
        skip = False
        for test in clause.header_require:
            leaf, exact = _header_leaf(test)
            if leaf is not None and (exact or not admit):
                parts.append(leaf)
                if not exact:
                    notes.append(f"{rid}: header test {list(test.values)} imported as {leaf}.")
            elif admit:
                notes.append(f"{rid}: header test {test.name or 'any header'} contains "
                             f"{list(test.values)} has no exact rule equivalent; the admitting "
                             "clause is skipped (stricter).")
                skip = True
            else:
                notes.append(f"{rid}: header test {list(test.values)} not imported; the filing "
                             "rule may match more, which only keeps more mail from the AI.")
        if clause.exclude_senders:
            parts.append({"not": {"sender.address": {"in": sorted(set(clause.exclude_senders))}}})
        for domain in clause.exclude_domains:
            parts.append({"not": {"sender.domain": {"is": domain, "include_subdomains": False}}})
        for test in clause.exclude_words:
            parts.append({"not": _words_leaf(test)})
        for test in clause.exclude_headers:
            leaf, _ = _header_leaf(test)
            if leaf is not None:
                # A broader leaf excludes more mail, which is stricter for the AI.
                if {"not": leaf} not in parts:
                    parts.append({"not": leaf})
            elif admit:
                notes.append(f"{rid}: header exclusion {list(test.values)} has no exact rule "
                             "equivalent; the admitting clause is skipped (stricter).")
                skip = True
            else:
                notes.append(f"{rid}: header exclusion {list(test.values)} not imported.")
        if skip:
            continue
        if not parts:
            notes.append(f"{rid}: the filter has no test the gate can express; skipped.")
            continue
        condition = parts[0] if len(parts) == 1 else {"all": parts}
        grouped.setdefault(rid, []).append((clause, condition))
    rules = []
    for rid, items in grouped.items():
        clause = items[0][0]
        conditions = [c for _, c in items]
        condition = conditions[0] if len(conditions) == 1 else {"any": conditions}
        if clause.folder == AI_ELIGIBLE:
            route = clause.route if clause.route in ADMITTED else "summary"
            folder = None
        else:
            route, folder = "file", clause.folder
        rule: dict[str, Any] = {
            "rule_id": rid, "condition": condition, "route": route,
            "source_text": f"Imported from a {target} filter file.", "proposed_by": "owner",
            "examples": [],
        }
        if folder:
            rule["folder"] = folder
        if _reads_words(condition):
            rule["languages"] = ["en"]
        rules.append(rule)
    return rules, notes


def _reads_words(condition: Any) -> bool:
    if isinstance(condition, dict):
        return any(k in ("subject.words", "body.words") or _reads_words(v)
                   for k, v in condition.items())
    if isinstance(condition, list):
        return any(_reads_words(item) for item in condition)
    return False


# ---------------------------------------------------------------- top level


def export(target: str, ruleset: Any, messages: Sequence[tuple[Any, str]],
           protections: Sequence[Any]) -> tuple[str, dict]:
    """Compile, refine, render, re-parse, and safety-check one export. Returns (file, report)."""
    mailbox = build_mailbox(messages, ruleset, protections)
    clauses, notes = compile_ruleset(target, ruleset, mailbox, protections)
    clauses = refine(target, clauses, mailbox, notes)
    text = render(target, clauses, owner=ruleset.owner, version=ruleset.version)
    reparsed = parse(target, text)
    check = safety_check(target, reparsed, mailbox)
    approximated_ids = {rid for rid, _ in notes.approximated}
    exported = {c.rule_id for c in clauses}
    exact = sorted(rid for rid in exported if rid not in approximated_ids)
    report = {
        "schema": "filter-export/1",
        "target": target,
        "owner": ruleset.owner,
        "rule_set_version": ruleset.version,
        "folder": AI_ELIGIBLE,
        "exact": exact,
        "approximated": [{"rule_id": rid, "approximation": text_, "why": why}
                         for (rid, text_), why in sorted(notes.approximated.items())],
        "omitted": [{"rule_id": rid, "why": why} for rid, why in sorted(notes.omitted.items())],
        "safety_check": check,
        "semantics": SEMANTICS[target],
        "live_import": "unverified",
    }
    return text, report


SEMANTICS = {
    "gmail": "Gmail mailFilters.xml: from: and subject:/hasTheWord are modelled as "
             "case-insensitive substring tests (broadest reading); doesNotHaveTheWord as a "
             "whole-word test (narrowest reading). Every filter applies; any match adds the label.",
    "outlook": "Microsoft Graph messageRule: fromAddresses is exact; senderContains, "
               "subjectContains, bodyOrSubjectContains, and headerContains are substring tests; "
               "rules run in sequence and stop processing on the first match.",
    "sieve": "Sieve (RFC 5228, fileinto, body): address :all :is and address :domain :is are "
             "exact, :matches \"*.x\" matches subdomains only, header :contains and body "
             ":contains are substring tests; the first matching block files and stops.",
}

__all__ = [
    "AI_ELIGIBLE", "TARGETS", "Clause", "HeaderTest", "MessageView", "WordTest", "Mailbox",
    "build_mailbox", "clauses_to_rules", "compile_ruleset", "export", "matches", "parse",
    "refine", "render", "safety_check"
]
