"""Decision backends: a Kleene three-valued Python baseline and a Z3 SMT backend.

Both receive the same bundle and fact map (``None`` = unknown) and answer two questions:
is the premise set ``B`` (domains, known facts, invariants) consistent, and does an
obligation ``O`` hold in every completion of the unknown facts?

The Python baseline evaluates expressions in Kleene logic, so it cannot see tautologies over
unknown facts (``x <= 5 OR x > 5`` is unknown when ``x`` is) or use domain bounds, and it
cannot detect conflicts among invariants that mention unknown facts. Those gaps are the
point of the comparison; it is a baseline, not a verifier.

The Z3 backend never assumes ``O``: it checks ``B AND NOT O`` (``unsat`` means ``O`` holds),
then ``B AND O`` to separate a definite violation from an underdetermined plan.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import z3

from .policy import COMPARISONS, PolicyBundle

STATUSES = ("holds", "violated", "undetermined", "indeterminate")


@dataclass
class Outcome:
    status: str
    missing_facts: list[str] = field(default_factory=list)
    witness: dict[str, Any] = field(default_factory=dict)


class Session(Protocol):
    def consistency(self) -> tuple[str, list[str]]: ...

    def check(self, expr: dict) -> Outcome: ...


def _domain_violations(bundle: PolicyBundle, facts: dict[str, Any]) -> list[str]:
    return sorted(
        f"domain:{name}" for name, spec in bundle.facts.items()
        if facts.get(name) is not None and not spec.accepts(facts[name])
    )


def _unknown_in(bundle: PolicyBundle, facts: dict[str, Any], expr: dict) -> list[str]:
    return sorted(name for name in bundle.referenced_facts(expr) if facts.get(name) is None)


class PythonSession:
    def __init__(self, bundle: PolicyBundle, facts: dict[str, Any]):
        self.bundle = bundle
        self.facts = {name: facts.get(name) for name in bundle.facts}
        self._domain = _domain_violations(bundle, self.facts)

    def evaluate(self, expr: dict) -> bool | None:
        (op, arg), = expr.items()
        if op == "const":
            return arg
        if op == "ref":
            return self.evaluate(self.bundle.definitions[arg])
        if op == "not":
            value = self.evaluate(arg)
            return None if value is None else not value
        if op in ("all", "any"):
            values = [self.evaluate(child) for child in arg]
            decisive = op == "any"
            if decisive in values:
                return decisive
            return None if None in values else not decisive
        value = self.facts.get(arg[0])
        if value is None:
            return None
        literal = arg[1]
        if op == "eq":
            return value == literal and type(value) is type(literal)
        if op == "ne":
            return not (value == literal and type(value) is type(literal))
        if op == "in":
            return any(value == item and type(value) is type(item) for item in literal)
        return {"lt": value < literal, "le": value <= literal,
                "gt": value > literal, "ge": value >= literal}[op]

    def consistency(self) -> tuple[str, list[str]]:
        if self._domain:
            return "conflict", list(self._domain)
        labels: list[str] = []
        for inv_id, expr in self.bundle.invariants:
            if self.evaluate(expr) is False:
                labels.append(f"invariant:{inv_id}")
                labels.extend(
                    f"fact:{name}" for name in sorted(self.bundle.referenced_facts(expr))
                    if self.facts.get(name) is not None
                )
        if labels:
            return "conflict", sorted(set(labels))
        return "consistent", []

    def check(self, expr: dict) -> Outcome:
        if self._domain:
            return Outcome("indeterminate")
        value = self.evaluate(expr)
        if value is True:
            return Outcome("holds")
        known = {name: self.facts[name] for name in sorted(self.bundle.referenced_facts(expr))
                 if self.facts[name] is not None}
        if value is False:
            return Outcome("violated", [], known)
        return Outcome("undetermined", _unknown_in(self.bundle, self.facts, expr), known)


class PythonBackend:
    name = "python"

    def open(self, bundle: PolicyBundle, facts: dict[str, Any]) -> PythonSession:
        return PythonSession(bundle, facts)


class Z3Session:
    def __init__(self, bundle: PolicyBundle, facts: dict[str, Any], timeout_ms: int):
        self.bundle = bundle
        self.facts = {name: facts.get(name) for name in bundle.facts}
        self._domain = _domain_violations(bundle, self.facts)
        self.ctx = z3.Context()
        self.solver = z3.Solver(ctx=self.ctx)
        self.solver.set("timeout", int(timeout_ms))
        self.vars: dict[str, Any] = {}
        self._defs: dict[str, Any] = {}
        for name, spec in bundle.facts.items():
            if spec.type == "bool":
                var = z3.Bool(f"v:{name}", self.ctx)
                domain = z3.BoolVal(True, self.ctx)
            elif spec.type == "int":
                var = z3.Int(f"v:{name}", self.ctx)
                domain = z3.And(var >= spec.min, var <= spec.max)
            else:
                var = z3.Int(f"v:{name}", self.ctx)
                domain = z3.And(var >= 0, var < len(spec.values))
            self.vars[name] = var
            self.solver.assert_and_track(domain, self._label(f"domain:{name}"))
            value = self.facts[name]
            if value is not None and spec.accepts(value):
                self.solver.assert_and_track(var == self._literal(name, value),
                                             self._label(f"fact:{name}"))
        for inv_id, expr in bundle.invariants:
            self.solver.assert_and_track(self.compile(expr), self._label(f"invariant:{inv_id}"))

    def _label(self, text: str) -> Any:
        return z3.Bool(text, self.ctx)

    def _literal(self, name: str, value: Any) -> Any:
        spec = self.bundle.facts[name]
        if spec.type == "bool":
            return z3.BoolVal(value, self.ctx)
        if spec.type == "int":
            return z3.IntVal(value, self.ctx)
        return z3.IntVal(spec.values.index(value), self.ctx)

    def compile(self, expr: dict) -> Any:
        (op, arg), = expr.items()
        if op == "const":
            return z3.BoolVal(arg, self.ctx)
        if op == "ref":
            if arg not in self._defs:
                self._defs[arg] = self.compile(self.bundle.definitions[arg])
            return self._defs[arg]
        if op == "not":
            return z3.Not(self.compile(arg), self.ctx)
        if op == "all":
            parts = [self.compile(child) for child in arg]
            return z3.And(*parts) if parts else z3.BoolVal(True, self.ctx)
        if op == "any":
            parts = [self.compile(child) for child in arg]
            return z3.Or(*parts) if parts else z3.BoolVal(False, self.ctx)
        var = self.vars[arg[0]]
        if op in COMPARISONS:
            bound = z3.IntVal(arg[1], self.ctx)
            return {"lt": var < bound, "le": var <= bound,
                    "gt": var > bound, "ge": var >= bound}[op]
        if op == "in":
            return z3.Or(*[var == self._literal(arg[0], item) for item in arg[1]])
        equal = var == self._literal(arg[0], arg[1])
        return equal if op == "eq" else z3.Not(equal, self.ctx)

    def _run(self) -> Any:
        return self.solver.check()

    def consistency(self) -> tuple[str, list[str]]:
        if self._domain:
            return "conflict", list(self._domain)
        try:
            result = self._run()
            if result == z3.sat:
                return "consistent", []
            if result == z3.unsat:
                return "conflict", sorted(str(label) for label in self.solver.unsat_core())
        except z3.Z3Exception:
            pass
        return "indeterminate", []

    def _witness(self, model: Any, names: list[str]) -> dict[str, Any]:
        witness: dict[str, Any] = {}
        for name in names:
            spec = self.bundle.facts[name]
            value = model.eval(self.vars[name], model_completion=True)
            if spec.type == "bool":
                witness[name] = z3.is_true(value)
            elif spec.type == "int":
                witness[name] = value.as_long()
            else:
                index = value.as_long()
                witness[name] = spec.values[index] if 0 <= index < len(spec.values) else index
        return witness

    def _query(self, formula: Any) -> tuple[Any, Any]:
        self.solver.push()
        try:
            self.solver.add(formula)
            result = self._run()
            model = self.solver.model() if result == z3.sat else None
            return result, model
        finally:
            self.solver.pop()

    def check(self, expr: dict) -> Outcome:
        if self._domain:
            return Outcome("indeterminate")
        try:
            obligation = self.compile(expr)
            violation, model = self._query(z3.Not(obligation, self.ctx))
            if violation == z3.unsat:
                return Outcome("holds")
            if violation != z3.sat:
                return Outcome("indeterminate")
            names = sorted(self.bundle.referenced_facts(expr))
            witness = self._witness(model, names)
            safe, _ = self._query(obligation)
        except z3.Z3Exception:
            return Outcome("indeterminate")
        if safe == z3.unsat:
            return Outcome("violated", [], witness)
        if safe == z3.sat:
            return Outcome("undetermined", _unknown_in(self.bundle, self.facts, expr), witness)
        return Outcome("indeterminate")


class Z3Backend:
    name = "z3"

    def __init__(self, timeout_ms: int = 2000):
        if not isinstance(timeout_ms, int) or isinstance(timeout_ms, bool) or timeout_ms <= 0:
            raise ValueError("timeout_ms must be a positive integer.")
        self.timeout_ms = timeout_ms
        self.version = z3.get_version_string()

    def open(self, bundle: PolicyBundle, facts: dict[str, Any]) -> Z3Session:
        return Z3Session(bundle, facts, self.timeout_ms)


BACKENDS = {"z3": Z3Backend, "python": PythonBackend}


def make_backend(name: str, timeout_ms: int | None = None) -> Z3Backend | PythonBackend:
    """Build a backend by name; ``timeout_ms`` applies to Z3 only."""
    if name not in BACKENDS:
        raise ValueError(f"Unknown backend {name!r}; choose one of {sorted(BACKENDS)}.")
    if name == "z3" and timeout_ms is not None:
        return Z3Backend(timeout_ms)
    return BACKENDS[name]()
