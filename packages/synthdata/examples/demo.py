"""Scrub one email with synthdata and print both synthetic versions.

Run from packages/synthdata:

    uv run --extra fake --extra presidio python examples/demo.py

Pass your own text file to scrub it instead of the built-in sample:

    uv run --extra fake --extra presidio python examples/demo.py path/to/email.txt
"""

from __future__ import annotations

import sys
from pathlib import Path

from synthdata import (
    DictEntry,
    DictionaryDetector,
    PatternDetector,
    build_index,
    check,
    detect,
    fake,
    placeholders,
)
from synthdata import presidio as presidio_mod

SAMPLE = """From: Vogt, Farid <farid.vogt@acme.test>
To: Krause, Petra <petra.krause@acme.test>
Subject: Updated bank details for invoice 4471

Hi Petra,

please use our new account IBAN DE89 3704 0044 0532 0130 00 for invoice 4471.
Call me on +49 471 4319-38 if anything is unclear. Our VAT ID is DE815263741.

Regards
Farid

Acme Trading GmbH, Am Wattkai 12, 26386 Wilhelmshaven, HRB 43217
"""

# Known people and their addresses. `owner` links an email to its person, so the fake
# address is built from the fake name.
ENTRIES = [
    DictEntry("PERSON", "Vogt, Farid", canonical_id="farid"),
    DictEntry("EMAIL", "farid.vogt@acme.test", canonical_id="farid-mail", owner="farid"),
    DictEntry("PERSON", "Krause, Petra", canonical_id="petra"),
    DictEntry("EMAIL", "petra.krause@acme.test", canonical_id="petra-mail", owner="petra"),
    DictEntry("ORG", "Acme Trading GmbH", canonical_id="acme"),
]


def main() -> int:
    text = Path(sys.argv[1]).read_text(encoding="utf-8") if len(sys.argv) > 1 else SAMPLE
    detectors = [DictionaryDetector(ENTRIES), PatternDetector()]
    if presidio_mod.available():
        detectors.append(presidio_mod.PresidioDetector())
    else:
        print(f"(Presidio off: {presidio_mod.unavailable_reason()})\n")

    found = detect([text], detectors, scope_key="demo-thread", langs=["en"])
    spans, emap = found.spans[0], found.entity_map
    templated = placeholders(text, spans, emap).text
    faked = fake(text, spans, emap, seed="demo-v1").text

    print("=== ORIGINAL ===\n" + text)
    print("=== TEMPLATED (placeholders) ===\n" + templated)
    print("=== FAKE VALUES (same output every run) ===\n" + faked)

    print("=== ENTITIES ===")
    for span in sorted(spans, key=lambda s: s.start):
        print(f"  {span.type:<12} {text[span.start:span.end]!r}  [{span.detector}]")

    gate = check([templated, faked], build_index([text], entity_map=emap))
    print("\n=== LEAKAGE CHECK ===")
    print("  PASS" if gate.passed else f"  FAIL {gate.codes} {gate.by_type}")
    return 0 if gate.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
