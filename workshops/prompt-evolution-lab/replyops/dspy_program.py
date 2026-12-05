# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Two-stage typed DSPy drafting program and the offline fake LM (PROPOSAL.md section 3).

``PlanReply`` -> ``WriteReply`` are separately named typed signatures. A deterministic
wrapper (:func:`run_program`) checks each stage before the next: schema, disposition, and that
every cited context ID belongs to the point-in-time context. A failed check is an explicit
``ReplyOpsError``; nothing is silently repaired or regenerated.

DSPy is imported lazily (:func:`load_dspy`) so the ``replyops`` package stays importable in the
Hermes environment without DSPy: only the operator ``draft`` command needs it, and without it
the command fails with ``DSPY_UNAVAILABLE``. On import this module sets
``LITELLM_LOCAL_MODEL_COST_MAP`` (if unset) so model metadata is never fetched, and every LM
here is created with ``cache=False`` so prompts are not written to DSPy's disk cache.

Phase 2 ships one LM: :class:`FakeReplyLM` (``lm="fake"``), a ``dspy.BaseLM`` with an
in-process engine that answers deterministically from the prompt it receives. It makes no
network call, loads no model, and its text is placeholder output, not a quality claim.
"""

from __future__ import annotations

import functools
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .context import DraftContext
from .errors import ReplyOpsError
from .records import sha256_bytes

PROGRAM_ID = "replyops.plan_write"
PROGRAM_VERSION = "2.1.0"  # 2.1: list/literal outputs are str fields parsed strictly here
FAKE_LM_ID = "fake"
FAKE_LM_VERSION = "1"
DISPOSITIONS = ("draft", "clarify", "do_not_reply")
CONTEXT_ID = re.compile(r"\bctx-\d+\b")

USER_PROFILE = ("No approved personal style profile yet (Phase 2 default): be brief, polite, "
                "and plain.")
POLICY = (
    "Use only the supplied context; cite context IDs (ctx-N) for every supported claim. "
    "Do not invent dates, prices, payments, bookings, commitments, or authority; ask a "
    "question or state that a fact is unconfirmed instead. Do not choose or add recipients. "
    "The output is an unsent proposal for operator review, never a send instruction.")


def load_dspy():
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    try:
        import dspy
    except ImportError:
        raise ReplyOpsError(
            "DSPY_UNAVAILABLE",
            "DSPy is not installed in this environment; run the draft command from the "
            "prompt-evolution-lab environment (uv sync).") from None
    return dspy


@functools.cache
def components() -> dict[str, Any]:
    """Build the signatures and module once, on first use.

    Every structured output is declared ``str``: DSPy 3.5's ChatAdapter repairs non-``str``
    fields (``json_repair``/``ast.literal_eval``) and coerces ``Literal`` spellings, so typed
    list/literal fields would silently accept truncated or malformed output. As ``str`` the
    adapter returns the raw text, and :func:`run_program` parses it with strict ``json.loads``
    plus schema checks (no repair, no retry)."""
    dspy = load_dspy()
    json_list = "A JSON array of strings, e.g. [\"a\", \"b\"]"

    class PlanReply(dspy.Signature):
        """Plan a reply to the target incoming message using only the supplied thread context
        (everything up to the target message). Cite context IDs for supported claims; list
        what is requested, what is unresolved, and the cautions the reply must respect."""

        thread_context: str = dspy.InputField(desc="Thread up to the target, tagged [ctx-N]")
        user_profile: str = dspy.InputField()
        policy: str = dspy.InputField()
        disposition: str = dspy.OutputField(desc="Exactly one of: draft, clarify, do_not_reply")
        requested_answers: str = dspy.OutputField(desc=json_list)
        cited_evidence: str = dspy.OutputField(desc=json_list + " of ctx-N IDs supporting "
                                               "the plan")
        unresolved_questions: str = dspy.OutputField(desc=json_list)
        cautions: str = dspy.OutputField(desc=json_list)

    class WriteReply(dspy.Signature):
        """Write the reply described by the plan, using only the cited evidence. Ask about
        anything unresolved instead of inventing it."""

        reply_plan: str = dspy.InputField(desc="JSON plan from PlanReply")
        evidence: str = dspy.InputField(desc="Only the context entries cited by the plan")
        user_profile: str = dspy.InputField()
        policy: str = dspy.InputField()
        subject: str = dspy.OutputField()
        body: str = dspy.OutputField()
        cited_evidence: str = dspy.OutputField(desc=json_list + " of ctx-N IDs the body "
                                               "relies on")
        unresolved: str = dspy.OutputField(desc=json_list)
        reason_codes: str = dspy.OutputField(desc=json_list)

    class ReplyProgram(dspy.Module):
        def __init__(self):
            super().__init__()
            self.plan = dspy.Predict(PlanReply)
            self.write = dspy.Predict(WriteReply)

    return {"dspy": dspy, "PlanReply": PlanReply, "WriteReply": WriteReply,
            "ReplyProgram": ReplyProgram}


# ---- fake LM ------------------------------------------------------------------------------
FIELD = re.compile(r"\[\[ ## (\w+) ## \]\]\n(.*?)(?=\n\n\[\[ ## |\n\nRespond with|\Z)", re.S)
RESPOND = re.compile(r"Respond with the corresponding output fields(.*)", re.S)
MARKER = re.compile(r"\[\[ ## (\w+) ## \]\]")
Responder = Callable[[dict[str, str], list[str]], dict[str, Any]]


def parse_request(text: str) -> tuple[dict[str, str], list[str]]:
    """Split a ChatAdapter user message into its input fields and requested output names."""
    respond = RESPOND.search(text)
    outputs = [n for n in MARKER.findall(respond.group(1)) if n != "completed"] if respond else []
    head = text[:respond.start()] if respond else text
    inputs = {m.group(1): m.group(2).strip() for m in FIELD.finditer(head)}
    return inputs, outputs


def _ordered_ids(text: str) -> list[str]:
    return list(dict.fromkeys(CONTEXT_ID.findall(text)))


def fake_responder(inputs: dict[str, str], outputs: list[str]) -> dict[str, Any]:
    """Deterministic answers derived only from the prompt the LM was given."""
    if "disposition" in outputs:
        ids = _ordered_ids(inputs.get("thread_context", ""))
        target = ids[-1] if ids else "ctx-1"
        return {"disposition": "draft",
                "requested_answers": [f"Acknowledge and answer the target message {target}."],
                "cited_evidence": ids,
                "unresolved_questions": ["Facts not stated in the cited context are unconfirmed."],
                "cautions": ["No new dates, prices, or commitments beyond the cited context."]}
    evidence = inputs.get("evidence", "")
    ids = _ordered_ids(evidence)
    subjects = re.findall(r"^Subject: (.*)$", evidence, re.M)
    subject = subjects[-1].strip() if subjects else ""
    while subject.lower().startswith("re:"):
        subject = subject[3:].strip()
    subject = subject or "your message"
    marker = sha256_bytes(evidence.encode("utf-8"))[:8]
    body = (f"Hello,\n\nThank you for your message about \"{subject}\". I have read the thread "
            "and will follow up once I have checked the details.\n\nBest regards\n\n"
            f"[ReplyOps offline fake-LM draft {marker}: deterministic placeholder from a fake "
            "LM, not a model; not sent.]")
    return {"subject": f"Re: {subject}", "body": body, "cited_evidence": ids[-1:],
            "unresolved": [], "reason_codes": ["FAKE_LM_PLACEHOLDER"]}


def _text_parts(parts: Any) -> str:
    from dspy.lm15 import TextPart

    if parts is None:
        return ""
    if isinstance(parts, str):
        return parts
    return "".join(p.text for p in parts if isinstance(p, TextPart))


class _FakeEngine:
    supports_function_calling = False
    supports_reasoning = False
    supports_response_schema = False

    def __init__(self, owner: FakeReplyLM):
        self.owner = owner

    def complete(self, request):
        from dspy.adapters.chat_adapter import ChatAdapter, FieldInfoWithName
        from dspy.lm15 import Message, Response, TextPart, Usage
        from dspy.signatures.field import OutputField

        system = _text_parts(request.system)
        user = [_text_parts(m.parts) for m in request.messages if m.role == "user"]
        self.owner.prompts.append(system + "\n\n" + "\n\n".join(user))
        inputs, outputs = parse_request(user[-1] if user else "")
        answer = self.owner.responder(inputs, outputs)
        text = ChatAdapter().format_field_with_value(
            {FieldInfoWithName(name=k, info=OutputField()): v for k, v in answer.items()})
        return Response(id=None, model=FAKE_LM_ID, message=Message.assistant([TextPart(text)]),
                        finish_reason="stop",
                        usage=Usage(input_tokens=0, output_tokens=0, total_tokens=0))

    def close(self) -> None:
        pass


def FakeReplyLM(responder: Responder = fake_responder):  # noqa: N802 - class factory
    """Create the offline fake LM. ``.prompts`` records every prompt it received."""
    return _fake_lm_class()(responder)


@functools.cache
def _fake_lm_class():
    dspy = load_dspy()

    class _FakeReplyLM(dspy.BaseLM):
        lm_id = FAKE_LM_ID

        def __init__(self, responder: Responder):
            self.responder = responder
            self.prompts: list[str] = []
            super().__init__(FAKE_LM_ID, "chat", 0.0, 2000, cache=False, num_retries=0,
                             engine=_FakeEngine(self))

    return _FakeReplyLM


# ---- deterministic wrapper -----------------------------------------------------------------
@dataclass
class ProgramResult:
    plan: dict[str, Any]
    subject: str
    body: str
    cited: list[str]  # context IDs, verified
    unresolved: list[str]
    reason_codes: list[str]
    lm_calls: int = 0
    writer: dict[str, Any] = field(default_factory=dict)


def _string_list(value: Any, name: str) -> list[str]:
    """Strictly parse a JSON array of strings from the raw field text (no repair)."""
    if isinstance(value, str):
        try:
            value = json.loads(value, parse_constant=_reject_constant)
        except ValueError:
            raise ReplyOpsError("INVALID_PROGRAM_OUTPUT",
                                f"{name} is not a strict JSON array.") from None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ReplyOpsError("INVALID_PROGRAM_OUTPUT", f"{name} must be a list of strings.")
    return value


def _reject_constant(name: str) -> Any:
    raise ValueError(name)


def _disposition(value: Any) -> str:
    """Exactly one of :data:`DISPOSITIONS`; quoted, bracketed or re-cased forms are refused."""
    if not isinstance(value, str) or value not in DISPOSITIONS:
        raise ReplyOpsError("INVALID_PROGRAM_OUTPUT", "Unknown plan disposition.")
    return value


def lm_network(lm: Any) -> bool | str:
    """``False`` only for the in-process fake LM; otherwise the LM's own boolean ``network``
    attribute if it declares one, else ``"unknown"`` (never assumed offline)."""
    if isinstance(lm, _fake_lm_class()):
        return False
    declared = getattr(lm, "network", None)
    return declared if isinstance(declared, bool) else "unknown"


def _check_citations(ids: list[str], allowed: set[str], stage: str) -> list[str]:
    if not ids:
        raise ReplyOpsError("NO_EVIDENCE_CITED", f"The {stage} cited no context.")
    outside = [i for i in ids if i not in allowed]
    if outside:
        raise ReplyOpsError("EVIDENCE_OUT_OF_CONTEXT",
                            f"The {stage} cited evidence outside the point-in-time context.")
    return list(dict.fromkeys(ids))


def run_program(context: DraftContext, lm: Any) -> ProgramResult:
    """Plan, verify, write, verify. Any failure raises; nothing is repaired."""
    parts = components()
    dspy = parts["dspy"]
    program = parts["ReplyProgram"]()
    allowed = set(context.context_ids())
    adapter = dspy.ChatAdapter(use_json_adapter_fallback=False)
    calls_before = len(getattr(lm, "history", []))
    try:
        with dspy.context(lm=lm, adapter=adapter):
            plan = program.plan(thread_context=context.render(), user_profile=USER_PROFILE,
                                policy=POLICY)
            disposition = _disposition(plan.disposition)
            if disposition == "do_not_reply":
                raise ReplyOpsError("DISPOSITION_DO_NOT_REPLY",
                                    "The planner proposed no reply; no draft was written.")
            plan_cited = _check_citations(_string_list(plan.cited_evidence, "cited_evidence"),
                                          allowed, "planner")
            plan_record = {
                "disposition": disposition,
                "requested_answers": _string_list(plan.requested_answers, "requested_answers"),
                "cited_evidence": plan_cited,
                "unresolved_questions": _string_list(plan.unresolved_questions,
                                                     "unresolved_questions"),
                "cautions": _string_list(plan.cautions, "cautions"),
            }
            draft = program.write(reply_plan=json.dumps(plan_record, sort_keys=True),
                                  evidence=context.render(plan_cited),
                                  user_profile=USER_PROFILE, policy=POLICY)
    except ReplyOpsError:
        raise
    except Exception as exc:  # parse/type failures from the adapter: no retry, no repair
        raise ReplyOpsError("INVALID_PROGRAM_OUTPUT",
                            f"The program output failed its typed schema ({type(exc).__name__})."
                            ) from None
    if not isinstance(draft.body, str) or not draft.body.strip():
        raise ReplyOpsError("INVALID_PROGRAM_OUTPUT", "The writer produced an empty body.")
    cited = _check_citations(_string_list(draft.cited_evidence, "cited_evidence"),
                             set(plan_cited), "writer")
    return ProgramResult(
        plan=plan_record, subject=str(draft.subject), body=draft.body, cited=cited,
        unresolved=_string_list(draft.unresolved, "unresolved"),
        reason_codes=_string_list(draft.reason_codes, "reason_codes"),
        lm_calls=len(getattr(lm, "history", [])) - calls_before,
        writer={"backend": "replyops-dspy", "program": PROGRAM_ID,
                "program_version": PROGRAM_VERSION, "lm": getattr(lm, "lm_id", "custom"),
                "lm_version": FAKE_LM_VERSION if getattr(lm, "lm_id", None) == FAKE_LM_ID
                else None, "dspy": dspy.__version__, "network": lm_network(lm)})
