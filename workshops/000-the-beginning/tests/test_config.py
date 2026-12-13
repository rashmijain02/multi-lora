from __future__ import annotations

import pytest
from langchain_openai import ChatOpenAI

from beginning_workshop import FakeEmailChatModel, describe_model, get_chat_model, load_settings

SECRET = "sk-test-do-not-print-0123456789"


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for name in ("BEGINNING_LLM_MODE", "BEGINNING_MODEL", "OPENAI_BASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path / ".env"


def test_defaults_to_fake_mode(clean_env):
    settings = load_settings(clean_env)
    assert settings.mode == "fake"
    assert not settings.is_live
    assert isinstance(get_chat_model(env_file=clean_env), FakeEmailChatModel)
    assert "fake" in describe_model(clean_env)


def test_env_file_is_read_and_process_env_wins(clean_env, monkeypatch):
    clean_env.write_text(
        "BEGINNING_LLM_MODE=live\nBEGINNING_MODEL=file-model\n"
        f"OPENAI_BASE_URL=http://127.0.0.1:4000/v1\nOPENAI_API_KEY={SECRET}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("BEGINNING_MODEL", "shell-model")
    settings = load_settings(clean_env)
    assert settings.mode == "live"
    assert settings.model == "shell-model"
    assert settings.base_url == "http://127.0.0.1:4000/v1"
    assert settings.has_api_key


def test_secret_never_appears_in_settings_or_description(clean_env, monkeypatch):
    monkeypatch.setenv("BEGINNING_LLM_MODE", "live")
    monkeypatch.setenv("BEGINNING_MODEL", "demo-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:4000/v1")
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    settings = load_settings(clean_env)
    assert SECRET not in repr(settings)
    assert SECRET not in str(settings)
    description = describe_model(clean_env)
    assert description == "live: demo-model at http://127.0.0.1:4000/v1"
    model = get_chat_model(temperature=0.2, env_file=clean_env)
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "demo-model"
    assert model.temperature == 0.2
    assert SECRET not in repr(model)


def test_live_mode_without_model_or_url_explains_what_is_missing(clean_env, monkeypatch):
    monkeypatch.setenv("BEGINNING_LLM_MODE", "live")
    with pytest.raises(ValueError, match="BEGINNING_MODEL and OPENAI_BASE_URL"):
        get_chat_model(env_file=clean_env)


def test_unknown_mode_is_rejected(clean_env, monkeypatch):
    monkeypatch.setenv("BEGINNING_LLM_MODE", "turbo")
    with pytest.raises(ValueError, match="'fake' or 'live'"):
        load_settings(clean_env)
