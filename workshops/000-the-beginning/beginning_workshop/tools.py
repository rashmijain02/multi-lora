"""Read-only helper tools for the email assistant. Nothing here sends or changes email.

Each tool exists twice:
- a plain Python function (for example `search_inbox`) you can call directly, and
- a LangChain tool (for example `search_inbox_tool`) that a model can ask to call.
"""

from __future__ import annotations

from datetime import date, timedelta

from langchain_core.tools import tool

from .data import email_to_text, get_email_by_id, load_contacts, load_emails
from .embeddings import tokenize

# In the workshop story, "today" is Monday 9 March 2026 (the sample emails arrived the week before).
WORKSHOP_TODAY = date(2026, 3, 9)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_CALENDAR = {
    "monday": ["09:30-10:00 Platform stand-up", "14:00-15:00 Q2 budget review (Priya Nair)"],
    "tuesday": ["07:10 Flight SEA to AUS (seat 14C)", "Afternoon: Austin offsite, day 1"],
    "wednesday": ["All day: Austin offsite, day 2", "12:00 Release 3.8 change approval deadline"],
    "thursday": ["10:00-11:00 Checkout incident review (Omar Haddad)", "22:00 Release 3.8 deploy"],
    "friday": ["12:30-13:30 Team lunch (Jordan Lee)", "17:45 Flight AUS to SEA"],
    "saturday": [],
    "sunday": [],
}


def search_inbox(query: str, limit: int = 3) -> str:
    """Find emails whose sender, subject, or body share words with the query."""
    wanted = set(tokenize(query))
    scored = []
    for email in load_emails():
        words = set(tokenize(f"{email.sender} {email.subject} {email.body}"))
        score = len(wanted & words)
        if score:
            scored.append((-score, email.received_at, email))
    if not scored:
        return f"No emails matched {query!r}."
    scored.sort(key=lambda item: (item[0], item[1]))
    lines = [
        f"{email.id} | {email.received_at[:10]} | {email.sender} | {email.subject}"
        for _, _, email in scored[: max(1, limit)]
    ]
    return "\n".join(lines)


def get_email(email_id: str) -> str:
    """Return the full text of one email, looked up by id (for example 'e-001')."""
    email = get_email_by_id(email_id)
    if email is None:
        return f"No email with id {email_id!r}. Ids look like 'e-001'."
    return email_to_text(email)


def lookup_contact(name: str) -> str:
    """Look up a person in the contact book by (part of) their name or email address."""
    wanted = name.strip().lower()
    if not wanted:
        return "Please give a name to look up."
    matches = [c for c in load_contacts() if wanted in c.name.lower() or wanted in c.email.lower()]
    if not matches:
        return f"No contact matched {name!r}."
    return "\n".join(f"{c.name} | {c.email} | {c.role} | {c.team} | {c.phone}" for c in matches)


def _resolve_day(day: str) -> tuple[str, date | None] | None:
    text = day.strip().lower()
    if text in ("today", ""):
        return _WEEKDAYS[WORKSHOP_TODAY.weekday()], WORKSHOP_TODAY
    if text == "tomorrow":
        moved = WORKSHOP_TODAY + timedelta(days=1)
        return _WEEKDAYS[moved.weekday()], moved
    for index, weekday in enumerate(_WEEKDAYS):
        if text in (weekday, weekday[:3]):
            return weekday, WORKSHOP_TODAY + timedelta(days=index - WORKSHOP_TODAY.weekday())
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None
    return _WEEKDAYS[parsed.weekday()], parsed


def check_calendar(day: str) -> str:
    """List the fictional meetings on a day: a weekday name, 'today', 'tomorrow', or YYYY-MM-DD."""
    resolved = _resolve_day(day)
    if resolved is None:
        return f"I could not understand the day {day!r}. Try 'monday' or '2026-03-10'."
    weekday, when = resolved
    label = f"{weekday.title()} {when.isoformat()}" if when else weekday.title()
    events = _CALENDAR[weekday]
    if not events:
        return f"{label}: no meetings. You are free all day."
    return f"{label}:\n" + "\n".join(f"- {event}" for event in events)


search_inbox_tool = tool("search_inbox")(search_inbox)
get_email_tool = tool("get_email")(get_email)
lookup_contact_tool = tool("lookup_contact")(lookup_contact)
check_calendar_tool = tool("check_calendar")(check_calendar)

EMAIL_TOOLS = [search_inbox_tool, get_email_tool, lookup_contact_tool, check_calendar_tool]


def get_email_tools() -> list:
    """Return the four read-only LangChain tools in a new list."""
    return list(EMAIL_TOOLS)
