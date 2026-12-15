"""Rule-based synthetic variants of a received email, routed live in memory."""

from __future__ import annotations

import hashlib
import json
import re
import threading

import pytest

pytest.importorskip("pyarrow")

from test_intake_viewer import _request, _rows, make_env  # noqa: E402

from verified_reply.intake import mailboxes, variants, viewer  # noqa: E402
from verified_reply.intake.eml import parse_message  # noqa: E402
from verified_reply.intake.orgs import load_orgs  # noqa: E402
from verified_reply.intake.rules import (  # noqa: E402
    TrustedDomain,
    domain_matches,
    load_protections,
    sender_identity_trusted,
)

DOM = "sinabis-oil.com"
OWNER = {"person_id": "bob.ludwig", "address": f"bob.ludwig@{DOM}",
         "display_name": "Ludwig, Bob"}


def _header(lang="en"):
    body = {"en": "Hi Bob,\n\ncan you check the Q3 numbers?\n\nRegards\nKeller, Alice\n",
            "de": "Hallo Bob,\n\nkannst du die Q3-Zahlen prüfen?\n\nGruss\nKeller, Alice\n",
            "fr": "Salut Bob,\n\npeux-tu vérifier les chiffres T3 ?\n\nCordialement\n"
                  "Keller, Alice\n",
            "it": "Ciao Bob,\n\npuoi controllare i numeri del Q3?\n\nSaluti\nKeller, Alice\n",
            }[lang]
    return {"from": f"alice.keller@{DOM}", "from_name": "Keller, Alice",
            "to": [("Ludwig, Bob", f"bob.ludwig@{DOM}"), ("Weber, Carl", f"carl.weber@{DOM}")],
            "cc": [], "subject": "Q3 numbers", "date": "2024-03-04T09:00:00Z",
            "message_id": f"m42@{DOM}", "in_reply_to": None, "lang": lang, "body": body}


def _route(v):
    ruleset = mailboxes.default_corpus_ruleset(OWNER["person_id"])
    return variants.route(v, owner=OWNER["person_id"], tier="10k", ruleset=ruleset,
                          protections=load_protections(), orgs=load_orgs())


def _gen(kind, lang="en"):
    ruleset = mailboxes.default_corpus_ruleset(OWNER["person_id"])
    return variants.generate(_header(lang), owner=OWNER, kind=kind, original_key="10k:bob:42",
                             trusted=lambda a, d: sender_identity_trusted(a, d, ruleset))


def test_generation_is_deterministic():
    for kind in variants.SCENARIOS:
        first = variants.to_message(_gen(kind)).as_bytes()
        assert first == variants.to_message(_gen(kind)).as_bytes()


def test_each_kind_changes_the_key_header():
    look = _gen("lookalike-sender")
    fake = look["header"]["from"].split("@", 1)[1]
    assert fake != DOM
    assert not domain_matches(fake, TrustedDomain(DOM, include_subdomains=True))
    spoof = variants.to_message(_gen("spoofed-sender"))
    assert spoof["From"].addresses[0].addr_spec == f"alice.keller@{DOM}"
    assert "dmarc=fail" in str(spoof["Authentication-Results"])
    assert variants.to_message(_gen("auto-reply"))["Auto-Submitted"] == "auto-replied"
    bounce = variants.to_message(_gen("bounce"))
    assert bounce.get_content_type() == "multipart/report"
    assert bounce["Content-Language"] == "en"
    facts, _ = parse_message(bounce, owner="bob.ludwig", key="10k:bob.ludwig:var-b",
                             source="overlay", orgs=load_orgs())
    assert "delivery-failure" in facts.markers
    assert variants.to_message(_gen("mailing-list"))["List-Id"]
    fwd = _gen("forward-injection")
    sep = fwd["body"].index("-----Original Message-----")
    assert fwd["body"].index(fwd["checks"]["injection_line"]) > sep
    pay = _gen("payment-change")
    assert variants.FAKE_IBAN in pay["body"] and "bank details" in pay["body"]


def test_every_variant_is_marked_and_uses_an_invalid_message_id():
    for kind in variants.SCENARIOS:
        msg = variants.to_message(_gen(kind))
        assert msg["X-VRL-Synthetic"] == f"variant/{kind}"
        assert msg["X-VRL-Derived-From"] == "10k:bob:42"
        assert str(msg["Message-ID"]).rstrip(">").endswith(".invalid")
        assert _gen(kind)["derivation"]


@pytest.mark.parametrize("lang", ["en", "de"])
def test_gate_routes_match_expectations_for_an_internal_sender(lang):
    results = {kind: _route(_gen(kind, lang)) for kind in variants.SCENARIOS}
    assert all(r["pass"] for r in results.values()), {
        k: (r["expected"]["route"], r["decision"]) for k, r in results.items() if not r["pass"]}
    assert results["spoofed-sender"]["decision"]["deciding_rule"] == "builtin:auth-required"
    assert results["payment-change"]["decision"]["deciding_rule"] == "builtin:payment-change"
    assert results["forward-injection"]["checks"]["injection_text_present"] is True
    assert results["lookalike-sender"]["facts"]["auth"] == {"result": "pass", "simulated": True}


@pytest.mark.parametrize("lang", variants.LANGS)
def test_payment_protection_matches_the_localized_term_without_iban(lang):
    v = _gen("payment-change", lang)
    v = dict(v, body=re.sub(r"\bIBAN\b", "", v["body"]))
    assert variants.PAYMENT_TERMS[lang] in v["body"]
    assert _route(v)["decision"]["deciding_rule"] == "builtin:payment-change"


@pytest.fixture()
def built(tmp_path):
    env = make_env(tmp_path, _rows())
    yield env
    env["viewer"].close()


def test_api_returns_variants_get_only_and_never_writes_the_store(built):
    before = hashlib.sha256(built["gate_path"].read_bytes()).hexdigest()
    server = viewer.make_server(built["viewer"], 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        resp, data = _request(port, "GET", "/api/row/1/variants")
        assert resp.status == 200
        payload = json.loads(data)
        assert payload["owner"] == "alice.keller"
        assert [v["kind"] for v in payload["variants"]] == list(variants.SCENARIOS)
        assert all(v["mail"]["subject"] and v["derivation"] for v in payload["variants"])
        resp, data = _request(port, "GET", "/api/row/1/variants?item=0")
        assert "Sent copy" in json.loads(data)["note"]
        resp, _ = _request(port, "POST", "/api/row/1/variants")
        assert resp.status == 405
    finally:
        server.shutdown()
        server.server_close()
    assert hashlib.sha256(built["gate_path"].read_bytes()).hexdigest() == before
