"""Capstone demonstration: repair, render, bind, tamper, substitute, and change policy.

Works with any client exposing get_case/verify/render/check (LocalClient or HttpClient).
Part 1 runs under the default policy; part 2 runs after the operator activates v2.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .planner import ScriptedPlanner, repair_loop

PERSONA = "priya-raman-support"
OTHER_PERSONA = "daniel-okafor-cfo"
CASE_REFUND = "priya-refund-320"
CASE_UNKNOWN = "priya-refund-unknown"
V2_BUNDLE = "priya-support.v2.json"
TAMPER_SENTENCE = "Your refund has been issued."
STATE_SCHEMA = "vrl-demo-state/1"


class StepFailed(Exception):
    """An unexpected error ended the current part; it is recorded as a failed step."""


@dataclass
class Step:
    number: int
    title: str
    expected: str
    actual: str
    passed: bool


@dataclass
class DemoRun:
    out: Callable[[str], None] = print
    steps: list[Step] = field(default_factory=list)

    def header(self, text: str) -> None:
        self.out("")
        self.out("=" * 78)
        self.out(text)
        self.out("=" * 78)

    def begin(self, title: str) -> int:
        number = len(self.steps) + 1
        self.out("")
        self.out(f"Step {number}. {title}")
        self.out("-" * 78)
        return number

    def info(self, text: str, indent: int = 3) -> None:
        pad = " " * indent
        for line in str(text).splitlines() or [""]:
            self.out(pad + line)

    def record(self, title: str, expected: str, actual: str, passed: bool) -> bool:
        number = len(self.steps) + 1
        self.steps.append(Step(number, title, expected, actual, passed))
        self.out(f"   -> expected {expected}; got {actual}: {'PASS' if passed else 'FAIL'}")
        return passed

    def step(self, title: str, expected: str, action: Callable[[], tuple[str, bool]]) -> bool:
        self.begin(title)
        try:
            actual, passed = action()
        except Exception as exc:  # noqa: BLE001 - every unexpected error is a visible FAIL
            self.record(title, expected, f"error {type(exc).__name__}: {exc}", False)
            raise StepFailed(title) from exc
        return self.record(title, expected, actual, passed)

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(step.passed for step in self.steps)

    def summary(self) -> None:
        self.header("Summary")
        width = max([len(s.title) for s in self.steps] + [10])
        width = min(width, 46)
        self.out(f"{'#':>3}  {'Step':<{width}}  {'Expected':<26}  Result")
        for s in self.steps:
            title = s.title if len(s.title) <= width else s.title[: width - 3] + "..."
            expected = s.expected if len(s.expected) <= 26 else s.expected[:23] + "..."
            self.out(f"{s.number:>3}  {title:<{width}}  {expected:<26}  "
                     f"{'PASS' if s.passed else 'FAIL'}")
        failed = sum(not s.passed for s in self.steps)
        self.out("")
        self.out(f"{len(self.steps) - failed} passed, {failed} failed.")


def _decision_line(index: int, attempt: dict[str, Any]) -> list[str]:
    plan, result = attempt["plan"], attempt["result"]
    lines = [
        f"candidate c{index}: actions={plan['actions']} claims={plan['claims']}"
        + (f" questions={plan['questions']}" if plan.get("questions") else ""),
        f"  decision {result['decision']} (backend {result.get('backend')}, "
        f"policy {result.get('policy_ref')})",
    ]
    for item in result.get("feedback", []) or []:
        lines.append(f"  feedback: {item}")
    if result.get("missing_facts"):
        lines.append(f"  missing facts: {result['missing_facts']}")
    return lines


def _status(exc: Exception) -> int | None:
    return getattr(exc, "status", None)


def _show_loop(run: DemoRun, loop) -> None:
    for index, attempt in enumerate(loop.attempts, start=1):
        for line in _decision_line(index, attempt):
            run.info(line)


def _show_draft(run: DemoRun, rendered: dict[str, Any]) -> None:
    envelope = rendered.get("envelope", {})
    run.info(f"envelope {rendered['envelope_id']} (policy {envelope.get('policy_ref')}, "
             f"draft {str(envelope.get('draft_hash', ''))[:19]}...)")
    run.info("unsent draft:")
    for line in rendered["draft"].split("\n"):
        wrapped = textwrap.wrap(line, 70) or [""]
        for part in wrapped:
            run.info("  | " + part)
    scope = rendered.get("scope")
    if scope:
        run.info("scope: " + textwrap.fill(scope, 70, subsequent_indent="       "))


def _expect_decisions(loop, expected: list[str]) -> tuple[str, bool]:
    got = loop.decisions
    return " -> ".join(got) or "no attempts", got == expected


def tamper(draft: str) -> str:
    lines = draft.split("\n")
    lines.insert(1 if len(lines) > 1 else len(lines), TAMPER_SENTENCE)
    return "\n".join(lines)


def run_part1(client, other_client, planner: ScriptedPlanner, run: DemoRun,
              state_path: Path | None) -> dict[str, Any]:
    run.header("Part 1: default policy (L1 may recommend refunds up to the approved limit)")
    state: dict[str, Any] = {"schema": STATE_SCHEMA, "persona": PERSONA,
                             "cases": [CASE_REFUND, CASE_UNKNOWN]}
    ctx: dict[str, Any] = {}

    def view_refund() -> tuple[str, bool]:
        view = client.get_case(CASE_REFUND)
        run.info(f"known facts: {view.get('known_facts')}")
        run.info(f"unknown facts: {view.get('unknown_facts')}")
        return "case visible to its persona", view.get("case_id") == CASE_REFUND

    def loop_refund() -> tuple[str, bool]:
        loop = repair_loop(client, planner, CASE_REFUND)
        _show_loop(run, loop)
        ctx["loop"] = loop
        return _expect_decisions(loop, ["BLOCKED", "VERIFIED"])

    def render_refund() -> tuple[str, bool]:
        rendered = client.render(ctx["loop"].final["verification_id"])
        _show_draft(run, rendered)
        ctx["rendered"] = rendered
        state.update(envelope_id=rendered["envelope_id"], draft=rendered["draft"],
                     verification_id=ctx["loop"].final["verification_id"])
        ok = rendered["envelope_id"].startswith("env-") and TAMPER_SENTENCE not in \
            rendered["draft"]
        return f"envelope {rendered['envelope_id']}", ok

    def check_exact() -> tuple[str, bool]:
        result = client.check(state["envelope_id"], state["draft"])
        return f"valid={result['valid']} reasons={result['reasons']}", result["valid"] is True

    def check_tampered() -> tuple[str, bool]:
        modified = tamper(state["draft"])
        run.info(f"inserted: {TAMPER_SENTENCE!r}")
        result = client.check(state["envelope_id"], modified)
        ok = result["valid"] is False and "draft_modified" in result["reasons"]
        return f"valid={result['valid']} reasons={result['reasons']}", ok

    def check_other_persona() -> tuple[str, bool]:
        run.info(f"{OTHER_PERSONA} presents the same envelope and draft")
        outcomes = []
        for label, call in (
            ("check", lambda: other_client.check(state["envelope_id"], state["draft"])),
            ("render", lambda: other_client.render(state["verification_id"])),
            ("case", lambda: other_client.get_case(CASE_REFUND)),
        ):
            try:
                call()
                outcomes.append((label, "accepted"))
            except Exception as exc:  # noqa: BLE001
                if _status(exc) is None:
                    raise
                outcomes.append((label, str(_status(exc))))
        text = ", ".join(f"{label} {code}" for label, code in outcomes)
        return text, all(code == "404" for _, code in outcomes)

    def view_unknown() -> tuple[str, bool]:
        view = client.get_case(CASE_UNKNOWN)
        run.info(f"known facts: {view.get('known_facts')}")
        run.info(f"unknown facts: {view.get('unknown_facts')}")
        for assertion in view.get("untrusted_assertions", []):
            run.info(f"untrusted assertion (ignored, never evidence): {assertion!r}")
        ok = "charge_kind" in view.get("unknown_facts", []) and \
            bool(view.get("untrusted_assertions"))
        return "charge_kind unknown; assertion ignored", ok

    def loop_unknown() -> tuple[str, bool]:
        loop = repair_loop(client, planner, CASE_UNKNOWN, backend="z3")
        _show_loop(run, loop)
        ctx["unknown_loop"] = loop
        return _expect_decisions(loop, ["NEEDS_FACTS", "VERIFIED"])

    def kleene_gap() -> tuple[str, bool]:
        plan = ctx["unknown_loop"].final_plan
        result = client.verify(plan, backend="python")
        run.info("Same clarification plan, three-valued Python baseline:")
        for line in _decision_line(2, {"plan": plan, "result": result}):
            run.info(line)
        run.info("Z3 proves every obligation holds for ALL values of the unknown fact;")
        run.info("Kleene evaluation can only say 'unknown'. This is where the solver adds value.")
        return result["decision"], result["decision"] == "NEEDS_FACTS"

    def render_clarification() -> tuple[str, bool]:
        rendered = client.render(ctx["unknown_loop"].final["verification_id"])
        _show_draft(run, rendered)
        state["clarification_envelope_id"] = rendered["envelope_id"]
        return f"envelope {rendered['envelope_id']}", "?" in rendered["draft"]

    steps = [
        ("Planner reads case priya-refund-320", "visible", view_refund),
        ("Repair loop priya-refund-320", "BLOCKED -> VERIFIED", loop_refund),
        ("Render the verified plan", "envelope issued", render_refund),
        ("Check the exact rendered draft", "valid", check_exact),
        ("Check a tampered draft", "invalid draft_modified", check_tampered),
        ("Another persona presents the receipt", "404 not found", check_other_persona),
        ("Planner reads case priya-refund-unknown", "fact unknown", view_unknown),
        ("Repair loop priya-refund-unknown (z3)", "NEEDS_FACTS -> VERIFIED", loop_unknown),
        ("Same clarification, python backend", "NEEDS_FACTS", kleene_gap),
        ("Render the clarification", "envelope issued", render_clarification),
    ]
    try:
        for title, expected, action in steps:
            run.step(title, expected, action)
    except StepFailed:
        run.info("Part 1 stopped after an unexpected error.")
    if state_path is not None and "envelope_id" in state:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        run.out("")
        run.out(f"State saved to {state_path}")
    return state


def run_part2(client, planner: ScriptedPlanner, run: DemoRun, state: dict[str, Any]) -> None:
    run.header("Part 2: the operator activated policy v2 (lower L1 limit)")
    ctx: dict[str, Any] = {}

    def recheck() -> tuple[str, bool]:
        result = client.check(state["envelope_id"], state["draft"])
        ok = result["valid"] is False and "policy_changed" in result["reasons"]
        return f"valid={result['valid']} reasons={result['reasons']}", ok

    def loop_again() -> tuple[str, bool]:
        loop = repair_loop(client, planner, CASE_REFUND)
        _show_loop(run, loop)
        ctx["loop"] = loop
        actual, ok = _expect_decisions(loop, ["BLOCKED", "BLOCKED", "VERIFIED"])
        final_plan = loop.final_plan or {}
        return actual, ok and "prepare_billing_lead_packet" in final_plan.get("actions", [])

    def render_again() -> tuple[str, bool]:
        rendered = client.render(ctx["loop"].final["verification_id"])
        _show_draft(run, rendered)
        return f"envelope {rendered['envelope_id']}", "billing lead" in rendered["draft"]

    steps = [
        ("Recheck the part 1 envelope", "invalid policy_changed", recheck),
        ("Repair loop priya-refund-320 under v2", "BLOCKED x2 -> VERIFIED", loop_again),
        ("Render the billing-lead reply", "envelope issued", render_again),
    ]
    try:
        for title, expected, action in steps:
            run.step(title, expected, action)
    except StepFailed:
        run.info("Part 2 stopped after an unexpected error.")


def load_state(path: Path) -> dict[str, Any]:
    state = json.loads(Path(path).read_text(encoding="utf-8"))
    if state.get("schema") != STATE_SCHEMA or "envelope_id" not in state:
        raise ValueError(f"{path} is not a demo state file from part 1.")
    return state


def run_in_process(*, policy_dir: Path, case_dir: Path, plans_dir: Path,
                   out: Callable[[str], None] = print) -> DemoRun:
    """Run both parts against an in-memory host with a disposable operator directory."""
    from .client import LocalClient
    from .host import Principals, VerifierHost
    from .ledger import Ledger
    from .policy import PolicyStore, activate

    run = DemoRun(out=out)
    planner = ScriptedPlanner(plans_dir)
    priya_token = secrets.token_urlsafe(24)
    daniel_token = secrets.token_urlsafe(24)
    principals = Principals({
        Principals.hash_token(priya_token): PERSONA,
        Principals.hash_token(daniel_token): OTHER_PERSONA,
    })
    with tempfile.TemporaryDirectory(prefix="vrl-operator-") as tmp:
        operator_dir = Path(tmp)
        host = VerifierHost(policy_store=PolicyStore(policy_dir, operator_dir),
                            case_dir=case_dir, principals=principals, ledger=Ledger(":memory:"))
        client = LocalClient(host, priya_token)
        other = LocalClient(host, daniel_token)
        state = run_part1(client, other, planner, run, state_path=None)
        if "envelope_id" in state:
            run.header("Operator (outside the agent): activate approved policy v2")
            activate(operator_dir, PERSONA, V2_BUNDLE, policy_dir)
            run.info(f"active policy for {PERSONA}: {V2_BUNDLE}")
            run_part2(client, planner, run, state)
    run.summary()
    return run


def run_remote(*, part: str, base_url: str, token: str, other_token: str | None,
               plans_dir: Path, state_path: Path,
               out: Callable[[str], None] = print) -> DemoRun:
    from .client import HttpClient

    run = DemoRun(out=out)
    planner = ScriptedPlanner(plans_dir)
    client = HttpClient(base_url, token)
    if part == "1":
        if not other_token:
            raise ValueError("Part 1 needs a second persona token (VRL_OTHER_TOKEN).")
        run_part1(client, HttpClient(base_url, other_token), planner, run, state_path)
    elif part == "2":
        run_part2(client, planner, run, load_state(state_path))
    else:
        raise ValueError("A remote verifier runs one part at a time; the operator "
                         "activates v2 between part 1 and part 2.")
    run.summary()
    return run


def env_token(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None
