"""Fact normalization and validation (T005)."""

from __future__ import annotations

import pytest

from verified_reply.intake.eml import facts_from_eml, load_mini_mailbox
from verified_reply.intake.facts import FactsError, MessageFacts
from verified_reply.intake.orgs import load_orgs

BASE = """From: "Jordan Blake (Acme)" <Jordan.Blake@Acme.Example>
To: priya@northwind.example
Cc: ops@acme.example, someone@outsider.example
Date: Thu, 02 Apr 2026 09:01:12 +0200
Subject: Invoice question
Message-ID: <1@mini.example>
Authentication-Results: mx.example; dmarc=pass
Content-Language: de
{extra}Content-Type: text/plain; charset=utf-8

Hallo Priya,
> earlier quoted line
"""


def _write(tmp_path, text, name="0001-test.eml"):
    path = tmp_path / "Inbox" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _facts(tmp_path, extra="", text=None):
    path = _write(tmp_path, text or BASE.format(extra=extra))
    facts, body = facts_from_eml(path, owner="priya", key="mini:priya:0001-test",
                                 orgs=load_orgs())
    return facts, body


def test_basic_headers_normalized(tmp_path):
    facts, body = _facts(tmp_path)
    assert facts.sender_address == "jordan.blake@acme.example"
    assert facts.sender_domain == "acme.example"
    assert facts.sender_name == "Jordan Blake (Acme)"
    assert facts.sender_org_kind == "customer"
    assert facts.date == "2026-04-02T07:01:12Z"
    assert facts.lang == "de" and facts.auth_result == "pass" and not facts.auth_simulated
    assert facts.recipients_count == 3
    assert facts.external_count == 1  # same-domain cc and internal recipient are not external
    assert facts.has_quoted_history and facts.folder == "Inbox"
    assert "Hallo" in body and "body" not in facts.to_dict()
    assert facts.to_dict(include_body=True)["body"] == body


def test_auth_absent_is_none_and_fail_detected(tmp_path):
    facts, _ = _facts(tmp_path, text=BASE.format(extra="").replace(
        "Authentication-Results: mx.example; dmarc=pass\n", ""))
    assert facts.auth_result == "none"
    facts, _ = _facts(tmp_path, text=BASE.format(extra="").replace("dmarc=pass", "dmarc=fail"))
    assert facts.auth_result == "fail"


@pytest.mark.parametrize(("extra", "marker"), [
    ("List-Id: <eng.lists.example>\n", "list"),
    ("List-Unsubscribe: <mailto:u@x.example>\n", "list"),
    ("Precedence: bulk\n", "bulk"),
    ("Auto-Submitted: auto-generated\n", "auto-submitted"),
    ("Auto-Submitted: auto-replied\n", "auto-reply"),
])
def test_markers_from_headers(tmp_path, extra, marker):
    facts, _ = _facts(tmp_path, extra)
    assert facts.markers == {marker}


@pytest.mark.parametrize("local", ["noreply", "no-reply", "do-not-reply", "donotreply",
                                   "mailer-daemon", "builds.noreply"])
def test_no_reply_senders(tmp_path, local):
    text = BASE.format(extra="").replace("Jordan.Blake@Acme.Example", f"{local}@acme.example")
    facts, _ = _facts(tmp_path, text=text)
    assert "no-reply" in facts.markers


def test_reply_word_alone_is_not_no_reply(tmp_path):
    text = BASE.format(extra="").replace("Jordan.Blake@Acme.Example", "replies@acme.example")
    assert "no-reply" not in _facts(tmp_path, text=text)[0].markers


def test_multipart_calendar_bounce_attachments_and_workshop_headers(tmp_path):
    text = """From: mailer-daemon@mx.example
To: priya@northwind.example
Date: Thu, 02 Apr 2026 09:01:12 +0000
Subject: Undeliverable
Message-ID: <2@mini.example>
X-VRL-Scenario: bounce
X-VRL-Forwarded-From: Someone <Orig@Evil.Example>
X-VRL-Inspectable: false
X-VRL-Build: ledger/main/12/failed
MIME-Version: 1.0
Content-Type: multipart/report; report-type=delivery-status; boundary="b1"

--b1
Content-Type: text/plain; charset=utf-8

Delivery failed.
--b1
Content-Type: message/delivery-status

Final-Recipient: rfc822; x@y.example
--b1
Content-Type: text/calendar; method=REQUEST; charset=utf-8

BEGIN:VCALENDAR
METHOD:REQUEST
END:VCALENDAR
--b1
Content-Type: application/pdf
Content-Disposition: attachment; filename="invoice.pdf"
Content-Transfer-Encoding: base64

JVBERi0=
--b1--
"""
    facts, body = _facts(tmp_path, text=text)
    assert {"delivery-failure", "calendar", "no-reply"} <= facts.markers
    assert facts.calendar_method == "REQUEST"
    assert [a.type for a in facts.attachments] == ["pdf"] and facts.attachments[0].bytes == 5
    assert facts.forwarded_from == "orig@evil.example"
    assert facts.inspectable is False and facts.scenario == "bounce"
    assert facts.build_id == "ledger/main/12/failed"
    assert body.strip() == "Delivery failed."


def test_unknown_language_rejected(tmp_path):
    with pytest.raises(FactsError):
        _facts(tmp_path, text=BASE.format(extra="").replace("Content-Language: de",
                                                            "Content-Language: es"))


def test_from_dict_rejects_unknown_fields_and_round_trips(tmp_path):
    facts, body = _facts(tmp_path)
    again = MessageFacts.from_dict(facts.to_dict(), body=body)
    assert again == facts and again.body == body
    raw = facts.to_dict()
    raw["approved"] = True
    with pytest.raises(FactsError, match="unknown"):
        MessageFacts.from_dict(raw)
    raw = facts.to_dict()
    raw["sender"]["trusted"] = True
    with pytest.raises(FactsError, match="unknown"):
        MessageFacts.from_dict(raw)


def test_corpus_requires_simulated_auth_and_overlay_scenario():
    base = {"message_key": "10k:p1:1", "owner": "p1", "date": "2020-01-01T00:00:00Z"}
    with pytest.raises(FactsError, match="simulated"):
        MessageFacts.from_dict({**base, "source": "corpus"})
    assert MessageFacts.from_dict({**base, "source": "corpus",
                                   "auth": {"result": "pass", "simulated": True}})
    with pytest.raises(FactsError, match="scenario"):
        MessageFacts.from_dict({**base, "source": "overlay"})
    with pytest.raises(FactsError, match="marker"):
        MessageFacts.from_dict({**base, "source": "mini", "markers": ["spam"]})


def test_load_mini_mailbox_from_root(tmp_path):
    root = tmp_path / "mailbox"
    _write(root / "priya", BASE.format(extra=""), "0002-acme.eml")
    items = load_mini_mailbox("priya", root=root)
    assert [f.message_key for f, _ in items] == ["mini:priya:0002-acme"]
    assert load_mini_mailbox("nobody", root=root) == []
