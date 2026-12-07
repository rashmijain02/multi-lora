# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Baseline triage-and-reply program: one LM call, strict JSON ``{priority, tag, body}``.

``replyops.triage_reply`` 1.0.0 is a deliberately simple first reply prompt, selectable with
``draft ... --program triage_reply`` (the default stays ``replyops.plan_write``). It sends one
user message built from the body of the prompt skill ``prompts/replyops-triage-reply/SKILL.md``
(read through ``prompts/programs.json`` by :mod:`replyops.prompts`; no prompt text lives here)
and the
point-in-time context of the target message (:meth:`replyops.context.DraftContext.render`: the
target plus earlier messages of its thread, nothing after the cutoff). The instructions are in
the user message itself, because Copilot-backed LiteLLM models drop the system message.

The model must answer with strict JSON and nothing else (:func:`parse_output`): exactly the
keys ``priority`` (``low``/``medium``/``high``), ``tag`` (one of the dataset's 10 queue names,
:data:`replyops.helpdesk.QUEUES`) and a non-empty ``body``. Code fences, prose, trailing text,
a missing or extra key, a duplicate key, an unknown enum or an empty body are refused with
``INVALID_PROGRAM_OUTPUT``; nothing is repaired or retried, and no draft is saved.

The LM is any callable ``lm(prompt, cache=False) -> [text]``: :class:`FakeTriageLM` offline
(deterministic, ``lm="fake"``) or a production LM from
:func:`replyops.dspy_program.production_lm` (``litellm/<model>``: no response cache, no
prompt/completion text in its history, the key never logged). This module is standard-library
only; DSPy is imported only when a production LM is created.

The program digest (:func:`program_digest`) covers the program ID, version, the output
contract and the SHA-256 of the prompt file (line endings normalized), so editing the prompt
changes the digest that every draft and replay report records.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .context import DraftContext
from .errors import ReplyOpsError
from .helpdesk import PRIORITIES as _PRIORITY_ENUMS
from .helpdesk import QUEUES
from .records import digest_json, sha256_bytes

PROGRAM_NAME = "triage_reply"
PROGRAM_ID = "replyops.triage_reply"
PROGRAM_VERSION = "1.0.0"
PROMPT_PROGRAM = "triage_reply"  # the entry in prompts/programs.json
PLACEHOLDERS = ("{{PRIORITIES}}", "{{TAGS}}", "{{EMAIL}}")
OUTPUT_KEYS = ("priority", "tag", "body")
PRIORITIES = tuple(_PRIORITY_ENUMS)  # low, medium, high
TAGS = tuple(QUEUES)  # the dataset's queue names, e.g. "Technical Support"
TAG_FOR_QUEUE = {enum: name for name, enum in QUEUES.items()}  # spec enum -> queue name
MAX_BODY_CHARS = 20000
FAKE_LM_ID = "fake"
FAKE_LM_VERSION = "triage-1"
_COMMENTS = re.compile(r"\A(?:\s*<!--.*?-->)*\s*", re.S)


def _invalid(message: str) -> ReplyOpsError:
    return ReplyOpsError("INVALID_PROGRAM_OUTPUT", message)


# ---- prompt (a prompt skill file, never code) --------------------------------------------
def prompt_skill() -> Any:
    """The program's prompt skill (``prompts/replyops-triage-reply/SKILL.md`` through
    ``prompts/programs.json``), read on every call so an edit applies to the next draft."""
    from . import prompts

    return prompts.skill(PROMPT_PROGRAM, "template")


def prompt_file() -> str:
    return prompt_skill().file


def prompt_digest() -> str:
    """SHA-256 of the whole skill file (frontmatter included; line endings normalized)."""
    return prompt_skill().sha256


def prompt_template() -> str:
    """The text sent to the model before filling: the skill body. Every placeholder must
    appear exactly once."""
    body = prompt_skill().body
    if any(body.count(p) != 1 for p in PLACEHOLDERS):
        raise ReplyOpsError("PROMPT_CONFIG_INVALID",
                            "The triage prompt must use each of {{PRIORITIES}}, {{TAGS}} and "
                            "{{EMAIL}} exactly once.")
    return body


