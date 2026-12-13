# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Two-stage typed DSPy drafting program and the offline fake LM (PROPOSAL.md section 3).

``PlanReply`` -> ``WriteReply`` are separately named typed signatures. Code declares only their
field names and types; the instructions, field descriptions and the ``user_profile``/``policy``
inputs are prompt files (``prompts/replyops-plan-reply/SKILL.md``,
``prompts/replyops-write-reply/SKILL.md``, ``prompts/references/``) read through
``prompts/programs.json`` by :mod:`replyops.prompts`. A deterministic
wrapper (:func:`run_program`) checks each stage before the next: schema, disposition, and that
every cited context ID belongs to the point-in-time context. A failed check is an explicit
``ReplyOpsError``; nothing is silently repaired or regenerated.

DSPy is imported lazily (:func:`load_dspy`) so the ``replyops`` package stays importable in the
Hermes environment without DSPy: only the operator ``draft`` command needs it, and without it
the command fails with ``DSPY_UNAVAILABLE``. On import this module sets
``LITELLM_LOCAL_MODEL_COST_MAP`` (if unset) so model metadata is never fetched, and every LM
here is created with ``cache=False`` so prompts are not written to DSPy's disk cache.

Two LMs are wired. :class:`FakeReplyLM` (``lm="fake"``, the default) is a ``dspy.BaseLM``
with an in-process engine that answers deterministically from the prompt it receives. It makes
no network call, loads no model, and its text is placeholder output, not a quality claim.
``lm="litellm/<model>"`` (:func:`litellm_lm`) is a real ``dspy.LM`` sent to an OpenAI-compatible
LiteLLM proxy, for production drafting only: it declares ``network = True``, so every learning
path refuses it.
"""

from __future__ import annotations

import dataclasses
import functools
import ipaddress
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from . import reply_contract
from .context import DraftContext
from .errors import ReplyOpsError
from .records import sha256_bytes

PROGRAM_ID = "replyops.plan_write"
PROGRAM_VERSION = "3.0.0"  # 3.0: the writer returns the shared JSON reply contract
FAKE_LM_ID = "fake"
FAKE_LM_VERSION = "1"
DISPOSITIONS = ("draft", "clarify", "do_not_reply")
CONTEXT_ID = re.compile(r"\bctx-\d+\b")

PROMPT_PROGRAM = "plan_write"  # the entry in prompts/programs.json


def user_profile() -> str:
    """The ``user_profile`` input, from ``prompts/references`` (never code)."""
    from . import prompts

    return prompts.reference(PROMPT_PROGRAM, "user_profile")


def policy() -> str:
    """The ``policy`` input, from ``prompts/references`` (never code)."""
    from . import prompts

    return prompts.reference(PROMPT_PROGRAM, "policy")


def prompt_digest() -> str:
    """Digest of every prompt file of this program (skills and references)."""
    from . import prompts

    return prompts.program_prompt_digest(PROMPT_PROGRAM)


def load_dspy():
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    try:
        import dspy
    except ImportError:
        raise ReplyOpsError(
            "DSPY_UNAVAILABLE",
            "DSPy is not installed in this environment; run the draft command from the "
            "090-prompt-evolution-lab environment (uv sync).") from None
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

    # The contract only: field names and types. Instructions and field descriptions are prompt
    # text and come from the prompt skills (prompts/replyops-*-reply/SKILL.md).
    class PlanReply(dspy.Signature):
        thread_context: str = dspy.InputField()
        user_profile: str = dspy.InputField()
        policy: str = dspy.InputField()
        disposition: str = dspy.OutputField()
        requested_answers: str = dspy.OutputField()
        cited_evidence: str = dspy.OutputField()
        unresolved_questions: str = dspy.OutputField()
        cautions: str = dspy.OutputField()

    class WriteReply(dspy.Signature):
        reply_plan: str = dspy.InputField()
        evidence: str = dspy.InputField()
        user_profile: str = dspy.InputField()
        policy: str = dspy.InputField()
        reply: str = dspy.OutputField()  # the JSON reply contract (replyops.reply_contract)
        cited_evidence: str = dspy.OutputField()
        unresolved: str = dspy.OutputField()
        reason_codes: str = dspy.OutputField()

    class ReplyProgram(dspy.Module):
        def __init__(self):
            super().__init__()
            # Read on every construction (not cached), so a prompt edit applies to the next
            # draft and always matches the prompt digest that draft records.
            self.plan = dspy.Predict(skill_signature(PlanReply, "plan"))
            self.write = dspy.Predict(skill_signature(WriteReply, "write"))

        def forward(self, context: DraftContext):
            """Plan, verify, write, verify (Phase 4: what GEPA evaluates). Raises on any failed
            check; the caller has set the LM and adapter with ``dspy.context``."""
            checked = plan_and_write(self, context)
            return dspy.Prediction(**checked)

    return {"dspy": dspy, "PlanReply": PlanReply, "WriteReply": WriteReply,
            "ReplyProgram": ReplyProgram}


PREDICTORS = ("plan", "write")


def skill_signature(signature: Any, component: str) -> Any:
    """``signature`` with its instructions and field descriptions from the component's prompt
    skill; the skill must describe exactly the signature's fields."""
    from . import prompts

    found = prompts.skill(PROMPT_PROGRAM, component)
    described = prompts.check_fields(found, tuple(signature.input_fields),
                                     tuple(signature.output_fields))
    for name, desc in described.items():
        if desc:
            signature = signature.with_updated_fields(name, desc=desc)
    return signature.with_instructions(found.body)


