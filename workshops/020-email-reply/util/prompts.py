"""Model profiles and shared prompt/completion preparation."""

import inspect
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

try:
    from jinja2 import TemplateError as _TemplateError
except ImportError:  # pragma: no cover
    _TemplateError = ValueError

INSTRUCTION = (
    "Draft a reply to the latest message using only the supplied conversation. "
    "Do not invent details. If essential information is missing, ask for it."
)

DEFAULT_MODEL_ID = "Qwen/Qwen3-4B-Instruct-2507"
DEFAULT_TARGET_MODULES: tuple[str, ...] = ("q_proj", "k_proj", "v_proj", "o_proj")
AUTO_TARGET_MODULE_CANDIDATES: tuple[tuple[str, ...], ...] = (
    ("q_proj", "k_proj", "v_proj", "o_proj"),
    ("qkv_proj", "o_proj"),
    ("query_key_value", "dense"),
    ("Wqkv", "out_proj"),
    ("c_attn", "c_proj"),
)
HOSTED_MODEL_PREFIXES = (
    "http://",
    "https://",
    "openai:",
    "anthropic:",
    "azure:",
    "bedrock:",
    "vertex:",
    "gemini:",
)
HF_REPO_ID_RE = re.compile(r"^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$")
REVISION_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


def format_model_ref(model_id: str, revision: str | None = None) -> str:
    if revision:
        short = revision[:12] if re.fullmatch(r"[0-9a-fA-F]{40}", revision) else revision
        return f"{model_id} @ {short}"
    return model_id


@dataclass(frozen=True)
class ModelProfile:
    model_id: str = DEFAULT_MODEL_ID
    revision: str | None = None
    target_modules: tuple[str, ...] | None = None
    end_token: str | None = None

    def __post_init__(self) -> None:
        mid = self.model_id.strip() if isinstance(self.model_id, str) else ""
        lowered = mid.lower()
        if (
            not mid
            or any(lowered.startswith(prefix) for prefix in HOSTED_MODEL_PREFIXES)
            or "://" in lowered
        ):
            raise ValueError(
                "Provide a Hugging Face model ID (org/name) or an existing local model directory."
            )
        if not HF_REPO_ID_RE.fullmatch(mid) and not Path(mid).is_dir():
            raise ValueError(
                "Provide a Hugging Face model ID (org/name) or an existing local model directory."
            )
        object.__setattr__(self, "model_id", mid)
        if self.revision is not None:
            if not isinstance(self.revision, str):
                raise ValueError("Model revision must be a string or None.")
            cleaned_rev = self.revision.strip()
            if not cleaned_rev:
                object.__setattr__(self, "revision", None)
            elif not REVISION_RE.fullmatch(cleaned_rev):
                raise ValueError("Model revision contains invalid characters.")
            else:
                object.__setattr__(self, "revision", cleaned_rev)
        if self.target_modules is not None:
            cleaned = tuple(module.strip() for module in self.target_modules if module.strip())
            if not cleaned or len(set(cleaned)) != len(self.target_modules):
                raise ValueError("Provide unique, nonempty LoRA target modules.")
            object.__setattr__(self, "target_modules", cleaned)
        if self.end_token is not None:
            if not isinstance(self.end_token, str):
                raise ValueError("End-of-turn token must be a string or None.")
            cleaned_end = self.end_token.strip()
            if not cleaned_end:
                raise ValueError("End-of-turn token must be nonempty (or omit for auto-detection).")
            if cleaned_end.lower() == "auto":
                object.__setattr__(self, "end_token", None)
            else:
                object.__setattr__(self, "end_token", cleaned_end)


def effective_target_modules(profile: ModelProfile) -> tuple[str, ...]:
    return profile.target_modules if profile.target_modules is not None else DEFAULT_TARGET_MODULES


@dataclass(frozen=True)
class Hardware:
    max_length: int = 2048
    completion_tokens: int = 384
    batch_size: int = 1
    accumulation: int = 8
    four_bit: bool = True
    bf16: bool = True

    def __post_init__(self) -> None:
        if not 0 < self.completion_tokens < self.max_length:
            raise ValueError("Reserve a completion budget smaller than the context limit.")
        if min(self.batch_size, self.accumulation) < 1:
            raise ValueError("Batch and accumulation sizes must be positive.")


class ChatTokenizer(Protocol):
    def apply_chat_template(
        self,
        messages: list[dict[str, str]],
        *,
        tokenize: bool,
        add_generation_prompt: bool,
    ) -> str: ...

    def encode(self, text: str, *, add_special_tokens: bool) -> list[int]: ...


@dataclass(frozen=True)
class Prompt:
    conversation: str
    ids: tuple[int, ...]
    truncated: bool


def apply_chat_template_compat(
    tokenizer: ChatTokenizer,
    messages: list[dict[str, str]],
    *,
    add_generation_prompt: bool,
) -> str:
    """Apply a chat template across model families, disabling thinking and folding system prompts if unsupported."""
    kwargs: dict[str, object] = {
        "tokenize": False,
        "add_generation_prompt": add_generation_prompt,
    }
    try:
        params = inspect.signature(tokenizer.apply_chat_template).parameters
        if "enable_thinking" in params or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
        ):
            kwargs["enable_thinking"] = False
    except (TypeError, ValueError):
        pass

    try:
        return tokenizer.apply_chat_template(messages, **kwargs)
    except (ValueError, RuntimeError, _TemplateError) as exc:
        if (
            messages
            and messages[0].get("role") == "system"
            and len(messages) >= 2
            and messages[1].get("role") == "user"
            and "system" in str(exc).lower()
        ):
            merged = [
                {
                    "role": "user",
                    "content": f"{messages[0]['content']}\n\n{messages[1]['content']}",
                },
                *messages[2:],
            ]
            return tokenizer.apply_chat_template(merged, **kwargs)
        raise


