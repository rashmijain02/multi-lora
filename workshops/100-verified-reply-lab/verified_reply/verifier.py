"""Verify a candidate ReplyPlan against an approved policy bundle and a trusted case snapshot.

Order: structural checks (any failure blocks before the solver runs), premise consistency,
then one obligation per planned action and claim. Backend errors fail closed as
INDETERMINATE; an inconsistent premise set never approves anything.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

from .backends import STATUSES, Outcome
from .contracts import Case, Decision, ReplyPlan
from .policy import ItemSpec, PolicyBundle

MAX_FEEDBACK = 8
MAX_FEEDBACK_CHARS = 200


@dataclass
class ObligationResult:
    subject: str
    rule: str
    status: str
    sources: list[str] = field(default_factory=list)
    missing_facts: list[str] = field(default_factory=list)
    witness: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VerificationResult:
    decision: Decision
    backend: str
    case_id: str
    persona: str
    plan_digest: str
    snapshot_digest: str
    policy_digest: str
    policy_ref: str
    structural: list[dict] = field(default_factory=list)
    obligations: list[ObligationResult] = field(default_factory=list)
    conflict: list[str] = field(default_factory=list)
    missing_facts: list[str] = field(default_factory=list)
    covered_sources: list[str] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)
    unmodelled_facts: list[str] = field(default_factory=list)
    feedback: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["decision"] = self.decision.value
        data["obligations"] = [item.to_dict() for item in self.obligations]
        return data


def _cite(sources: Any) -> str:
    return f" ({', '.join(sources)})" if sources else ""


def _issue(code: str, subject: str, message: str, sources: Any = ()) -> dict:
    return {"code": code, "subject": subject, "message": message, "sources": sorted(set(sources))}


def _requirement_issues(kind: str, item: ItemSpec, planned: set[str]) -> list[dict]:
    subject = f"{kind}:{item.name}"
    issues = []
    missing = [action for action in item.requires_actions if action not in planned]
    if missing:
        issues.append(_issue("claim_without_action", subject,
                             f"{subject} requires action(s) {', '.join(missing)}", item.sources))
    if item.requires_any_action and not planned.intersection(item.requires_any_action):
        issues.append(_issue(
            "claim_without_action", subject,
            f"{subject} requires one of {', '.join(item.requires_any_action)}", item.sources))
    return issues


def structural_issues(plan: ReplyPlan, case: Case, bundle: PolicyBundle) -> list[dict]:
    issues: list[dict] = []
    if plan.case_id != case.id:
        issues.append(_issue("case_mismatch", f"case:{plan.case_id}",
                             "plan case_id does not match the case being verified"))
    if case.persona != bundle.persona:
        issues.append(_issue("persona_mismatch", f"persona:{case.persona}",
                             f"case persona is not covered by policy {bundle.ref}"))
    if not plan.actions and not plan.claims:
        issues.append(_issue("empty_plan", "plan", "plan has no actions and no claims"))
    planned = set(plan.actions)
    for action in plan.actions:
        if action not in bundle.actions:
            issues.append(_issue("unknown_action", f"action:{action}",
                                 f"action:{action} is not in the policy vocabulary"))
        else:
            issues.extend(_requirement_issues("action", bundle.actions[action], planned))
    for claim in plan.claims:
        if claim not in bundle.claims:
            issues.append(_issue("unknown_claim", f"claim:{claim}",
                                 f"claim:{claim} is not in the policy vocabulary"))
        else:
            issues.extend(_requirement_issues("claim", bundle.claims[claim], planned))
    for first, second in bundle.exclusive:
        if first in planned and second in planned:
            sources = bundle.actions[first].sources + bundle.actions[second].sources
            issues.append(_issue("exclusive_actions", f"action:{first}",
                                 f"action:{first} and action:{second} are mutually exclusive",
                                 sources))
    for question in plan.questions:
        if question not in bundle.facts:
            issues.append(_issue("unknown_question_fact", f"question:{question}",
                                 f"question:{question} does not name a policy fact"))
        elif case.facts.get(question) is not None:
            issues.append(_issue("question_about_known_fact", f"question:{question}",
                                 f"question:{question} asks about a fact already known"))
    clarifying = bundle.clarification_action in planned
    if bool(plan.questions) != clarifying:
        action = bundle.clarification_action
        message = (f"questions require action:{action}" if plan.questions
                   else f"action:{action} requires at least one question")
        issues.append(_issue("clarification_mismatch", f"action:{action}", message,
                             bundle.actions[action].sources))
    return issues


def _obligation_feedback(result: ObligationResult) -> str | None:
    cite = _cite(result.sources)
    if result.status == "violated":
        if result.rule == "forbidden":
            return f"{result.subject} is forbidden{cite}"
        return f"{result.subject} requires {result.rule}, which the known facts violate{cite}"
    if result.status == "undetermined":
        return (f"{result.subject} under {result.rule} needs facts: "
                f"{', '.join(result.missing_facts) or 'unspecified'}{cite}")
    if result.status == "indeterminate":
        return f"{result.subject}: verifier could not decide {result.rule}{cite}"
    return None


def _bounded(messages: list[str]) -> list[str]:
    clipped = [m if len(m) <= MAX_FEEDBACK_CHARS else m[: MAX_FEEDBACK_CHARS - 3] + "..."
               for m in messages]
    return clipped[:MAX_FEEDBACK]


def _check(session: Any, expr: dict) -> Outcome:
    try:
        outcome = session.check(expr)
    except Exception:
        return Outcome("indeterminate")
    if not isinstance(outcome, Outcome) or outcome.status not in STATUSES:
        return Outcome("indeterminate")
    return outcome


def verify(plan: ReplyPlan, case: Case, bundle: PolicyBundle, backend: Any) -> VerificationResult:
    start = time.perf_counter()
    result = VerificationResult(
        decision=Decision.INDETERMINATE,
        backend=str(getattr(backend, "name", type(backend).__name__)),
        case_id=case.id,
        persona=case.persona,
        plan_digest=plan.digest,
        snapshot_digest=case.snapshot_digest,
        policy_digest=bundle.digest,
        policy_ref=bundle.ref,
        exclusions=list(bundle.exclusions),
        unmodelled_facts=sorted(set(case.facts) - set(bundle.facts)),
    )
    feedback: list[str] = []
    covered: set[str] = set()

    result.structural = structural_issues(plan, case, bundle)
    if result.structural:
        result.decision = Decision.BLOCKED
        for issue in result.structural:
            covered.update(issue["sources"])
            feedback.append(f"{issue['code']}: {issue['message']}{_cite(issue['sources'])}")
    else:
        facts = {name: case.facts.get(name) for name in bundle.facts}
        try:
            session = backend.open(bundle, facts)
            state, labels = session.consistency()
        except Exception:
            state, labels = "indeterminate", []
        if state == "conflict":
            result.decision = Decision.POLICY_CONFLICT
            result.conflict = sorted(str(label) for label in labels)
            feedback.append("policy conflict among " + ", ".join(result.conflict)
                            + "; report to the policy owner")
        elif state != "consistent":
            result.decision = Decision.INDETERMINATE
            feedback.append("verifier could not establish that the policy premises are consistent")
        else:
            subjects = [("action", name, bundle.actions[name]) for name in plan.actions]
            subjects += [("claim", name, bundle.claims[name]) for name in plan.claims]
            for kind, name, item in subjects:
                outcome = _check(session, bundle.obligation_expr(item))
                obligation = ObligationResult(
                    subject=f"{kind}:{name}",
                    rule=item.rule if item.mode == "permitted_if" else item.mode,
                    status=outcome.status,
                    sources=list(item.sources),
                    missing_facts=sorted(outcome.missing_facts),
                    witness=dict(outcome.witness),
                )
                result.obligations.append(obligation)
                covered.update(item.sources)
                message = _obligation_feedback(obligation)
                if message:
                    feedback.append(message)
            statuses = {item.status for item in result.obligations}
            result.missing_facts = sorted({
                fact for item in result.obligations if item.status == "undetermined"
                for fact in item.missing_facts
            })
            if "violated" in statuses:
                result.decision = Decision.BLOCKED
            elif "indeterminate" in statuses:
                result.decision = Decision.INDETERMINATE
            elif "undetermined" in statuses:
                result.decision = Decision.NEEDS_FACTS
            else:
                result.decision = Decision.VERIFIED

    result.covered_sources = sorted(covered)
    result.feedback = _bounded(feedback)
    result.elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
    return result
