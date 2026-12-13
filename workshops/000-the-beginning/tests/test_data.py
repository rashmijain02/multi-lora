from __future__ import annotations

from collections import Counter

from beginning_workshop import (
    CATEGORIES,
    DATA_DIR,
    email_to_text,
    get_email_by_id,
    load_contacts,
    load_emails,
)
from beginning_workshop.fake_model import classify

DOMAIN = "@mailbox.personadesk.test"


def test_sample_inbox_shape():
    emails = load_emails()
    assert 12 <= len(emails) <= 16
    assert len({email.id for email in emails}) == len(emails)
    assert all(email.sender.endswith(DOMAIN) and email.to.endswith(DOMAIN) for email in emails)
    threads = Counter(email.thread_id for email in emails if email.thread_id)
    assert any(count >= 2 for count in threads.values())


def test_inbox_covers_every_category():
    found = {classify(email_to_text(email)) for email in load_emails()}
    assert found == set(CATEGORIES)


def test_load_emails_returns_independent_copies():
    first = load_emails()
    first[0].subject = "changed"
    assert load_emails()[0].subject != "changed"


def test_email_to_text_and_lookup():
    email = get_email_by_id("E-002")
    assert email is not None
    text = email_to_text(email)
    assert text.startswith("ID: e-002\nFrom: ")
    assert "Subject: URGENT: checkout server outage" in text
    assert "Thread: t-outage-0302" in text
    assert get_email_by_id("e-999") is None


def test_contacts_cover_every_sender():
    contacts = load_contacts()
    addresses = {contact.email for contact in contacts}
    assert all(contact.email.endswith(DOMAIN) for contact in contacts)
    assert {email.sender for email in load_emails()} - addresses <= {
        "newsletter@mailbox.personadesk.test",
        "hotel.reservations@mailbox.personadesk.test",
    }


def test_data_dir_is_inside_the_workshop():
    assert DATA_DIR.name == "data"
    assert DATA_DIR.parent.name == "000-the-beginning"
