import sqlite3

import pytest

from verified_reply.cli import main
from verified_reply.intake.accesslog import AccessLog, IntakeDelivery
from verified_reply.intake.facts import MessageFacts
from verified_reply.intake.gate import RouteDecision
from verified_reply.intake.store import GateStore


def decision(stem, route="drafting", version=1, owner="marcus"):
    return RouteDecision(f"mini:{owner}:{stem}", owner, route, "Archive" if route == "file"
                         else None, f"rule-{route}", version, f"plain reason for {stem}")


@pytest.fixture
def store():
    store = GateStore(":memory:")
    store.put_messages([(MessageFacts(message_key=f"mini:marcus:{stem}", owner="marcus",
                                      source="mini", date=f"2026-05-0{i}T08:00:00Z"),
                         f"SECRET BODY {stem}")
                        for i, stem in enumerate(("0001-a", "0002-b", "0003-c"), start=1)])
    return store


def test_only_admitted_mail_is_logged_without_bodies(store):
    log = AccessLog(store)
    entry = log.append("marcus", decision("0001-a"), delivered_at="2026-05-01T09:00:00Z")
    assert entry["seq"] == 1 and entry["rule_version"] == 1
    assert entry["deciding_rule"] == "rule-drafting"
    for route in ("file", "hold", "quarantine", "human"):
        with pytest.raises(ValueError):
            log.append("marcus", decision("0002-b", route))
    with pytest.raises(ValueError):
        log.append("priya", decision("0001-a"))
    rows = store.conn.execute("SELECT * FROM ai_access_log").fetchall()
    assert not any("SECRET BODY" in str(value) for row in rows for value in tuple(row))
    assert set(entry) == {"seq", "owner", "message_key", "route", "deciding_rule",
                          "rule_version", "reason", "delivered_at", "prev_hash", "entry_hash"}


def test_rule_change_does_not_rewrite_history(store):
    store.put_decisions([decision("0001-a"), decision("0002-b", "summary")], rule_version=1)
    delivery = IntakeDelivery(store)
    assert delivery.next("marcus")["rule_version"] == 1
    store.put_decisions([decision("0001-a", "file", 2), decision("0002-b", "summary", 2)],
                        rule_version=2)
    assert delivery.next("marcus")["rule_version"] == 2
    entries = AccessLog(store).entries("marcus")
    assert [(e["message_key"], e["rule_version"]) for e in entries] == [
        ("mini:marcus:0001-a", 1), ("mini:marcus:0002-b", 2)]
    assert delivery.next("marcus") is None


def test_update_and_delete_are_refused(store):
    log = AccessLog(store)
    log.append("marcus", decision("0001-a"))
    with pytest.raises(sqlite3.DatabaseError):
        store.conn.execute("UPDATE ai_access_log SET route = 'summary'")
    with pytest.raises(sqlite3.DatabaseError):
        store.conn.execute("DELETE FROM ai_access_log")
    assert len(log.entries("marcus")) == 1


def test_tampering_is_detected(store):
    log = AccessLog(store)
    for stem in ("0001-a", "0002-b", "0003-c"):
        log.append("marcus", decision(stem))
    assert log.verify_chain()
    store.conn.execute("DROP TRIGGER ai_access_log_no_update")
    store.conn.execute("UPDATE ai_access_log SET rule_version = 9 WHERE seq = 2")
    assert not log.verify_chain()


def test_date_filter(store):
    log = AccessLog(store)
    log.append("marcus", decision("0001-a"), delivered_at="2026-05-01T09:00:00Z")
    log.append("marcus", decision("0002-b"), delivered_at="2026-06-01T09:00:00Z")
    assert [e["seq"] for e in log.entries("marcus", "2026-05-01", "2026-05-31")] == [1]
    assert [e["seq"] for e in log.entries("marcus", "2026-06-01", "2026-06-01")] == [2]


def test_log_command(tmp_path, monkeypatch, capsys):
    path = tmp_path / "gate.sqlite3"
    store = GateStore(path)
    store.put_messages([(MessageFacts(message_key="mini:marcus:0001-a", owner="marcus",
                                      source="mini", date="2026-05-01T08:00:00Z"), "body")])
    store.put_decisions([decision("0001-a")], rule_version=1)
    IntakeDelivery(store).next("marcus")
    store.close()
    monkeypatch.setattr("verified_reply.intake.store.store_path", lambda tier="mini": path)
    assert main(["intake", "log", "--owner", "marcus", "--from", "2000-01-01",
                 "--to", "2999-12-31"]) == 0
    out = capsys.readouterr().out
    assert "mini:marcus:0001-a drafting by rule-drafting v1" in out
    assert "Hash chain: valid" in out and "body" not in out.split("\n")[1]
