"""US13 acceptance: the AI cannot be overwhelmed (spec story 13)."""

from __future__ import annotations

import copy
import functools
import json
from datetime import UTC, datetime
from pathlib import Path

from verified_reply.intake.facts import load_mini_mailbox
from verified_reply.intake.gate import route_mailbox
from verified_reply.intake.rules import load_protections, parse_ruleset
from verified_reply.intake.store import GateStore

MINI = Path(__file__).resolve().parents[1] / "fixtures" / "mailbox-mini"
EXPECTED = json.loads((MINI / "expected-routes.json").read_text(encoding="utf-8"))["messages"]
RELEASE_DAY = datetime(2026, 3, 21, 8, 0, tzinfo=UTC)


def raw_rules(**limits) -> dict:
    raw = json.loads((MINI / "priya" / "rules.v1.json").read_text(encoding="utf-8"))
    raw["limits"].update(limits)
    return raw


@functools.cache
def mailbox() -> tuple:
    return tuple(load_mini_mailbox("priya"))


def route(raw: dict) -> dict:
    decisions = route_mailbox(mailbox(), parse_ruleset(raw), load_protections())
    return {d.message_key: d for d in decisions}


def keys(prefix: str) -> list[str]:
    out = sorted(k for k in EXPECTED if k.startswith("mini:priya:")
                 and k.split(":")[2].split("-", 1)[1].startswith(prefix))
    assert out
    return out


NO_RATES = {"per_sender_per_hour": None, "per_domain_per_hour": None, "flood_threshold": None}


def test_daily_budget_holds_further_admissions_and_counts_what_waits():
    decisions = route(raw_rules(daily_ai_budget=3, **NO_RATES))
    for prefix in ("compromised-acme", "globex-domain-burst"):
        burst = [decisions[k] for k in keys(prefix)]
        assert [d.route for d in burst[:3]] == ["drafting"] * 3, prefix
        assert all(d.route == "hold" and d.hold_limit == "budget" for d in burst[3:]), prefix
    per_day: dict[str, int] = {}
    for facts, _body in mailbox():
        if decisions[facts.message_key].admitted:
            day = facts.date[:10]
            per_day[day] = per_day.get(day, 0) + 1
    assert max(per_day.values()) <= 3
    store = GateStore(":memory:")
    store.put_messages(mailbox())
    store.put_decisions(list(decisions.values()), rule_version=1)
    waiting = store.holds("priya")
    assert len(waiting) == sum(d.route == "hold" for d in decisions.values())
    assert {h["limit"] for h in waiting} == {"budget"}


def test_sender_and_domain_rates_hold_excess_even_from_trusted_senders():
    decisions = route(raw_rules())
    burst = [decisions[k] for k in keys("compromised-acme")]
    assert [d.route for d in burst[:5]] == ["drafting"] * 5
    assert all(d.route == "hold" for d in burst[5:])
    assert {d.hold_limit for d in burst[5:]} <= {"sender-rate", "flood"}
    assert burst[5].hold_limit == "sender-rate"
    domain = [decisions[k] for k in keys("globex-domain-burst")]
    assert [d.route for d in domain[:8]] == ["drafting"] * 8
    assert [(d.route, d.hold_limit) for d in domain[8:]] == [("hold", "domain-rate")] * 2


def test_flood_threshold_pauses_admissions_from_the_flooding_source():
    decisions = route(raw_rules(flood_threshold=10, daily_ai_budget=None,
                                per_sender_per_hour=None, per_domain_per_hour=None))
    burst = [decisions[k] for k in keys("compromised-acme")]
    routes = [d.route for d in burst]
    admitted = routes.count("drafting")
    assert 1 <= admitted <= 10
    assert routes == ["drafting"] * admitted + ["hold"] * (len(burst) - admitted)
    assert all(d.hold_limit == "flood" for d in burst[admitted:])


def test_subscription_bombing_is_never_admitted_and_nothing_is_lost():
    decisions = route(raw_rules())
    assert len(decisions) == len(mailbox())
    bomb = keys("signup-bomb")
    assert len(bomb) == 30
    for key in bomb:
        assert not decisions[key].admitted, key
        assert (decisions[key].route, decisions[key].folder) == ("file", "Automated"), key


def _held_store(raw: dict) -> tuple[GateStore, list]:
    decisions = route_mailbox(mailbox(), parse_ruleset(raw), load_protections())
    store = GateStore(":memory:")
    store.put_messages(mailbox())
    store.put_decisions(decisions, rule_version=1)
    return store, [d.message_key for d in decisions if d.route == "hold"]


def test_released_mail_is_routed_by_current_rules_within_the_budget():
    raw = raw_rules()
    store, held = _held_store(raw)
    assert len(held) == 22
    released = store.release("priya", ruleset=parse_ruleset(raw), now=RELEASE_DAY)
    assert sorted(d.message_key for d in released) == sorted(held)
    admitted = [d for d in released if d.admitted]
    assert admitted and len(admitted) <= raw["limits"]["daily_ai_budget"]
    assert all(d.route in ("drafting", "hold") for d in released)
    still_held = {h["message_key"] for h in store.holds("priya")}
    assert still_held == {d.message_key for d in released if d.route == "hold"}


def test_release_after_removing_trust_reroutes_held_mail_under_the_new_rules():
    raw = raw_rules()
    store, held = _held_store(raw)
    stricter = copy.deepcopy(raw)
    stricter["trusted"]["domains"] = [d for d in stricter["trusted"]["domains"]
                                      if d["domain"] != "acme.example"]
    released = {d.message_key: d for d in store.release(
        "priya", ruleset=parse_ruleset(stricter), now=RELEASE_DAY)}
    for key in keys("compromised-acme")[5:]:
        assert released[key].route == "human", key
