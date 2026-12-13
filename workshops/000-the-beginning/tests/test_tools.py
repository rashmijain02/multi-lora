from __future__ import annotations

from beginning_workshop import (
    EMAIL_TOOLS,
    check_calendar,
    get_email,
    get_email_tools,
    lookup_contact,
    search_inbox,
    search_inbox_tool,
)


def test_search_inbox_ranks_matches():
    result = search_inbox("invoice overdue")
    assert result.splitlines()[0].startswith("e-001 |")
    assert "e-011" in result
    assert search_inbox("zebra quantum") == "No emails matched 'zebra quantum'."
    assert len(search_inbox("alex", limit=2).splitlines()) == 2


def test_get_email():
    assert get_email("e-004").startswith("ID: e-004")
    assert "No email with id" in get_email("nope")


def test_lookup_contact():
    assert lookup_contact("priya").startswith("Priya Nair |")
    assert "omar.haddad" in lookup_contact("OMAR")
    assert lookup_contact("Nobody") == "No contact matched 'Nobody'."


def test_check_calendar_days():
    assert check_calendar("Tuesday").startswith("Tuesday 2026-03-10:")
    assert check_calendar("today").startswith("Monday 2026-03-09:")
    assert check_calendar("tomorrow").startswith("Tuesday 2026-03-10:")
    assert "no meetings" in check_calendar("2026-03-14")
    assert "could not understand" in check_calendar("someday")


def test_langchain_tool_versions():
    assert [t.name for t in get_email_tools()] == [
        "search_inbox",
        "get_email",
        "lookup_contact",
        "check_calendar",
    ]
    assert get_email_tools() is not EMAIL_TOOLS
    assert search_inbox_tool.invoke({"query": "flight"}).startswith("e-004")
    assert all(t.description for t in EMAIL_TOOLS)
