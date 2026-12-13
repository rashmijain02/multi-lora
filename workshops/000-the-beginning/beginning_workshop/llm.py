"""One function that every notebook calls to get a chat model."""

from __future__ import annotations

from pathlib import Path

from langchain_core.language_models import BaseChatModel

from .config import _api_key, load_settings
from .fake_model import FakeEmailChatModel


def get_chat_model(temperature: float = 0.0, env_file: Path | None = None) -> BaseChatModel:
    """Return the fake offline model, or a live OpenAI-compatible model when mode is `live`."""
    settings = load_settings(env_file)
    if not settings.is_live:
        return FakeEmailChatModel()
    missing = [
        name
        for name, value in (
            ("BEGINNING_MODEL", settings.model),
            ("OPENAI_BASE_URL", settings.base_url),
        )
        if not value
    ]
    if missing:
        raise ValueError(
            "Live mode needs " + " and ".join(missing) + ". Set them in "
            "workshops/000-the-beginning/.env (copy .env.example) or set BEGINNING_LLM_MODE=fake."
        )
    from langchain_openai import ChatOpenAI

    # Local servers such as Ollama accept any key, so a placeholder keeps the client happy.
    return ChatOpenAI(
        model=settings.model,
        base_url=settings.base_url,
        api_key=_api_key(env_file) or "not-needed",
        temperature=temperature,
    )


def describe_model(env_file: Path | None = None) -> str:
    """A one-line, secret-free description of the model the notebooks will use."""
    settings = load_settings(env_file)
    if not settings.is_live:
        return "fake offline model (BEGINNING_LLM_MODE=fake): deterministic, no network"
    return f"live: {settings.model or '<BEGINNING_MODEL not set>'} at " + (
        settings.base_url or "<OPENAI_BASE_URL not set>"
    )
