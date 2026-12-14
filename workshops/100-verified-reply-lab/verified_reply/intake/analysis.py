"""Solver checks for proposed intake rules (contracts/intake-rules.md, "Checking").

The translator that proposes a rule is untrusted. This module encodes rule conditions over
message facts in Z3 and proves their consequences: protected leaks, counterexamples on the sender
and word leaves, conflicts, dead rules, plus a preview and example evaluation on a mailbox. Every
query runs in a fresh ``z3.Context`` with a per-query timeout; a ``unknown`` answer is reported as
``indeterminate`` and rejects the proposal, it is never treated as a pass.

How counterexamples are found
-----------------------------
Sender address and domain are not free strings: the solver picks the sender from a finite list
of representative ``(address, domain)`` pairs (``sender_candidates``), built from every address
and domain constant in the rule set, its protections, and the trusted list. For each domain
constant ``c`` the list holds ``c`` itself, two fresh subdomains (``billing.c``, ``x-sub.c``),
look-alikes (``c.evil.example``, ``c-with-hyphens.example``, ``xc``), plus one unrelated domain;
every address constant is kept, and each domain also gets a generic address. Equality leaves
(``sender.address is/in``) and label-boundary leaves (``sender.domain is`` with or without
``include_subdomains``) only ask "is the domain equal to ``c``" and "does it end with ``.c``".
Any real sender answers those questions exactly like one representative: a constant if it
equals one, otherwise a fresh subdomain of the deepest constant it lies under (whose answers
follow from that constant's), otherwise the unrelated domain. So the representatives partition
all senders for these leaves, and an unsatisfiable query is a proof (``method: "proof"``): "none
exists" really means none. Substring leaves (``contains``, ``ends_with``) can depend on any
substring, which no finite list partitions; for them the list only adds look-alike probes built
from the leaf's text. Findings for a rule with such a leaf are marked ``method: "probe"``, an
empty search reads "none found among N probe senders (not exhaustive)", and the rule is never
reported as proven safe. Word leaves are independent booleans per word, which over-approximates
real text, so a constructed message may combine words no real message would.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import fields, is_dataclass, replace
from datetime import UTC, datetime
from typing import Any

import z3

from . import gate, rules
from .facts import (
    ADMITTED_ROUTES as ADMITTED,
)
from .facts import (
    ATTACHMENT_TYPES,
    AUTH_RESULTS,
    CALENDAR_METHODS,
    LANGS,
    MARKERS,
    ORG_KINDS,
    ROUTES,
    domain_of,
    normalize_address,
)
from .facts import (
    AUTOMATED_MARKERS as DRAFT_FORBIDDEN,
)

AUTH = AUTH_RESULTS
CAL_METHODS = ("none", *CALENDAR_METHODS)
# Over-broad operators a translator may propose: the solver analyses them so the owner sees
# where they reach, but the gate's rule language does not execute them.
EXTENDED_OPS = {"sender.domain": ("contains", "ends_with"),
                "sender.address": ("contains", "ends_with")}
PLACEHOLDER = {"sender.trusted": {"is": True}}
SENDER_LEAVES = ("sender.address", "sender.domain")
WORD_LEAVES = ("subject.words", "body.words")
COUNT_LEAVES = {
    "recipients.count": "rcount",
    "recipients.external_count": "ext",
    "thread.position": "tpos",
}
COMPARISONS = ("lt", "le", "gt", "ge", "eq")
EXAMPLE_LIMIT = 10
DEFAULT_TIMEOUT_MS = 2000


class Indeterminate(Exception):
    """The solver answered ``unknown`` (timeout or incompleteness)."""


def _rank(route: str) -> int:
    return ROUTES.index(route) if route in ROUTES else len(ROUTES)


def _canon(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _canon(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {str(k): _canon(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        return sorted((_canon(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    if isinstance(value, (list, tuple)):
        return [_canon(v) for v in value]
    return value


def digest(value: Any) -> str:
    text = json.dumps(_canon(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _leaf(node: dict) -> tuple[str, Any]:
    (key, spec), = node.items()
    return key, spec


def iter_leaves(condition: Any) -> Iterable[dict]:
    if not isinstance(condition, dict):
        return
    if len(condition) == 1:
        key, value = next(iter(condition.items()))
        if key in ("all", "any"):
            for child in value:
                yield from iter_leaves(child)
            return
        if key == "not":
            yield from iter_leaves(value)
            return
    yield condition


def label_match(domain: str, target: str, include_subdomains: bool) -> bool:
    return domain == target or (include_subdomains and domain.endswith("." + target))


def _constants(condition: Any, out: dict[str, set[str]]) -> None:
    for leaf in iter_leaves(condition):
        key, spec = _leaf(leaf)
        if key not in SENDER_LEAVES or not isinstance(spec, dict):
            continue
        for op, value in spec.items():
            if op == "include_subdomains":
                continue
            values = value if isinstance(value, (list, tuple)) else [value]
            bucket = "fragments" if op in ("contains", "ends_with") else (
                "addresses" if key == "sender.address" else "domains")
            out[bucket].update(str(v).lower() for v in values)


def _domain_reps(domain: str) -> list[str]:
    return [domain, f"billing.{domain}", f"x-sub.{domain}", f"{domain}.evil.example",
            domain.replace(".", "-") + ".example", f"x{domain}"]


def sender_candidates(ruleset: Any, conditions: Iterable[Any] = ()) -> list[tuple[str, str]]:
    """Representative senders, complete for the rule language's sender leaves.

    For equality and label-boundary leaves, any real sender behaves exactly like one of these:
    every constant, a fresh subdomain of each constant, look-alikes, and an unrelated domain.
    Substring leaves (``contains``/``ends_with``) add look-alike probes built from their text,
    so findings for them are searched over those representatives.
    """
    found: dict[str, set[str]] = {"addresses": set(), "domains": set(), "fragments": set()}
    found["addresses"].update(a.lower() for a in _get(ruleset, "trusted_addresses", ()) or ())
    found["domains"].update(str(_get(e, "domain")).lower()
                            for e in _get(ruleset, "trusted_domains", ()) or ())
    for rule in _rules_of(ruleset):
        _constants(_get(rule, "condition"), found)
    for prot in _get(ruleset, "protected", ()) or ():
        _constants(_get(prot, "condition"), found)
    for condition in conditions:
        _constants(condition, found)
    domains = set(found["domains"]) | {domain_of(a) for a in found["addresses"] if "@" in a}
    reps = {"unrelated.example"}
    for fragment in found["fragments"]:
        part = fragment.split("@")[-1].strip(".")
        if "." in part:
            domains.add(part)
        elif part:
            reps.update({f"{part}.example", f"{part}.example.evil.example",
                         f"{part}-example.example", f"evil-{part}.example"})
    for domain in domains:
        reps.update(_domain_reps(domain))
    pairs = {(a, domain_of(a)) for a in found["addresses"] if "@" in a}
    pairs.update((f"someone@{d}", d) for d in reps)
    return sorted(pairs, key=lambda pair: (pair[1], pair[0]))


class Encoder:
    """Z3 encoding of message facts and rule conditions in one fresh context."""

    def __init__(self, ruleset: Any, *, timeout_ms: int = DEFAULT_TIMEOUT_MS,
                 check_fn: Callable[[z3.Solver], Any] | None = None,
                 conditions: Iterable[Any] = ()):
        self.ctx = z3.Context()
        self.solver = z3.Solver(ctx=self.ctx)
        self.solver.set("timeout", int(timeout_ms))
        self.check_fn = check_fn or (lambda solver: solver.check())
        self.ruleset = ruleset
        self.senders = sender_candidates(ruleset, conditions)
        self.sid = z3.Int("sender", self.ctx)
        self.ints = {
            name: z3.Int(name, self.ctx)
            for name in ("org_kind", "auth", "lang", "cal", "rcount", "ext", "tpos")
        }
        self.bools: dict[str, z3.BoolRef] = {}
        self.opaque: dict[str, str] = {}
        self.solver.add(*self._wellformed())

    def _b(self, name: str) -> z3.BoolRef:
        if name not in self.bools:
            self.bools[name] = z3.Bool(name, self.ctx)
        return self.bools[name]

    def true(self) -> z3.BoolRef:
        return z3.BoolVal(True, self.ctx)

    def false(self) -> z3.BoolRef:
        return z3.BoolVal(False, self.ctx)

    def _or(self, parts: list) -> z3.BoolRef:
        return z3.Or(*parts) if parts else self.false()

    def _and(self, parts: list) -> z3.BoolRef:
        return z3.And(*parts) if parts else self.true()

    def _wellformed(self) -> list:
        i = self.ints
        return [
            self.sid >= 0, self.sid < len(self.senders),
            i["org_kind"] >= 0, i["org_kind"] < len(ORG_KINDS),
            i["auth"] >= 0, i["auth"] < len(AUTH),
            i["lang"] >= 0, i["lang"] < len(LANGS),
            i["cal"] >= 0, i["cal"] < len(CAL_METHODS),
            i["rcount"] >= 1, i["rcount"] <= 500,
            i["ext"] >= 0, i["ext"] <= i["rcount"],
            i["tpos"] >= 1, i["tpos"] <= 500,
            z3.Implies(self._b("marker:calendar"), i["cal"] != 0),
            z3.Implies(i["cal"] != 0, self._b("marker:calendar")),
        ]

    # --- sender -------------------------------------------------------------------------------

    def where(self, pred: Callable[[str, str], bool]) -> z3.BoolRef:
        """The sender is one of the representatives satisfying ``pred(address, domain)``."""
        return self._or([self.sid == index for index, (address, domain)
                         in enumerate(self.senders) if pred(address, domain)])

    def domain_eq(self, domain: str) -> z3.BoolRef:
        return self.where(lambda _a, d: d == domain)

    def domain_is(self, domain: str, include_subdomains: bool) -> z3.BoolRef:
        domain = domain.lower().strip(".")
        return self.where(lambda _a, d: label_match(d, domain, include_subdomains))

    def trusted_domains(self, entries: Iterable[Any] | None = None) -> z3.BoolRef:
        if entries is None:
            entries = _get(self.ruleset, "trusted_domains", ()) or ()
        return self._or([
            self.domain_is(_get(e, "domain"), bool(_get(e, "include_subdomains", False)))
            for e in entries
        ])

    def trusted(self, addresses: Iterable[str] | None = None,
                domains: Iterable[Any] | None = None) -> z3.BoolRef:
        if addresses is None:
            addresses = _get(self.ruleset, "trusted_addresses", ()) or ()
        wanted = {a.lower() for a in addresses}
        return z3.Or(self.where(lambda a, _d: a in wanted), self.trusted_domains(domains))

    # --- conditions ---------------------------------------------------------------------------

    def compile(self, cond: Any, overrides: dict[int, z3.BoolRef] | None = None) -> z3.BoolRef:
        if overrides and id(cond) in overrides:
            return overrides[id(cond)]
        if not isinstance(cond, dict) or len(cond) != 1:
            raise rules.RuleError(f"a condition must be an object with one key: {cond!r}")
        key, value = next(iter(cond.items()))
        if key == "all":
            return self._and([self.compile(c, overrides) for c in value])
        if key == "any":
            return self._or([self.compile(c, overrides) for c in value])
        if key == "not":
            return z3.Not(self.compile(value, overrides))
        return self.leaf(key, value)

    def _enum(self, var: str, values: tuple[str, ...], wanted: Iterable[str]) -> z3.BoolRef:
        parts = []
        for item in wanted:
            if item not in values:
                raise rules.RuleError(f"unknown value {item!r} for {var}")
            parts.append(self.ints[var] == values.index(item))
        return self._or(parts)

    @staticmethod
    def _items(spec: dict, *ops: str) -> list:
        for op in ops:
            if op in spec:
                value = spec[op]
                return list(value) if isinstance(value, (list, tuple)) else [value]
        raise rules.RuleError(f"unsupported operator in {spec!r}")

    def leaf(self, key: str, spec: Any) -> z3.BoolRef:
        if not isinstance(spec, dict):
            raise rules.RuleError(f"leaf {key} needs an operator object")
        if key in SENDER_LEAVES:
            field = 0 if key == "sender.address" else 1
            for op in ("contains", "ends_with"):
                if op in spec:
                    value = str(spec[op]).lower()
                    if op == "contains":
                        return self.where(lambda a, d, v=value: v in (a, d)[field])
                    return self.where(lambda a, d, v=value: (a, d)[field].endswith(v))
            items = [str(v).lower() for v in self._items(spec, "is", "in")]
            if field == 0:
                return self.where(lambda a, _d: a in items)
            subs = bool(spec.get("include_subdomains", False))
            return self._or([self.domain_is(d, subs) for d in items])
        if key == "sender.trusted":
            value = bool(self._items(spec, "is")[0])
            trusted = z3.And(self.trusted(), self.ints["auth"] == AUTH.index("pass"))
            return trusted if value else z3.Not(trusted)
        if key == "sender.org_kind":
            return self._enum("org_kind", ORG_KINDS, self._items(spec, "is", "in"))
        if key == "auth.result":
            return self._enum("auth", AUTH, self._items(spec, "is", "in"))
        if key == "lang":
            return self._enum("lang", LANGS, self._items(spec, "in", "is"))
        if key == "calendar.method":
            return self._enum("cal", CAL_METHODS, [str(m).upper() for m in
                                                    self._items(spec, "is", "in")])
        if key == "marker":
            if "present" in spec:
                return self._or([self._marker(m) for m in self._items(spec, "present")])
            return self._and([z3.Not(self._marker(m)) for m in self._items(spec, "absent")])
        if key in COUNT_LEAVES:
            var = self.ints[COUNT_LEAVES[key]]
            ops = {"lt": var.__lt__, "le": var.__le__, "gt": var.__gt__, "ge": var.__ge__,
                   "eq": var.__eq__}
            parts = [ops[op](int(v)) for op, v in spec.items() if op in ops]
            if not parts:
                raise rules.RuleError(f"{key} needs one of {', '.join(COMPARISONS)}")
            return self._and(parts)
        if key in ("forwarded", "inspectable"):
            value = bool(self._items(spec, "is")[0])
            var = self._b(key)
            return var if value else z3.Not(var)
        if key == "attachment.type":
            types = self._items(spec, "in", "is")
            for t in types:
                if t not in ATTACHMENT_TYPES:
                    raise rules.RuleError(f"unknown attachment type {t!r}")
            return self._or([self._b(f"attachment:{t}") for t in types])
        if key in WORD_LEAVES:
            per_lang = spec.get("any_of")
            if not isinstance(per_lang, dict):
                raise rules.RuleError(f"{key} needs any_of per language")
            field = key.split(".")[0]
            parts = []
            for lang, words in per_lang.items():
                if lang not in LANGS:
                    raise rules.RuleError(f"unknown language {lang!r}")
                hits = [self._b(f"word:{field}:{str(w).lower()}") for w in words]
                parts.append(z3.And(self.ints["lang"] == LANGS.index(lang), self._or(hits)))
            return self._or(parts)
        # Leaves the solver does not model are free booleans: a sound over-approximation.
        text = json.dumps({key: spec}, sort_keys=True)
        name = f"opaque:{hashlib.sha256(text.encode()).hexdigest()[:12]}"
        self.opaque[name] = text
        return self._b(name)

    def _marker(self, name: str) -> z3.BoolRef:
        if name not in MARKERS:
            raise rules.RuleError(f"unknown marker {name!r}")
        return self._b(f"marker:{name}")

    def rule(self, rule: Any, overrides: dict[int, z3.BoolRef] | None = None) -> z3.BoolRef:
        """A rule's match condition, including the FR-065 language scope of content rules."""
        formula = self.compile(_get(rule, "condition"), overrides)
        if _reads_content(_get(rule, "condition")):
            langs = [lang for lang in (_get(rule, "languages", ()) or ()) if lang in LANGS]
            formula = z3.And(formula, self._enum("lang", LANGS, langs))
        return formula

    # --- gate guards --------------------------------------------------------------------------

    def admit_guard(self, route: str) -> z3.BoolRef:
        parts = [self._b("inspectable"),
                 z3.Not(z3.And(self.trusted(), self.ints["auth"] != AUTH.index("pass")))]
        if route == "drafting":
            parts += [z3.Not(self._marker(m)) for m in DRAFT_FORBIDDEN]
        return self._and(parts)

    # --- solving ------------------------------------------------------------------------------

    def solve(self, *constraints: Any) -> dict | None:
        self.solver.push()
        try:
            self.solver.add(*constraints)
            try:
                result = self.check_fn(self.solver)
            except z3.Z3Exception as exc:
                raise Indeterminate(str(exc)) from exc
            if result == z3.unsat:
                return None
            if result != z3.sat:
                raise Indeterminate(str(self.solver.reason_unknown() or "unknown"))
            return self.witness(self.solver.model())
        finally:
            self.solver.pop()

    def witness(self, model: Any) -> dict:
        def ev(term: Any) -> Any:
            return model.eval(term, model_completion=True)

        def flag(name: str) -> bool:
            return z3.is_true(ev(self._b(name)))

        ints = {k: ev(v).as_long() for k, v in self.ints.items()}
        ints["sender"] = ev(self.sid).as_long()
        words: dict[str, list[str]] = {"subject": [], "body": []}
        for name in sorted(self.bools):
            if name.startswith("word:") and flag(name):
                _, field, word = name.split(":", 2)
                words[field].append(word)
        facts = {
            "constructed": True,
            "sender": {"address": self.senders[ints["sender"]][0],
                       "domain": self.senders[ints["sender"]][1],
                       "org_kind": ORG_KINDS[ints["org_kind"]]},
            "auth": {"result": AUTH[ints["auth"]]},
            "lang": LANGS[ints["lang"]],
            "markers": [m for m in MARKERS if flag(f"marker:{m}")],
            "recipients": {"count": ints["rcount"], "external_count": ints["ext"]},
            "thread": {"position": ints["tpos"]},
            "forwarded": flag("forwarded"),
            "inspectable": flag("inspectable"),
            "attachments": [{"type": t} for t in ATTACHMENT_TYPES if flag(f"attachment:{t}")],
            "calendar_method": None if ints["cal"] == 0 else CAL_METHODS[ints["cal"]],
            "subject_words": words["subject"],
            "body_words": words["body"],
        }
        assumed = [self.opaque[n] for n in sorted(self.opaque) if flag(n)]
        if assumed:
            facts["assumed_true"] = assumed
        return facts


