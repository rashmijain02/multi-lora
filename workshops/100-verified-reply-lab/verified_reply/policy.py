"""Approved, versioned policy bundles ("policy-bundle/1") and the operator-selected active one.

Parsing is strict and fails closed: unknown keys, ill-typed literals, cyclic definitions, or
references to undeclared facts, actions, definitions, or sources raise :class:`PolicyError`.
"""

from __future__ import annotations

import copy
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import ContractError, check_keys, digest, require_id

BUNDLE_SCHEMA = "policy-bundle/1"
INDEX_SCHEMA = "policy-index/1"
OVERRIDE_FILE = "active-policy.json"
MAX_EXPR_DEPTH = 32
FACT_TYPES = ("enum", "int", "bool")
COMPARISONS = ("lt", "le", "gt", "ge")
EXPR_OPS = ("const", "ref", "all", "any", "not", "eq", "ne", "in", *COMPARISONS)


class PolicyError(ValueError):
    """A policy bundle, index, or operator override is invalid or not approved."""


def _keys(raw: Any, required: set[str], optional: set[str], where: str) -> dict[str, Any]:
    try:
        return check_keys(raw, required, optional, where)
    except ContractError as exc:
        raise PolicyError(str(exc)) from exc


def _id(value: Any, label: str) -> str:
    try:
        return require_id(value, label)
    except ContractError as exc:
        raise PolicyError(str(exc)) from exc


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _name_list(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise PolicyError(f"{label} must be a list.")
    names = tuple(_id(item, label) for item in value)
    if len(set(names)) != len(names):
        raise PolicyError(f"{label} contains duplicates.")
    return names


@dataclass(frozen=True)
class FactSpec:
    name: str
    type: str
    values: tuple[str, ...] | None = None
    min: int | None = None
    max: int | None = None

    def accepts(self, value: Any) -> bool:
        if self.type == "bool":
            return isinstance(value, bool)
        if self.type == "int":
            return _is_int(value) and self.min <= value <= self.max
        return isinstance(value, str) and value in (self.values or ())


@dataclass(frozen=True)
class ItemSpec:
    name: str
    kind: str
    mode: str
    rule: str | None
    requires_actions: tuple[str, ...] = ()
    requires_any_action: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class PolicyBundle:
    id: str
    version: int
    persona: str
    digest: str
    facts: dict[str, FactSpec]
    definitions: dict[str, dict]
    actions: dict[str, ItemSpec]
    claims: dict[str, ItemSpec]
    invariants: tuple[tuple[str, dict], ...]
    exclusive: tuple[tuple[str, str], ...]
    clarification_action: str
    sources: dict[str, dict]
    exclusions: tuple[str, ...]
    raw: dict

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    def obligation_expr(self, item: ItemSpec) -> dict:
        if item.mode == "forbidden":
            return {"const": False}
        if item.mode == "always":
            return {"const": True}
        return {"ref": item.rule}

    def referenced_facts(self, expr: dict) -> set[str]:
        found: set[str] = set()
        self._collect(expr, found, set())
        return found

    def _collect(self, expr: dict, found: set[str], seen: set[str]) -> None:
        (op, arg), = expr.items()
        if op == "ref":
            if arg not in seen:
                seen.add(arg)
                self._collect(self.definitions[arg], found, seen)
        elif op in ("all", "any"):
            for child in arg:
                self._collect(child, found, seen)
        elif op == "not":
            self._collect(arg, found, seen)
        elif op != "const":
            found.add(arg[0])


def _parse_fact(name: str, raw: Any) -> FactSpec:
    where = f"fact {name!r}"
    if not isinstance(raw, dict) or raw.get("type") not in FACT_TYPES:
        raise PolicyError(f"{where} must declare a type in {FACT_TYPES}.")
    kind = raw["type"]
    if kind == "bool":
        _keys(raw, {"type"}, {"description"}, where)
        return FactSpec(name, "bool")
    if kind == "int":
        _keys(raw, {"type", "min", "max"}, {"description"}, where)
        low, high = raw["min"], raw["max"]
        if not (_is_int(low) and _is_int(high)) or low > high:
            raise PolicyError(f"{where} needs integer min <= max.")
        return FactSpec(name, "int", min=low, max=high)
    _keys(raw, {"type", "values"}, {"description"}, where)
    values = raw["values"]
    if (not isinstance(values, list) or not values
            or not all(isinstance(v, str) and v for v in values)
            or len(set(values)) != len(values)):
        raise PolicyError(f"{where} needs a non-empty list of distinct string values.")
    return FactSpec(name, "enum", values=tuple(values))


class _ExprChecker:
    def __init__(self, facts: dict[str, FactSpec], definitions: dict[str, Any]):
        self.facts = facts
        self.definitions = definitions

    def fact(self, value: Any, where: str) -> FactSpec:
        if not isinstance(value, str) or value not in self.facts:
            raise PolicyError(f"{where} references undeclared fact {value!r}.")
        return self.facts[value]

    def literal(self, spec: FactSpec, value: Any, where: str) -> None:
        if not spec.accepts(value):
            raise PolicyError(f"{where}: literal {value!r} is outside the domain of {spec.name!r}.")

    def check(self, expr: Any, where: str, depth: int = 0) -> set[str]:
        """Validate ``expr``; return the definition names it references directly."""
        if depth > MAX_EXPR_DEPTH:
            raise PolicyError(f"{where} is nested deeper than {MAX_EXPR_DEPTH}.")
        if not isinstance(expr, dict) or len(expr) != 1:
            raise PolicyError(f"{where} must be an object with exactly one operator.")
        (op, arg), = expr.items()
        if op not in EXPR_OPS:
            raise PolicyError(f"{where} uses unknown operator {op!r}.")
        if op == "const":
            if not isinstance(arg, bool):
                raise PolicyError(f"{where}: const must be a boolean.")
            return set()
        if op == "ref":
            if not isinstance(arg, str) or arg not in self.definitions:
                raise PolicyError(f"{where} references undefined definition {arg!r}.")
            return {arg}
        if op in ("all", "any"):
            if not isinstance(arg, list):
                raise PolicyError(f"{where}: {op} needs a list.")
            refs: set[str] = set()
            for index, child in enumerate(arg):
                refs |= self.check(child, f"{where}.{op}[{index}]", depth + 1)
            return refs
        if op == "not":
            return self.check(arg, f"{where}.not", depth + 1)
        if not isinstance(arg, list) or len(arg) != 2:
            raise PolicyError(f"{where}: {op} needs [fact, literal].")
        spec = self.fact(arg[0], where)
        if op in COMPARISONS:
            if spec.type != "int":
                raise PolicyError(f"{where}: {op} applies only to int facts, not {spec.name!r}.")
            if not _is_int(arg[1]):
                raise PolicyError(f"{where}: {op} needs an integer literal.")
        elif op == "in":
            if not isinstance(arg[1], list) or not arg[1]:
                raise PolicyError(f"{where}: in needs a non-empty literal list.")
            for literal in arg[1]:
                self.literal(spec, literal, where)
        else:
            self.literal(spec, arg[1], where)
        return set()


def _check_acyclic(graph: dict[str, set[str]]) -> None:
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> None:
        if state.get(node) == 2:
            return
        if state.get(node) == 1:
            cycle = " -> ".join(path[path.index(node):] + [node])
            raise PolicyError(f"Definitions are cyclic: {cycle}.")
        state[node] = 1
        for child in sorted(graph[node]):
            visit(child, path + [node])
        state[node] = 2

    for name in sorted(graph):
        visit(name, [])


def _parse_item(name: str, kind: str, raw: Any, definitions: dict, actions: set[str],
                sources: dict) -> ItemSpec:
    where = f"{kind} {name!r}"
    _keys(raw, set(), {"forbidden", "always", "permitted_if", "requires_actions",
                       "requires_any_action", "sources", "description"}, where)
    modes = [mode for mode in ("forbidden", "always", "permitted_if") if mode in raw]
    if len(modes) != 1:
        raise PolicyError(f"{where} must have exactly one of forbidden, always, permitted_if.")
    mode = modes[0]
    rule = None
    if mode == "permitted_if":
        rule = raw["permitted_if"]
        if not isinstance(rule, str) or rule not in definitions:
            raise PolicyError(f"{where}: permitted_if must name a definition, not {rule!r}.")
    elif raw[mode] is not True:
        raise PolicyError(f"{where}: {mode} must be true.")
    required = _name_list(raw.get("requires_actions", []), f"{where} requires_actions")
    any_of = _name_list(raw.get("requires_any_action", []), f"{where} requires_any_action")
    for action in required + any_of:
        if action not in actions:
            raise PolicyError(f"{where} requires undeclared action {action!r}.")
    item_sources = raw.get("sources", [])
    if not isinstance(item_sources, list) or not all(
        isinstance(key, str) and key in sources for key in item_sources
    ):
        raise PolicyError(f"{where}: sources must be a list of declared source keys.")
    return ItemSpec(name, kind, mode, rule, required, any_of, tuple(item_sources))


def parse_bundle(raw: Any) -> PolicyBundle:
    _keys(raw, {"schema", "id", "version", "persona", "approved_by", "approved_on", "sources",
                "facts", "definitions", "actions", "claims", "clarification_action"},
          {"invariants", "exclusive", "exclusions", "description"}, "PolicyBundle")
    if raw["schema"] != BUNDLE_SCHEMA:
        raise PolicyError(f"PolicyBundle.schema must be {BUNDLE_SCHEMA!r}.")
    if not _is_int(raw["version"]) or raw["version"] < 1:
        raise PolicyError("PolicyBundle.version must be a positive integer.")
    for key in ("approved_by", "approved_on"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise PolicyError(f"PolicyBundle.{key} must be a non-empty string.")

    sources_raw = raw["sources"]
    if not isinstance(sources_raw, dict):
        raise PolicyError("PolicyBundle.sources must be an object.")
    for key, source in sources_raw.items():
        _id(key, "source key")
        _keys(source, {"path", "text"}, {"clause"}, f"source {key!r}")
        if not isinstance(source["path"], str) or not isinstance(source["text"], str):
            raise PolicyError(f"source {key!r} needs string path and text.")

    facts_raw = raw["facts"]
    if not isinstance(facts_raw, dict) or not facts_raw:
        raise PolicyError("PolicyBundle.facts must be a non-empty object.")
    facts = {_id(name, "fact name"): _parse_fact(name, spec) for name, spec in facts_raw.items()}

    definitions = raw["definitions"]
    if not isinstance(definitions, dict):
        raise PolicyError("PolicyBundle.definitions must be an object.")
    checker = _ExprChecker(facts, definitions)
    graph = {
        _id(name, "definition name"): checker.check(expr, f"definition {name!r}")
        for name, expr in definitions.items()
    }
    _check_acyclic(graph)

    invariants: list[tuple[str, dict]] = []
    invariants_raw = raw.get("invariants", [])
    if not isinstance(invariants_raw, list):
        raise PolicyError("PolicyBundle.invariants must be a list.")
    for entry in invariants_raw:
        _keys(entry, {"id", "expr"}, {"sources", "description"}, "invariant")
        inv_id = _id(entry["id"], "invariant id")
        checker.check(entry["expr"], f"invariant {inv_id!r}")
        if not all(key in sources_raw for key in entry.get("sources", [])):
            raise PolicyError(f"invariant {inv_id!r} cites undeclared sources.")
        invariants.append((inv_id, copy.deepcopy(entry["expr"])))
    if len({inv_id for inv_id, _ in invariants}) != len(invariants):
        raise PolicyError("Invariant ids must be unique.")

    for section in ("actions", "claims"):
        if not isinstance(raw[section], dict):
            raise PolicyError(f"PolicyBundle.{section} must be an object.")
    action_names = {_id(name, "action name") for name in raw["actions"]}
    actions = {
        name: _parse_item(name, "action", spec, definitions, action_names, sources_raw)
        for name, spec in raw["actions"].items()
    }
    claims = {
        _id(name, "claim name"): _parse_item(name, "claim", spec, definitions, action_names,
                                             sources_raw)
        for name, spec in raw["claims"].items()
    }

    exclusive: list[tuple[str, str]] = []
    exclusive_raw = raw.get("exclusive", [])
    if not isinstance(exclusive_raw, list):
        raise PolicyError("PolicyBundle.exclusive must be a list of action pairs.")
    for pair in exclusive_raw:
        if (not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]
                or not all(isinstance(a, str) and a in actions for a in pair)):
            raise PolicyError(f"exclusive entry {pair!r} must name two distinct actions.")
        exclusive.append((pair[0], pair[1]))

    if raw["clarification_action"] not in actions:
        raise PolicyError("clarification_action must name a declared action.")
    exclusions = raw.get("exclusions", [])
    if not isinstance(exclusions, list) or not all(isinstance(e, str) for e in exclusions):
        raise PolicyError("PolicyBundle.exclusions must be a list of strings.")

    return PolicyBundle(
        id=_id(raw["id"], "policy id"),
        version=raw["version"],
        persona=_id(raw["persona"], "persona"),
        digest=digest(raw),
        facts=facts,
        definitions=copy.deepcopy(definitions),
        actions=actions,
        claims=claims,
        invariants=tuple(invariants),
        exclusive=tuple(exclusive),
        clarification_action=raw["clarification_action"],
        sources=copy.deepcopy(sources_raw),
        exclusions=tuple(exclusions),
        raw=copy.deepcopy(raw),
    )


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PolicyError(f"Cannot read {label} {Path(path).name}: {exc}") from exc


def load_bundle(path: Path) -> PolicyBundle:
    return parse_bundle(_read_json(path, "policy bundle"))


def _plain_name(name: Any, label: str) -> str:
    if (not isinstance(name, str) or not name.endswith(".json") or Path(name).name != name
            or name.startswith(".")):
        raise PolicyError(f"{label} must be a plain .json file name.")
    return name


def _read_index(policy_dir: Path) -> dict[str, dict]:
    index = _keys(_read_json(Path(policy_dir) / "index.json", "policy index"),
                  {"schema", "personas"}, set(), "PolicyIndex")
    if index["schema"] != INDEX_SCHEMA or not isinstance(index["personas"], dict):
        raise PolicyError(f"PolicyIndex.schema must be {INDEX_SCHEMA!r} with a personas object.")
    for persona, entry in index["personas"].items():
        _keys(entry, {"default", "approved", "templates"}, set(), f"index persona {persona!r}")
        approved = entry["approved"]
        if not isinstance(approved, list):
            raise PolicyError(f"index persona {persona!r}: approved must be a list.")
        for name in approved:
            _plain_name(name, "approved bundle")
        if entry["default"] not in approved:
            raise PolicyError(f"index persona {persona!r}: default must be approved.")
    return index["personas"]


def _persona_entry(policy_dir: Path, persona: str) -> dict:
    personas = _read_index(policy_dir)
    if persona not in personas:
        raise PolicyError(f"No approved policy for persona {persona!r}.")
    return personas[persona]


def _read_override(operator_dir: Path | None) -> dict[str, str]:
    if operator_dir is None:
        return {}
    path = Path(operator_dir) / OVERRIDE_FILE
    if not path.exists():
        return {}
    data = _read_json(path, "operator override")
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in data.items()
    ):
        raise PolicyError("Operator override must map persona ids to bundle file names.")
    return data


