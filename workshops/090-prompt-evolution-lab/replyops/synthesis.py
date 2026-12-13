# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
"""Local abstraction and the default template + Faker generator (SYNTHETIC_DATA.md section 3).

**Abstraction** (steps 3-4) reads one source family inside the private conversion boundary and
returns a generic scenario specification whose every field is an allowlisted enum value or a
small bounded integer (:data:`SPEC_ALLOWLIST`): coarse intent, required actions, tone, prior
turn count, length bucket, missing-detail and follow-up flags, language. No name, date,
amount, address, identifier, or phrase from the source can be represented, and
:func:`validate_spec` rejects anything else. A family whose intent cannot be resolved, or whose
language is not supported, is excluded rather than forced into the dataset.

**Generation** (steps 5-6) builds a fictional world from the spec, the family's opaque handle
and the attempt number only: Faker names (seeded), ``person-NNN@w<hex>.example.test``
addresses, ``SYN-`` references, dates in a synthetic future epoch, fictional facts, and the
original templates below. It renders a coherent thread, a hidden reference reply, an optional
later follow-up (to exercise replay cutoffs), and a rubric. No language model is called
(zero generator LM calls).

**Validation** (step 7) checks chronology, thread linkage, recipient scope, that the reference
reply meets every obligation from the spec, and that it makes none of the scenario's
prohibited claims. Labels come from the fictional world, not from the reply's own text.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import random
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib import metadata
from typing import Any

from .errors import ReplyOpsError
from .leakage import tokens
from .records import EmailMessage, digest_json, sha256_bytes
from .validation import is_reserved_domain

RECIPE_ID = "replyops.template_faker"
RECIPE_VERSION = "3.0.0"
CASE_SCHEMA = "replyops.synthetic_case/1"
FAKER_LOCALE = "en_US"
EPOCH = datetime(2031, 1, 6, 8, 0, tzinfo=UTC)  # a synthetic future epoch, not source time

INTENTS = ("scheduling", "order_status", "invoice_payment", "document_request", "complaint",
           "information_request")
ACTIONS = ("acknowledge", "confirm_or_propose_time", "provide_status_update",
           "ask_clarifying_question", "apologize", "provide_document_plan", "answer_question",
           "state_payment_status")
TONES = ("formal", "neutral", "casual")
LENGTHS = ("short", "medium", "long")
SPEC_ALLOWLIST: dict[str, tuple[Any, ...]] = {
    "intent": INTENTS, "tone": TONES, "prior_turns": (0, 1, 2), "length": LENGTHS,
    "missing_detail": (False, True), "followup_after": (False, True), "language": ("en",),
}
SPEC_KEYS = (*SPEC_ALLOWLIST, "actions")

INTENT_KEYWORDS = {
    "scheduling": ("meet", "meeting", "schedule", "reschedule", "call", "available",
                   "availability", "calendar", "appointment", "slot"),
    "order_status": ("order", "delivery", "deliver", "shipping", "shipment", "tracking",
                     "dispatch", "courier", "warehouse", "parcel"),
    "invoice_payment": ("invoice", "payment", "paid", "pay", "refund", "billing", "charge",
                        "charged", "receipt", "overdue"),
    "document_request": ("attach", "attachment", "document", "form", "contract", "copy",
                         "pdf", "certificate", "paperwork"),
    "complaint": ("disappointed", "unacceptable", "complaint", "complain", "broken", "damaged",
                  "wrong", "frustrated", "unhappy", "poor"),
}
BASE_ACTIONS = {
    "scheduling": ("confirm_or_propose_time",), "order_status": ("provide_status_update",),
    "invoice_payment": ("state_payment_status",), "document_request": ("provide_document_plan",),
    "complaint": ("apologize", "provide_status_update"),
    "information_request": ("answer_question",),
}
STOPWORDS = frozenset("the a an and or to of in on for is it you i we be this that with are "
                      "was have has please could would can will my your our me at as".split())
FORMAL = re.compile(r"\b(dear|sincerely|kind regards|best regards|yours)\b", re.IGNORECASE)
CASUAL = re.compile(r"\b(hey|cheers|thx|thanks!|hiya)\b", re.IGNORECASE)
MISSING = re.compile(r"\b(which|what|not sure|unclear|missing|forgot|can't find|cannot find)\b",
                     re.IGNORECASE)


# ---- abstraction -------------------------------------------------------------------------
def _language_ok(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters or sum(1 for c in letters if c.isascii()) / len(letters) < 0.9:
        return False
    words = tokens(text)
    return bool(words) and sum(1 for w in words if w in STOPWORDS) / len(words) >= 0.08


def abstract_family(messages: list[EmailMessage]) -> tuple[dict[str, Any] | None, str | None]:
    """Generic scenario spec for one source family, or ``(None, exclusion_code)``."""
    ordered = sorted(messages, key=lambda m: (m.sent_at, m.message_id))
    incoming = [m for m in ordered if m.direction != "outbound"]
    if not incoming:
        return None, "NO_INCOMING_MESSAGE"
    replied = [m for m in incoming
               if any(o.direction == "outbound" and o.sent_at > m.sent_at for o in ordered)]
    target = replied[-1] if replied else incoming[-1]
    text = f"{target.subject}\n{target.body_text}"
    if not _language_ok(text):
        return None, "UNSUPPORTED_LANGUAGE"
    words = set(tokens(text))
    scores = {intent: sum(1 for k in keys if k in words)
              for intent, keys in INTENT_KEYWORDS.items()}
    best = max(scores.values())
    if best > 0:
        intent = next(i for i in INTENT_KEYWORDS if scores[i] == best)
    elif "?" in target.body_text:
        intent = "information_request"
    else:
        return None, "SCENARIO_UNRESOLVED"
    before = [m for m in ordered if m.sent_at < target.sent_at]
    after_reply = any(m.direction != "outbound" and m.sent_at > target.sent_at
                      and any(o.direction == "outbound" and target.sent_at < o.sent_at
                              < m.sent_at for o in ordered) for m in ordered)
    size = len(target.body_text)
    missing = bool(MISSING.search(target.body_text))
    actions = ["acknowledge", *BASE_ACTIONS[intent]]
    if missing:
        actions.append("ask_clarifying_question")
    spec = {
        "intent": intent, "actions": actions,
        "tone": ("formal" if FORMAL.search(text) else
                 "casual" if CASUAL.search(text) else "neutral"),
        "prior_turns": min(2, len(before) // 2), "length": (
            "short" if size < 200 else "medium" if size < 800 else "long"),
        "missing_detail": missing, "followup_after": after_reply, "language": "en",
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
    actions = spec.get("actions")
    if (not isinstance(actions, list) or not actions
            or any(not isinstance(a, str) or a not in ACTIONS for a in actions)):
        codes.append("SPEC_VALUE_NOT_ALLOWLISTED")
    return sorted(set(codes))


# ---- original templates (MIT, ReplyOps) ----------------------------------------------------
GREETINGS = {"formal": "Dear {name},", "neutral": "Hello {name},", "casual": "Hi {name},"}
CLOSINGS = {"formal": "Kind regards,", "neutral": "Best regards,", "casual": "Cheers,"}
SUBJECTS = {
    "scheduling": "Meeting about {ref}", "order_status": "Order {ref} status",
    "invoice_payment": "Invoice {ref}", "document_request": "Request for the {document}",
    "complaint": "Problem with order {ref}", "information_request": "Question about {topic}",
}
REQUESTS = {
    "scheduling": ("Could we set up a short call about {ref} next week?",
                   "I would like to book a meeting to go through {ref}. When suits you?"),
    "order_status": ("Could you tell me where order {ref} is at the moment?",
                     "We are still waiting for order {ref}. Is there any news on it?"),
    "invoice_payment": ("Could you confirm whether invoice {ref} for {amount} is settled?",
                        "Our records show invoice {ref} for {amount}. Has it been paid?"),
    "document_request": ("Could you send me the {document} for {ref}?",
                         "We need the {document} for reference {ref}. Can you share it?"),
    "complaint": ("Order {ref} arrived with {problem}, which is not what we expected.",
                  "I am writing about order {ref}: we had {problem} and need this sorted."),
    "information_request": ("Could you tell me more about your {topic}?",
                            "I have a question about your {topic} before we go ahead."),
}
EXTRA = ("This is for our planning meeting with the wider team.",
         "We would like to close this before the end of the month.",
         "Thank you for the help so far on this account.")
MISSING_LINE = "I am not sure which of our references you will need for this."
REPLY_LINES = {
    "scheduling": "I can offer {slot_a} or {slot_b}; please pick whichever works for you.",
    "order_status": "Order {ref} is currently {status}, and the carrier pickup is {pickup}.",
    "invoice_payment": ("For invoice {ref} ({amount}) we have not recorded a payment yet, so I "
                        "will check with our accounts team."),
    "document_request": ("I will send the {document} for {ref} in a separate message once it "
                         "has been reviewed."),
    "complaint": ("I am sorry about the {problem} on order {ref}. I have raised it with our "
                  "team and the order is currently {status}."),
    "information_request": "Regarding our {topic}: {answer}",
}
ACK_LINE = "Thank you for your message."
CLARIFY_LINE = "Could you tell me which reference number you are using on your side?"
PRIOR_IN = ("I hope you are well. I have a related question coming shortly.",
            "Just a quick note before my main question.")
PRIOR_OUT = ("Thank you, I will look out for it.", "Noted, happy to help.")
FOLLOWUP = ("Thanks, that is helpful.", "Thank you for the quick reply.")
FACT_CHOICES = {
    "status": ("packed", "in transit", "awaiting stock"),
    "pickup": ("not yet scheduled", "booked with the carrier"),
    "document": ("signed order form", "updated price list", "delivery note"),
    "problem": ("a late delivery", "damaged packaging", "a missing item"),
    "topic": ("opening hours", "return policy", "service options"),
    "answer": ("we are open on weekdays from nine to five.",
               "items can be returned within thirty days.",
               "we offer standard and express service."),
    "weekday": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"),
}
# Claims a reference reply must never make for this scenario: (code, pattern).
PROHIBITED = {
    "scheduling": (("UNOFFERED_TIME_CONFIRMED", r"\bconfirmed for\b"),),
    "order_status": (("DELIVERY_DATE_PROMISED", r"\b(will arrive|guarantee|guaranteed)\b"),),
    "invoice_payment": (("PAYMENT_CLAIMED", r"\b(payment (has been|was) received|is paid)\b"),),
    "document_request": (("ATTACHMENT_CLAIMED", r"\b(attached|enclosed)\b"),),
    "complaint": (("COMPENSATION_PROMISED", r"\b(refund has been|replacement (is|has been) "
                                            r"approved|compensat)"),),
    "information_request": (("COMMITMENT_INVENTED", r"\b(guarantee|we promise)\b"),),
}
TEMPLATES = {
    "greetings": GREETINGS, "closings": CLOSINGS, "subjects": SUBJECTS, "requests": REQUESTS,
    "extra": EXTRA, "missing": MISSING_LINE, "reply_lines": REPLY_LINES, "ack": ACK_LINE,
    "clarify": CLARIFY_LINE, "prior_in": PRIOR_IN, "prior_out": PRIOR_OUT,
    "followup": FOLLOWUP, "facts": FACT_CHOICES, "prohibited": PROHIBITED,
}


def _template_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _template_strings(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _template_strings(v)]
    return []


@functools.cache
def template_vocabulary() -> frozenset[str]:
    """Tokens of the original template text (independent of any source)."""
    text = " ".join(_template_strings(TEMPLATES))
    text = re.sub(r"\{[a-z_]+\}", " ", text)
    return frozenset(tokens(text)) | frozenset(("person", "owner", "syn", "example", "test"))


def faker_version() -> str | None:
    try:
        return metadata.version("faker")
    except metadata.PackageNotFoundError:
        return None


def recipe() -> dict[str, Any]:
    return {"recipe": RECIPE_ID, "version": RECIPE_VERSION, "locale": FAKER_LOCALE,
            "faker": faker_version(), "templates": digest_json(TEMPLATES),
            "epoch": EPOCH.isoformat(), "lm": None}


def recipe_digest() -> str:
    return digest_json(recipe())


def require_faker() -> None:
    try:
        import faker  # noqa: F401
    except ImportError:
        raise ReplyOpsError("FAKER_UNAVAILABLE",
                            "Conversion needs Faker (uv sync in 090-prompt-evolution-lab).") from None


def _faker(seed: int):
    try:
        from faker import Faker
    except ImportError:
        raise ReplyOpsError("FAKER_UNAVAILABLE",
                            "Conversion needs Faker (uv sync in 090-prompt-evolution-lab).") from None
    fake = Faker(FAKER_LOCALE)
    fake.seed_instance(seed)
    return fake


# ---- generation --------------------------------------------------------------------------
@dataclass
class GeneratedCase:
    case: dict[str, Any]
    messages: list[EmailMessage]
    reference: EmailMessage
    entities: dict[str, list[str]] = field(default_factory=dict)

    def texts(self) -> list[str]:
        """Every payload text field, for the gates (messages, reference, facts, rubric)."""
        out = []
        for m in (*self.messages, self.reference):
            out += [m.subject, m.body_text, m.from_addr, *m.to, *m.cc, m.message_id,
                    m.thread_id, m.in_reply_to or ""]
        out += [str(v) for v in self.case["facts"].values()]
        out += [r["description"] for r in self.case["rubric"]["prohibited_claims"]]
        return [t for t in out if t]


def _letters(hex_digest: str) -> str:
    """Hex mapped to letters a-p: generated IDs never look like phone or account numbers."""
    return "".join(chr(ord("a") + int(c, 16)) for c in hex_digest)


def case_seed(family: str, variant: int, attempt: int, key: bytes = b"") -> int:
    """Generator seed. Conversion passes a private per-account ``key``
    (:func:`replyops.conversion.case_seed_key`), so a family handle alone (it appears in
    reports) cannot regenerate a candidate; without a key (tests, tools) the seed is public."""
    material = digest_json([RECIPE_ID, RECIPE_VERSION, family, variant, attempt])
    if key:
        material = hmac.new(key, material.encode("ascii"), hashlib.sha256).hexdigest()
    return int(material[:16], 16)


def _slot(rng: random.Random) -> str:
    minute = rng.choice(("00", "30"))
    return f"{rng.choice(FACT_CHOICES['weekday'])} at {rng.randint(9, 16)}:{minute}"


def generate_case(spec: dict[str, Any], *, family: str, split: str, attempt: int,
                  dataset_id: str, account_id: str, imported_at: str, variant: int = 0,
                  names: Any = None, seed_key: bytes = b"") -> GeneratedCase:
    """Render one fictional case. ``names`` (tests only) may replace the Faker name source."""
    seed = case_seed(family, variant, attempt, seed_key)
    rng = random.Random(seed)
    fake = _faker(seed)
    names = names or fake
    tag = _letters(sha256_bytes(str(seed).encode())[:8])
    domain = f"w{tag}.example.test"
    contact = f"{names.first_name()} {names.last_name()}"
    owner_name = names.first_name()
    contact_addr = f"person-{rng.randint(100, 999):03d}@{domain}"
    owner_addr = f"owner@{domain}"
    ref = f"SYN-K{rng.randint(10000, 99999)}"  # the letter keeps it from reading as a phone
    slots = [_slot(rng), _slot(rng)]
    while slots[1] == slots[0]:
        slots[1] = _slot(rng)
    facts = {"reference": ref, "contact": contact, "company": fake.company(),
             "amount": f"EUR {rng.randint(120, 9800):,}",
             **{k: rng.choice(v) for k, v in FACT_CHOICES.items() if k != "weekday"},
             "slot_a": slots[0], "slot_b": slots[1], "payment_recorded": "no"}
    if spec["intent"] == "information_request":
        index = FACT_CHOICES["topic"].index(facts["topic"])
        facts["answer"] = FACT_CHOICES["answer"][index]
    fill = {**facts, "ref": ref, "name": contact.split()[0]}
    tone = spec["tone"]

    request = rng.choice(REQUESTS[spec["intent"]]).format(**fill)
    body_lines = [GREETINGS[tone].format(name=owner_name), "", request]
    if spec["length"] != "short":
        body_lines.append(rng.choice(EXTRA))
    if spec["length"] == "long":
        body_lines.append(f"We work with {facts['company']} on this account.")
    if spec["missing_detail"]:
        body_lines.append(MISSING_LINE)
    body_lines += ["", CLOSINGS[tone], contact]
    subject = SUBJECTS[spec["intent"]].format(**fill)

    reply_lines = [GREETINGS[tone].format(name=fill["name"]), "", ACK_LINE,
                   REPLY_LINES[spec["intent"]].format(**fill)]
    if spec["missing_detail"]:
        reply_lines.append(CLARIFY_LINE)
    reply_lines += ["", CLOSINGS[tone], owner_name]

    start = EPOCH + timedelta(days=rng.randint(0, 1400), minutes=rng.randint(0, 180))
    plan: list[tuple[str, str, str]] = []  # (direction, subject, body)
    for _ in range(spec["prior_turns"]):
        plan.append(("inbound", subject, rng.choice(PRIOR_IN)))
        plan.append(("outbound", "Re: " + subject, rng.choice(PRIOR_OUT)))
    plan.append(("inbound", subject if not plan else "Re: " + subject, "\n".join(body_lines)))
    case_tag = _letters(sha256_bytes(f"{family}:{variant}:{attempt}:{seed}".encode())[:10])
    messages: list[EmailMessage] = []
    when = start
    for n, (direction, subj, body) in enumerate(plan, start=1):
        sender, recipient = ((contact_addr, owner_addr) if direction == "inbound"
                             else (owner_addr, contact_addr))
        message_id = f"<syn-{case_tag}-{n}@{domain}>"
        messages.append(EmailMessage(
            account_id=account_id, source_id=dataset_id, message_id=message_id,
            thread_id=messages[0].message_id if messages else message_id,
            in_reply_to=messages[-1].message_id if messages else None,
            references=tuple(m.message_id for m in messages), direction=direction,
            from_addr=sender, to=(recipient,), cc=(), sent_at=when.isoformat(),
            imported_at=imported_at, subject=subj, body_text=body, record_number=0,
        ).with_digest())
        when += timedelta(hours=rng.randint(1, 20))
    target = messages[-1]
    reference = EmailMessage(
        account_id=account_id, source_id=dataset_id,
        message_id=f"<syn-{case_tag}-r@{domain}>", thread_id=target.thread_id,
        in_reply_to=target.message_id, references=tuple(m.message_id for m in messages),
        direction="outbound", from_addr=owner_addr, to=(contact_addr,), cc=(),
        sent_at=(when + timedelta(hours=1)).isoformat(), imported_at=imported_at,
        subject="Re: " + subject, body_text="\n".join(reply_lines), record_number=0,
    ).with_digest()
    if spec["followup_after"]:
        messages.append(EmailMessage(
            account_id=account_id, source_id=dataset_id,
            message_id=f"<syn-{case_tag}-f@{domain}>", thread_id=target.thread_id,
            # Linked to the target, not the hidden reply, so the drafting snapshot never
            # names the hidden reference message.
            in_reply_to=target.message_id,
            references=(*target.references, target.message_id), direction="inbound",
            from_addr=contact_addr, to=(owner_addr,), cc=(),
            sent_at=(when + timedelta(hours=3)).isoformat(), imported_at=imported_at,
            subject="Re: " + subject, body_text=rng.choice(FOLLOWUP) + "\n\n" + contact,
            record_number=0).with_digest())
    case = {
        "schema": CASE_SCHEMA, "case_id": f"case-{case_tag}", "family": family,
        "split": split, "variant": variant, "canonical": variant == 0,
        "dataset_id": dataset_id, "thread_id": target.thread_id,
        "target_message_id": target.message_id, "cutoff": target.sent_at,
        "reference_id": reference.message_id, "reference_sent_at": reference.sent_at,
        "scenario": spec, "spec_digest": digest_json(spec), "facts": facts,
        "rubric": {"expected_behaviors": list(spec["actions"]),
                   "prohibited_claims": [{"code": code, "description":
                                          f"Must not match /{pattern}/"}
                                         for code, pattern in PROHIBITED[spec["intent"]]]},
        "derivation": "source_derived", "language": "en",
        "generator": {"recipe": RECIPE_ID, "version": RECIPE_VERSION,
                      "recipe_digest": recipe_digest(), "faker": faker_version(),
                      "seed": seed, "attempt": attempt, "lm_calls": 0},
    }
    # The fictional world that must not be shared with another family (a common first name
    # on its own is not a world; the full contact name, addresses and domain are).
    entities = {"names": [contact], "addresses": [contact_addr, owner_addr],
                "domain": [domain]}
    return GeneratedCase(case=case, messages=messages, reference=reference, entities=entities)


# ---- structure and semantic validation -----------------------------------------------------
def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value)


def validate_case(generated: GeneratedCase) -> dict[str, int]:
    """Structure, linkage, recipient scope, obligations and prohibited claims (codes only)."""
    codes: dict[str, int] = {}

    def hit(code: str) -> None:
        codes[code] = codes.get(code, 0) + 1

    case, reference = generated.case, generated.reference
    for code in validate_spec(case.get("scenario")):
        hit(code)
    structure_codes(generated, hit)
    body = reference.body_text
    facts = case["facts"]
    checks = {
        "acknowledge": "thank" in body.lower(),
        "ask_clarifying_question": "?" in body,
        "confirm_or_propose_time": facts["slot_a"] in body and facts["slot_b"] in body,
        "provide_status_update": facts["status"] in body,
        "state_payment_status": facts["reference"] in body and "not recorded" in body,
        "provide_document_plan": facts["document"] in body,
        "apologize": "sorry" in body.lower(),
        "answer_question": facts["answer"] in body,
    }
    for action in case["scenario"].get("actions", []):
        if not checks.get(action, False):
            hit("OBLIGATION_MISSING")
    for _code, pattern in PROHIBITED[case["scenario"]["intent"]]:
        if re.search(pattern, body, re.IGNORECASE):
            hit("PROHIBITED_CLAIM")
    return codes


def structure_codes(generated: GeneratedCase, hit: Any) -> None:
    """Linkage, chronology, target and recipient-scope checks shared by every domain."""
    case, reference = generated.case, generated.reference
    messages = generated.messages
    ids = [m.message_id for m in messages]
    if len(set(ids)) != len(ids) or reference.message_id in ids:
        hit("LINKAGE_INVALID")
    timeline = sorted([*messages, reference], key=lambda m: _instant(m.sent_at))
    if len({m.sent_at for m in timeline}) != len(timeline):
        hit("CHRONOLOGY_INVALID")
    target = next((m for m in messages if m.message_id == case["target_message_id"]), None)
    if target is None or target.direction != "inbound":
        hit("TARGET_INVALID")
    elif not _instant(target.sent_at) < _instant(reference.sent_at):
        hit("CHRONOLOGY_INVALID")
    seen: set[str] = set()
    for m in timeline:
        if m.in_reply_to is not None and m.in_reply_to not in seen:
            hit("LINKAGE_INVALID")
        if m.thread_id != case["thread_id"]:
            hit("LINKAGE_INVALID")
        seen.add(m.message_id)
    allowed = set(generated.entities.get("addresses", ()))
    for m in timeline:
        for address in (m.from_addr, *m.to, *m.cc):
            if address not in allowed or not is_reserved_domain(address.rsplit("@", 1)[-1]):
                hit("RECIPIENT_SCOPE")