# --- report helpers ---------------------------------------------------------------------------


def _rules_of(ruleset: Any) -> list:
    return list(_get(ruleset, "rules", ()) or ())


def _examples(rule: Any) -> list[tuple[str, str]]:
    out = []
    for ex in _get(rule, "examples", ()) or ():
        out.append((str(_get(ex, "message_key")), str(_get(ex, "must"))))
    return out


def _protections(ruleset: Any, builtin: Iterable[Any]) -> list[tuple[str, Any]]:
    out = [(f"builtin:{_get(p, 'id')}", p) for p in builtin]
    out += [(f"protected:{_get(p, 'id')}", p) for p in (_get(ruleset, "protected", ()) or ())]
    return out


def _addr_str(facts: dict) -> str:
    return facts["sender"]["address"]


def _related_domains(value: str, ruleset: Any) -> list[Any]:
    value = value.lower().lstrip("@").strip(".")
    out = []
    for entry in _get(ruleset, "trusted_domains", ()) or ():
        domain = str(_get(entry, "domain")).lower()
        if value and (value == domain or value in domain or domain in value):
            out.append(entry)
    return out


def _leaf_value(spec: dict) -> str | None:
    for op in ("contains", "ends_with", "is", "in"):
        if op in spec:
            value = spec[op]
            if isinstance(value, (list, tuple)):
                return str(value[0]) if value else None
            return str(value)
    return None


