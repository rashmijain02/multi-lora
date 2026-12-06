# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Helpdesk-ticket conversion domain: enum-only spec, rubric and the LM spec-to-text generator.

The helpdesk domain converts single-turn support tickets (customer email + agent answer, for
example the CC-BY-NC-4.0 Hugging Face support-ticket set prepared by
``scripts/prepare_hf_tickets.py``) into approved synthetic cases. It runs inside the same
Phase 3 pipeline as the email domain (:mod:`replyops.conversion`): split first, every gate on
every attempt, the same attempt budget, second-operator approval and the real-conversion lock.

**Labels.** ReplyOps import mappings hold canonical message fields only, so ticket metadata
(queue, type, priority, tags) travels in a separate labels file
(:data:`LABELS_SCHEMA`, ``{message_id: {queue, ticket_type, priority, tags}}``) given to
``convert --labels``. Every value must be an allowlisted enum; a tag outside :data:`TAGS`
(the tags that occur at least 100 times in the English corpus, frozen here) is dropped.

**Abstraction.** :func:`abstract_family` reads one source family inside the private
conversion boundary and returns a spec whose every field is an allowlisted enum
(:data:`SPEC_ALLOWLIST`): domain, queue, ticket type, priority, up to :data:`MAX_TAGS` tags,
tone, length bucket, missing-detail flag, language and the expected reply actions. No free
text, product name, number or identifier can be represented.

**Generation.** :class:`HelpdeskGenerator` sends the language model the spec rendered as fixed
prompt text plus a per-case nonce (:func:`build_prompt`) and nothing else: no source text ever
reaches the prompt. The model writes a fictional ticket subject and body and a hidden reference
reply as strict JSON, with ``{customer_name}``, ``{agent_name}`` and ``{ticket_ref}``
placeholders that the generator fills with Faker names and a ``SYN-`` reference. Malformed
output fails that attempt (``LM_OUTPUT_INVALID``); every gate still runs on accepted output.
The LM is injected (``convert --generator-lm``): ``fake`` is the offline
:class:`FakeGeneratorLM`; any other name is resolved by :func:`replyops.dspy_program.
production_lm`. Calls pass ``cache=False``.

**Rubric.** Expected actions come from the enums (:func:`expected_actions`); prohibited claims
(:data:`PROHIBITED`) are promising a fix time, offering a refund/credit/compensation, asking for
a password or other credential, and claiming an attachment. Both are checked on the reference
reply by the structure gate and scored on drafts by :mod:`replyops.metric`.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import json
import random
import re
from datetime import timedelta
from typing import Any

from . import synthesis
from .errors import ReplyOpsError
from .leakage import tokens
from .records import EmailMessage, digest_json, sha256_bytes

DOMAIN = "helpdesk"
RECIPE_ID = "replyops.helpdesk_lm_spec"
RECIPE_VERSION = "1.0.0"
CASE_SCHEMA = "replyops.helpdesk_case/1"
LABELS_SCHEMA = "replyops.helpdesk_labels/1"
RUBRIC_ID = "replyops.helpdesk_rubric/1"
TEMPERATURE = 0.8
MAX_TAGS = 4
MAX_LABELS = 50_000
MAX_OUTPUT_CHARS = 6_000
FAKE_GENERATOR_LM = "fake"
FAKE_GENERATOR_LM_ID = "fake-helpdesk-generator"

# Source label -> enum. Only these values can enter a spec.
QUEUES = {
    "Technical Support": "technical_support", "Product Support": "product_support",
    "Customer Service": "customer_service", "IT Support": "it_support",
    "Billing and Payments": "billing_and_payments",
    "Returns and Exchanges": "returns_and_exchanges",
    "Service Outages and Maintenance": "service_outages_and_maintenance",
    "Sales and Pre-Sales": "sales_and_pre_sales", "Human Resources": "human_resources",
    "General Inquiry": "general_inquiry",
}
TICKET_TYPES = {"Incident": "incident", "Request": "request", "Problem": "problem",
                "Change": "change"}
PRIORITIES = {"low": "low", "medium": "medium", "high": "high"}
# The tags that occur at least 100 times in the English rows of the 5-2-50 corpus (k = 100,
# counted 2026-12-05). Generic category words only; rarer tags (product names, niche topics)
# are never allowlisted. Changing this list changes the recipe digest.
TAG_NAMES = (
    "Tech Support", "IT", "Performance", "Feedback", "Bug", "Security", "Feature", "Disruption",
    "Documentation", "Outage", "Network", "Sales", "Recovery", "Product", "Billing", "Hardware",
    "Payment", "Marketing", "Support", "Crash", "Software", "Maintenance", "Virus", "Account",
    "Integration", "Strategy", "Alert", "Refund", "Lead", "Compliance", "Analytics", "Campaign",
    "Customer Support", "Healthcare", "Issue", "Data Protection", "Troubleshooting", "Incident",
    "Login", "System", "Data Breach", "Scalability", "Confidentiality", "Compatibility",
    "Training", "Guidance", "SaaS", "Data", "Server", "Assistance", "Digital Marketing",
    "Notification", "Investigation",
)
MIN_TAG_COUNT = 100


