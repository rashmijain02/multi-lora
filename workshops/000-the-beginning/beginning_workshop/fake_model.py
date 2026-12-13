"""A deterministic, offline stand-in for a real chat model.

It never calls the network. It reads the conversation, looks for keywords, and returns
answers that fit the email-assistant theme. That is enough to run every notebook,
including tool calling, structured output, and LangGraph agent loops.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool

# Words that point to each triage category. The category names themselves are left out on
# purpose: prompts often list "operations / finance / travel / other" as instructions.
CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "finance": (
        "invoice",
        "payment",
        "budget",
        "expense",
        "reimburse",
        "receipt",
        "payroll",
        "billing",
        "refund",
        "remittance",
        "$",
    ),
    "travel": (
        "flight",
        "hotel",
        "itinerary",
        "booking",
        "booked",
        "airport",
        "train",
        "trip",
        "boarding",
        "check-in",
        "seat",
    ),
    "operations": (
        "outage",
        "server",
        "deploy",
        "incident",
        "database",
        "rollback",
        "on-call",
        "maintenance",
        "release",
        "downtime",
        "502",
        "latency",
    ),
}
HIGH_URGENCY = ("urgent", "asap", "immediately", "right away", "outage", " down ", "critical")
MEDIUM_URGENCY = (
    "today",
    "tomorrow",
    "this week",
    "by monday",
    "by tuesday",
    "by wednesday",
    "by thursday",
    "by friday",
    "overdue",
    "deadline",
    "before",
    "within 24 hours",
    "cutoff",
)
REPLY_HINTS = (
    "?",
    "please",
    "could you",
    "can you",
    "let me know",
    "confirm",
    "are you in",
    "would you",
)
NO_REPLY_HINTS = ("no action is required", "no action needed", "no further action")

# Built-in hints for the workshop tools; other tools are matched by their name words.
TOOL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "search_inbox": ("search", "find", "look for", "any emails", "emails about", "inbox"),
    "get_email": ("open email", "read email", "show email", "full text", "e-0"),
    "lookup_contact": ("contact", "who is", "phone", "email address"),
    "check_calendar": (
        "calendar",
        "schedule",
        "meeting",
        "free on",
        "busy",
        "available",
        "agenda",
    ),
}
_GENERIC_TOOL_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "the",
        "of",
        "to",
        "for",
        "get",
        "set",
        "my",
        "email",
        "emails",
        "tool",
        "tools",
        "run",
        "use",
        "with",
        "from",
    ]
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_FILLER = frozenset(
    [
        "a",
        "about",
        "an",
        "and",
        "any",
        "are",
        "at",
        "can",
        "could",
        "do",
        "email",
        "emails",
        "find",
        "for",
        "from",
        "get",
        "have",
        "i",
        "in",
        "inbox",
        "is",
        "it",
        "look",
        "me",
        "my",
        "of",
        "on",
        "please",
        "search",
        "show",
        "tell",
        "the",
        "there",
        "to",
        "what",
        "which",
        "with",
        "you",
    ]
)
_NAME_SKIP = frozenset(
    [
        "Who",
        "What",
        "Can",
        "Could",
        "Please",
        "Find",
        "Look",
        "Is",
        "The",
        "I",
        "Tell",
        "Show",
        "Search",
        "Give",
        "Get",
        "When",
        "Where",
    ]
)


def _text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict) and part.get("type") == "text":
            parts.append(str(part.get("text", "")))
    return " ".join(parts)


def _email_body(text: str) -> str:
    """Prefer the email part of a prompt (from a 'From:'/'Subject:' line) over instructions."""
    match = re.search(r"^(from|subject):", text, flags=re.IGNORECASE | re.MULTILINE)
    return text[match.start() :] if match else text


def classify(text: str) -> str:
    """Pick operations / finance / travel / other by counting keyword hits."""
    lowered = _email_body(text).lower()
    scores = {
        category: sum(lowered.count(word) for word in words)
        for category, words in CATEGORY_KEYWORDS.items()
    }
    best = max(scores, key=lambda category: scores[category])
    return best if scores[best] > 0 else "other"


def urgency(text: str) -> str:
    """Return 'high', 'medium', or 'low' from simple keyword hints."""
    lowered = f" {_email_body(text).lower()} "
    if any(word in lowered for word in HIGH_URGENCY):
        return "high"
    if any(word in lowered for word in MEDIUM_URGENCY):
        return "medium"
    return "low"


def needs_reply(text: str) -> bool:
    """True when the email seems to ask the reader for something."""
    lowered = _email_body(text).lower()
    if any(hint in lowered for hint in NO_REPLY_HINTS):
        return False
    return any(hint in lowered for hint in REPLY_HINTS)


def _subject(text: str) -> str | None:
    match = re.search(r"subject:\s*(.+)", text, flags=re.IGNORECASE)
    return match.group(1).strip() if match else None


def _sender_name(text: str) -> str:
    match = re.search(r"from:\s*([a-z]+)[._]([a-z]+)@", text, flags=re.IGNORECASE)
    if match:
        return match.group(1).title()
    match = re.search(r"from:\s*([A-Z][a-z]+)", text)
    return match.group(1) if match else "there"


def _first_sentence(text: str, limit: int = 160) -> str:
    body = _email_body(text)
    after_headers = body.split("\n\n", 1)[1] if "\n\n" in body else body
    lines = [
        line.strip()
        for line in after_headers.splitlines()
        if line.strip() and not re.match(r"^(hi|hey|hello|dear)\b", line.strip(), re.IGNORECASE)
    ]
    candidate = " ".join(lines)
    match = re.search(r"(.+?[.!?])(\s|$)", candidate)
    sentence = (match.group(1) if match else candidate).strip()
    if len(sentence) > limit:
        sentence = sentence[: limit - 3].rstrip() + "..."
    return sentence or _subject(text) or "a short message"


def summarize(text: str) -> str:
    """One-sentence heuristic summary of an email or message."""
    subject = _subject(text)
    sentence = _first_sentence(text)
    return f"{subject}: {sentence}" if subject and subject != sentence else sentence


def draft_reply(text: str) -> str:
    """A polite reply draft. Drafts are never sent; a human approves them first."""
    name = _sender_name(text)
    subject = _subject(text) or "your message"
    action = {
        "finance": "I am checking this with our finance team and will confirm the details soon.",
        "travel": "The travel details look good to me; I will let you know if anything changes.",
        "operations": "I am on it and will follow up with an update shortly.",
        "other": "I will get back to you soon.",
    }[classify(text)]
    return f'Hi {name},\n\nThanks for your email about "{subject}". {action}\n\nBest regards,\nAlex'


def _keywords(text: str, limit: int = 4) -> str:
    words = [w for w in re.findall(r"[A-Za-z0-9$-]+", text.lower()) if w not in _FILLER]
    return " ".join(words[:limit]) or text.strip()[:40]


class FakeEmailChatModel(BaseChatModel):
    """Offline chat model with keyword rules. Same interface as a real LangChain chat model."""

    model_name: str = "fake-email-model"

    @property
    def _llm_type(self) -> str:
        return "fake-email-chat-model"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model_name": self.model_name}

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Any],
        *,
        tool_choice: str | dict | bool | None = None,
        **kwargs: Any,
    ) -> Runnable:
        formatted = [convert_to_openai_tool(t) for t in tools]
        return self.bind(tools=formatted, tool_choice=tool_choice, **kwargs)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        message = self._respond(messages, kwargs.get("tools") or [], kwargs.get("tool_choice"))
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        message = self._respond(messages, kwargs.get("tools") or [], kwargs.get("tool_choice"))
        if message.tool_calls:
            chunk = AIMessageChunk(
                content="",
                id=message.id,
                tool_call_chunks=[
                    {
                        "name": call["name"],
                        "args": json.dumps(call["args"]),
                        "id": call["id"],
                        "index": index,
                    }
                    for index, call in enumerate(message.tool_calls)
                ],
            )
            yield ChatGenerationChunk(message=chunk)
            return
        for piece in re.findall(r"\S+\s*|\s+", str(message.content)) or [""]:
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=piece, id=message.id))
            if run_manager:
                run_manager.on_llm_new_token(piece, chunk=chunk)
            yield chunk

    def _respond(
        self, messages: list[BaseMessage], tools: list[dict], tool_choice: Any
    ) -> AIMessage:
        last = messages[-1] if messages else HumanMessage(content="")
        conversation = "\n".join(_text(m) for m in messages)
        message_id = "fake-" + hashlib.sha1(conversation.encode("utf-8")).hexdigest()[:12]
        forced = _forced_tool(tools, tool_choice)
        if forced is not None:
            prompt = "\n".join(_text(m) for m in messages if not isinstance(m, SystemMessage))
            args = _fill_schema(forced["function"].get("parameters", {}), prompt)
            call = _tool_call(forced["function"]["name"], args, message_id, 0)
            return AIMessage(content="", id=message_id, tool_calls=[call])
        if isinstance(last, ToolMessage):
            return AIMessage(content=_answer_from_tools(messages), id=message_id)
        if tools and isinstance(last, HumanMessage):
            calls = _pick_tools(_text(last), tools, message_id)
            if calls:
                return AIMessage(content="", id=message_id, tool_calls=calls)
        return AIMessage(content=_reply(messages), id=message_id)


def _forced_tool(tools: list[dict], tool_choice: Any) -> dict | None:
    if not tools or tool_choice in (None, False, "auto", "none"):
        return None
    if isinstance(tool_choice, dict):
        tool_choice = tool_choice.get("function", {}).get("name") or tool_choice.get("name")
    if isinstance(tool_choice, str):
        for spec in tools:
            if spec["function"]["name"] == tool_choice:
                return spec
    return tools[0]


def _pick_tools(text: str, tools: list[dict], message_id: str) -> list[dict]:
    lowered = text.lower()
    calls = []
    for spec in tools:
        function = spec["function"]
        name = function["name"]
        hints = TOOL_KEYWORDS.get(name)
        if hints is None:
            words = re.split(r"[_\W]+", name.lower())
            hints = tuple(w for w in words if w and w not in _GENERIC_TOOL_WORDS)
        if any(hint in lowered for hint in hints):
            args = _tool_args(function.get("parameters", {}), text)
            calls.append(_tool_call(name, args, message_id, len(calls)))
    names = {call["name"] for call in calls}
    if "get_email" in names and re.search(r"\be-\d{3}\b", lowered):
        # An explicit id means "open this one", not "search for it".
        calls = [call for call in calls if call["name"] != "search_inbox"]
    return calls


def _answer_from_tools(messages: list[BaseMessage]) -> str:
    results = []
    for message in reversed(messages):
        if not isinstance(message, ToolMessage):
            break
        results.append(_text(message).strip())
    joined = "\n".join(r for r in reversed(results) if r)
    if len(joined) > 600:
        joined = joined[:597].rstrip() + "..."
    return f"Here is what I found:\n{joined}" if joined else "The tool returned nothing."


def _instruction(text: str) -> str:
    """The part of a prompt before any pasted email, so the email itself is not obeyed."""
    match = re.search(r"^(id|from|subject|to|date):", text, flags=re.IGNORECASE | re.MULTILINE)
    return text[: match.start()] if match else text


def _intent(instruction: str) -> str | None:
    lowered = instruction.lower()
    if any(word in lowered for word in ("draft", "reply", "respond", "write back")):
        return "draft"
    if "summar" in lowered or "tl;dr" in lowered:
        return "summary"
    if any(word in lowered for word in ("classify", "categor", "triage")):
        return "classify"
    return None


def _reply(messages: list[BaseMessage]) -> str:
    humans = [m for m in messages if isinstance(m, HumanMessage)]
    last_text = _text(humans[-1]) if humans else ""
    lowered = last_text.lower()
    system = " ".join(_text(m) for m in messages if isinstance(m, SystemMessage))

    if re.search(r"\b(what('s| is) my name|who am i)\b", lowered):
        name = _remembered_name(humans[:-1])
        if name:
            return f"Your name is {name}. You told me earlier in this conversation."
        return "I don't know your name yet. You haven't told me in this conversation."
    name_match = re.search(r"\b(?i:my name is) ([A-Z][a-z]+)", last_text)
    if name_match:
        return (
            f"Nice to meet you, {name_match.group(1)}! "
            "I'm your email assistant. How can I help with your inbox?"
        )
    intent = _intent(_instruction(last_text)) or _intent(system)
    if intent == "draft":
        return draft_reply(last_text)
    if intent == "summary":
        return f"Summary: {summarize(last_text)}"
    if intent == "classify":
        return classify(last_text)
    context = _retrieved_context(messages)
    if context:
        snippet = context if len(context) <= 300 else context[:297].rstrip() + "..."
        return f"Based on the retrieved emails: {snippet}"
    if "say hello" in lowered or re.match(
        r"^\s*(hi|hello|hey|good (morning|afternoon|evening))\b", lowered
    ):
        return "Hello! I'm your email assistant. I can summarize, triage, and draft replies."
    if len(humans) > 1 and re.search(r"\b(earlier|before|previous|first)\b", lowered):
        return f'Earlier you said: "{_text(humans[0]).strip()[:120]}"'
    topic = last_text.strip().splitlines()[0][:80] if last_text.strip() else "that"
    return (
        f'(fake model) I read your message about "{topic}". '
        "Switch to live mode for a real model's answer."
    )


def _retrieved_context(messages: list[BaseMessage]) -> str:
    for message in reversed(messages):
        match = re.search(r"context:\s*(.+)", _text(message), flags=re.IGNORECASE | re.DOTALL)
        if match:
            context = re.split(r"\n\s*question:", match.group(1), flags=re.IGNORECASE)[0]
            return " ".join(context.split())
    return ""


def _remembered_name(messages: list[BaseMessage]) -> str | None:
    for message in reversed(messages):
        match = re.search(r"\b(?i:my name is|i am|i'm) ([A-Z][a-z]+)", _text(message))
        if match:
            return match.group(1)
    return None


def _tool_call(name: str, args: dict, message_id: str, index: int) -> dict:
    return {"name": name, "args": args, "id": f"call_{message_id[5:]}_{index}", "type": "tool_call"}


def _tool_args(parameters: dict, text: str) -> dict:
    properties = parameters.get("properties", {})
    required = set(parameters.get("required", properties))
    return {
        field: _argument_value(field, schema, text)
        for field, schema in properties.items()
        if field in required or "default" not in schema
    }


def _argument_value(field: str, schema: dict, text: str) -> Any:
    lowered = text.lower()
    kind = schema.get("type", "string")
    if field in ("email_id", "id", "message_id"):
        match = re.search(r"\be-\d{3}\b", lowered)
        return match.group(0) if match else "e-001"
    if field in ("day", "date", "when"):
        for word in (*_WEEKDAYS, "today", "tomorrow"):
            if word in lowered:
                return word
        match = re.search(r"\d{4}-\d{2}-\d{2}", text)
        return match.group(0) if match else "today"
    if field in ("name", "person", "contact"):
        after = re.search(r"\b(?i:who is|contact(?: for| details for)?|about) ([A-Z][a-z]+)", text)
        if after:
            return after.group(1)
        names = [
            c
            for c in re.findall(r"\b([A-Z][a-z]+)\b", text)
            if c not in _NAME_SKIP and c.lower() not in _WEEKDAYS
        ]
        return names[0] if names else _keywords(text, 1)
    if field in ("query", "topic", "keywords", "search", "text", "q"):
        match = re.search(r"\b(?:about|regarding|for)\s+(.+?)[?.!]*$", text.strip(), re.IGNORECASE)
        return _keywords(match.group(1) if match else text)
    if kind == "integer":
        match = re.search(r"\b\d+\b", text)
        return int(match.group(0)) if match else 1
    if kind == "number":
        return 1.0
    if kind == "boolean":
        return False
    return _keywords(text)


# ----- structured output: fill any JSON schema from the prompt ---------------------------
def _fill_schema(schema: dict, text: str, defs: dict | None = None, field: str = "") -> Any:
    if defs is None:
        defs = schema.get("$defs", schema.get("definitions", {}))
    if "$ref" in schema:
        schema = defs.get(schema["$ref"].split("/")[-1], {})
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = [s for s in schema[key] if s.get("type") != "null"] or schema[key]
            return _fill_schema(options[0], text, defs, field)
    if "allOf" in schema and len(schema["allOf"]) == 1:
        return _fill_schema(schema["allOf"][0], text, defs, field)
    if "enum" in schema:
        return _pick_enum(schema["enum"], text)
    if "const" in schema:
        return schema["const"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        return {
            name: _fill_schema(sub, text, defs, name)
            for name, sub in schema.get("properties", {}).items()
        }
    if kind == "array":
        item = _fill_schema(schema.get("items", {"type": "string"}), text, defs, field)
        return [item] * max(1, int(schema.get("minItems", 1)))
    name = field.lower()
    if kind == "boolean":
        if any(word in name for word in ("reply", "respon", "action", "follow")):
            return needs_reply(text)
        if "urgent" in name:
            return urgency(text) == "high"
        return False
    if kind == "integer":
        if "urgen" in name or "priority" in name:
            return int(_clamp({"high": 5, "medium": 3, "low": 1}[urgency(text)], schema))
        return int(_clamp(1, schema))
    if kind == "number":
        value = 0.8 if "confiden" in name or "score" in name else 1.0
        return float(_clamp(value, schema))
    return _string_for(name, text)


def _clamp(value: float, schema: dict) -> float:
    low = schema.get("minimum", schema.get("exclusiveMinimum"))
    high = schema.get("maximum", schema.get("exclusiveMaximum"))
    if low is not None and value < low:
        value = low
    if high is not None and value > high:
        value = high
    return value


def _pick_enum(options: list, text: str) -> Any:
    lowered = [str(option).lower() for option in options]
    for guess in (classify(text), urgency(text)):
        if guess in lowered:
            return options[lowered.index(guess)]
    return options[0]


def _string_for(name: str, text: str) -> str:
    if "categor" in name or name in ("label", "topic", "kind", "type"):
        return classify(text)
    if "urgen" in name or "priority" in name:
        return urgency(text)
    if "subject" in name or "title" in name:
        return f"Re: {_subject(text) or 'your email'}"
    if any(word in name for word in ("draft", "reply", "body", "response", "message")):
        return draft_reply(text)
    if "sender" in name or name in ("from", "from_address", "email", "email_address"):
        match = re.search(r"[\w.+-]+@[\w.-]+", _email_body(text))
        return match.group(0) if match else "unknown@mailbox.personadesk.test"
    if "name" in name:
        return _sender_name(text)
    if "sentiment" in name or "tone" in name:
        return "neutral"
    if any(word in name for word in ("action", "task", "todo", "next_step")):
        return f"Follow up on: {_subject(text) or _first_sentence(text, 80)}"
    if "reason" in name or "explanation" in name or "justification" in name:
        return f"Keywords point to {classify(text)} with {urgency(text)} urgency."
    return summarize(text)