def _describe_leaf(key: str, spec: dict) -> str:
    return f"{key} {json.dumps(spec, sort_keys=True, ensure_ascii=False)}"


def check_references(ruleset: Any, proposed_ids: set[str]) -> list[str]:
    """Schema and reference problems the solver encoding does not catch (FR-038, FR-065)."""
    errors: list[str] = []
    folders = set(_get(ruleset, "folders", ()) or ())
    seen: set[str] = set()
    builtin_ids = {"otp", "password-reset", "security-alert", "bank-alert", "payment-change"}
    for p in _get(ruleset, "protected", ()) or ():
        if _get(p, "owner") == "builtin" or _get(p, "id") in builtin_ids:
            errors.append(f"protected category {_get(p, 'id')!r}: built-in protections can only "
                          "be changed by the workshop policy owner")
    for rule in _rules_of(ruleset):
        rid = str(_get(rule, "rule_id"))
        if rid in seen:
            errors.append(f"rule {rid}: duplicate rule_id")
        seen.add(rid)
        if rid not in proposed_ids:
            continue
        route = _get(rule, "route")
        if route not in ROUTES:
            errors.append(f"rule {rid}: unknown route {route!r}")
        folder = _get(rule, "folder")
        if route == "file" and not folder:
            errors.append(f"rule {rid}: route file needs a folder")
        if folder and folder not in folders:
            errors.append(f"rule {rid}: folder {folder!r} is not in the owner's folder list")
        languages = set(_get(rule, "languages", ()) or ())
        for leaf in iter_leaves(_get(rule, "condition")):
            key, spec = _leaf(leaf)
            if key in WORD_LEAVES and isinstance(spec, dict):
                used = set((spec.get("any_of") or {}).keys())
                missing = sorted(used - languages)
                if missing:
                    errors.append(f"rule {rid}: {key} uses languages {missing} not listed in "
                                  "the rule's languages")
    return errors