class PolicyStore:
    """Resolves the active approved bundle per persona; re-reads index and override each call."""

    def __init__(self, policy_dir: Path, operator_dir: Path | None = None):
        self.policy_dir = Path(policy_dir)
        self.operator_dir = Path(operator_dir) if operator_dir is not None else None
        self._cache: dict[Path, tuple[tuple[int, int], PolicyBundle]] = {}
        self._lock = threading.Lock()

    def approved(self, persona: str) -> list[str]:
        return list(_persona_entry(self.policy_dir, persona)["approved"])

    def active_name(self, persona: str) -> str:
        entry = _persona_entry(self.policy_dir, persona)
        name = _read_override(self.operator_dir).get(persona, entry["default"])
        if name not in entry["approved"]:
            raise PolicyError(f"Active policy {name!r} for {persona!r} is not approved.")
        return name

    def active_bundle(self, persona: str) -> PolicyBundle:
        path = self.policy_dir / self.active_name(persona)
        try:
            stat = path.stat()
        except OSError as exc:
            raise PolicyError(f"Policy bundle {path.name} is missing.") from exc
        key = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            cached = self._cache.get(path)
        if cached and cached[0] == key:
            bundle = cached[1]
        else:
            bundle = load_bundle(path)
            with self._lock:
                self._cache[path] = (key, bundle)
        if bundle.persona != persona:
            raise PolicyError(f"Policy bundle {path.name} is not for persona {persona!r}.")
        return bundle

    def templates_path(self, persona: str) -> Path:
        name = _persona_entry(self.policy_dir, persona)["templates"]
        if not isinstance(name, str) or not name.endswith(".json"):
            raise PolicyError("Templates entry must be a relative .json path.")
        root = self.policy_dir.resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise PolicyError("Templates path must stay inside the policy directory.")
        return path


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def activate(operator_dir: Path, persona: str, bundle_name: str | None,
             policy_dir: Path) -> None:
    """Select an approved bundle for ``persona``; ``None`` resets to the index default."""
    entry = _persona_entry(Path(policy_dir), persona)
    if bundle_name is not None:
        if bundle_name not in entry["approved"]:
            raise PolicyError(f"Bundle {bundle_name!r} is not approved for {persona!r}.")
        bundle = load_bundle(Path(policy_dir) / bundle_name)
        if bundle.persona != persona:
            raise PolicyError(f"Bundle {bundle_name!r} is not for persona {persona!r}.")
    operator_dir = Path(operator_dir)
    override = _read_override(operator_dir)
    if bundle_name is None:
        override.pop(persona, None)
    else:
        override[persona] = bundle_name
    path = operator_dir / OVERRIDE_FILE
    if override:
        operator_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(path, json.dumps(override, indent=2, sort_keys=True) + "\n")
    elif path.exists():
        path.unlink()