def render(
    tokenizer: ChatTokenizer,
    conversation: str,
    reply: str | None = None,
    *,
    instruction: str = INSTRUCTION,
) -> tuple[int, ...]:
    messages = [
        {"role": "system", "content": instruction},
        {"role": "user", "content": conversation},
    ]
    if reply is not None:
        messages.append({"role": "assistant", "content": reply})
    text = apply_chat_template_compat(
        tokenizer,
        messages,
        add_generation_prompt=reply is None,
    )
    return tuple(tokenizer.encode(text, add_special_tokens=False))


def prepare_prompt(tokenizer: ChatTokenizer, hardware: Hardware, conversation: str) -> Prompt:
    # Conversations place the newest message first; trim older quoted history from the tail.
    budget = hardware.max_length - hardware.completion_tokens
    ids = render(tokenizer, conversation)
    if len(ids) <= budget:
        return Prompt(conversation, ids, False)
    low, high = 0, len(conversation)
    prefix = ""
    ids = render(tokenizer, prefix)
    if len(ids) >= budget:
        raise ValueError("The token budget cannot fit the chat template and instruction.")
    while low <= high:
        middle = (low + high) // 2
        candidate = conversation[:middle].rstrip()
        attempt = render(tokenizer, candidate)
        if len(attempt) <= budget:
            prefix, ids = candidate, attempt
            low = middle + 1
        else:
            high = middle - 1
    if not prefix:
        raise ValueError("The token budget cannot fit any conversation text.")
    return Prompt(prefix, ids, True)


def detect_end_token_id(tokenizer: ChatTokenizer) -> int:
    """Auto-detect the single assistant end-of-turn token ID from the tokenizer's chat template."""
    prompt_ids = render(tokenizer, "Hello", reply=None)
    full_a = render(tokenizer, "Hello", reply="Alpha")
    full_b = render(tokenizer, "Hello", reply="Beta!")
    if full_a[: len(prompt_ids)] != prompt_ids or full_b[: len(prompt_ids)] != prompt_ids:
        raise ValueError("The model template does not preserve the generation prompt as a prefix.")
    suffix_a = full_a[len(prompt_ids) :]
    suffix_b = full_b[len(prompt_ids) :]

    common_rev: list[int] = []
    for tok_a, tok_b in zip(reversed(suffix_a), reversed(suffix_b)):
        if tok_a != tok_b:
            break
        common_rev.append(tok_a)
    common = list(reversed(common_rev))

    if common:
        special_ids = set(getattr(tokenizer, "all_special_ids", ()) or ())
        if special_ids:
            for token_id in common:
                if token_id in special_ids:
                    return token_id
        return common[0]

    eos = getattr(tokenizer, "eos_token_id", None)
    if isinstance(eos, int) and not isinstance(eos, bool):
        return eos
    raise ValueError(
        "Could not auto-detect an end-of-turn token from the tokenizer chat template; "
        "pass --end-token explicitly."
    )


def detect_end_token(tokenizer: ChatTokenizer) -> tuple[str | None, int]:
    """Return ``(token_str_or_None, token_id)`` for the chat template's end-of-turn marker."""
    token_id = detect_end_token_id(tokenizer)
    candidates: list[str] = []
    convert = getattr(tokenizer, "convert_ids_to_tokens", None)
    if callable(convert):
        converted = convert(token_id)
        if isinstance(converted, str) and converted:
            candidates.append(converted)
    decode = getattr(tokenizer, "decode", None)
    if callable(decode):
        decoded = decode([token_id], skip_special_tokens=False)
        if isinstance(decoded, str) and decoded and decoded not in candidates:
            candidates.append(decoded)
    for token_str in candidates:
        if tokenizer.encode(token_str, add_special_tokens=False) == [token_id]:
            return token_str, token_id
    return None, token_id


def end_id(tokenizer: ChatTokenizer, model: ModelProfile) -> int:
    if model.end_token is None:
        return detect_end_token_id(tokenizer)
    ids = tokenizer.encode(model.end_token, add_special_tokens=False)
    if len(ids) != 1:
        raise ValueError("The configured end-of-turn marker must be a single token.")
    return ids[0]


def supervised_example(
    tokenizer: ChatTokenizer,
    model: ModelProfile,
    hardware: Hardware,
    prompt: Prompt,
    reply: str,
) -> dict[str, list[int]] | None:
    full = render(tokenizer, prompt.conversation, reply)
    if full[: len(prompt.ids)] != prompt.ids:
        raise ValueError("The model template does not preserve the generation prompt as a prefix.")
    suffix = full[len(prompt.ids) :]
    token = end_id(tokenizer, model)
    if suffix.count(token) != 1 or suffix[0] == token:
        raise ValueError("Expected one nonempty assistant turn with an end-of-turn token.")
    completion = suffix[: suffix.index(token) + 1]
    if len(completion) > hardware.completion_tokens:
        return None
    return {
        "input_ids": list(prompt.ids + completion),
        "labels": [-100] * len(prompt.ids) + list(completion),
    }