def _reads_content(condition: Any) -> bool:
    return any(_leaf(leaf)[0] in WORD_LEAVES for leaf in iter_leaves(condition))


def _is_extended(leaf: dict) -> bool:
    key, spec = _leaf(leaf)
    return isinstance(spec, dict) and any(op in spec for op in EXTENDED_OPS.get(key, ()))


def _substitute(condition: Any) -> Any:
    if not isinstance(condition, dict) or len(condition) != 1:
        return condition
    key, value = next(iter(condition.items()))
    if key in ("all", "any") and isinstance(value, list):
        return {key: [_substitute(item) for item in value]}
    if key == "not":
        return {key: _substitute(value)}
    return dict(PLACEHOLDER) if _is_extended(condition) else condition


def extended_leaves(condition: Any) -> list[dict]:
    return [leaf for leaf in iter_leaves(condition) if _is_extended(leaf)]


def parse_lenient(raw: dict) -> tuple[Any, list[str]]:
    """Parse a rule set, keeping over-broad operators the gate cannot execute.

    Returns ``(ruleset, unsupported)``. Rules using ``contains``/``ends_with`` sender leaves are
    validated with a placeholder leaf, then carry their original condition so the solver can
    show where they reach; ``unsupported`` names them, and the report rejects them.
    """
    try:
        return rules.parse_ruleset(raw), []
    except rules.RuleError:
        items = list(raw.get("rules") or []) if isinstance(raw, dict) else []
        if not any(isinstance(r, dict) and extended_leaves(r.get("condition")) for r in items):
            raise
    swapped = dict(raw)
    swapped["rules"] = [dict(r, condition=_substitute(r.get("condition"))) for r in items]
    parsed = rules.parse_ruleset(swapped)
    out, unsupported = [], []
    for rule, original in zip(parsed.rules, items, strict=True):
        found = extended_leaves(original.get("condition"))
        if found:
            rule = replace(rule, condition=original["condition"])
            rule = replace(rule, restatement=_restate_rule(rule))
            unsupported += [f"rule {rule.rule_id}: {_describe_leaf(*_leaf(leaf))} is analysed "
                            "but the gate cannot execute it; rewrite it as sender.domain is "
                            "<domain> with include_subdomains" for leaf in found]
        out.append(rule)
    return replace(parsed, rules=tuple(out)), unsupported


def _restate_condition(condition: Any) -> str:
    key, value = next(iter(condition.items()))
    if key == "all":
        return "(" + " and ".join(_restate_condition(c) for c in value) + ")"
    if key == "any":
        return "(" + " or ".join(_restate_condition(c) for c in value) + ")"
    if key == "not":
        return "not " + _restate_condition(value)
    if _is_extended(condition):
        what = "address" if key == "sender.address" else "domain"
        if "contains" in value:
            return (f"the sender's {what} contains the text {value['contains']!r} anywhere "
                    "(no label boundary: look-alike domains match too)")
        return (f"the sender's {what} ends with the text {value['ends_with']!r} "
                "(no label boundary)")
    return rules.restate_condition(condition)


def _restate_rule(rule: Any) -> str:
    try:
        return rules.restate(rule)
    except (rules.RuleError, KeyError, TypeError):
        route = _get(rule, "route")
        action = f"file into {_get(rule, 'folder')}" if route == "file" else route
        return (f"Rule {_get(rule, 'rule_id')}: if {_restate_condition(_get(rule, 'condition'))}"
                f", then {action}.")


def _effective(facts: dict) -> tuple[str, str]:
    original = facts.get("forwarded_from")
    address = normalize_address(original or (facts.get("sender") or {}).get("address") or "")
    domain = domain_of(address) if original else (
        (facts.get("sender") or {}).get("domain") or domain_of(address) or "")
    return address, domain.lower().rstrip(".")


def evaluate(condition: Any, facts: dict, ruleset: Any) -> bool:
    """``rules.evaluate`` plus the over-broad operators the solver understands."""
    key, value = next(iter(condition.items()))
    if key == "all":
        return all(evaluate(c, facts, ruleset) for c in value)
    if key == "any":
        return any(evaluate(c, facts, ruleset) for c in value)
    if key == "not":
        return not evaluate(value, facts, ruleset)
    if _is_extended(condition):
        address, domain = _effective(facts)
        text = address if key == "sender.address" else domain
        if not text:
            return False
        if "contains" in value:
            return str(value["contains"]).lower() in text
        return text.endswith(str(value["ends_with"]).lower())
    return rules.evaluate(condition, facts, ruleset)


def rule_matches(rule: Any, facts: dict, ruleset: Any) -> bool:
    cond = _get(rule, "condition")
    if _reads_content(cond) and facts.get("lang") not in (_get(rule, "languages") or ()):
        return False
    return evaluate(cond, facts, ruleset)


def _messages(mailbox: Iterable[Any]) -> list:
    out = []
    for item in mailbox:
        if isinstance(item, tuple):
            facts, body = item
            if body and not getattr(facts, "body", ""):
                facts = replace(facts, body=body)
            item = facts
        out.append(item)
    return out


def _merge_rules(active: Any, proposed: list) -> Any:
    by_id = {str(_get(r, "rule_id")): r for r in _rules_of(active)}
    order = [str(_get(r, "rule_id")) for r in _rules_of(active)]
    for rule in proposed:
        rid = str(_get(rule, "rule_id"))
        if rid not in by_id:
            order.append(rid)
        by_id[rid] = rule
    return replace(active, rules=tuple(by_id[rid] for rid in order),
                   version=int(_get(active, "version", 0)) + 1)


