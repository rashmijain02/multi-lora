"""synthdata: detectors, consistency, rendering, determinism, leakage (offline)."""

from __future__ import annotations

import importlib
import subprocess
import sys

import pytest

from synthdata import (
    DictEntry,
    DictionaryDetector,
    EntityMap,
    PatternDetector,
    build_index,
    check,
    detect,
    fake,
    faker_available,
    iban_valid,
    placeholders,
)
from synthdata import presidio as sp

DOM = "acme.test"
ENTRIES = [
    DictEntry("PERSON", "Vogt, Farid", canonical_id=f"farid.vogt@{DOM}"),
    DictEntry("EMAIL", f"farid.vogt@{DOM}", canonical_id=f"farid.vogt@{DOM}",
              owner=f"farid.vogt@{DOM}"),
    DictEntry("PERSON", "Kerstin Thode", canonical_id=f"kerstin.thode@{DOM}"),
    DictEntry("EMAIL", f"kerstin.thode@{DOM}", canonical_id=f"kerstin.thode@{DOM}",
              owner=f"kerstin.thode@{DOM}"),
    DictEntry("PERSON", "Müller, Jürgen", canonical_id=f"juergen.mueller@{DOM}"),
    DictEntry("ORG", "Acme Oil & Gas GmbH", aliases=("Acme",), canonical_id="acme"),
    DictEntry("DOMAIN", DOM, canonical_id=DOM),
]
needs_faker = pytest.mark.skipif(not faker_available(), reason="fake extra not installed")


def _detect(texts, langs=None, key="scope-1", detectors=None):
    detectors = detectors or [DictionaryDetector(ENTRIES), PatternDetector()]
    return detect(texts, detectors, scope_key=key, langs=langs)


def _types(spans):
    return [(s.type, s.text) for s in spans]


def test_dictionary_last_first_first_last_diacritics_and_signoff():
    text = ("From: Vogt, Farid <farid.vogt@acme.test>\n\nHi Kerstin,\n\nI met Juergen? no, "
            "MULLER, JURGEN and kerstin thode.\n\nRegards\nFarid")
    d = _detect([text])
    found = _types(d.spans[0])
    assert ("PERSON", "Vogt, Farid") in found
    assert ("PERSON", "MULLER, JURGEN") in found  # case and diacritics folded
    assert ("PERSON", "kerstin thode") in found
    assert ("PERSON", "Kerstin") in found  # first name of a person seen in the scope
    assert ("PERSON", "Farid") in found  # first-name sign-off
    keys = {s.text: s.key for s in d.spans[0]}
    assert keys["Farid"] == keys["Vogt, Farid"] == f"PERSON:farid.vogt@{DOM}"
    assert keys["Kerstin"] == keys["kerstin thode"]


def test_email_owner_makes_first_name_linkable():
    d = _detect(["To: kerstin.thode@acme.test\n\nHello Kerstin, see you."])
    assert ("PERSON", "Kerstin") in _types(d.spans[0])
    email = d.entity_map.get(f"EMAIL:kerstin.thode@{DOM}")
    assert email.link == f"PERSON:kerstin.thode@{DOM}"


@pytest.mark.parametrize("text,type_,value", [
    ("Call +49 471 4319-38 today", "PHONE", "+49 471 4319-38"),
    ("Tel. 0471 4319-38.", "PHONE", "0471 4319-38"),
    ("Appelez le +33 1 42 68 53 00", "PHONE", "+33 1 42 68 53 00"),
    ("IBAN: DE89 3704 0044 0532 0130 00", "IBAN", "DE89 3704 0044 0532 0130 00"),
    ("BIC: COBADEFFXXX", "BIC", "COBADEFFXXX"),
    ("USt-IdNr. DE815263741", "VAT_ID", "DE815263741"),
    ("Partita IVA IT12345678901", "VAT_ID", "IT12345678901"),
    ("Amtsgericht Wilhelmshaven, HRB 43217", "REGISTER_ID", "HRB 43217"),
    ("Write to a.b@example.org now", "EMAIL", "a.b@example.org"),
    ("see https://portal.acme.test/path?x=1.", "URL", "https://portal.acme.test/path?x=1"),
    ("www.sinabis-oil.com", "DOMAIN", "www.sinabis-oil.com"),
    ("Am Wattkai 12, 26386 Wilhelmshaven", "ADDRESS", "Am Wattkai 12"),
    ("Am Wattkai 12, 26386 Wilhelmshaven", "ADDRESS", "26386 Wilhelmshaven"),
    ("12 rue de la Paix, Paris", "ADDRESS", "12 rue de la Paix"),
    ("Via Roma 5, Milano", "ADDRESS", "Via Roma 5"),
    ("Rechnung Nr. 2024-118 offen", "ID", "2024-118"),
    ("ticket INC-20431 closed", "ID", "INC-20431"),
])
def test_pattern_detectors(text, type_, value):
    d = _detect([text], detectors=[PatternDetector()])
    assert (type_, value) in _types(d.spans[0])


