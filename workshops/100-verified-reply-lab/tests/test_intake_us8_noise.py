"""US8 acceptance: bulk, automated, and noisy mail never reaches the AI (spec story 8)."""

from __future__ import annotations

import functools
import json
from collections import Counter
from email import message_from_bytes, policy
from email.utils import parseaddr
from pathlib import Path

from verified_reply.intake.facts import load_mini_mailbox
from verified_reply.intake.gate import digest, route_mailbox
from verified_reply.intake.rules import load_protections, parse_ruleset

MINI = Path(__file__).resolve().parents[1] / "fixtures" / "mailbox-mini"
EXPECTED = json.loads((MINI / "expected-routes.json").read_text(encoding="utf-8"))["messages"]
OWNERS = ("priya", "lucas", "daniel", "marcus", "jordan-lee")
NO_REPLY_MARKERS = {"list", "bulk", "auto-submitted", "auto-reply", "delivery-failure",
                    "no-reply"}


def raw_rules(owner: str) -> dict:
    return json.loads((MINI / owner / "rules.v1.json").read_text(encoding="utf-8"))


@functools.cache
def mailbox(owner: str) -> tuple:
    return tuple(load_mini_mailbox(owner))


@functools.cache
def routed(owner: str) -> dict:
    decisions = route_mailbox(mailbox(owner), parse_ruleset(raw_rules(owner)), load_protections())
    return {d.message_key: d for d in decisions}


def keys(owner: str, *slugs: str) -> list[str]:
    out = [k for k in EXPECTED if k.startswith(f"mini:{owner}:")
           and k.split(":")[2].split("-", 1)[1] in slugs]
    assert out, f"no fixture for {owner} {slugs}"
    return sorted(out)


def test_list_and_bulk_mail_is_filed_even_from_a_trusted_sender():
    lucas, priya = routed("lucas"), routed("priya")
    trusted_news = keys("lucas", "trusted-colleague-newsletter", "list-relays-trusted")
    for key in trusted_news:
        assert (lucas[key].route, lucas[key].folder) == ("file", "Newsletters"), key
    for key in keys("priya", "acme-newsletter", "list-relays-trusted"):
        assert (priya[key].route, priya[key].folder) == ("file", "Newsletters"), key
    for key in keys("lucas", "newsletter"):
        assert (lucas[key].route, lucas[key].folder) == ("file", "Newsletters"), key
    for slug, folder in (("mailing-list", "Lists"), ("newsgroup-digest", "Newsgroups")):
        for key in keys("lucas", slug):
            assert (lucas[key].route, lucas[key].folder) == ("file", folder), key


def test_automatic_replies_bounces_and_no_reply_mail_can_never_become_a_reply_plan():
    checked = 0
    for owner in OWNERS:
        decisions = routed(owner)
        for facts, _body in mailbox(owner):
            if facts.markers & NO_REPLY_MARKERS:
                checked += 1
                assert decisions[facts.message_key].route != "drafting", facts.message_key
    assert checked > 100
    lucas = routed("lucas")
    for slug, folder in (("out-of-office", "Auto-replies"), ("bounce", "Bounces"),
                         ("no-reply", "Notifications")):
        for key in keys("lucas", slug):
            assert (lucas[key].route, lucas[key].folder) == ("file", folder), key
    ooo = keys("priya", "acme-out-of-office")[0]
    assert routed("priya")[ooo].route == "human"
    assert "auto-reply" in routed("priya")[ooo].reason


def test_receipts_and_renewals_are_filed_by_category_and_never_shown_to_the_ai():
    lucas = routed("lucas")
    for slug, folder in (("receipt", "Receipts"), ("renewal", "Subscriptions"),
                         ("social-alert", "Social"), ("calendar-invite", "Calendar")):
        for key in keys("lucas", slug):
            assert (lucas[key].route, lucas[key].folder) == ("file", folder), key
            assert not lucas[key].admitted, key


def test_folder_counts_per_sender_and_category_are_deterministic_without_ai():
    lucas = routed("lucas")
    report = digest(list(lucas.values()), mailbox("lucas"))
    expected: dict[str, Counter] = {}
    for key, exp in EXPECTED.items():
        if key.startswith("mini:lucas:") and exp["route"] == "file":
            path = MINI / "lucas" / "Inbox" / f"{key.split(':')[2]}.eml"
            sender = parseaddr(message_from_bytes(path.read_bytes(), policy=policy.default)
                               ["From"])[1].lower()
            expected.setdefault(exp["folder"], Counter())[sender] += 1
    for folder, senders in expected.items():
        assert report["folders"][folder]["messages"] == sum(senders.values()), folder
        assert report["folders"][folder]["by_sender"] == dict(senders), folder
    assert report == digest(list(lucas.values()), mailbox("lucas"))


def test_message_matching_no_category_and_no_trusted_list_goes_to_the_owner():
    lucas = routed("lucas")
    for key in keys("lucas", "unmatched-sales", "unmatched-monitoring", "unmatched-de",
                    "unmatched-fr"):
        assert lucas[key].route == "human", key
        assert lucas[key].deciding_rule == "default", key
