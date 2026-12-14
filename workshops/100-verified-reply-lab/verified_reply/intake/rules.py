"""Intake rule language: parsing, validation, evaluation, trusted-sender matching, restatement.

See ``specs/003-verified-reply-lab/contracts/intake-rules.md``. Parsing is strict: unknown keys,
unknown leaves, unknown folders, or undeclared languages are rejected (FR-038, FR-065).
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from .facts import (
    ATTACHMENT_TYPES,
    AUTH_RESULTS,
    CALENDAR_METHODS,
    LANGS,
    MARKERS,
    ORG_KINDS,
    ROUTES,
    WORKSHOP,
    domain_of,
    get_path,
    normalize_address,
)
from .orgs import load_orgs, normalize_domain

RULESET_SCHEMA = "intake-ruleset/1"
RULE_SCHEMA = "intake-rule/1"
PROTECTIONS_SCHEMA = "intake-protections/1"
DEFAULT_PROTECTIONS = WORKSHOP / "policies" / "intake" / "protections.v1.json"
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
FOLDER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _./-]{0,63}$")
PROPOSED_BY = re.compile(r"^(owner|scripted-translator|model:[A-Za-z0-9_.:/-]{1,64})$")
COMPARISONS = ("lt", "le", "gt", "ge", "eq")
CONTENT_LEAVES = ("subject.words", "body.words")
CI_GROUPS = ("repository", "branch", "status")
LEAVES = (
    "sender.address", "sender.domain", "sender.org_kind", "sender.trusted", "auth.result",
    "marker", "recipients.count", "recipients.external_count", "lang", "subject.words",
    "body.words", "attachment.type", "calendar.method", "thread.position", "forwarded",
    "inspectable",
)
LANG_NAMES = {"en": "English", "de": "German", "fr": "French", "it": "Italian"}
ROUTE_WORDS = {
    "drafting": "admit for drafting",
    "summary": "admit for summary only",
    "file": "file",
    "human": "show to the owner only (human only)",
    "hold": "hold",
    "quarantine": "quarantine",
}


class RuleError(ValueError):
    """A rule, rule set, or protection does not match its schema."""


@dataclass(frozen=True)
class TrustedDomain:
    domain: str
    include_subdomains: bool

    def to_dict(self) -> dict[str, Any]:
        return {"domain": self.domain, "include_subdomains": self.include_subdomains}


@dataclass(frozen=True)
class Limits:
    daily_ai_budget: int | None = None
    per_sender_per_hour: int | None = None
    per_domain_per_hour: int | None = None
    flood_threshold: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "daily_ai_budget": self.daily_ai_budget,
            "per_sender_per_hour": self.per_sender_per_hour,
            "per_domain_per_hour": self.per_domain_per_hour,
            "flood_threshold": self.flood_threshold,
        }


@dataclass(frozen=True)
class ProtectedCategory:
    id: str
    owner: str
    condition: dict
    languages: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "owner": self.owner, "languages": list(self.languages),
                "condition": self.condition}


@dataclass(frozen=True)
class IntakeRule:
    rule_id: str
    condition: dict
    route: str
    folder: str | None = None
    languages: tuple[str, ...] = ()
    source_text: str | None = None
    restatement: str = ""
    examples: tuple[dict, ...] = ()
    proposed_by: str = "owner"
    digest: dict | None = None

    @property
    def reads_content(self) -> bool:
        return bool(_leaf_names(self.condition) & set(CONTENT_LEAVES))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": RULE_SCHEMA,
            "rule_id": self.rule_id,
            "condition": self.condition,
            "route": self.route,
            "folder": self.folder,
            "languages": list(self.languages),
            "source_text": self.source_text,
            "restatement": self.restatement,
            "examples": [dict(item) for item in self.examples],
            "proposed_by": self.proposed_by,
        }
        if self.digest is not None:
            out["digest"] = dict(self.digest)
        return out


@dataclass(frozen=True)
class RuleSet:
    owner: str
    version: int
    trusted_addresses: frozenset[str] = frozenset()
    trusted_domains: tuple[TrustedDomain, ...] = ()
    rules: tuple[IntakeRule, ...] = ()
    limits: Limits = field(default_factory=Limits)
    attachment_types_allowed: frozenset[str] = frozenset()
    protected: tuple[ProtectedCategory, ...] = ()
    folders: frozenset[str] = frozenset()

    def rule(self, rule_id: str) -> IntakeRule | None:
        return next((rule for rule in self.rules if rule.rule_id == rule_id), None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": RULESET_SCHEMA,
            "owner": self.owner,
            "version": self.version,
            "trusted": {
                "addresses": sorted(self.trusted_addresses),
                "domains": [item.to_dict() for item in self.trusted_domains],
            },
            "folders": sorted(self.folders),
            "limits": self.limits.to_dict(),
            "attachment_types_allowed": sorted(self.attachment_types_allowed),
            "protected": [item.to_dict() for item in self.protected],
            "rules": [rule.to_dict() for rule in self.rules],
        }


def empty_ruleset(owner: str, version: int = 0) -> RuleSet:
    """No rules: every message routes human (FR-025)."""
    return RuleSet(owner=owner, version=version)


# ---------------------------------------------------------------- validation helpers


def _obj(raw: Any, required: set[str], optional: set[str], where: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RuleError(f"{where} must be a JSON object.")
    missing = sorted(required - raw.keys())
    unknown = sorted(raw.keys() - required - optional)
    if missing:
        raise RuleError(f"{where} is missing {', '.join(missing)}.")
    if unknown:
        raise RuleError(f"{where} has unknown field(s): {', '.join(unknown)}.")
    return raw


def _id(value: Any, where: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.match(value):
        raise RuleError(f"{where} must match {ID_PATTERN.pattern}.")
    return value


def _str_list(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RuleError(f"{where} must be a list of strings.")
    return value


def _choices(value: Any, allowed: tuple[str, ...], where: str) -> list[str]:
    items = [value] if isinstance(value, str) else _str_list(value, where)
    bad = [item for item in items if item not in allowed]
    if bad or not items:
        raise RuleError(f"{where} must use only {', '.join(allowed)}; got {items!r}.")
    return items


def _bool(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise RuleError(f"{where} must be true or false.")
    return value


def _int(value: Any, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RuleError(f"{where} must be a non-negative integer.")
    return value


def _leaf_names(condition: Any) -> set[str]:
    if not isinstance(condition, dict) or len(condition) != 1:
        return set()
    (key, value), = condition.items()
    if key in ("all", "any"):
        out: set[str] = set()
        for item in value if isinstance(value, list) else []:
            out |= _leaf_names(item)
        return out
    if key == "not":
        return _leaf_names(value)
    return {key}


def reads_body(condition: Any) -> bool:
    """True when evaluating ``condition`` needs the message body (a ``body.words`` leaf)."""
    return "body.words" in _leaf_names(condition)


def validate_condition(condition: Any, where: str = "condition") -> set[str]:
    """Validate a condition tree; return the languages its word leaves use."""
    if not isinstance(condition, dict) or len(condition) != 1:
        raise RuleError(f"{where} must be an object with exactly one key.")
    (key, value), = condition.items()
    if key in ("all", "any"):
        if not isinstance(value, list) or not value:
            raise RuleError(f"{where}.{key} must be a non-empty list.")
        langs: set[str] = set()
        for index, item in enumerate(value):
            langs |= validate_condition(item, f"{where}.{key}[{index}]")
        return langs
    if key == "not":
        return validate_condition(value, f"{where}.not")
    if key not in LEAVES:
        raise RuleError(f"{where}: unknown leaf {key!r}.")
    here = f"{where}.{key}"
    if key == "sender.address":
        ops = _obj(value, set(), {"is", "in"}, here)
        if len(ops) != 1:
            raise RuleError(f"{here} needs exactly one of is, in.")
        items = [ops["is"]] if "is" in ops else _str_list(ops["in"], here)
        for item in items:
            if (not isinstance(item, str) or "@" not in item or not item.isascii()
                    or normalize_domain(domain_of(item)) is None):
                raise RuleError(f"{here}: {item!r} is not an ASCII address.")
    elif key == "sender.domain":
        ops = _obj(value, {"is", "include_subdomains"}, set(), here)
        if not isinstance(ops["is"], str) or normalize_domain(ops["is"]) != ops["is"]:
            raise RuleError(f"{here}: {ops['is']!r} is not a lower-case ASCII domain.")
        _bool(ops["include_subdomains"], f"{here}.include_subdomains (state it explicitly, "
                                         "FR-028)")
    elif key in ("sender.org_kind", "auth.result", "calendar.method"):
        allowed = {"sender.org_kind": ORG_KINDS, "auth.result": AUTH_RESULTS,
                   "calendar.method": CALENDAR_METHODS}[key]
        ops = _obj(value, set(), {"is", "in"}, here)
        if len(ops) != 1:
            raise RuleError(f"{here} needs exactly one of is, in.")
        _choices(ops.get("is", ops.get("in")), allowed, here)
    elif key in ("sender.trusted", "forwarded", "inspectable"):
        _bool(_obj(value, {"is"}, set(), here)["is"], f"{here}.is")
    elif key == "marker":
        ops = _obj(value, set(), {"present", "absent"}, here)
        if len(ops) != 1:
            raise RuleError(f"{here} needs exactly one of present, absent.")
        _choices(next(iter(ops.values())), MARKERS, here)
    elif key in ("recipients.count", "recipients.external_count", "thread.position"):
        ops = _obj(value, set(), set(COMPARISONS), here)
        if not ops:
            raise RuleError(f"{here} needs a comparison ({', '.join(COMPARISONS)}).")
        for op, number in ops.items():
            _int(number, f"{here}.{op}")
    elif key == "lang":
        _choices(_obj(value, {"in"}, set(), here)["in"], LANGS, here)
    elif key == "attachment.type":
        _choices(_obj(value, {"in"}, set(), here)["in"], ATTACHMENT_TYPES, here)
    elif key in CONTENT_LEAVES:
        terms = _obj(value, {"any_of"}, set(), here)["any_of"]
        if not isinstance(terms, dict) or not terms:
            raise RuleError(f"{here}.any_of must map languages to word lists.")
        for lang, words in terms.items():
            if lang not in LANGS:
                raise RuleError(f"{here}: unknown language {lang!r}.")
            if not _str_list(words, f"{here}.any_of.{lang}") or any(
                    not word.strip() for word in words):
                raise RuleError(f"{here}.any_of.{lang} must list non-empty words.")
        return set(terms)
    return set()


def _languages(value: Any, used: set[str], content: bool, where: str) -> tuple[str, ...]:
    langs = tuple(_choices(value, LANGS, f"{where}.languages")) if value else ()
    if content and not langs:
        raise RuleError(f"{where} reads message content and must state its languages (FR-065).")
    missing = sorted(used - set(langs))
    if missing:
        raise RuleError(f"{where} uses words in {', '.join(missing)} but does not list "
                        "them in languages (FR-065).")
    return langs


# ---------------------------------------------------------------- parsing


def parse_rule(raw: dict) -> IntakeRule:
    raw = _obj(raw, {"rule_id", "condition", "route"},
               {"schema", "folder", "languages", "source_text", "restatement", "examples",
                "proposed_by", "digest"}, "rule")
    if raw.get("schema", RULE_SCHEMA) != RULE_SCHEMA:
        raise RuleError(f"rule schema must be {RULE_SCHEMA}.")
    rule_id = _id(raw["rule_id"], "rule_id")
    where = f"rule {rule_id}"
    used = validate_condition(raw["condition"], f"{where} condition")
    route = raw["route"]
    if route not in ROUTES:
        raise RuleError(f"{where}: route must be one of {', '.join(ROUTES)}.")
    folder = raw.get("folder")
    if route == "file":
        if not isinstance(folder, str) or not FOLDER_PATTERN.match(folder):
            raise RuleError(f"{where}: route file requires a folder name.")
    elif folder is not None:
        raise RuleError(f"{where}: only route file may name a folder.")
    content = bool(_leaf_names(raw["condition"]) & set(CONTENT_LEAVES))
    languages = _languages(raw.get("languages"), used, content, where)
    examples = []
    for index, item in enumerate(raw.get("examples") or []):
        item = _obj(item, {"message_key", "must"}, set(), f"{where} example {index}")
        if item["must"] not in ("match", "no-match") or not isinstance(item["message_key"], str):
            raise RuleError(f"{where} example {index}: must is match or no-match.")
        examples.append({"message_key": item["message_key"], "must": item["must"]})
    proposed_by = raw.get("proposed_by") or "owner"
    if not isinstance(proposed_by, str) or not PROPOSED_BY.match(proposed_by):
        raise RuleError(f"{where}: proposed_by must be owner, scripted-translator, "
                        "or model:<name>.")
    source_text = raw.get("source_text")
    if source_text is not None and not isinstance(source_text, str):
        raise RuleError(f"{where}: source_text must be text.")
    digest_spec = raw.get("digest")
    if digest_spec is not None:
        if route != "file":
            raise RuleError(f"{where}: only a file rule may define a digest.")
        digest_spec = _obj(digest_spec, {"subject_pattern"}, set(), f"{where} digest")
        try:
            pattern = re.compile(digest_spec["subject_pattern"])
        except (re.error, TypeError) as exc:
            raise RuleError(f"{where}: digest subject_pattern is not a valid pattern.") from exc
        missing = [name for name in CI_GROUPS if name not in pattern.groupindex]
        if missing:
            raise RuleError(f"{where}: digest subject_pattern needs named groups "
                            f"{', '.join(missing)}.")
        digest_spec = {"subject_pattern": digest_spec["subject_pattern"]}
    rule = IntakeRule(
        rule_id=rule_id,
        condition=raw["condition"],
        route=route,
        folder=folder,
        languages=languages,
        source_text=source_text,
        examples=tuple(examples),
        proposed_by=proposed_by,
        digest=digest_spec,
    )
    return replace(rule, restatement=restate(rule))


def parse_protection(raw: dict, *, owner: str | None = None) -> ProtectedCategory:
    raw = _obj(raw, {"id", "owner", "condition"},
               {"languages", "description", "label", "note"}, "protected category")
    category_id = _id(raw["id"], "protected category id")
    where = f"protected category {category_id}"
    if owner is None and raw["owner"] != "builtin":
        raise RuleError(f"{where}: built-in protections must have owner builtin.")
    if owner is not None and raw["owner"] != owner:
        raise RuleError(f"{where}: an owner may only define protections owned by {owner}; "
                        "built-in protections cannot be changed by mailbox owners (FR-033).")
    used = validate_condition(raw["condition"], f"{where} condition")
    content = bool(_leaf_names(raw["condition"]) & set(CONTENT_LEAVES))
    languages = _languages(raw.get("languages"), used, content, where)
    return ProtectedCategory(category_id, raw["owner"], raw["condition"], languages)


def parse_ruleset(raw: dict) -> RuleSet:
    raw = _obj(raw, {"schema", "owner", "version"},
               {"trusted", "folders", "limits", "attachment_types_allowed", "protected", "rules",
                "approved_by", "approved_at", "note", "description", "ai_drafted"}, "rule set")
    if raw["schema"] != RULESET_SCHEMA:
        raise RuleError(f"rule set schema must be {RULESET_SCHEMA}.")
    owner = _id(raw["owner"], "rule set owner")
    if owner == "builtin":
        raise RuleError("builtin is not a mailbox owner.")
    version = _int(raw["version"], "rule set version")
    trusted = _obj(raw.get("trusted") or {}, set(), {"addresses", "domains"}, "trusted")
    addresses = set()
    for item in _str_list(trusted.get("addresses", []), "trusted.addresses"):
        address = normalize_address(item)
        if (not address.isascii() or "@" not in address
                or normalize_domain(domain_of(address)) is None):
            raise RuleError(f"trusted address {item!r} is not an ASCII address.")
        addresses.add(address)
    domains = []
    for item in trusted.get("domains", []):
        item = _obj(item, {"domain"}, {"include_subdomains"}, "trusted domain")
        domain = normalize_domain(item["domain"])
        if domain is None:
            raise RuleError(f"trusted domain {item['domain']!r} is not an ASCII domain.")
        domains.append(TrustedDomain(domain, _bool(item.get("include_subdomains", False),
                                                   f"trusted domain {domain}")))
    folders = _str_list(raw.get("folders", []), "folders")
    for folder in folders:
        if not FOLDER_PATTERN.match(folder):
            raise RuleError(f"folder {folder!r} is not a valid folder name.")
    limits_raw = _obj(raw.get("limits") or {}, set(),
                      {"daily_ai_budget", "per_sender_per_hour", "per_domain_per_hour",
                       "flood_threshold"}, "limits")
    limits = Limits(**{key: (None if value is None else _int(value, f"limits.{key}"))
                       for key, value in limits_raw.items()})
    attachment_types = _str_list(raw.get("attachment_types_allowed", []),
                                 "attachment_types_allowed")
    if attachment_types:
        _choices(attachment_types, ATTACHMENT_TYPES, "attachment_types_allowed")
    protected = tuple(parse_protection(item, owner=owner) for item in raw.get("protected", []))
    if len({item.id for item in protected}) != len(protected):
        raise RuleError("owner protected category ids must be unique.")
    rules = tuple(parse_rule(item) for item in raw.get("rules", []))
    seen: set[str] = set()
    for rule in rules:
        if rule.rule_id in seen:
            raise RuleError(f"rule id {rule.rule_id} is used twice.")
        seen.add(rule.rule_id)
        if rule.folder is not None and rule.folder not in folders:
            raise RuleError(f"rule {rule.rule_id} files into unknown folder {rule.folder!r} "
                            "(FR-038).")
    return RuleSet(
        owner=owner,
        version=version,
        trusted_addresses=frozenset(addresses),
        trusted_domains=tuple(domains),
        rules=rules,
        limits=limits,
        attachment_types_allowed=frozenset(attachment_types),
        protected=protected,
        folders=frozenset(folders),
    )


def load_ruleset(path: str | Path) -> RuleSet:
    return parse_ruleset(json.loads(Path(path).read_text(encoding="utf-8")))


def load_protections(path: str | Path | None = None) -> tuple[ProtectedCategory, ...]:
    raw = json.loads(Path(path or DEFAULT_PROTECTIONS).read_text(encoding="utf-8"))
    raw = _obj(raw, {"schema", "categories"},
               {"version", "approved_by", "approved_at", "ai_drafted", "note", "description"},
               "protections")
    if raw["schema"] != PROTECTIONS_SCHEMA:
        raise RuleError(f"protections schema must be {PROTECTIONS_SCHEMA}.")
    categories = tuple(parse_protection(item) for item in raw["categories"])
    if len({item.id for item in categories}) != len(categories):
        raise RuleError("built-in protection ids must be unique.")
    return categories


# ---------------------------------------------------------------- matching


def domain_matches(domain: str, trusted: TrustedDomain) -> bool:
    """Label-boundary match; non-ASCII and IDNA lookalikes never match."""
    value = normalize_domain(domain)
    target = normalize_domain(trusted.domain)
    if value is None or target is None:
        return False
    if value == target:
        return True
    return trusted.include_subdomains and value.endswith("." + target)


def _effective_sender(facts: dict[str, Any]) -> tuple[str, str]:
    """The original sender for forwarded mail (FR-051), else the sender."""
    original = facts.get("forwarded_from")
    if original:
        address = normalize_address(original)
        return address, domain_of(address)
    address = normalize_address(get_path(facts, "sender.address"))
    domain = (get_path(facts, "sender.domain") or domain_of(address) or "").lower().rstrip(".")
    return address, domain


def sender_identity_trusted(address: str, domain: str, ruleset: RuleSet) -> bool:
    if not address or "@" not in address or not address.isascii():
        return False
    if address in ruleset.trusted_addresses:
        return True
    return any(domain_matches(domain, item) for item in ruleset.trusted_domains)


def is_trusted_sender(facts: dict[str, Any], ruleset: RuleSet) -> bool:
    """Trusted address or domain (original sender when forwarded) AND authentication pass."""
    address, domain = _effective_sender(facts)
    if get_path(facts, "auth.result") != "pass":
        return False
    return sender_identity_trusted(address, domain, ruleset)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


@lru_cache(maxsize=4096)
def _word_pattern(term: str) -> re.Pattern[str]:
    parts = [re.escape(part) for part in _fold(term).split()]
    return re.compile(r"(?<!\w)" + r"\s+".join(parts) + r"(?!\w)")


def words_match(text: str, terms: dict[str, list[str]], lang: str) -> bool:
    words = terms.get(lang)
    if not words:
        return False
    folded = _fold(text)
    return any(_word_pattern(term).search(folded) for term in words)


def _compare(value: Any, ops: dict[str, int]) -> bool:
    if not isinstance(value, int):
        return False
    checks = {"lt": value.__lt__, "le": value.__le__, "gt": value.__gt__, "ge": value.__ge__,
              "eq": value.__eq__}
    return all(checks[op](number) for op, number in ops.items())


def _is_or_in(value: Any, ops: dict[str, Any]) -> bool:
    if "is" in ops:
        return value == ops["is"]
    return value in ops["in"]


def evaluate(condition: dict, facts: dict[str, Any], ruleset: RuleSet | None) -> bool:
    (key, value), = condition.items()
    if key == "all":
        return all(evaluate(item, facts, ruleset) for item in value)
    if key == "any":
        return any(evaluate(item, facts, ruleset) for item in value)
    if key == "not":
        return not evaluate(value, facts, ruleset)
    if key == "sender.address":
        address, _ = _effective_sender(facts)
        expected = [value["is"]] if "is" in value else value["in"]
        return bool(address) and address in {normalize_address(item) for item in expected}
    if key == "sender.domain":
        _, domain = _effective_sender(facts)
        return domain_matches(domain, TrustedDomain(value["is"],
                                                    value.get("include_subdomains", False)))
    if key == "sender.org_kind":
        if facts.get("forwarded_from"):
            kind = load_orgs().kind(_effective_sender(facts)[1])
        else:
            kind = get_path(facts, "sender.org_kind")
        return _is_or_in(kind, value)
    if key == "sender.trusted":
        trusted = ruleset is not None and is_trusted_sender(facts, ruleset)
        return trusted == value["is"]
    if key == "auth.result":
        return _is_or_in(get_path(facts, "auth.result") or "none", value)
    if key == "calendar.method":
        return _is_or_in(get_path(facts, "calendar.method"), value)
    if key == "marker":
        markers = set(facts.get("markers") or ())
        if "present" in value:
            wanted = value["present"]
            return bool(markers & set([wanted] if isinstance(wanted, str) else wanted))
        unwanted = value["absent"]
        return not markers & set([unwanted] if isinstance(unwanted, str) else unwanted)
    if key in ("recipients.count", "recipients.external_count", "thread.position"):
        return _compare(get_path(facts, key), value)
    if key == "lang":
        return facts.get("lang") in value["in"]
    if key == "attachment.type":
        return any(item.get("type") in value["in"] for item in facts.get("attachments") or ())
    if key == "subject.words":
        return words_match(facts.get("subject") or "", value["any_of"], facts.get("lang"))
    if key == "body.words":
        return words_match(facts.get("body") or "", value["any_of"], facts.get("lang"))
    if key == "forwarded":
        return bool(facts.get("forwarded_from")) == value["is"]
    if key == "inspectable":
        return bool(facts.get("inspectable", True)) == value["is"]
    raise RuleError(f"unknown leaf {key!r}.")


def rule_matches(rule: IntakeRule, facts: dict[str, Any], ruleset: RuleSet | None) -> bool:
    """A content rule never matches a message in a language it does not cover (FR-065)."""
    if rule.reads_content and facts.get("lang") not in rule.languages:
        return False
    return evaluate(rule.condition, facts, ruleset)


# ---------------------------------------------------------------- restatement


def _list_words(items: list[str]) -> str:
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " or " + items[-1]


def restate_condition(condition: dict) -> str:
    (key, value), = condition.items()
    if key == "all":
        return "(" + " and ".join(restate_condition(item) for item in value) + ")"
    if key == "any":
        return "(" + " or ".join(restate_condition(item) for item in value) + ")"
    if key == "not":
        return "not " + restate_condition(value)
    if key == "sender.address":
        items = [value["is"]] if "is" in value else value["in"]
        return f"the sender's address is exactly {_list_words(sorted(items))}"
    if key == "sender.domain":
        scope = ("or any of its subdomains" if value.get("include_subdomains")
                 else "(subdomains not included)")
        return f"the sender's domain is exactly {value['is']} {scope}"
    if key == "sender.org_kind":
        items = [value["is"]] if "is" in value else value["in"]
        return f"the sender's organization kind is {_list_words(items)}"
    if key == "sender.trusted":
        prefix = "" if value["is"] else "not "
        return (f"the sender is {prefix}on the trusted list with authentication passing")
    if key == "auth.result":
        items = [value["is"]] if "is" in value else value["in"]
        return f"sender authentication is {_list_words(items)}"
    if key == "calendar.method":
        items = [value["is"]] if "is" in value else value["in"]
        return f"the calendar method is {_list_words(items)}"
    if key == "marker":
        if "present" in value:
            items = [value["present"]] if isinstance(value["present"], str) else value["present"]
            return f"the message carries a {_list_words(items)} marker"
        items = [value["absent"]] if isinstance(value["absent"], str) else value["absent"]
        return f"the message carries no {_list_words(items)} marker"
    if key in ("recipients.count", "recipients.external_count", "thread.position"):
        label = {"recipients.count": "the number of recipients",
                 "recipients.external_count": "the number of external recipients",
                 "thread.position": "the position in the thread"}[key]
        words = {"lt": "less than", "le": "at most", "gt": "more than", "ge": "at least",
                 "eq": "exactly"}
        return label + " is " + " and ".join(f"{words[op]} {n}" for op, n in value.items())
    if key == "lang":
        return "the message language is " + _list_words(
            [LANG_NAMES[item] for item in value["in"]])
    if key == "attachment.type":
        return "the message has a " + _list_words(value["in"]) + " attachment"
    if key in CONTENT_LEAVES:
        where = "subject" if key == "subject.words" else "body"
        parts = [f"{_list_words([repr(w) for w in words])} ({LANG_NAMES[lang]} messages)"
                 for lang, words in value["any_of"].items()]
        return f"the {where} contains the whole word or phrase " + "; or ".join(parts)
    if key == "forwarded":
        return "the message is forwarded" if value["is"] else "the message is not forwarded"
    if key == "inspectable":
        return ("the content can be inspected" if value["is"]
                else "the content cannot be inspected")
    raise RuleError(f"unknown leaf {key!r}.")


def restate(rule: IntakeRule) -> str:
    action = ROUTE_WORDS[rule.route]
    if rule.route == "file":
        action = f"file into {rule.folder}"
    text = f"Rule {rule.rule_id}: if {restate_condition(rule.condition)}, then {action}."
    if rule.reads_content:
        text += (" Applies only to messages in "
                 + _list_words([LANG_NAMES[item] for item in rule.languages]) + ".")
    if rule.route in ("drafting", "summary"):
        text += (" Built-in protections, owner protections, authentication, automation"
                 " markers, and limits still apply first.")
    if rule.route == "summary":
        text += " Summary only: no reply plan may be created."
    return text