def test_dates_and_amounts_are_kept():
    text = "On 2024-01-15 at 14h00 we paid EUR 1.250,00 (12.03.2024) for 3 pumps."
    assert _detect([text], detectors=[PatternDetector()]).spans[0] == []


def test_iban_checksum():
    assert iban_valid("DE89 3704 0044 0532 0130 00")
    assert not iban_valid("DE00 0000 0000 0000 0000 00")
    d = _detect(["IBAN DE00 0000 0000 0000 0000 00"], detectors=[PatternDetector()])
    assert d.entity_map.get("IBAN:DE00000000000000000000").attrs["valid"] is False


def test_thread_consistent_numbering():
    d = _detect(["From: Vogt, Farid\nHi Kerstin Thode", "Kerstin, ask Farid Vogt. Vogt, Farid"])
    p1 = placeholders("From: Vogt, Farid\nHi Kerstin Thode", d.spans[0], d.entity_map).text
    p2 = placeholders("Kerstin, ask Farid Vogt. Vogt, Farid", d.spans[1], d.entity_map).text
    assert p1 == "From: {PERSON_1}\nHi {PERSON_2}"
    assert p2 == "{PERSON_2}, ask {PERSON_1}. {PERSON_1}"


@needs_faker
def test_fake_is_deterministic_consistent_and_linked():
    text = ("From: Vogt, Farid <farid.vogt@acme.test>\nHi Kerstin,\nRegards\nFarid\n"
            "Acme Oil & Gas GmbH")
    outs = []
    for _ in range(2):
        d = _detect([text, "Farid Vogt wrote to kerstin.thode@acme.test"], langs=["de", "de"])
        outs.append([fake(t, s, d.entity_map, seed="x").text
                     for t, s in zip([text, "Farid Vogt wrote to kerstin.thode@acme.test"],
                                     d.spans, strict=True)])
    assert outs[0] == outs[1]
    first_text, second = outs[0]
    head = first_text.splitlines()[0]
    last, first = head.removeprefix("From: ").split(" <")[0].split(", ")
    assert f"\n{first}\n" in first_text  # the sign-off uses the same fake first name
    assert second.startswith(f"{first} {last} wrote")
    email = head.split("<")[1].rstrip(">")
    assert email.endswith(".example") and email.split("@")[0].replace(".", "").isascii()
    assert "Vogt" not in first_text and "Farid" not in first_text
    other = _detect([text], langs=["de"], key="scope-2")
    assert fake(text, other.spans[0], other.entity_map, seed="x").text != first_text


@needs_faker
@pytest.mark.parametrize("lang", ["en", "de", "fr", "it"])
def test_fake_locales_and_fictional_iban(lang):
    text = "IBAN DE89 3704 0044 0532 0130 00 from Vogt, Farid"
    d = _detect([text], langs=[lang])
    out = fake(text, d.spans[0], d.entity_map, seed="s").text
    iban = out.split("IBAN ")[1].split(" from")[0]
    assert iban.startswith("DE00 TEST") and not iban_valid(iban)
    assert len(iban) == len("DE89 3704 0044 0532 0130 00")


def test_leakage_catches_planted_survivors():
    source = "From: Vogt, Farid\nCall me on +49 471 4319-38.\nRegards\nFarid"
    d = _detect([source])
    good = placeholders(source, d.spans[0], d.entity_map).text
    index = build_index([source], entity_map=d.entity_map)
    assert check([good], index).passed
    planted = check([good + "\nPS: Vogt says hi", good + "\n+49 (471) 431938"], index)
    assert planted.codes["PROTECTED_STRING_SURVIVED"] == 2
    assert planted.by_type == {"PERSON": 1, "PHONE": 1}


