"""US16: the savings report (estimated, reconciled, missed mail only from expectations)."""

from __future__ import annotations

import socket

import pytest

from verified_reply.intake import savings

PRICES = {
    "schema": "price-scenarios/1", "status": "illustrative", "note": "test", "currency": "USD",
    "chars_per_token": {"en": 4.0, "de": 2.0}, "default_chars_per_token": 4.0,
    "overhead_tokens_per_message": 10,
    "scenarios": [{"name": "low", "usd_per_million_input_tokens": 1.0},
                  {"name": "high", "usd_per_million_input_tokens": 10.0}],
}


def _facts(key, *, owner="a", lang="en", chars=400, folder="Inbox", dup=None, kind="internal",
           date="2024-01-05T09:00:00Z"):
    return {"message_key": key, "owner": owner, "folder": folder, "lang": lang, "date": date,
            "sender": {"org_kind": kind}, "size": {"chars": chars}, "duplicate_of": dup}


ITEMS = [
    _facts("k1"),
    _facts("k2", lang="de", owner="b", kind="supplier", date="2024-02-01T00:00:00Z"),
    _facts("k3"),
    _facts("k4", dup="k3"),
    _facts("k5", folder="Sent"),
    _facts("k6", chars=0),
]
ROUTES = {"k1": "drafting", "k2": "human", "k3": "file", "k6": "summary"}


@pytest.fixture()
def report(monkeypatch):
    def no_network(*_a, **_k):
        raise AssertionError("the savings report must not use the network")

    monkeypatch.setattr(socket, "socket", no_network)
    return savings.compute(ITEMS, ROUTES, {"k2": {"route": "drafting", "source": "overlay"},
                                           "k3": {"route": "file", "source": "labelled-sample"}},
                           tier="1k", revision="rev", attribution="credit", prices=PRICES)


def test_totals_reconcile_and_duplicates_counted_once(report):
    send, gate = report["policies"]["send_everything"], report["policies"]["gate_first"]
    assert send["messages"] == 4 and gate["messages"] == 2
    # 400/4 + 10 = 110 (en), 400/2 + 10 = 210 (de), 0 + 10 = 10
    assert send["tokens_estimated"] == 110 + 210 + 110 + 10
    assert gate["tokens_estimated"] == 120
    assert report["excluded"] == {"duplicates": 1, "not_received": 1, "repeated_keys": 0}
    assert report["reconciliation"] == {"ok": True, "problems": []}
    assert report["breakdowns"]["by_route"]["file"]["messages"] == 1
    assert set(report["breakdowns"]["by_month"]) == {"2024-01", "2024-02"}


def test_every_figure_is_labelled_estimated(report):
    assert report["figures"] == "estimated" and report["measured"] is None
    for policy in report["policies"].values():
        assert policy["figures"] == "estimated"
    assert report["method"]["price_status"] == "illustrative"
    assert report["policies"]["send_everything"]["cost_by_scenario"]["high"] == pytest.approx(
        440 / 1e6 * 10, abs=1e-4)
    md = savings.to_markdown(report)
    assert "all figures estimated" in md and "illustrative" in md


def test_missed_mail_only_from_expectations(report):
    mm = report["missed_mail"]
    assert mm["count"] == 1 and mm["labelled_denominator"] == 1
    assert mm["messages"][0]["message_key"] == "k2"
    assert report["unlabelled_messages"] == 2
    assert report["unexpected_admissions"]["count"] == 0


def test_unrouted_messages_refuse():
    with pytest.raises(savings.SavingsError, match="vrl intake route"):
        savings.compute(ITEMS, {"k1": "drafting"}, tier="1k", revision="r", attribution="a",
                        prices=PRICES)


def test_reconcile_detects_a_broken_total(report):
    report["policies"]["gate_first"]["messages"] += 1
    assert not savings.reconcile(report)["ok"]


def test_calibration_refused_without_approval_or_adapter(monkeypatch):
    monkeypatch.delenv("VRL_CALIBRATION_ADAPTER", raising=False)
    with pytest.raises(savings.SavingsError, match="approve-spend"):
        savings.calibrate(5, approve_spend=False)
    with pytest.raises(savings.SavingsError, match="not configured"):
        savings.calibrate(5, approve_spend=True)


def test_shipped_price_scenarios_are_illustrative():
    prices = savings.load_prices()
    assert prices["status"] == "illustrative"
    assert {s["name"] for s in prices["scenarios"]} == {"low", "high"}
    assert set(prices["chars_per_token"]) == {"en", "de", "fr", "it"}
