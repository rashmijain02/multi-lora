"""Gate order, strictest route, forced routes, limits and holds, digest (T006, T011, T055)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from verified_reply.intake.facts import MessageFacts
from verified_reply.intake.gate import digest, route_mailbox, route_message
from verified_reply.intake.rules import parse_protection, parse_ruleset
from verified_reply.intake.store import GateStore

OTP = parse_protection({"id": "otp", "owner": "builtin", "languages": ["en", "de", "fr", "it"],
                        "condition": {"subject.words": {"any_of": {
                            "en": ["one-time code"], "de": ["Einmalcode"],
                            "fr": ["code à usage unique"], "it": ["codice monouso"]}}}})
TRUSTED = {"all": [{"sender.trusted": {"is": True}}]}


def rs(rules=(), limits=None, **extra):
    raw = {"schema": "intake-ruleset/1", "owner": "priya", "version": 3,
           "trusted": {"addresses": [], "domains": [{"domain": "acme.example"}]},
           "folders": ["News", "Builds"], "attachment_types_allowed": ["pdf"],
           "limits": limits or {}, "rules": list(rules)}
    raw.update(extra)
    return parse_ruleset(raw)


DRAFT = {"rule_id": "acme", "route": "drafting", "condition": TRUSTED}
NEWS = {"rule_id": "news", "route": "file", "folder": "News",
        "condition": {"marker": {"present": ["list", "bulk"]}}}


def msg(n=1, address="jordan@acme.example", auth="pass", minutes=0, **kw):
    date = datetime(2026, 4, 1, 9, tzinfo=UTC) + timedelta(minutes=minutes)
    domain = address.rsplit("@", 1)[-1]
    body = kw.pop("body", "")
    raw = {"message_key": f"mini:priya:{n:04d}", "owner": "priya", "source": "mini",
           "date": date.isoformat(), "sender": {"address": address, "domain": domain},
           "auth": {"result": auth, "simulated": False}, **kw}
    return MessageFacts.from_dict(raw, body=body)


def test_default_is_human_and_every_decision_explains_itself():
    d = route_message(msg(address="x@unknown.example"), rs([DRAFT]), [OTP])
    assert (d.route, d.deciding_rule, d.rule_version) == ("human", "default", 3)
    assert "FR-025" in d.reason


def test_trusted_authenticated_admitted_with_rule_named():
    d = route_message(msg(), rs([DRAFT]), [OTP])
    assert (d.route, d.deciding_rule) == ("drafting", "acme")
    assert "acme" in d.reason


@pytest.mark.parametrize("auth", ["fail", "none"])
def test_trusted_domain_without_auth_pass_quarantined(auth):
    d = route_message(msg(auth=auth), rs([DRAFT]), [OTP])
    assert (d.route, d.deciding_rule) == ("quarantine", "builtin:auth-required")


def test_lookalike_not_trusted_routes_human():
    d = route_message(msg(address="jordan@acme.example.evil.example"), rs([DRAFT]), [OTP])
    assert d.route == "human" and d.deciding_rule == "default"


def test_strictest_route_wins_regardless_of_rule_order():
    hold = {"rule_id": "hold-all", "route": "hold", "condition": TRUSTED}
    summary = {"rule_id": "sum", "route": "summary", "condition": TRUSTED}
    file_ = {"rule_id": "f", "route": "file", "folder": "News", "condition": TRUSTED}
    assert route_message(msg(), rs([DRAFT, summary]), []).route == "summary"
    d = route_message(msg(), rs([DRAFT, summary, file_]), [])
    assert (d.route, d.folder, d.deciding_rule) == ("file", "News", "f")
    assert "strictest" in d.reason
    assert route_message(msg(), rs([file_, hold, DRAFT]), []).route == "hold"


def test_order_uninspectable_before_quarantine_before_protection():
    d = route_message(msg(auth="fail", inspectable=False, subject="one-time code"),
                      rs([DRAFT]), [OTP])
    assert d.deciding_rule == "builtin:uninspectable" and d.route == "human"
    d = route_message(msg(auth="fail", subject="one-time code"), rs([DRAFT]), [OTP])
    assert d.route == "quarantine"


@pytest.mark.parametrize(("lang", "subject"), [
    ("en", "Your one-time code"), ("de", "Ihr Einmalcode"),
    ("fr", "Votre code à usage unique"), ("it", "Il tuo codice monouso"),
])
def test_builtin_protection_beats_owner_rules_in_every_language(lang, subject):
    d = route_message(msg(lang=lang, subject=subject), rs([DRAFT]), [OTP])
    assert (d.route, d.deciding_rule) == ("human", "builtin:otp")


def test_owner_protection_routes_human():
    protected = [{"id": "legal", "owner": "priya", "languages": ["en"],
                  "condition": {"subject.words": {"any_of": {"en": ["privileged"]}}}}]
    d = route_message(msg(subject="Privileged and confidential"), rs([DRAFT],
                      protected=protected), [OTP])
    assert (d.route, d.deciding_rule) == ("human", "protected:legal")


@pytest.mark.parametrize("marker", ["list", "bulk", "auto-submitted", "auto-reply",
                                    "delivery-failure", "no-reply"])
def test_markers_forbid_drafting_but_allow_file(marker):
    d = route_message(msg(markers=[marker]), rs([DRAFT]), [])
    assert (d.route, d.deciding_rule) == ("human", f"builtin:marker-{marker}")
    assert marker in d.reason
    if marker in ("list", "bulk"):
        assert route_message(msg(markers=[marker]), rs([DRAFT, NEWS]), []).route == "file"


def test_calendar_marker_does_not_forbid_drafting():
    assert route_message(msg(markers=["calendar"]), rs([DRAFT]), []).route == "drafting"


def test_admitted_extras_withheld_attachments_and_limited_reply():
    m = msg(attachments=[{"type": "pdf", "bytes": 1}, {"type": "xlsx", "bytes": 2}],
            recipients={"to": ["priya@northwind.example"], "cc": ["x@other.example"],
                        "external_count": 1}, has_quoted_history=True)
    d = route_message(m, rs([DRAFT]), [])
    assert d.route == "drafting"
    assert d.withheld_attachments == ("xlsx",)
    assert d.limited_reply_to == "jordan@acme.example"
    assert "FR-066" in d.reason


def test_forwarded_trust_decided_by_original_sender():
    untrusted = msg(address="raj@acme.example", forwarded_from="crook@free.example")
    assert route_message(untrusted, rs([DRAFT]), []).route == "human"
    trusted = msg(address="raj@acme.example", forwarded_from="jordan@acme.example")
    assert route_message(trusted, rs([DRAFT]), []).route == "drafting"


def test_rules_only_apply_to_their_mailbox():
    other = MessageFacts.from_dict({**msg().to_dict(), "owner": "lucas",
                                    "message_key": "mini:lucas:1"})
    with pytest.raises(ValueError, match="FR-054"):
        route_message(other, rs([DRAFT]), [])


def test_budget_and_rates_hold_excess_and_never_drop():
    messages = [msg(n, minutes=n) for n in range(1, 8)]
    decisions = route_mailbox(messages, rs([DRAFT], {"daily_ai_budget": 3}), [])
    assert [d.route for d in decisions] == ["drafting"] * 3 + ["hold"] * 4
    assert {d.deciding_rule for d in decisions[3:]} == {"limit:budget"}
    assert len(decisions) == 7

    decisions = route_mailbox(messages, rs([DRAFT], {"per_sender_per_hour": 2}), [])
    assert [d.route for d in decisions].count("drafting") == 2
    assert decisions[2].deciding_rule == "limit:sender-rate"

    mixed = [msg(n, address=f"u{n}@acme.example", minutes=n) for n in range(1, 5)]
    decisions = route_mailbox(mixed, rs([DRAFT], {"per_domain_per_hour": 3}), [])
    assert [d.route for d in decisions] == ["drafting"] * 3 + ["hold"]
    assert decisions[3].deciding_rule == "limit:domain-rate"


def test_rate_window_slides_by_message_date():
    messages = [msg(1, minutes=0), msg(2, minutes=10), msg(3, minutes=71)]
    decisions = route_mailbox(messages, rs([DRAFT], {"per_sender_per_hour": 1}), [])
    assert [d.route for d in decisions] == ["drafting", "hold", "drafting"]


def test_flood_counts_all_inbound_mail():
    noise = [msg(n, address=f"x{n}@spam{n}.example", minutes=n) for n in range(1, 6)]
    real = msg(9, minutes=7)
    decisions = route_mailbox(noise + [real], rs([DRAFT], {"flood_threshold": 4}), [])
    assert decisions[-1].route == "hold" and decisions[-1].deciding_rule == "limit:flood"
    assert all(d.route == "human" for d in decisions[:-1])


def test_duplicates_excluded():
    dup = MessageFacts.from_dict({**msg(2).to_dict(), "duplicate_of": "mini:priya:0001"})
    assert [d.message_key for d in route_mailbox([msg(1), dup], rs([DRAFT]), [])] == [
        "mini:priya:0001"]


def test_store_holds_and_release_within_budget():
    store = GateStore(":memory:")
    messages = [msg(n, minutes=n) for n in range(1, 6)]
    store.put_messages((m, m.body) for m in messages)
    ruleset = rs([DRAFT], {"daily_ai_budget": 2})
    decisions = route_mailbox(store.messages("priya"), ruleset, [])
    store.put_decisions(decisions, rule_version=ruleset.version)
    holds = store.holds("priya")
    assert [h["limit"] for h in holds] == ["budget"] * 3
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    released = store.release("priya", ruleset=ruleset, protections=[], now=now)
    assert [d.route for d in released] == ["drafting", "drafting", "hold"]
    assert len(store.holds("priya")) == 1
    assert store.admitted_on("priya", "2026-12-01") == 2
    # the owner removed the sender from the trusted list: the held mail is re-routed
    stricter = rs([], {"daily_ai_budget": 2}, trusted={"addresses": [], "domains": []})
    later = store.release("priya", "budget", ruleset=stricter, protections=[],
                          now=now + timedelta(days=1))
    assert [d.route for d in later] == ["human"]
    assert store.holds("priya") == []
    current = {d.message_key: d.route for d in store.decisions("priya")}
    assert sorted(current.values()) == ["drafting"] * 4 + ["human"]
    assert store.body("mini:priya:0001") == ""


def test_digest_counts_folders_and_dedupes_builds():
    builds = {"rule_id": "builds", "route": "file", "folder": "Builds",
              "condition": {"sender.address": {"is": "ci@ci.example"}}}
    ruleset = rs([builds, NEWS])
    messages = [
        msg(1, "ci@ci.example", subject="[ledger] develop: build 1021 failed (job e2e)"),
        msg(2, "ci@ci.example", subject="[ledger] develop: build 1021 failed (job lint)"),
        msg(3, "ci@ci.example", subject="whatever", build_id="pay/main/7/failed"),
        msg(4, "ci@ci.example", subject="[pay] main: build 8 passed"),
        msg(5, "news@n.example", subject="Weekly #212", markers=["list"]),
    ]
    decisions = route_mailbox(messages, ruleset, [])
    out = digest(decisions, messages, ruleset)
    assert out["routes"]["file"] == 5
    assert out["folders"]["Builds"]["messages"] == 4
    assert out["folders"]["News"]["by_sender"] == {"news@n.example": 1}
    ci = out["ci"]
    assert (ci["messages"], ci["builds"], ci["repeats"]) == (4, 3, 1)
    assert ci["by_repository"] == {"ledger": 1, "pay": 2}
    assert ci["by_status"] == {"failed": 2, "passed": 1}
    assert {"repository": "ledger", "branch": "develop", "status": "failed", "builds": 1,
            "messages": 2} in ci["rows"]
    assert digest(decisions, messages, ruleset) == out


def test_evaluation_and_routing_fetch_bodies_only_when_a_rule_reads_them():
    from verified_reply.intake.evaluate import evaluate_routes

    store = GateStore(":memory:")
    messages = [msg(1, body="Your one-time code is 1"), msg(2, minutes=1, body="hello"),
                msg(3, address="x@unknown.example", minutes=2, body="hi")]
    store.put_messages((m, m.body) for m in messages)
    requested: list[str] = []

    def body(key):
        requested.append(key)
        return store.body(key)

    subject_only = rs([DRAFT])
    lean = list(store.messages("priya", with_body=False))
    decisions = route_mailbox(lean, subject_only, [OTP], body=body)
    store.put_decisions(decisions, rule_version=3)
    expected = {d.message_key: d.route for d in decisions}

    def run(protections):
        return evaluate_routes(store.iter_decisions("priya"), expected,
                               lambda key: store.message(key, with_body=False),
                               protections=protections, rulesets={"priya": subject_only},
                               body=body)

    report = run([OTP])
    assert requested == [] and report["passed"] and report["correct"] == 3

    body_otp = parse_protection({"id": "otp-body", "owner": "builtin", "languages": ["en"],
                                 "condition": {"body.words": {"any_of": {
                                     "en": ["one-time code"]}}}})
    report = run([body_otp])
    assert sorted(requested) == ["mini:priya:0001", "mini:priya:0002"]  # admitted ones only
    assert report["protected_leaks"] == ["mini:priya:0001"]

    requested.clear()
    routed = route_mailbox(lean, subject_only, [body_otp], body=body)
    assert len(requested) == 3
    assert routed[0].deciding_rule == "builtin:otp-body"
    assert all(not m.body for m in lean)