def program_digest() -> str:
    found = prompt_skill()
    return digest_json({"program_id": PROGRAM_ID, "version": PROGRAM_VERSION,
                        "prompt_file": found.file, "prompt_sha256": found.sha256,
                        "prompt_version": found.version,
                        "output_keys": list(OUTPUT_KEYS), "priorities": list(PRIORITIES),
                        "tags": list(TAGS)})


def build_prompt(context: DraftContext) -> str:
    """The single user message: fixed instructions, the enum lists and the point-in-time
    thread. No label, reference or later message can enter it: only ``context`` is read."""
    return (prompt_template()
            .replace("{{PRIORITIES}}", ", ".join(json.dumps(p) for p in PRIORITIES))
            .replace("{{TAGS}}", ", ".join(json.dumps(t) for t in TAGS))
            .replace("{{EMAIL}}", context.render()))


# ---- strict output parsing -----------------------------------------------------------------
def _reject_constant(name: str) -> Any:
    raise ValueError(name)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def parse_output(text: Any) -> dict[str, str]:
    """Strict ``json.loads`` of the whole output (surrounding whitespace only), exact key set,
    enum checks and a non-empty body. Raises ``INVALID_PROGRAM_OUTPUT``; never repairs."""
    if not isinstance(text, str):
        raise _invalid("The model returned no text.")
    try:
        value = json.loads(text, parse_constant=_reject_constant,
                           object_pairs_hook=_no_duplicates)
    except ValueError:
        raise _invalid("The model output is not one strict JSON object.") from None
    if not isinstance(value, dict) or set(value) != set(OUTPUT_KEYS):
        raise _invalid("The model output must have exactly priority, tag and body.")
    if not isinstance(value["priority"], str) or value["priority"] not in PRIORITIES:
        raise _invalid("The model output has an unknown priority.")
    if not isinstance(value["tag"], str) or value["tag"] not in TAGS:
        raise _invalid("The model output has an unknown tag.")
    body = value["body"]
    if not isinstance(body, str) or not body.strip():
        raise _invalid("The model output has an empty body.")
    if len(body) > MAX_BODY_CHARS:
        raise _invalid("The model output body exceeds the size limit.")
    return {"priority": value["priority"], "tag": value["tag"], "body": body.strip()}


def _output_text(raw: Any) -> Any:
    """The first output of a ``dspy.BaseLM``-style string call (list of str or dicts)."""
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if isinstance(raw, dict):
        raw = raw.get("text")
    return raw


# ---- fake LM -------------------------------------------------------------------------------
_TARGET = "(target: reply to this message)"
_FAKE_TAGS = (  # keyword -> queue name, first match wins (placeholder logic, not a model)
    (r"invoice|billing|charge|payment|refund", "Billing and Payments"),
    (r"return|exchange|damaged", "Returns and Exchanges"),
    (r"outage|maintenance|downtime", "Service Outages and Maintenance"),
    (r"printer|laptop|vpn|network|password reset", "IT Support"),
    (r"seat|pricing|quote|subscription plan|demo", "Sales and Pre-Sales"),
    (r"dashboard|feature|product", "Product Support"),
    (r"crash|error|bug|install|update", "Technical Support"),
    (r"payroll|vacation|employee|hiring", "Human Resources"),
    (r"account|order|delivery", "Customer Service"),
)
_FAKE_HIGH = re.compile(r"\b(urgent|asap|immediately|security|breach|outage|down)\b", re.I)
_FAKE_LOW = re.compile(r"\b(question|wondering|information|training|when you can)\b", re.I)


def fake_triage_text(prompt: str) -> str:
    """Deterministic valid JSON derived only from the prompt (the target message)."""
    target = prompt.rsplit(_TARGET, 1)[-1] if _TARGET in prompt else prompt
    subjects = re.findall(r"^Subject: (.*)$", target, re.M)
    subject = subjects[0].strip() if subjects else ""
    while subject.lower().startswith("re:"):
        subject = subject[3:].strip()
    lowered = target.lower()
    tag = next((name for pattern, name in _FAKE_TAGS if re.search(pattern, lowered)),
               "General Inquiry")
    priority = ("high" if _FAKE_HIGH.search(target) else
                "low" if _FAKE_LOW.search(target) else "medium")
    marker = sha256_bytes(target.encode("utf-8"))[:8]
    body = (f"Hello,\n\nThank you for your message about \"{subject or 'your request'}\". "
            "I have read it and will follow up once I have checked the details.\n\n"
            f"Best regards\n\n[ReplyOps offline fake-LM triage draft {marker}: deterministic "
            "placeholder from a fake LM, not a model; not sent.]")
    return json.dumps({"priority": priority, "tag": tag, "body": body})


