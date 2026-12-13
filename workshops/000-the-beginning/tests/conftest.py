from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def fake_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test uses the offline fake model, whatever the developer's shell or .env says."""
    monkeypatch.setenv("BEGINNING_LLM_MODE", "fake")
