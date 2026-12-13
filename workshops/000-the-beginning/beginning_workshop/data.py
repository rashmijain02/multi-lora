"""Load the fictional sample inbox and contact book that ship with the workshop."""

from __future__ import annotations

import json
from functools import lru_cache

from pydantic import BaseModel

from .config import DATA_DIR

CATEGORIES = ("operations", "finance", "travel", "other")


class Email(BaseModel):
    """One email in the sample inbox."""

    id: str
    sender: str
    to: str
    subject: str
    body: str
    received_at: str
    thread_id: str | None = None


class Contact(BaseModel):
    """One person in the sample contact book."""

    name: str
    email: str
    role: str
    team: str
    phone: str


@lru_cache(maxsize=1)
def _emails() -> tuple[Email, ...]:
    raw = json.loads((DATA_DIR / "emails.json").read_text(encoding="utf-8"))
    return tuple(Email.model_validate(item) for item in raw)


@lru_cache(maxsize=1)
def _contacts() -> tuple[Contact, ...]:
    raw = json.loads((DATA_DIR / "contacts.json").read_text(encoding="utf-8"))
    return tuple(Contact.model_validate(item) for item in raw)


def load_emails() -> list[Email]:
    """Return every sample email (a fresh list each time, safe to modify)."""
    return [email.model_copy() for email in _emails()]


def load_contacts() -> list[Contact]:
    """Return every sample contact."""
    return [contact.model_copy() for contact in _contacts()]


def get_email_by_id(email_id: str) -> Email | None:
    """Find one email by its id, such as 'e-001'. Returns None when it does not exist."""
    wanted = email_id.strip().lower()
    return next((email.model_copy() for email in _emails() if email.id == wanted), None)


def email_to_text(email: Email) -> str:
    """Format an email as plain text, ready to paste into a prompt."""
    lines = [
        f"ID: {email.id}",
        f"From: {email.sender}",
        f"To: {email.to}",
        f"Date: {email.received_at}",
        f"Subject: {email.subject}",
    ]
    if email.thread_id:
        lines.append(f"Thread: {email.thread_id}")
    return "\n".join(lines) + "\n\n" + email.body