def test_leakage_copying_codes_mirror_workshop_9():
    src = "one two three four five six seven eight nine ten eleven twelve thirteen"
    index = build_index([src], scan_patterns=False)
    result = check([src], index, copying=True)
    assert {"EXACT_DUPLICATE", "SOURCE_SPAN_COPIED", "SOURCE_SHINGLE_OVERLAP"} <= set(
        result.codes)
    assert check(["completely different words here"], index, copying=True).passed


def test_entity_table_hides_originals_by_default():
    d = _detect(["From: Vogt, Farid"])
    assert "originals" not in d.entity_map.table()[0]
    assert d.entity_map.table(include_originals=True)[0]["originals"] == ["Vogt, Farid"]


def test_base_install_imports_without_extras():
    code = ("import sys; sys.modules['faker'] = None; sys.modules['presidio_analyzer'] = None; "
            "import synthdata, synthdata.presidio as p; "
            "assert not synthdata.faker_available(); assert p.unavailable_reason()")
    subprocess.run([sys.executable, "-c", code], check=True)


def test_presidio_skips_non_english_and_reports_it():
    emap = EntityMap("s")
    assert sp.PresidioDetector().find("Hallo Herr Schmidt", lang="de", scope=emap) == []
    assert emap.stats["presidio_skipped_non_english"] == 1


@pytest.mark.presidio
@pytest.mark.skipif(not sp.available(), reason="presidio extra or model not installed")
def test_presidio_finds_english_names_and_high_risk():
    d = _detect(["Please ask John Smith in London about it."],
                detectors=[sp.PresidioDetector()], langs=["en"])
    assert "PERSON" in {s.type for s in d.spans[0]}
    assert sp.high_risk_codes(["IBAN DE89 3704 0044 0532 0130 00"]) == {"PII_IBAN_CODE": 1}
    assert sp.high_risk_codes(["IBAN DE89 3704 0044 0532 0130 00"],
                              ignore={"DE89 3704 0044 0532 0130 00"}) == {}


def test_presidio_unavailable_is_reported_cleanly(monkeypatch):
    monkeypatch.setitem(sys.modules, "presidio_analyzer", None)
    importlib.reload(sp)
    try:
        assert "not installed" in sp.unavailable_reason()
        assert not sp.PresidioDetector.available()
    finally:
        monkeypatch.undo()
        importlib.reload(sp)


def test_city_from_postcode_line_is_scrubbed_where_it_stands_alone():
    text = "Am Wattkai 12, 26386 Wilhelmshaven. Registered office: Wilhelmshaven."
    d = _detect([text], detectors=[DictionaryDetector(ENTRIES), PatternDetector()])
    out = placeholders(text, d.spans[0], d.entity_map).text
    assert "Wilhelmshaven" not in out and "{LOCATION_1}" in out
    assert check([out], build_index([text], entity_map=d.entity_map)).passed


def test_names_never_match_across_lines_and_composed_names_are_found():
    text = "Thanks,\nKerstin\n\n-- \nThode\n\nBoard: Dr. Farid Thode, Jürgen Vogt; Herr Gruber"
    d = _detect([text])
    found = _types(d.spans[0])
    assert ("PERSON", "Kerstin\n\n-- \nThode") not in found
    assert ("PERSON", "Farid Thode") in found  # known first name + known last name
    assert ("PERSON", "Jürgen Vogt") in found
    assert ("PERSON", "Gruber") in found  # titled name


def test_phone_rewritten_in_national_format_is_caught():
    source = "Call +49 471 4319-38."
    d = _detect([source])
    index = build_index([source], entity_map=d.entity_map)
    assert check(["Call 0471 431938."], index).by_type == {"PHONE": 1}


def test_known_value_is_replaced_where_a_detector_missed_it():
    d = _detect(["Regards\nFarid Vogt", "Farid Vogt approved it."],
                detectors=[PatternDetector()])
    assert ("PERSON", "Farid Vogt") in _types(d.spans[1])
    assert d.spans[1][0].detector == "propagate"