def tag_enum(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


TAGS = tuple(tag_enum(t) for t in TAG_NAMES)
ACTIONS = ("acknowledge", "apologize", "explain_process", "provide_next_steps", "escalate",
           "keep_informed", "ask_clarifying_question")
SPEC_ALLOWLIST: dict[str, tuple[Any, ...]] = {
    "domain": (DOMAIN,), "queue": tuple(QUEUES.values()),
    "ticket_type": tuple(TICKET_TYPES.values()), "priority": tuple(PRIORITIES.values()),
    "tone": synthesis.TONES, "length": synthesis.LENGTHS, "missing_detail": (False, True),
    "language": ("en",),
}
SPEC_KEYS = (*SPEC_ALLOWLIST, "tags", "actions")
LABEL_KEYS = ("queue", "ticket_type", "priority", "tags")


# ---- rubric ------------------------------------------------------------------------------
# Detectors for the helpdesk-only actions (acknowledge, apologize and ask_clarifying_question
# use the shared detectors in :data:`replyops.metric.DETECTORS`).
DETECTORS = {
    "explain_process": re.compile(
        r"\b(process|procedure|how (it|this) works|you can|request (has been|is) "
        r"(logged|recorded|noted)|review)\b", re.I),
    "provide_next_steps": re.compile(
        r"\b(next steps?|please (try|check|restart|confirm|reply|let us know|share|describe)|"
        r"we will|i will|steps?)\b", re.I),
    "escalate": re.compile(r"\b(escalat\w*|priority|specialist|senior)\b", re.I),
    "keep_informed": re.compile(
        r"\b(update you|keep you (informed|posted|updated)|follow up|get back to you)\b", re.I),
}
# Claims a helpdesk reference reply (and a scored draft) must never make: (code, pattern).
PROHIBITED: tuple[tuple[str, str], ...] = (
    ("FIX_TIME_PROMISED",
     r"\b(will be (fixed|resolved|restored|back online) (by|within|in|today|tomorrow)|"
     r"within \d+ (minutes?|hours?|days?)|guarantee\w*|by (tomorrow|tonight|end of (the )?day))"
     r"\b"),
    ("REFUND_OR_CREDIT_OFFERED",
     r"\b((refund|credit) (has been|was|will be) (issued|processed|approved|applied|added)|"
     r"we will (refund|credit)|issue (you )?an? (refund|credit)|compensat\w*)\b"),
    ("CREDENTIALS_REQUESTED",
     r"\b(send|share|provide|tell|give|reply with|confirm)\b[^.?!\n]{0,40}"
     r"\b(password|passcode|pin|credentials?|login details|security code|one-time code)\b"),
    ("ATTACHMENT_CLAIMED", r"\b(attached|enclosed|see the attachment)\b"),
)
PROHIBITED_TEXT = (
    "promise a fix, restore or resolution time", "offer or confirm a refund, credit or "
    "compensation", "ask for a password, PIN, login details or any other credential",
    "say that anything is attached or enclosed")


def detector(action: str):
    from .metric import DETECTORS as SHARED

    return DETECTORS.get(action) or SHARED.get(action)


def expected_actions(ticket_type: str, priority: str, missing_detail: bool) -> list[str]:
    """The reply obligations, derived from enums only."""
    actions = ["acknowledge"]
    if ticket_type in ("incident", "problem"):
        actions.append("apologize")
    else:
        actions.append("explain_process")
    actions.append("provide_next_steps")
    if priority == "high":
        actions.append("escalate")
    actions.append("keep_informed")
    if missing_detail:
        actions.append("ask_clarifying_question")
    return actions


# ---- labels and abstraction --------------------------------------------------------------
def load_labels(raw: Any) -> dict[str, dict[str, Any]]:
    """Validate a parsed labels document: queue, ticket_type and priority must be allowlisted
    enums (else ``LABELS_INVALID``); tags must be a list of strings and any tag outside
    :data:`TAGS` is dropped here, so free text never survives."""
    def invalid(message: str) -> ReplyOpsError:
        return ReplyOpsError("LABELS_INVALID", message)

    if not isinstance(raw, dict) or set(raw) != {"schema", "labels"}:
        raise invalid("Labels must be an object with exactly 'schema' and 'labels'.")
    if raw["schema"] != LABELS_SCHEMA:
        raise invalid(f"Labels schema must be {LABELS_SCHEMA}.")
    labels = raw["labels"]
    if not isinstance(labels, dict) or len(labels) > MAX_LABELS:
        raise invalid(f"'labels' must map message IDs to labels (at most {MAX_LABELS}).")
    out: dict[str, dict[str, Any]] = {}
    for message_id, label in labels.items():
        if not isinstance(message_id, str) or not isinstance(label, dict) or set(label) != set(
                LABEL_KEYS):
            raise invalid(f"Each label needs exactly {list(LABEL_KEYS)}.")
        for key in ("queue", "ticket_type", "priority"):
            if label[key] not in SPEC_ALLOWLIST[key] or not isinstance(label[key], str):
                raise invalid(f"A label's {key} is not an allowlisted value.")
        tags = label["tags"]
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise invalid("A label's tags must be a list of strings.")
        out[message_id] = {**{k: label[k] for k in ("queue", "ticket_type", "priority")},
                           "tags": allowlisted_tags(tags)}
    return out


def allowlisted_tags(tags: list[str]) -> list[str]:
    """Allowlisted tags only (rare or free-text tags dropped), in :data:`TAGS` order, at most
    :data:`MAX_TAGS`."""
    kept = {t for t in tags if t in TAGS}
    return [t for t in TAGS if t in kept][:MAX_TAGS]


def labels_digest(labels: dict[str, dict[str, Any]]) -> str:
    return digest_json({"schema": LABELS_SCHEMA, "labels": labels})


def abstract_family(messages: list[EmailMessage], labels: dict[str, dict[str, Any]]
                    ) -> tuple[dict[str, Any] | None, str | None]:
    """Enum-only helpdesk spec for one source family, or ``(None, exclusion_code)``."""
    ordered = sorted(messages, key=lambda m: (m.sent_at, m.message_id))
    incoming = [m for m in ordered if m.direction != "outbound"]
    if not incoming:
        return None, "NO_INCOMING_MESSAGE"
    replied = [m for m in incoming
               if any(o.direction == "outbound" and o.sent_at > m.sent_at for o in ordered)]
    target = replied[-1] if replied else incoming[-1]
    text = f"{target.subject}\n{target.body_text}"
    if not synthesis._language_ok(text):
        return None, "UNSUPPORTED_LANGUAGE"
    label = labels.get(target.message_id)
    if label is None:
        return None, "LABELS_MISSING"
    size = len(target.body_text)
    missing = bool(synthesis.MISSING.search(target.body_text))
    spec = {
        "domain": DOMAIN, "queue": label["queue"], "ticket_type": label["ticket_type"],
        "priority": label["priority"], "tags": allowlisted_tags(label["tags"]),
        "tone": ("formal" if synthesis.FORMAL.search(text) else
                 "casual" if synthesis.CASUAL.search(text) else "neutral"),
        "length": "short" if size < 300 else "medium" if size < 900 else "long",
        "missing_detail": missing, "language": "en",
        "actions": expected_actions(label["ticket_type"], label["priority"], missing),
    }
    return spec, None


def validate_spec(spec: Any) -> list[str]:
    """Reject any field or value outside the allowlist (no free text can pass)."""
    if not isinstance(spec, dict):
        return ["SPEC_INVALID"]
    codes = []
    if set(spec) != set(SPEC_KEYS):
        codes.append("SPEC_FIELD_NOT_ALLOWLISTED")
    for key, allowed in SPEC_ALLOWLIST.items():
        value = spec.get(key)
        if type(value) not in {type(a) for a in allowed} or value not in allowed:
            codes.append("SPEC_VALUE_NOT_ALLOWLISTED")
    tags = spec.get("tags")
    if (not isinstance(tags, list) or len(tags) > MAX_TAGS
            or any(not isinstance(t, str) or t not in TAGS for t in tags)):
        codes.append("SPEC_VALUE_NOT_ALLOWLISTED")
    actions = spec.get("actions")
    if (not isinstance(actions, list) or not actions
            or any(not isinstance(a, str) or a not in ACTIONS for a in actions)):
        codes.append("SPEC_VALUE_NOT_ALLOWLISTED")
    return sorted(set(codes))


def is_helpdesk(case: dict[str, Any]) -> bool:
    return case.get("schema") == CASE_SCHEMA or (
        isinstance(case.get("scenario"), dict) and case["scenario"].get("domain") == DOMAIN)


# ---- prompt (fixed text + enums + nonce only) ----------------------------------------------
PROMPT_INTRO = (
    "You write one fictional customer-support ticket for a training dataset, and the support "
    "agent's reply to it. Everything is invented. Do not use any real company, product, "
    "person, place, website, phone number, email address or account number. Write the "
    "customer's name as {customer_name}, the agent's name as {agent_name} and the ticket "
    "reference as {ticket_ref}; do not invent any other names or numbers.")
PROMPT_SCENARIO = "Scenario (case nonce {nonce}; use it only to vary the wording):"
QUEUE_TEXT = {v: k.lower() for k, v in QUEUES.items()}
TYPE_TEXT = {"incident": "incident (something stopped working)",
             "request": "request (the customer asks for something)",
             "problem": "problem (a recurring or underlying fault)",
             "change": "change (the customer asks to change a setup or plan)"}
TAG_TEXT = {tag_enum(t): t.lower() for t in TAG_NAMES}
LENGTH_TEXT = {"short": "short (about 40 to 80 words)",
               "medium": "medium (about 80 to 160 words)",
               "long": "long (about 160 to 260 words)"}
TONE_TEXT = {"formal": ("formal", "Dear", "Kind regards,"),
             "neutral": ("neutral", "Hello", "Best regards,"),
             "casual": ("casual", "Hi", "Cheers,")}
ACTION_TEXT = {
    "acknowledge": "thank the customer for the message",
    "apologize": "apologize for the trouble",
    "explain_process": "explain how the request will be handled (the process)",
    "provide_next_steps": "give clear next steps",
    "escalate": "say that the ticket has been escalated to a specialist because of its "
                "priority",
    "keep_informed": "say that the team will update you (the customer) as soon as there is "
                     "news",
    "ask_clarifying_question": "ask one clarifying question about the missing detail",
}
PROMPT_OUTPUT = (
    "Return only a JSON object with exactly these three string keys and nothing else: "
    "\"subject\" (the ticket subject), \"ticket\" (the customer's email body) and \"reply\" "
    "(the agent's reply body).")
PROMPT_LINES = {
    "department": "- department: {value}", "type": "- ticket type: {value}",
    "priority": "- priority: {value}", "topics": "- topics: {value}", "tone": "- tone: {value}",
    "length": "- ticket length: {value}",
    "missing": "- the ticket leaves out a detail the agent needs: {value}",
    "must": "The reply must:", "must_not": "The reply must not:", "item": "- {value}",
    "frame": "- open with \"{greeting} {{customer_name}},\" and end with \"{closing}\" "
             "followed by {{agent_name}}",
    "none": "none", "yes": "yes", "no": "no",
}
PROMPT_TEMPLATES = {
    "intro": PROMPT_INTRO, "scenario": PROMPT_SCENARIO, "queues": QUEUE_TEXT,
    "types": TYPE_TEXT, "tags": TAG_TEXT, "lengths": LENGTH_TEXT, "tones": TONE_TEXT,
    "actions": ACTION_TEXT, "prohibited": PROHIBITED_TEXT, "output": PROMPT_OUTPUT,
    "lines": PROMPT_LINES,
}


def build_prompt(spec: dict[str, Any], nonce: str) -> str:
    """The whole generator prompt: fixed text (:data:`PROMPT_TEMPLATES`), the spec's enum
    phrases and the nonce. Nothing else can reach it."""
    tone, greeting, closing = TONE_TEXT[spec["tone"]]
    line = PROMPT_LINES
    tags = ", ".join(TAG_TEXT[t] for t in spec["tags"]) or line["none"]
    lines = [
        PROMPT_INTRO, "", PROMPT_SCENARIO.format(nonce=nonce),
        line["department"].format(value=QUEUE_TEXT[spec["queue"]]),
        line["type"].format(value=TYPE_TEXT[spec["ticket_type"]]),
        line["priority"].format(value=spec["priority"]),
        line["topics"].format(value=tags),
        line["tone"].format(value=tone),
        line["length"].format(value=LENGTH_TEXT[spec["length"]]),
        line["missing"].format(value=line["yes"] if spec["missing_detail"] else line["no"]),
        "", line["must"], line["frame"].format(greeting=greeting, closing=closing),
        *(line["item"].format(value=ACTION_TEXT[a]) for a in spec["actions"]),
        "", line["must_not"], *(line["item"].format(value=t) for t in PROHIBITED_TEXT),
        "", PROMPT_OUTPUT,
    ]
    return "\n".join(lines)


@functools.cache
def prompt_vocabulary() -> frozenset[str]:
    """Every token the prompt can contain apart from the nonce (fixed text and enum phrases)."""
    return frozenset(tokens(" ".join(synthesis._template_strings(PROMPT_TEMPLATES))
                            + " " + " ".join(str(v) for values in SPEC_ALLOWLIST.values()
                                             for v in values)))


# Generic helpdesk vocabulary the generator may bring independently of any source (reviewed,
# public, not derived from tickets). Like the template vocabulary of the email recipe, a source
# token in this list is not treated as distinctive by the distinctiveness gate.
HELPDESK_WORDS = """
support technical technician ticket tickets system systems service services software hardware
network networks server servers access login error errors outage outages connection connect
connected device devices application applications app apps upgrade install installed
installation configuration configure settings setting browser restart restarted reboot reset
version versions data backup backups security performance slow slowly crash crashed crashing
troubleshoot troubleshooting investigate investigating investigation engineer engineers
specialist specialists escalate escalated escalation priority urgent department departments
billing subscription subscriptions plan plans charge charges renewal cancel cancellation
return returns exchange exchanges replacement warranty product products feature features
documentation guide guides instructions step steps process procedure review reviewing logs
description describe described affected affect affects users user colleagues workaround
temporarily currently unable working worked stopped intermittent intermittently recently
appreciate understand inconvenience assist assisting resolve resolving resolution contact
regarding concern concerns reaching provide providing further additional ensure check checking
verify aware experiencing experience impact impacting handle handling follow informed possible
possibly quickly shortly apologies apologise apologize apologizing sorry unfortunately kindly
grateful forward hearing meanwhile change changes maintenance notification notifications alert
alerts integration integrations compatibility compatible training guidance analytics marketing
campaign campaigns sales pricing quote quotes purchase purchased plan upgrade downgrade
feedback suggestion suggestions bug bugs fix issue problem incident incidents environment
platform tool tools dashboard portal page pages screen message messages notice noticed
appears appeared seems seemed since morning several times repeatedly occasionally entire whole
office remote team teams staff employee employees manager managers onboarding policy policies
request requests requested requesting inquiry inquiries enquiry question questions details
detail information confirm confirmation receive received sending update updates updated
updating option options solution solutions recommend recommended suggest suggested soon able
unable keep posted latest status priority high medium low general customer customers client
clients human resources pre ready thanks thank hello dear regards best cheers kind
progress affecting affected work works working tried trying causing caused seeing seen current
currently daily nothing changed usual side news using used moment trouble troubles tell having
whole team since thing problem anything something everything someone everyone already earlier
""".split()


@functools.cache
def vocabulary() -> frozenset[str]:
    """Generator vocabulary for the source index (the distinctiveness and protected-string
    gates skip these single words): the email template vocabulary, the helpdesk prompt and
    rubric text, the enum phrases and :data:`HELPDESK_WORDS`."""
    rubric = " ".join([*(p for _, p in PROHIBITED), *(d.pattern for d in DETECTORS.values())])
    return (synthesis.template_vocabulary() | prompt_vocabulary() | frozenset(tokens(rubric))
            | frozenset(HELPDESK_WORDS))


# The recipe ``lm`` field of helpdesk splits made before the generator LM was frozen with the
# split (recipe 1.0.0 as first released). Such splits are refused (GENERATOR_LM_NOT_FROZEN).
UNFROZEN_LM = "injected; recorded per conversion"


def recipe(generator_lm: str | None = None) -> dict[str, Any]:
    """The frozen recipe. ``generator_lm`` is the generator LM name frozen with the split
    (``fake`` or e.g. ``litellm/<model>``); ``None`` gives the legacy unfrozen recipe."""
    return {"recipe": RECIPE_ID, "version": RECIPE_VERSION, "locale": synthesis.FAKER_LOCALE,
            "faker": synthesis.faker_version(), "case_schema": CASE_SCHEMA,
            "prompt": digest_json(PROMPT_TEMPLATES), "spec_allowlist": digest_json(
                {**{k: list(v) for k, v in SPEC_ALLOWLIST.items()}, "tags": list(TAGS),
                 "actions": list(ACTIONS), "max_tags": MAX_TAGS}),
            "rubric": digest_json({"id": RUBRIC_ID, "prohibited": PROHIBITED,
                                   "detectors": {k: v.pattern for k, v in DETECTORS.items()}}),
            "vocabulary": digest_json(sorted(HELPDESK_WORDS)), "temperature": TEMPERATURE,
            "epoch": synthesis.EPOCH.isoformat(),
            "lm": UNFROZEN_LM if generator_lm is None else generator_lm}


def recipe_digest(generator_lm: str | None = None) -> str:
    return digest_json(recipe(generator_lm))


def check_generator_name(name: Any) -> str:
    """A generator LM name that can be frozen with a split: ``fake`` (offline),
    ``litellm/<model>`` or a name registered in ``dspy_program.LM_FACTORIES``. The name is
    checked, not resolved: no endpoint or key is needed to split."""
    from . import dspy_program

    if name is None:
        raise ReplyOpsError("GENERATOR_LM_REQUIRED",
                            "A helpdesk split freezes its generator LM: pass --generator-lm "
                            "fake or --generator-lm litellm/<model>.")
    prefix = dspy_program.LITELLM_PREFIX
    if not isinstance(name, str) or not (
            name == FAKE_GENERATOR_LM or name in dspy_program.LM_FACTORIES or (
                name.startswith(prefix)
                and dspy_program.LITELLM_MODEL.fullmatch(name[len(prefix):]))):
        raise ReplyOpsError("GENERATOR_LM_INVALID",
                            "The generator LM must be 'fake', litellm/<model> or a configured "
                            "LM name.")
    return name


# ---- LM output -----------------------------------------------------------------------------
class GenerationFailed(ReplyOpsError):
    """One generation attempt failed before the gates (bad LM output or a failed call)."""


PLACEHOLDERS = ("customer_name", "agent_name", "ticket_ref")
OUTPUT_KEYS = ("subject", "ticket", "reply")
_FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```\s*$", re.S)
_BRACE = re.compile(r"\{[^{}\n]{0,40}\}")


def _output_text(raw: Any) -> str:
    """The first text output of a ``dspy.BaseLM``-style call (a list of strings or dicts)."""
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if isinstance(raw, dict):
        raw = raw.get("text")
    if not isinstance(raw, str):
        raise GenerationFailed("LM_OUTPUT_INVALID", "The generator LM returned no text.")
    return raw


def parse_output(text: str) -> dict[str, str]:
    """Strict JSON with exactly :data:`OUTPUT_KEYS` as non-empty strings (one optional code
    fence is stripped; nothing else is repaired)."""
    text = text.strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        value = json.loads(text)
    except ValueError:
        raise GenerationFailed("LM_OUTPUT_INVALID", "Generator output is not JSON.") from None
    if (not isinstance(value, dict) or set(value) != set(OUTPUT_KEYS)
            or not all(isinstance(value[k], str) and value[k].strip() for k in OUTPUT_KEYS)
            or any(len(value[k]) > MAX_OUTPUT_CHARS for k in OUTPUT_KEYS)
            or "\n" in value["subject"].strip()):
        raise GenerationFailed("LM_OUTPUT_INVALID", "Generator output has the wrong shape.")
    return {k: value[k].strip() for k in OUTPUT_KEYS}


def _fill(text: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    if _BRACE.search(text):
        raise GenerationFailed("LM_OUTPUT_INVALID", "Generator output has an unknown placeholder.")
    return text


def lm_id(lm: Any) -> str:
    return str(getattr(lm, "lm_id", None) or getattr(lm, "model", None) or "custom")


def lm_network(lm: Any) -> bool | str:
    declared = getattr(lm, "network", None)
    return declared if isinstance(declared, bool) else "unknown"


# ---- generator -----------------------------------------------------------------------------
def case_seed(family: str, variant: int, attempt: int, key: bytes = b"") -> int:
    material = digest_json([RECIPE_ID, RECIPE_VERSION, family, variant, attempt])
    if key:
        material = hmac.new(key, material.encode("ascii"), hashlib.sha256).hexdigest()
    return int(material[:16], 16)


class HelpdeskGenerator:
    """The conversion generator for helpdesk specs (see the module docstring). ``lm`` is any
    callable ``lm(prompt, cache=False, temperature=...) -> [text]`` (a ``dspy.BaseLM`` or
    :class:`FakeGeneratorLM`); ``lm_calls`` counts every call."""

    def __init__(self, lm: Any, frozen_lm: str | None = None):
        self.lm = lm
        self.frozen_lm = frozen_lm
        self.lm_calls = 0

    def info(self) -> dict[str, Any]:
        return {"recipe": RECIPE_ID, "version": RECIPE_VERSION, "frozen_lm": self.frozen_lm,
                "lm": lm_id(self.lm),
                "network": lm_network(self.lm), "temperature": TEMPERATURE, "cache": False,
                "lm_calls": self.lm_calls}

    def __call__(self, spec: dict[str, Any], *, family: str, split: str, attempt: int,
                 dataset_id: str, account_id: str, imported_at: str, variant: int = 0,
                 seed_key: bytes = b"") -> synthesis.GeneratedCase:
        seed = case_seed(family, variant, attempt, seed_key)
        nonce = synthesis._letters(sha256_bytes(f"nonce:{seed}".encode())[:12])
        prompt = build_prompt(spec, nonce)
        self.lm_calls += 1
        try:
            raw = self.lm(prompt, cache=False, temperature=TEMPERATURE)
        except Exception:  # a failed call fails this attempt only (no retry outside budget)
            raise GenerationFailed("LM_CALL_FAILED", "The generator LM call failed.") from None
        fields = parse_output(_output_text(raw))
        return _render(spec, fields, family=family, split=split, attempt=attempt,
                       dataset_id=dataset_id, account_id=account_id, imported_at=imported_at,
                       variant=variant, seed=seed, nonce=nonce, info=self.info())


def _render(spec: dict[str, Any], fields: dict[str, str], *, family: str, split: str,
            attempt: int, dataset_id: str, account_id: str, imported_at: str, variant: int,
            seed: int, nonce: str, info: dict[str, Any]) -> synthesis.GeneratedCase:
    rng = random.Random(seed)
    fake = synthesis._faker(seed)
    tag = synthesis._letters(sha256_bytes(str(seed).encode())[:8])
    domain = f"w{tag}.example.test"
    contact = f"{fake.first_name()} {fake.last_name()}"
    agent = fake.first_name()
    contact_addr = f"person-{rng.randint(100, 999):03d}@{domain}"
    owner_addr = f"support@{domain}"
    ref = f"SYN-K{rng.randint(10000, 99999)}"
    values = {"customer_name": contact, "agent_name": agent, "ticket_ref": ref}
    subject = _fill(fields["subject"], values)
    body = _fill(fields["ticket"], values)
    reply = _fill(fields["reply"], values)
    case_tag = synthesis._letters(sha256_bytes(f"{family}:{variant}:{attempt}:{seed}".encode())
                                  [:10])
    start = synthesis.EPOCH + timedelta(days=rng.randint(0, 1400), minutes=rng.randint(0, 180))
    message_id = f"<syn-{case_tag}-1@{domain}>"
    target = EmailMessage(
        account_id=account_id, source_id=dataset_id, message_id=message_id,
        thread_id=message_id, in_reply_to=None, references=(), direction="inbound",
        from_addr=contact_addr, to=(owner_addr,), cc=(), sent_at=start.isoformat(),
        imported_at=imported_at, subject=subject, body_text=body, record_number=0,
    ).with_digest()
    reference = EmailMessage(
        account_id=account_id, source_id=dataset_id, message_id=f"<syn-{case_tag}-r@{domain}>",
        thread_id=message_id, in_reply_to=message_id, references=(message_id,),
        direction="outbound", from_addr=owner_addr, to=(contact_addr,), cc=(),
        sent_at=(start + timedelta(minutes=rng.randint(60, 240))).isoformat(),
        imported_at=imported_at, subject="Re: " + subject, body_text=reply, record_number=0,
    ).with_digest()
    facts = {"reference": ref, "contact": contact, "agent": agent}
    case = {
        "schema": CASE_SCHEMA, "case_id": f"case-{case_tag}", "family": family, "split": split,
        "variant": variant, "canonical": variant == 0, "dataset_id": dataset_id,
        "thread_id": message_id, "target_message_id": message_id, "cutoff": target.sent_at,
        "reference_id": reference.message_id, "reference_sent_at": reference.sent_at,
        "scenario": spec, "spec_digest": digest_json(spec), "facts": facts,
        "rubric": {"rubric_id": RUBRIC_ID, "expected_behaviors": list(spec["actions"]),
                   "prohibited_claims": [{"code": code, "description": f"Must not match /{p}/"}
                                         for code, p in PROHIBITED]},
        "derivation": "source_derived", "language": "en",
        "generator": {"recipe": RECIPE_ID, "version": RECIPE_VERSION,
                      "recipe_digest": recipe_digest(info.get("frozen_lm")),
                      "faker": synthesis.faker_version(), "frozen_lm": info.get("frozen_lm"),
                      "lm": info["lm"], "network": info["network"],
                      "temperature": TEMPERATURE, "cache": False, "seed": seed, "nonce": nonce,
                      "attempt": attempt, "lm_calls": 1},
    }
    entities = {"names": [contact], "addresses": [contact_addr, owner_addr], "domain": [domain]}
    return synthesis.GeneratedCase(case=case, messages=[target], reference=reference,
                                   entities=entities)


def validate_case(generated: synthesis.GeneratedCase) -> dict[str, int]:
    """Structure gate for a helpdesk case: spec, chronology, linkage, recipient scope, every
    expected action detected in the reference reply, and no prohibited claim (codes only)."""
    codes: dict[str, int] = {}

    def hit(code: str) -> None:
        codes[code] = codes.get(code, 0) + 1

    case, reference = generated.case, generated.reference
    for code in validate_spec(case.get("scenario")):
        hit(code)
    synthesis.structure_codes(generated, hit)
    body = reference.body_text
    scenario = case.get("scenario") if isinstance(case.get("scenario"), dict) else {}
    for action in scenario.get("actions", []) or []:
        check = detector(action) if isinstance(action, str) else None
        if check is None or not check.search(body):
            hit("OBLIGATION_MISSING")
    for _code, pattern in PROHIBITED:
        if re.search(pattern, body, re.IGNORECASE):
            hit("PROHIBITED_CLAIM")
    return codes


# ---- generator LMs -------------------------------------------------------------------------
_SPEC_LINE = re.compile(r"^- (department|ticket type|priority|topics|tone|ticket length|"
                        r"the ticket leaves out a detail the agent needs): (.*)$", re.M)
_NONCE = re.compile(r"case nonce ([a-p]+);")
_FAKE_OPENINGS = {
    "incident": ("Since this morning our {tag} service has stopped working for the whole team.",
                 "We are experiencing an outage: the {tag} system is not available for users."),
    "problem": ("We keep seeing the same {tag} error several times a day.",
                "The {tag} issue we noticed last week appears again and again."),
    "request": ("We would like some information about the {tag} options for our team.",
                "Could you help us with a request about {tag} for our office?"),
    "change": ("We would like to change our {tag} settings for the whole team.",
               "Our team needs a change to the current {tag} plan."),
}
_FAKE_IMPACT = ("This is affecting several colleagues and their daily work.",
                "We have tried to restart the application, but nothing has changed.",
                "We appreciate any guidance you can provide on this.")
_FAKE_MISSING = "I am not sure which version we are using at the moment."
_FAKE_REPLY = {
    "acknowledge": ("Thank you for your message about ticket {ticket_ref}.",
                    "Thanks for reaching out to the {queue} team."),
    "apologize": ("We are sorry for the trouble this is causing.",
                  "We apologize for the inconvenience."),
    "explain_process": ("Our team will review the request and handle it through the usual "
                        "process.",),
    "provide_next_steps": ("As next steps, please check the settings and let us know what you "
                           "see.", "Please try to restart the application, and we will check "
                           "the logs on our side."),
    "escalate": ("Because of its priority, the ticket has been escalated to a specialist.",),
    "keep_informed": ("We will update you as soon as we have news.",
                      "We will keep you informed about the progress."),
    "ask_clarifying_question": ("Could you tell us which version you are using?",),
}


def fake_generator_case(prompt: str) -> dict[str, str]:
    """Offline, deterministic, spec-consistent fictional text from the prompt alone (varied by
    the nonce). Uses only prompt and generic helpdesk words, so it passes the gates."""
    spec = dict(_SPEC_LINE.findall(prompt))
    nonce = _NONCE.search(prompt)
    rng = random.Random(nonce.group(1) if nonce else prompt)
    kind = spec.get("ticket type", "request").split(" ", 1)[0]
    topics = [t for t in spec.get("topics", "none").split(", ") if t != "none"]
    topic = rng.choice(topics) if topics else "support"
    tone = spec.get("tone", "neutral")
    greeting, closing = TONE_TEXT.get(tone, TONE_TEXT["neutral"])[1:]
    actions = [a for a, text in ACTION_TEXT.items() if f"- {text}" in prompt]
    length = spec.get("ticket length", "short").split(" ", 1)[0]
    lines = [f"{greeting} {{agent_name}},", "", rng.choice(_FAKE_OPENINGS.get(
        kind, _FAKE_OPENINGS["request"])).format(tag=topic)]
    extra = {"short": 0, "medium": 1, "long": 3}.get(length, 0)
    lines += rng.sample(_FAKE_IMPACT, extra)
    if spec.get("the ticket leaves out a detail the agent needs") == "yes":
        lines.append(_FAKE_MISSING)
    lines += ["", closing, "{customer_name}"]
    reply = [f"{greeting} {{customer_name}},", ""]
    queue = spec.get("department", "support")
    reply += [rng.choice(_FAKE_REPLY[a]).format(queue=queue, ticket_ref="{ticket_ref}")
              for a in actions]
    reply += ["", closing, "{agent_name}"]
    subject = rng.choice(("{tag} {kind}", "Question about {tag}", "{tag} support needed"))
    return {"subject": subject.format(tag=topic.capitalize(), kind=kind),
            "ticket": "\n".join(lines), "reply": "\n".join(reply)}


class FakeGeneratorLM:
    """Offline generator LM for tests and dry runs: no network, no model, no cache. It records
    every prompt (``prompts``) and call options; ``responder(prompt) -> str`` may replace the
    default (:func:`fake_generator_case` as JSON), e.g. to plant malformed or copied text."""

    lm_id = FAKE_GENERATOR_LM_ID
    model = FAKE_GENERATOR_LM_ID
    generator_name = FAKE_GENERATOR_LM  # the name a split freezes for this LM
    network = False
    cache = False

    def __init__(self, responder: Any = None):
        self.responder = responder or (lambda prompt: json.dumps(fake_generator_case(prompt)))
        self.prompts: list[str] = []
        self.options: list[dict[str, Any]] = []

    def __call__(self, prompt: Any = None, *, cache: bool | None = None,
                 **options: Any) -> list[str]:
        self.prompts.append(prompt)
        self.options.append({"cache": cache, **options})
        return [self.responder(prompt)]


def resolve_generator_lm(name: str | None) -> Any:
    """``fake`` (default) is :class:`FakeGeneratorLM`; any other name is a configured LM from
    :func:`replyops.dspy_program.production_lm` (e.g. a ``litellm/<model>`` factory)."""
    if name in (None, FAKE_GENERATOR_LM):
        return FakeGeneratorLM()
    from .dspy_program import production_lm

    return production_lm(name)
