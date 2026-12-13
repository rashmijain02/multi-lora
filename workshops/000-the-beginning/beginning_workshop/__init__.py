"""Helpers for Workshop 0: The Beginning (a chat-based email assistant)."""

from .config import DATA_DIR, WORKSHOP_ROOT, Settings, load_settings
from .data import (
    CATEGORIES,
    Contact,
    Email,
    email_to_text,
    get_email_by_id,
    load_contacts,
    load_emails,
)
from .embeddings import HashingEmbeddings, get_embeddings
from .fake_model import FakeEmailChatModel
from .llm import describe_model, get_chat_model
from .tools import (
    EMAIL_TOOLS,
    WORKSHOP_TODAY,
    check_calendar,
    check_calendar_tool,
    get_email,
    get_email_tool,
    get_email_tools,
    lookup_contact,
    lookup_contact_tool,
    search_inbox,
    search_inbox_tool,
)

__all__ = [
    "CATEGORIES",
    "DATA_DIR",
    "EMAIL_TOOLS",
    "WORKSHOP_ROOT",
    "WORKSHOP_TODAY",
    "Contact",
    "Email",
    "FakeEmailChatModel",
    "HashingEmbeddings",
    "Settings",
    "check_calendar",
    "check_calendar_tool",
    "describe_model",
    "email_to_text",
    "get_chat_model",
    "get_email",
    "get_email_by_id",
    "get_email_tool",
    "get_email_tools",
    "get_embeddings",
    "load_contacts",
    "load_emails",
    "load_settings",
    "lookup_contact",
    "lookup_contact_tool",
    "search_inbox",
    "search_inbox_tool",
]