def _preview(mailbox: list, active: Any, proposed: Any, protections: Any) -> dict:
    before = {d.message_key: d for d in gate.route_mailbox(mailbox, active, protections)}
    after = {d.message_key: d for d in gate.route_mailbox(mailbox, proposed, protections)}
    buckets: dict[str, list] = {"newly_admitted": [], "newly_excluded": [], "unchanged": []}
    for key in sorted(after):
        old, new = before.get(key), after[key]
        was = old is not None and old.route in ADMITTED
        now = new.route in ADMITTED
        bucket = ("newly_admitted" if now and not was else
                  "newly_excluded" if was and not now else "unchanged")
        buckets[bucket].append({
            "message_key": key,
            "before": old.route if old else None,
            "after": new.route,
            "deciding_rule": new.deciding_rule,
            "reason": new.reason,
        })
    return {name: {"count": len(items), "examples": items[:EXAMPLE_LIMIT]}
            for name, items in buckets.items()}


def check(proposal: Any, *, owner: str, mailbox: list, active: Any, protections: Any,
          timeout_ms: int = DEFAULT_TIMEOUT_MS,
          check_fn: Callable[[z3.Solver], Any] | None = None,
          errors: list[str] | None = None, unsupported: list[str] | None = None) -> dict:
    """Return a JSON-safe RuleCheckReport for a proposed RuleSet or list of IntakeRules.

    A list of rules is merged into ``active`` (same ``rule_id`` replaces, new ids append); a
    RuleSet replaces the active rule set. ``errors`` carries schema errors found while parsing;
    ``unsupported`` names over-broad operators from ``parse_lenient`` (they reject).
    """
    mailbox = _messages(mailbox)
    if isinstance(proposal, (list, tuple)):
        proposed_ids = {str(_get(r, "rule_id")) for r in proposal}
        ruleset = _merge_rules(active, list(proposal))
    else:
        ruleset = proposal
        old = {str(_get(r, "rule_id")): digest(r) for r in _rules_of(active)}
        proposed_ids = {str(_get(r, "rule_id")) for r in _rules_of(ruleset)
                        if old.get(str(_get(r, "rule_id"))) != digest(r)}
    unsupported = list(unsupported or [])
    if not unsupported:
        for rule in _rules_of(ruleset):
            unsupported += [f"rule {_get(rule, 'rule_id')}: {_describe_leaf(*_leaf(leaf))} is "
                            "analysed but the gate cannot execute it"
                            for leaf in extended_leaves(_get(rule, "condition"))]
    report: dict[str, Any] = {
        "schema": "rule-check-report/1",
        "owner": owner,
        "checked_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "solver": {"name": "z3", "version": z3.get_version_string(), "timeout_ms": timeout_ms},
        "active_version": int(_get(active, "version", 0)),
        "proposed_version": int(_get(ruleset, "version", 0)),
        "proposed_rules": sorted(proposed_ids),
        "restatement": [],
        "preview": {},
        "counterexamples": [],
        "conflicts": [],
        "dead_rules": [],
        "protected_leaks": [],
        "protected_overlaps": [],
        "targets_protected_mail": [],
        "example_failures": [],
        "indeterminate": [],
        "schema_errors": list(errors or []),
        "unsupported_operators": unsupported,
        "assumptions": [],
        "decision": "reject",
        "reasons": [],
    }
    if _get(ruleset, "owner") not in (None, owner):
        report["schema_errors"].append(
            f"rule set owner {_get(ruleset, 'owner')!r} does not match --owner {owner!r}")
    report["schema_errors"] += check_references(ruleset, proposed_ids)
    if report["schema_errors"]:
        return _decide(report)

    report["restatement"] = _restate(ruleset, proposed_ids)
    if unsupported:
        report["preview"] = {"unavailable": "the proposal uses operators the gate cannot "
                                            "execute, so it cannot be routed; see "
                                            "unsupported_operators"}
    else:
        report["preview"] = _preview(mailbox, active, ruleset, protections)
    report["example_failures"] = _example_failures(ruleset, proposed_ids, mailbox)

    try:
        enc = Encoder(ruleset, timeout_ms=timeout_ms, check_fn=check_fn,
                      conditions=[_get(p, "condition") for p in protections])
        compiled = {str(_get(r, "rule_id")): enc.rule(r) for r in _rules_of(ruleset)}
    except rules.RuleError as exc:
        report["schema_errors"].append(str(exc))
        return _decide(report)
    _protection_findings(enc, ruleset, compiled, protections, proposed_ids, mailbox, report)
    _counterexamples(enc, ruleset, compiled, proposed_ids, report)
    _conflicts_and_dead(enc, ruleset, compiled, proposed_ids, report)
    _label_methods(enc, ruleset, report)
    return _decide(report)


def _label_methods(enc: Encoder, ruleset: Any, report: dict) -> None:
    """Mark each finding as proof or probe; never claim absence for substring leaves."""
    probed = {str(_get(r, "rule_id")) for r in _rules_of(ruleset)
              if extended_leaves(_get(r, "condition"))}
    probes = f"none found among {len(enc.senders)} probe senders (not exhaustive)"

    def method(*rule_ids: str) -> str:
        return "probe" if probed & set(rule_ids) else "proof"

    for item in report["counterexamples"]:
        item["method"] = method(item["rule_id"])
        if item["method"] == "probe" and item["message"] is None:
            item["note"] = item["note"].replace("none exists", probes, 1)
    for item in report["conflicts"]:
        item["method"] = method(*item["rules"])
    for item in report["dead_rules"]:
        item["method"] = method(item["rule_id"])
        if item["method"] == "probe":
            item["note"] += f" ({probes})"
    for key in ("protected_leaks", "protected_overlaps"):
        for item in report[key]:
            item["method"] = method(item["rule_id"])
    report["probe_only_rules"] = sorted(probed)


