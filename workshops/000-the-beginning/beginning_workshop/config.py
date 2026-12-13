"""Settings for Workshop 0: choose the offline fake model or a live OpenAI-compatible model."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

WORKSHOP_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = WORKSHOP_ROOT / "data"
ENV_FILE = WORKSHOP_ROOT / ".env"

FAKE_MODE = "fake"
LIVE_MODE = "live"
_VALID_MODES = (FAKE_MODE, LIVE_MODE)


def _read_env(env_file: Path | None = None) -> dict[str, str]:
    """Merge the optional workshop `.env` file with the process environment (process wins)."""
    path = ENV_FILE if env_file is None else env_file
    values: dict[str, str] = {}
    if path.is_file():
        values.update({k: v for k, v in dotenv_values(path).items() if v is not None})
    values.update(os.environ)
    return values


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


@dataclass(frozen=True)
class Settings:
    """Which model the notebooks use. The API key itself is never stored here."""

    mode: str = FAKE_MODE
    model: str | None = None
    base_url: str | None = None
    has_api_key: bool = False

    @property
    def is_live(self) -> bool:
        return self.mode == LIVE_MODE


def load_settings(env_file: Path | None = None) -> Settings:
    """Read BEGINNING_LLM_MODE, BEGINNING_MODEL, OPENAI_BASE_URL and OPENAI_API_KEY."""
    env = _read_env(env_file)
    mode = (_clean(env.get("BEGINNING_LLM_MODE")) or FAKE_MODE).lower()
    if mode not in _VALID_MODES:
        raise ValueError(
            f"BEGINNING_LLM_MODE must be 'fake' or 'live', not {mode!r}. "
            "Check workshops/000-the-beginning/.env or your shell environment."
        )
    return Settings(
        mode=mode,
        model=_clean(env.get("BEGINNING_MODEL")),
        base_url=_clean(env.get("OPENAI_BASE_URL")),
        has_api_key=_clean(env.get("OPENAI_API_KEY")) is not None,
    )


def _api_key(env_file: Path | None = None) -> str | None:
    """Return the live API key for the model client only. Never print this value."""
    return _clean(_read_env(env_file).get("OPENAI_API_KEY"))