class FakeTriageLM:
    """Offline triage LM: no network, no model, no cache. Records every prompt (``prompts``)
    and counts calls in ``history`` (no text). ``reply`` scripts a fixed raw output (e.g. a
    fenced or malformed answer); ``responder(prompt) -> str`` replaces the default."""

    lm_id = FAKE_LM_ID
    network = False
    cache = False

    def __init__(self, responder: Callable[[str], str] | None = None, *,
                 reply: str | None = None):
        if reply is not None:
            responder = lambda prompt: reply  # noqa: E731 - scripted output
        self.responder = responder or fake_triage_text
        self.prompts: list[str] = []
        self.history: list[dict[str, Any]] = []
        self.options: list[dict[str, Any]] = []

    def __call__(self, prompt: Any = None, *, cache: bool | None = None,
                 **options: Any) -> list[str]:
        self.prompts.append(prompt)
        self.options.append({"cache": cache, **options})
        self.history.append({"lm": self.lm_id})
        return [self.responder(prompt)]


def resolve_lm(name: str = FAKE_LM_ID) -> Any:
    """``fake`` is :class:`FakeTriageLM`; any other name is a configured production LM
    (:func:`replyops.dspy_program.production_lm`, e.g. ``litellm/<model>``)."""
    if name == FAKE_LM_ID:
        return FakeTriageLM()
    from .dspy_program import production_lm

    return production_lm(name)


def lm_network(lm: Any) -> bool | str:
    declared = getattr(lm, "network", None)
    return declared if isinstance(declared, bool) else "unknown"


def _is_lm_error(exc: Exception) -> bool:
    try:
        from dspy.utils.exceptions import LMError
    except ImportError:
        return False
    return isinstance(exc, LMError)


# ---- run -----------------------------------------------------------------------------------
@dataclass
class TriageResult:
    """Same attribute names the drafting ledger reads from a plan_write result."""

    priority: str
    tag: str
    subject: str
    body: str
    cited: list[str]  # the target's context ID (this program cites nothing itself)
    unresolved: list[str] = field(default_factory=list)
    reason_codes: list[str] = field(default_factory=list)
    plan: dict[str, Any] | None = None
    lm_calls: int = 0
    writer: dict[str, Any] = field(default_factory=dict)


def writer_meta(lm: Any) -> dict[str, Any]:
    lm_id = str(getattr(lm, "lm_id", None) or "custom")
    return {"backend": "replyops-triage", "program": PROGRAM_ID,
            "program_version": PROGRAM_VERSION, "program_digest": program_digest(),
            "prompt_file": prompt_file(), "prompt_digest": prompt_digest(),
            "prompt_version": prompt_skill().version,
            "program_release": None, "lm": lm_id,
            "lm_version": FAKE_LM_VERSION if isinstance(lm, FakeTriageLM) else None,
            "network": lm_network(lm),
            **({"lm_endpoint": lm.lm_endpoint} if isinstance(
                getattr(lm, "lm_endpoint", None), str) else {})}


def run_program(context: DraftContext, lm: Any) -> TriageResult:
    """One call, strict parse. ``LM_CALL_FAILED`` for a failed call (no content),
    ``INVALID_PROGRAM_OUTPUT`` for any contract violation; nothing is retried."""
    prompt = build_prompt(context)
    try:
        raw = lm(prompt, cache=False)
    except Exception as exc:  # transport, auth, timeout, provider error: content-free
        raise ReplyOpsError("LM_CALL_FAILED", "The drafting model call failed.",
                            {"error": "LMError" if _is_lm_error(exc) else type(exc).__name__}
                            ) from None
    fields = parse_output(_output_text(raw))
    subject = context.target.subject.strip()
    while subject.lower().startswith("re:"):
        subject = subject[3:].strip()
    target_id = context.id_for(context.target.message_id)
    return TriageResult(priority=fields["priority"], tag=fields["tag"],
                        subject=f"Re: {subject or 'your message'}", body=fields["body"],
                        cited=[target_id], lm_calls=1, writer=writer_meta(lm))