def _guarded(report: dict, what: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Indeterminate as exc:
        report["indeterminate"].append({"check": what, "detail": str(exc)})
        return "indeterminate"


def _restate(ruleset: Any, proposed_ids: set[str]) -> list[str]:
    lines = []
    for entry in _get(ruleset, "trusted_domains", ()) or ():
        d = _get(entry, "domain")
        if _get(entry, "include_subdomains"):
            lines.append(f"Trusted domain {d} means exactly {d} and its subdomains (for example "
                         f"billing.{d}), never look-alikes such as {d}.evil.example.")
        else:
            lines.append(f"Trusted domain {d} means exactly {d}, not its subdomains "
                         f"(billing.{d} is not trusted) and never {d}.evil.example.")
    addresses = sorted(_get(ruleset, "trusted_addresses", ()) or ())
    if addresses:
        lines.append("Trusted addresses (exact, display names ignored): " + ", ".join(addresses))
    for rule in _rules_of(ruleset):
        rid = str(_get(rule, "rule_id"))
        marker = "proposed" if rid in proposed_ids else "unchanged"
        lines.append(f"({marker}) {_restate_rule(rule)}")
    return lines


def _example_failures(ruleset: Any, proposed_ids: set[str], mailbox: list) -> list[dict]:
    by_key = {m.message_key: m for m in mailbox}
    failures = []
    for rule in _rules_of(ruleset):
        rid = str(_get(rule, "rule_id"))
        if rid not in proposed_ids:
            continue
        for key, must in _examples(rule):
            facts = by_key.get(key)
            if facts is None:
                failures.append({"rule_id": rid, "message_key": key, "must": must,
                                 "actual": None,
                                 "note": "example message is not in the owner's mailbox"})
                continue
            view = facts.to_dict(include_body=True)
            matched = rule_matches(rule, view, ruleset)
            if matched != (must == "match"):
                sender = (view.get("sender") or {}).get("address")
                said = "must match" if must == "match" else "must not match"
                failures.append({
                    "rule_id": rid, "message_key": key, "must": must,
                    "actual": "match" if matched else "no-match",
                    "sender": sender, "subject": view.get("subject"),
                    "note": f"rule {rid} {'matches' if matched else 'does not match'} "
                            f"{key} (from {sender}) but the owner said it {said}"})
    return failures


TARGET_SHARE = 0.5
OVERLAP_EXAMPLES = 5


def protection_intent(protection: Any) -> dict:
    """The protection's condition as declared: word lists cover every language it claims.

    The gate evaluates the literal condition, so a word leaf without terms for a declared
    language misses that language. The intent fills the gap with the union of the leaf's terms;
    a message matching the intent but not the literal condition is a real gap.
    """
    langs = tuple(_get(protection, "languages", ()) or ()) or LANGS

    def widen(node: Any) -> Any:
        key, value = next(iter(node.items()))
        if key in ("all", "any"):
            return {key: [widen(item) for item in value]}
        if key == "not":
            return {key: widen(value)}
        if key in WORD_LEAVES:
            terms = dict(value.get("any_of") or {})
            union = sorted({w for words in terms.values() for w in words})
            for lang in langs:
                terms.setdefault(lang, union)
            return {key: {"any_of": terms}}
        return node

    return widen(_get(protection, "condition"))


def _mailbox_view(ruleset: Any, mailbox: list, prots: list) -> list[dict]:
    """Per owner message: route without and with protections, and the protections it hits."""
    owner = _get(ruleset, "owner")
    # The gate cannot execute over-broad operators; route without those rules (they reject).
    ruleset = replace(ruleset, rules=tuple(r for r in _rules_of(ruleset)
                                           if not extended_leaves(_get(r, "condition"))))
    bare = replace(ruleset, protected=())
    out = []
    for facts in mailbox:
        if getattr(facts, "owner", owner) != owner:
            continue
        view = facts.to_dict(include_body=True)
        hits = [pid for pid, prot in prots if rules.evaluate(_get(prot, "condition"), view,
                                                              ruleset)]
        gaps = [pid for pid, prot in prots if pid not in hits
                and protection_intent(prot) != _get(prot, "condition")
                and evaluate(protection_intent(prot), view, ruleset)]
        out.append({
            "facts": facts, "view": view, "hits": hits, "gaps": gaps,
            "bare": gate.route_message(facts, bare, ()).route,
            "full": gate.route_message(facts, ruleset, [p for pid, p in prots
                                                        if pid.startswith("builtin:")]),
        })
    return out


def _example(item: dict, protection: str | None = None) -> dict:
    facts = item["facts"]
    out = {"message_key": facts.message_key, "sender": item["view"].get("sender", {}).get(
        "address"), "subject": item["view"].get("subject")}
    if protection:
        out["protection"] = protection
    return out


def _protection_findings(enc: Encoder, ruleset: Any, compiled: dict, builtin: Any,
                         proposed_ids: set[str], mailbox: list, report: dict) -> None:
    prots = _protections(ruleset, builtin)
    rule_list = _rules_of(ruleset)
    items = _mailbox_view(ruleset, mailbox, prots) if mailbox else []
    blocked = [enc.compile(_get(p, "condition")) for _, p in prots]
    for rule in rule_list:
        route = _get(rule, "route")
        rid = str(_get(rule, "rule_id"))
        if route not in ADMITTED or rid not in proposed_ids:
            continue
        stricter = [compiled[str(_get(q, "rule_id"))] for q in rule_list
                    if _rank(_get(q, "route")) < _rank(route)]
        bare_admits = z3.And(compiled[rid], enc.admit_guard(route),
                             *[z3.Not(s) for s in stricter])
        gate_admits = z3.And(bare_admits, *[z3.Not(b) for b in blocked])
        matches = [i for i in items if i["bare"] in ADMITTED
                   and rule_matches(rule, i["view"], ruleset)]
        protected = [i for i in matches if i["hits"]]
        # Owner categories are deliberate carve-outs from trusted senders; built-in categories
        # mark account and security mail, so only they decide whether a rule targets it.
        # The share is over every message the rule matches, even where a stricter rule wins:
        # it measures what the rule is aimed at.
        aimed = [i for i in items if rule_matches(rule, i["view"], ruleset)]
        targeted = [i for i in aimed if any(h.startswith("builtin:") for h in i["hits"])]

        # 1. Real gaps: protected by the protection's declared intent, admitted by the gate.
        for pid, prot in prots:
            intent = protection_intent(prot)
            mail = [i for i in items if pid in i["gaps"] and i["full"].route in ADMITTED
                    and i["full"].deciding_rule == rid]
            found = None
            if intent != _get(prot, "condition"):
                def leak(intent: dict = intent, gate_admits: Any = gate_admits) -> Any:
                    return enc.solve(gate_admits, enc.compile(intent))

                found = _guarded(report, f"protected-leak {rid} x {pid}", leak)
            if isinstance(found, dict) or mail:
                report["protected_leaks"].append({
                    "rule_id": rid, "protection": pid, "route": route,
                    "message": found if isinstance(found, dict) else None,
                    "mailbox_examples": [_example(i) for i in mail[:OVERLAP_EXAMPLES]],
                    "note": f"rule {rid} would send {pid} mail to {route} because the protection "
                            "does not cover the message's language"
                            + (f" (for example from {_addr_str(found)} in "
                               f"{found['lang']})" if isinstance(found, dict) else "")})

        # 2. Overlaps: admitted only if protections did not exist (a warning).
        for pid, prot in prots:
            mail = [i for i in protected if pid in i["hits"]]

            def overlap(prot: Any = prot, bare_admits: Any = bare_admits) -> Any:
                return enc.solve(bare_admits, enc.compile(_get(prot, "condition")))

            found = _guarded(report, f"protected-overlap {rid} x {pid}", overlap)
            if not mail and not isinstance(found, dict):
                continue
            report["protected_overlaps"].append({
                "rule_id": rid, "protection": pid, "route": route,
                "message": found if isinstance(found, dict) else None,
                "mailbox_count": len(mail),
                "mailbox_examples": [_example(i, pid) for i in mail[:OVERLAP_EXAMPLES]],
                "note": f"rule {rid} would admit {pid.split(':', 1)[1]} mail "
                        f"({len(mail)} in the mailbox) if protections did not exist; it is "
                        f"still kept from the AI by {pid}"})

        # 3. Rules aimed at protected mail.
        if targeted and len(targeted) / len(aimed) >= TARGET_SHARE:
            share = len(targeted) / len(aimed)
            kinds = sorted({h for i in targeted for h in i["hits"] if h.startswith("builtin:")})
            report["targets_protected_mail"].append({
                "rule_id": rid, "route": route, "matches": len(aimed),
                "protected": len(targeted), "share": round(share, 3), "protections": kinds,
                "mailbox_examples": [_example(i, i["hits"][0])
                                     for i in targeted[:OVERLAP_EXAMPLES]],
                "note": f"{len(targeted)} of the {len(aimed)} messages rule {rid} matches "
                        f"in the current mailbox ({share:.0%}) are protected "
                        f"({', '.join(kinds)}); a rule mostly aimed at protected mail is "
                        "refused, for example "
                        + ", ".join(i["facts"].message_key for i in targeted[:3])})


def _counterexamples(enc: Encoder, ruleset: Any, compiled: dict, proposed_ids: set[str],
                     report: dict) -> None:
    for rule in _rules_of(ruleset):
        rid = str(_get(rule, "rule_id"))
        if rid not in proposed_ids:
            continue
        cond = _get(rule, "condition")
        for leaf in iter_leaves(cond):
            key, spec = _leaf(leaf)
            if key in SENDER_LEAVES and isinstance(spec, dict):
                _sender_findings(enc, ruleset, rid, rule, compiled[rid], leaf, key, spec, report)
            elif key in WORD_LEAVES and isinstance(spec, dict):
                _word_findings(enc, rid, rule, compiled[rid], leaf, key, spec, report)


def _exact_meaning(enc: Encoder, key: str, spec: dict) -> z3.BoolRef:
    value = (_leaf_value(spec) or "").lower()
    if key == "sender.address" and "@" in value and not value.startswith("@"):
        return enc.where(lambda a, _d: a == value)
    domain = value.split("@")[-1].strip(".")
    if not domain:
        return enc.false()
    return enc.domain_is(domain, True)


def _probe_domains(value: str, related: list[Any]) -> tuple[list[str], list[str]]:
    bases = [str(_get(e, "domain")).lower() for e in related]
    value = value.lower().split("@")[-1].strip(".")
    if value and "." in value and value not in bases:
        bases.append(value)
    outside = []
    inside = []
    for base in bases:
        outside += [f"{base}.evil.example", base.replace(".", "-") + ".example"]
        inside += [f"billing.{base}", base]
    if value and "." not in value:
        outside += [f"{value}.example.evil.example", f"{value}-example.example"]
    return list(dict.fromkeys(outside)), list(dict.fromkeys(inside))


def _sender_findings(enc: Encoder, ruleset: Any, rid: str, rule: Any, rule_z3: Any, leaf: dict,
                     key: str, spec: dict, report: dict) -> None:
    value = _leaf_value(spec) or ""
    related = _related_domains(value.split("@")[-1], ruleset)
    outside, inside = _probe_domains(value, related)
    # Compare with the trusted list's exact meaning; only a leaf unrelated to the trusted list
    # is compared with its own label-boundary meaning instead.
    allowed = enc.trusted() if related else z3.Or(enc.trusted(), _exact_meaning(enc, key, spec))
    leaf_z3 = enc.compile(leaf)
    desc = _describe_leaf(key, spec)

    def broader() -> dict | None:
        base = (rule_z3, leaf_z3, z3.Not(allowed))
        for probe in outside:
            found = enc.solve(*base, enc.domain_eq(probe))
            if found:
                return found
        hints = [str(_get(e, "domain")).lower() for e in related]
        if hints:
            found = enc.solve(*base, enc.where(lambda _a, d: any(h in d for h in hints)))
            if found:
                return found
        return enc.solve(*base)

    found = _guarded(report, f"counterexample {rid} {key}", broader)
    if found != "indeterminate":
        report["counterexamples"].append({
            "rule_id": rid, "leaf": desc, "kind": "unexpected-match", "message": found,
            "note": (f"{_addr_str(found)} matches rule {rid} but is outside the trusted list's "
                     "exact meaning" + ("" if related else
                                        f" and outside the label-boundary meaning of {value!r}"))
            if found else
            f"none exists: no sender outside the trusted list or {value!r} matches rule {rid}"})

    domain_related = [e for e in related if key == "sender.domain"
                      or "ends_with" in spec or "contains" in spec]
    if domain_related:
        intended = enc.trusted_domains(domain_related)
        free_leaf = enc.rule(rule, {id(leaf): enc.true()})

        def narrower() -> dict | None:
            base = (free_leaf, z3.Not(leaf_z3), intended)
            for probe in inside:
                found = enc.solve(*base, enc.domain_eq(probe))
                if found:
                    return found
            return enc.solve(*base)

        found = _guarded(report, f"counterexample-narrower {rid} {key}", narrower)
        if found != "indeterminate":
            names = ", ".join(str(_get(e, "domain")) for e in domain_related)
            report["counterexamples"].append({
                "rule_id": rid, "leaf": desc, "kind": "unexpected-no-match", "message": found,
                "note": (f"{_addr_str(found)} is trusted ({names}) and meets the rest of rule "
                         f"{rid}, but {key} does not match it")
                if found else
                f"none exists: every trusted sender of {names} meeting the rest of rule {rid} "
                "matches"})

    if key == "sender.domain":
        reported = {c["message"]["sender"]["domain"] for c in report["counterexamples"]
                    if c["rule_id"] == rid and c["message"]}
        for probe in [p for p in inside[:1] + outside[:1] if p not in reported]:
            def boundary(probe: str = probe) -> dict | None:
                return enc.solve(rule_z3, enc.domain_eq(probe))

            found = _guarded(report, f"boundary {rid} {probe}", boundary)
            if found == "indeterminate":
                continue
            report["counterexamples"].append({
                "rule_id": rid, "leaf": desc,
                "kind": "boundary-match" if found else "boundary-no-match",
                "message": found or {"constructed": True, "sender": {"domain": probe}},
                "note": f"a message from {probe} would {'match' if found else 'not match'} "
                        f"rule {rid}"})


def _word_findings(enc: Encoder, rid: str, rule: Any, rule_z3: Any, leaf: dict, key: str,
                   spec: dict, report: dict) -> None:
    listed = set((spec.get("any_of") or {}).keys())
    missing = [lang for lang in LANGS if lang not in listed]
    desc = _describe_leaf(key, spec)
    if not missing:
        report["counterexamples"].append({
            "rule_id": rid, "leaf": desc, "kind": "language-gap", "message": None,
            "note": f"none exists: rule {rid} lists words for all of {', '.join(LANGS)}"})
        return
    free_leaf = enc.compile(_get(rule, "condition"), {id(leaf): enc.true()})
    lang_out = enc._enum("lang", LANGS, missing)

    def query() -> dict | None:
        return enc.solve(free_leaf, z3.Not(enc.compile(leaf)), lang_out)

    found = _guarded(report, f"language-gap {rid} {key}", query)
    if found == "indeterminate":
        return
    report["counterexamples"].append({
        "rule_id": rid, "leaf": desc, "kind": "language-gap", "message": found,
        "note": (f"a message in language {found['lang']} meeting the rest of rule {rid} would "
                 f"not match: {key} lists words only for {', '.join(sorted(listed))}")
        if found else f"none exists: rule {rid} cannot match outside {sorted(listed)}"})


def _conflicts_and_dead(enc: Encoder, ruleset: Any, compiled: dict, proposed_ids: set[str],
                        report: dict) -> None:
    rule_list = _rules_of(ruleset)
    for i, a in enumerate(rule_list):
        for b in rule_list[i + 1:]:
            ra, rb = str(_get(a, "rule_id")), str(_get(b, "rule_id"))
            if ra not in proposed_ids and rb not in proposed_ids:
                continue
            route_a, route_b = _get(a, "route"), _get(b, "route")
            if (route_a, _get(a, "folder")) == (route_b, _get(b, "folder")):
                continue

            def query(ra: str = ra, rb: str = rb) -> dict | None:
                return enc.solve(compiled[ra], compiled[rb])

            found = _guarded(report, f"conflict {ra} x {rb}", query)
            if isinstance(found, dict):
                winner = ra if _rank(route_a) <= _rank(route_b) else rb
                report["conflicts"].append({
                    "rules": [ra, rb], "routes": [route_a, route_b], "winner": winner,
                    "message": found,
                    "note": f"a message from {_addr_str(found)} matches both {ra} ({route_a}) "
                            f"and {rb} ({route_b}); the strictest route wins, so {winner} decides"})
    for rule in rule_list:
        rid = str(_get(rule, "rule_id"))
        if rid not in proposed_ids:
            continue
        route = _get(rule, "route")
        stricter = [(str(_get(q, "rule_id")), compiled[str(_get(q, "rule_id"))])
                    for q in rule_list if _rank(_get(q, "route")) < _rank(route)]

        def dead_query(rid: str = rid, route: str = route, stricter: list = stricter) -> Any:
            if enc.solve(compiled[rid]) is None:
                return "can never match: its condition is unsatisfiable"
            if route in ADMITTED and enc.solve(compiled[rid], enc.admit_guard(route)) is None:
                return (f"can never reach {route}: built-in gate rules (inspectability, "
                        "authentication, automated-mail markers) always override it")
            if stricter and enc.solve(compiled[rid], *[z3.Not(s) for _, s in stricter]) is None:
                names = ", ".join(name for name, _ in stricter)
                return f"never decides: a stricter rule ({names}) always matches as well"
            return None

        found = _guarded(report, f"dead-rule {rid}", dead_query)
        if isinstance(found, str) and found != "indeterminate":
            report["dead_rules"].append({"rule_id": rid, "note": f"rule {rid} {found}"})


def _decide(report: dict) -> dict:
    rejects: list[str] = []
    notes: list[str] = []
    for err in report["schema_errors"]:
        rejects.append(f"schema/reference error: {err}")
    for leak in report["protected_leaks"]:
        rejects.append(f"protected leak: {leak['note']}")
    for target in report["targets_protected_mail"]:
        rejects.append(f"targets protected mail: {target['note']}")
    for fail in report["example_failures"]:
        rejects.append(f"example disagreement on {fail['message_key']}: {fail['note']}")
    for item in report.get("unsupported_operators", []):
        rejects.append(f"unsupported operator: {item}")
    for item in report["indeterminate"]:
        rejects.append(f"solver indeterminate ({item['check']}); the proposal cannot be accepted "
                       "without a definite answer")
    for rid in report.get("probe_only_rules", []):
        notes.append(f"rule {rid} has a substring sender leaf: its solver findings are probes, "
                     "not proofs, so it is not proven safe")
    for c in report["protected_overlaps"]:
        notes.append(f"warning: protected overlap: {c['note']}")
    for c in report["conflicts"]:
        notes.append(f"conflict: {c['note']}")
    for d in report["dead_rules"]:
        notes.append(f"dead rule: {d['note']}")
    for c in report["counterexamples"]:
        if c["kind"] in ("unexpected-match", "unexpected-no-match") and c["message"]:
            notes.append(f"counterexample ({c['kind']}): {c['note']}")
    report["decision"] = "reject" if rejects else "accept"
    lines = [f"reject: {r}" for r in rejects] + [f"note: {n}" for n in notes]
    if not rejects and not report.get("probe_only_rules"):
        lines.insert(0, "accept: no protected leak, no rule aimed at protected mail, every "
                        "example agrees, no schema error, and every solver query was decided")
    report["reasons"] = [f"{i}. {text}" for i, text in enumerate(lines, 1)]
    return report


def summary(report: dict) -> str:
    """Human-readable summary of a RuleCheckReport."""
    out = [f"Rule check for {report.get('owner')}: {report['decision'].upper()}"]
    if report.get("restatement"):
        out.append("Restatement:")
        out += [f"  - {line}" for line in report["restatement"]]
    preview = report.get("preview") or {}
    if "unavailable" in preview:
        out.append(f"Preview unavailable: {preview['unavailable']}")
    elif preview:
        out.append("Preview: " + ", ".join(f"{k.replace('_', ' ')} {v['count']}"
                                            for k, v in preview.items()))
        for name in ("newly_admitted", "newly_excluded"):
            for ex in preview.get(name, {}).get("examples", []):
                out.append(f"  {name.replace('_', ' ')}: {ex['message_key']} "
                           f"({ex['before']} -> {ex['after']})")
    for c in report.get("counterexamples", []):
        out.append(f"Counterexample [{c['kind']}] {c['note']}")
    for c in report.get("conflicts", []):
        out.append(f"Conflict: {c['note']}")
    for d in report.get("dead_rules", []):
        out.append(f"Dead rule: {d['note']}")
    for leak in report.get("protected_leaks", []):
        out.append(f"Protected leak: {leak['note']}")
    for target in report.get("targets_protected_mail", []):
        out.append(f"Targets protected mail: {target['note']}")
    for overlap in report.get("protected_overlaps", []):
        out.append(f"Warning (protected overlap): {overlap['note']}")
    for f in report.get("example_failures", []):
        out.append(f"Example failure: {f['message_key']}: {f['note']}")
    out.append("Reasons:")
    out += [f"  {r}" for r in report.get("reasons", [])]
    return "\n".join(out)