def baseline_instructions() -> dict[str, str]:
    """The baseline instruction text of each predictor: the body of its prompt skill."""
    from . import prompts

    return {name: prompts.skill(PROMPT_PROGRAM, name).body for name in PREDICTORS}


def validate_prompts() -> None:
    """Check the current prompt files (shipped, or a variant's under ``prompts.using``) against
    the code's contract: each skill describes exactly its signature's fields."""
    parts = components()
    skill_signature(parts["PlanReply"], "plan")
    skill_signature(parts["WriteReply"], "write")
    user_profile()
    policy()


def build_program(instructions: dict[str, str] | None = None) -> Any:
    """A fresh :class:`ReplyProgram`, with ``instructions`` (a frozen program artifact's
    ``{"plan": ..., "write": ...}``) applied when given. Only instruction text changes: the
    signatures, fields and checks are the shipped ones."""
    program = components()["ReplyProgram"]()
    if instructions is not None:
        if set(instructions) != set(PREDICTORS) or not all(
                isinstance(v, str) and v.strip() for v in instructions.values()):
            raise ReplyOpsError("PROGRAM_ARTIFACT_INVALID",
                                "A program artifact must give non-empty plan and write "
                                "instructions.")
        for name, pred in program.named_predictors():
            pred.signature = pred.signature.with_instructions(instructions[name])
    return program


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
    return {"reply": reply_contract.dumps("medium", ["general"], f"Re: {subject}", body),
            "cited_evidence": ids[-1:],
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
        if getattr(self.owner, "sees_instructions", False):  # scripted, instruction-aware
            answer = self.owner.responder(inputs, outputs, system)
        else:
            answer = self.owner.responder(inputs, outputs)
        text = ChatAdapter().format_field_with_value(
            {FieldInfoWithName(name=k, info=OutputField()): v for k, v in answer.items()})
        return Response(id=None, model=FAKE_LM_ID, message=Message.assistant([TextPart(text)]),
                        finish_reason="stop",
                        usage=Usage(input_tokens=0, output_tokens=0, total_tokens=0))

    def close(self) -> None:
        pass


def FakeReplyLM(responder: Responder = fake_responder, *,  # noqa: N802 - class factory
                sees_instructions: bool = False):
    """Create the offline fake LM. ``.prompts`` records every prompt it received.

    The default responder ignores the system prompt (and so the predictors' instructions):
    an optimized program drafts exactly what the baseline drafts. ``sees_instructions`` passes
    the system text as a third argument, for scripted tests only."""
    lm = _fake_lm_class()(responder)
    lm.sees_instructions = sees_instructions
    return lm


@functools.cache
def _fake_lm_class():
    dspy = load_dspy()

    class _FakeReplyLM(dspy.BaseLM):
        lm_id = FAKE_LM_ID

        network = False  # in-process only

        def __init__(self, responder: Responder):
            self.responder = responder
            self.sees_instructions = False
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
    priority: str = "medium"
    tags: list[str] = field(default_factory=list)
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


def _is_lm_call_error(exc: Exception) -> bool:
    from dspy.utils.exceptions import LMError

    return isinstance(exc, LMError)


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


def plan_and_write(program: Any, context: DraftContext) -> dict[str, Any]:
    """The checked two-stage run inside an active ``dspy.context``. Any failure raises a
    :class:`ReplyOpsError`; nothing is repaired or retried."""
    allowed = set(context.context_ids())
    try:
        profile, rules = user_profile(), policy()
        plan = program.plan(thread_context=context.render(), user_profile=profile,
                            policy=rules)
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
                              user_profile=profile, policy=rules)
    except ReplyOpsError:
        raise
    except Exception as exc:  # parse/type failures from the adapter: no retry, no repair
        if _is_lm_call_error(exc):  # transport, auth, timeout, provider error: no content
            raise ReplyOpsError("LM_CALL_FAILED", "The drafting model call failed.",
                                {"error": type(exc).__name__}) from None
        raise ReplyOpsError("INVALID_PROGRAM_OUTPUT",
                            f"The program output failed its typed schema ({type(exc).__name__})."
                            ) from None
    reply = reply_contract.parse_reply(draft.reply)
    cited = _check_citations(_string_list(draft.cited_evidence, "cited_evidence"),
                             set(plan_cited), "writer")
    return {"plan": plan_record, "subject": reply["subject"], "body": reply["body"],
            "priority": reply["priority"], "tags": reply["tags"],
            "cited": cited, "unresolved": _string_list(draft.unresolved, "unresolved"),
            "reason_codes": _string_list(draft.reason_codes, "reason_codes")}


