"""Check the Workshop 0 environment: versions, model mode, and one small model call.

Run from workshops/000-the-beginning:  uv run python scripts/check_local.py
"""

from __future__ import annotations

import sys
from importlib.metadata import version

PACKAGES = (
    "langchain",
    "langchain-core",
    "langchain-openai",
    "langchain-text-splitters",
    "langgraph",
    "pydantic",
    "python-dotenv",
)


def main() -> int:
    if not (3, 11) <= sys.version_info[:2] < (3, 14):
        print(f"FAIL: Python 3.11-3.13 is required, found {sys.version.split()[0]}.")
        return 1
    print(f"python: {sys.version.split()[0]}")
    for package in PACKAGES:
        print(f"{package}: {version(package)}")

    from beginning_workshop import describe_model, get_chat_model, load_emails, load_settings

    settings = load_settings()
    print(f"mode: {settings.mode}")
    print(f"model: {describe_model()}")
    if settings.is_live:
        print(f"api key set: {'yes' if settings.has_api_key else 'no'}")
    print(f"sample emails: {len(load_emails())}")
    try:
        reply = get_chat_model().invoke(
            "Say hello to a new workshop learner in one short sentence."
        )
    except Exception as error:  # noqa: BLE001 - show any connection problem in plain words
        print(f"FAIL: the model call did not work: {type(error).__name__}: {error}")
        return 1
    print(f"model says: {str(reply.content).strip()[:200]}")
    print("PASS: the workshop environment is ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