def test_name_parts_are_matched_in_their_original_case():
    source = "Regards\nRose Hose"
    d = _detect([source], detectors=[PatternDetector()])
    index = build_index([source], entity_map=d.entity_map)
    assert check(["a hose and a rose"], index).passed
    assert check(["Rose said hi"], index).by_type == {"PERSON": 1}
    folded = build_index([source], entity_map=d.entity_map, case_sensitive_words=False)
    assert not check(["a hose"], folded).passed  # Workshop 9 semantics


def test_first_last_address_names_its_owner_even_in_lower_case():
    d = _detect(["To: ruth.becker@other.test\n\nhey ruth, will you join? Ruth agreed."])
    found = _types(d.spans[0])
    assert ("PERSON", "ruth") in found and ("PERSON", "Ruth") in found
    assert ("PERSON", "will") not in found  # common words stay
    email = d.entity_map.get("EMAIL:ruth.becker@other.test")
    assert email.link == "PERSON:ruth becker"


def test_role_mailboxes_are_not_people():
    d = _detect(["To: compliance.office@other.test\n\nthe compliance review is done"])
    assert [t for t in _types(d.spans[0]) if t[0] == "PERSON"] == []


SPLIT = [  # one person under two spellings and ids; "Frank" is also a first name
    DictEntry("PERSON", "Xenia Frank", canonical_id="p-a"),
    DictEntry("PERSON", "Frank, Xenia", canonical_id="p-b"),
    DictEntry("EMAIL", "xenia.frank@acme.test", canonical_id="xenia.frank@acme.test",
              owner="p-b"),
    DictEntry("PERSON", "Frank Miller", canonical_id="p-c"),
    DictEntry("EMAIL", "frank.miller@acme.test", canonical_id="frank.miller@acme.test",
              owner="p-c"),
    DictEntry("ORG", "Acme Oil & Gas GmbH", canonical_id="acme"),
    DictEntry("DOMAIN", "acme.test", canonical_id="acme.test", owner="acme"),
]


@needs_faker
def test_last_first_name_that_is_also_a_first_name_stays_linked_to_its_email():
    from synthdata.render import FakeRenderer, email_local, linkage_mismatches

    text = ("From: Frank, Xenia <xenia.frank@acme.test>\nCc: Frank Miller "
            "<frank.miller@acme.test>\n\nHi Xenia, ask Frank.\nAcme Oil & Gas GmbH, acme.test")
    d = detect([text], [DictionaryDetector(SPLIT), PatternDetector()], scope_key="s")
    r = FakeRenderer(d.entity_map, seed="x")
    out = fake(text, d.spans[0], d.entity_map, renderer=r).text
    head = out.splitlines()[0].removeprefix("From: ")
    last, rest = head.split(", ", 1)
    first, email = rest.split(" <")
    local, domain = email.rstrip(">").split("@")
    assert local == email_local(first, last)
    assert linkage_mismatches(d.entity_map, r) == []
    org = r.org_name("ORG:acme")
    from synthdata.render import _slug

    assert domain == f"{_slug(org)}.example" and f", {domain}" in out  # domain follows the org


@needs_faker
def test_every_linked_email_uses_its_person_fake_name():
    from synthdata.render import FakeRenderer, linkage_mismatches

    texts = ["From: Frank, Xenia <xenia.frank@acme.test>\nTo: Xenia Frank, Farid Vogt "
             "<farid.vogt@acme.test>, kerstin.thode@acme.test\n\nHi Kerstin, Xenia here.",
             "To: Müller, Jürgen <juergen.mueller@acme.test>; ruth.becker@other.test",
             "Cc: Frank Miller <frank.miller@acme.test>\nRegards\nFarid"]
    checked = 0
    for i, text in enumerate(texts):
        d = detect([text], [DictionaryDetector(ENTRIES + SPLIT), PatternDetector()],
                   scope_key=f"s{i}")
        r = FakeRenderer(d.entity_map, seed="x")
        fake(text, d.spans[0], d.entity_map, renderer=r)
        assert linkage_mismatches(d.entity_map, r) == []
        checked += sum(1 for e in d.entity_map.entities.values() if e.type == "EMAIL" and e.link)
    assert checked >= 5