def run_program(context: DraftContext, lm: Any, *,
                instructions: dict[str, str] | None = None,
                program_meta: dict[str, Any] | None = None) -> ProgramResult:
    """Plan, verify, write, verify. Any failure raises; nothing is repaired.

    ``instructions`` come from a released program artifact (Phase 4); ``None`` runs the shipped
    baseline. ``program_meta`` (artifact digest, release ID) is recorded in the writer record."""
    dspy = components()["dspy"]
    program = build_program(instructions)
    adapter = dspy.ChatAdapter(use_json_adapter_fallback=False)
    calls_before = len(getattr(lm, "history", []))
    with dspy.context(lm=lm, adapter=adapter):
        checked = plan_and_write(program, context)
    return ProgramResult(
        plan=checked["plan"], subject=checked["subject"], body=checked["body"],
        cited=checked["cited"], unresolved=checked["unresolved"],
        reason_codes=checked["reason_codes"],
        priority=checked["priority"], tags=checked["tags"],
        lm_calls=len(getattr(lm, "history", [])) - calls_before,
        writer={"backend": "replyops-dspy", "program": PROGRAM_ID,
                "program_version": PROGRAM_VERSION, "prompt_digest": prompt_digest(),
                "lm": getattr(lm, "lm_id", "custom"),
                "lm_version": FAKE_LM_VERSION if getattr(lm, "lm_id", None) == FAKE_LM_ID
                else None, "dspy": dspy.__version__, "network": lm_network(lm),
                **({"lm_endpoint": lm.lm_endpoint} if isinstance(
                    getattr(lm, "lm_endpoint", None), str) else {}),
                **(program_meta or {})})


# ---- production LM setting -----------------------------------------------------------------
# Production drafting (real or synthetic input) may use any configured LM: a factory returning
# a ``dspy.BaseLM`` that declares a boolean ``network`` attribute (recorded on every draft,
# "unknown" if absent). ``fake`` is the offline default; ``litellm/<model>`` names a model on
# an OpenAI-compatible LiteLLM proxy (:func:`litellm_lm`). Learning paths (optimize, evaluate,
# replay) accept offline LMs only and refuse every networked one.
LM_FACTORIES: dict[str, Callable[[], Any]] = {FAKE_LM_ID: lambda: FakeReplyLM()}

LITELLM_PREFIX = "litellm/"
LITELLM_BASE_ENV = "REPLYOPS_LITELLM_BASE"
LITELLM_KEY_ENV = "LITELLM_MASTER_KEY"
LITELLM_DEFAULT_BASE = "http://127.0.0.1:4000"
LITELLM_TIMEOUT_SECONDS = 120.0
LITELLM_MAX_TOKENS = 4000
LITELLM_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")


def production_lm(name: str = FAKE_LM_ID) -> Any:
    if isinstance(name, str) and name.startswith(LITELLM_PREFIX):
        return litellm_lm(name[len(LITELLM_PREFIX):])
    factory = LM_FACTORIES.get(name)
    if factory is None:
        raise ReplyOpsError("LM_NOT_CONFIGURED", "No drafting LM is configured under that name.")
    return factory()


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def litellm_endpoint() -> tuple[str, str]:
    """``(api_base, host[:port])`` from ``REPLYOPS_LITELLM_BASE`` (default loopback :4000).

    The base must be an http(s) URL with no user info, query or fragment; plain http is
    accepted for loopback hosts only, so real mail and the key never cross a network in clear.
    Only the host and port are ever recorded."""
    raw = os.environ.get(LITELLM_BASE_ENV, "").strip() or LITELLM_DEFAULT_BASE
    problem = ReplyOpsError(
        "LM_NOT_CONFIGURED",
        f"{LITELLM_BASE_ENV} must be an http(s) URL without credentials, query or fragment "
        "(plain http for a loopback host only).")
    try:
        parts = urlsplit(raw)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise problem from None
    if (parts.scheme not in ("http", "https") or not host or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or "@" in parts.netloc or (parts.scheme == "http" and not _is_loopback(host))):
        raise problem
    shown = f"[{host}]" if ":" in host else host
    return raw.rstrip("/"), f"{shown}:{port}" if port else shown


def proxy_model_ids(timeout: float = 5.0) -> list[str]:
    """The model names the LiteLLM proxy serves (``GET <base>/v1/models``), valid names only.

    Standard library only (no DSPy). The key goes only to the configured proxy: environment
    HTTP proxies are ignored. Failures are content-free codes (``LM_NOT_CONFIGURED`` without a
    key, ``LM_CALL_FAILED`` with the error class name otherwise)."""
    import urllib.request

    key = os.environ.get(LITELLM_KEY_ENV, "").strip()
    if not key:
        raise ReplyOpsError("LM_NOT_CONFIGURED",
                            f"Set {LITELLM_KEY_ENV} to list the LiteLLM proxy's models.")
    api_base, _ = litellm_endpoint()
    request = urllib.request.Request(
        api_base + "/v1/models",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read(2_000_000).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - transport, HTTP or JSON errors: no content
        raise ReplyOpsError("LM_CALL_FAILED", "Could not list the LiteLLM proxy's models.",
                            {"error": type(exc).__name__}) from None
    entries = data.get("data") if isinstance(data, dict) else None
    ids = {m.get("id") for m in entries or [] if isinstance(m, dict)}
    # Embedding models cannot write a reply; leave them out of the drafting choices.
    return sorted(i for i in ids if isinstance(i, str) and LITELLM_MODEL.fullmatch(i)
                  and "embedding" not in i.lower())


def litellm_lm(model: str) -> Any:
    """A real ``dspy.LM`` for ``model`` on the LiteLLM proxy (production drafting only).

    The key is read only from ``LITELLM_MASTER_KEY`` and lives only in the LM object; it is
    never part of an error, receipt, audit row, or log line. DSPy's response cache (memory and
    disk) is off, the call history keeps no prompt or completion text, the native lm15 HTTP
    engine is required (no LiteLLM client library, so no client-side LiteLLM logging or
    callbacks), retries are off and each call has a timeout."""
    if not isinstance(model, str) or not LITELLM_MODEL.fullmatch(model):
        raise ReplyOpsError("LM_NOT_CONFIGURED", "The LiteLLM model name is not valid.")
    key = os.environ.get(LITELLM_KEY_ENV, "").strip()
    if not key:
        raise ReplyOpsError("LM_NOT_CONFIGURED",
                            f"Set {LITELLM_KEY_ENV} to use a LiteLLM drafting model.")
    api_base, endpoint = litellm_endpoint()
    return _litellm_lm_class()(model, api_base, endpoint, key)


def _system_into_user(prompt: Any) -> Any:
    """Move the system instructions to the front of the first user message.

    Some LiteLLM upstreams (the GitHub Copilot provider) drop or override the request's system
    message, so the model never sees DSPy's field-format instructions and answers in free text.
    The same text as the opening of the first user turn is honoured. Content is unchanged."""
    from dspy._vendor.lm15.types import Message, Request

    if not isinstance(prompt, Request) or not prompt.system or not prompt.messages:
        return prompt
    first = prompt.messages[0]
    if first.role != "user":
        return prompt
    system = prompt.system
    text = system if isinstance(system, str) else "".join(
        getattr(part, "text", "") or "" for part in system)
    if not text.strip():
        return dataclasses.replace(prompt, system=None)
    merged = Message(role="user", parts=(*Message.user(text + "\n\n").parts, *first.parts))
    return dataclasses.replace(prompt, system=None, messages=(merged, *prompt.messages[1:]))


@functools.cache
def _litellm_lm_class():
    dspy = load_dspy()

    class _LiteLLMReplyLM(dspy.LM):
        network = True

        def __init__(self, model: str, api_base: str, endpoint: str, api_key: str):
            super().__init__(f"openai/{model}", model_type="chat", engine="lm15", cache=False,
                             num_retries=0, max_tokens=LITELLM_MAX_TOKENS, api_base=api_base,
                             api_key=api_key, timeout=LITELLM_TIMEOUT_SECONDS)
            self.lm_id = LITELLM_PREFIX + model
            self.lm_endpoint = endpoint

        def __call__(self, prompt: Any = None, **kwargs: Any) -> Any:
            return super().__call__(_system_into_user(prompt), **kwargs)

        async def acall(self, prompt: Any = None, **kwargs: Any) -> Any:
            return await super().acall(_system_into_user(prompt), **kwargs)

        def update_history(self, entry: dict[str, Any]) -> None:
            """Count the call without keeping its prompt or completion (no global history)."""
            self.history.append({"lm": self.lm_id})

        def __repr__(self) -> str:
            return f"<ReplyOps LiteLLM LM {self.lm_id} at {self.lm_endpoint}>"

    return _LiteLLMReplyLM
