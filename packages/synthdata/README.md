# synthdata

`synthdata` is a shared, domain-free library for finding personal data in text. It turns that
data into typed placeholders or into consistent fake values, and then checks that nothing
original survived. Any workshop in this repository can use it. It contains no knowledge of a
particular dataset: callers pass their own dictionaries of known names, addresses, and
organizations.

## API overview

| Module | What it does |
|---|---|
| `synthdata.detect` | `Span`, `DictEntry`, and `Detector` (a protocol). `DictionaryDetector` matches known values; `PatternDetector` uses the standard library. `detect(texts, detectors, scope_key=..., langs=...)` merges overlapping spans by priority (dictionary > pattern > Presidio, then longest). |
| `synthdata.entities` | `EntityMap`: one numbering per scope, such as a conversation. The same entity always gets the same placeholder index. It links a name to an e-mail address through `DictEntry.owner`, and links a bare first name to a person seen earlier in the scope. |
| `synthdata.render` | `placeholders(text, spans, entity_map)` produces `{PERSON_1}`, `{EMAIL_2}`, and so on. `fake(text, spans, entity_map, seed=..., locale_for=...)` produces deterministic Faker values. Both return the new text plus the replacement spans, for highlighting. |
| `synthdata.leakage` | `build_index(sources, entity_map=...)` and `check(outputs, index, copying=..., ignore=...)` return reason codes and counts only. |
| `synthdata.presidio` | `PresidioDetector` (English only), `available()`, `unavailable_reason()`, `high_risk_codes(texts, ignore=...)`, and `source_entities(texts)`. |
| `synthdata.report` | Manifest helpers: `Tally` (counts by type, detector, and code), `detector_versions()`, and `presidio_status()`. They never include original values. |

Entity types: `PERSON`, `EMAIL`, `PHONE`, `ORG`, `DOMAIN`, `URL`, `IBAN`, `BIC`, `VAT_ID`,
`REGISTER_ID`, `ADDRESS`, `LOCATION`, `ID`. Dates and amounts are deliberately not detected.

```python
from synthdata import DictEntry, DictionaryDetector, PatternDetector, detect, placeholders
from synthdata import build_index, check, fake

entries = [DictEntry("PERSON", "Vogt, Farid", canonical_id="farid@acme.test"),
           DictEntry("EMAIL", "farid@acme.test", canonical_id="farid@acme.test",
                     owner="farid@acme.test")]
texts = ["From: Vogt, Farid <farid@acme.test>\n\nCall +49 471 4319-38.\nRegards\nFarid"]
found = detect(texts, [DictionaryDetector(entries), PatternDetector()], scope_key="thread-1",
               langs=["en"])
templated = placeholders(texts[0], found.spans[0], found.entity_map).text
faked = fake(texts[0], found.spans[0], found.entity_map, seed="v1").text   # needs [fake]
gate = check([templated], build_index(texts, entity_map=found.entity_map))
assert gate.passed, gate.codes
```

## Extras and offline guarantees

| Install | Contents |
|---|---|
| base | Standard library only. Covers detection with dictionaries and patterns, placeholders, and leakage checks. |
| `fake` | `faker==40.69.0`. Fake values are seeded from `seed + scope_key + entity key`, so they are byte-identical across runs. Locales are `en_GB`, `de_DE`, `fr_FR`, and `it_IT`. |
| `presidio` | `presidio-analyzer==2.2.366` and `en-core-web-sm==3.8.0`. The spaCy model wheel is pinned in `[tool.uv.sources]` and downloaded only at setup time. |

- Nothing downloads at runtime. `presidio.unavailable_reason()` is checked before anything
  loads, so Presidio's own model download is never reached.
- Only the listed recognizers are registered. Presidio's e-mail and URL recognizers are
  excluded because `tldextract` may fetch the public-suffix list over the network.
  `PatternDetector` covers e-mail addresses and URLs instead.
- Fake domains use `.example` (RFC 2606).
- A fake IBAN keeps the original country code but uses check digits `00` (never valid) and the
  bank code `TEST`. Workshop 9 never fakes bank details, so this choice is new here.

From this folder:

```powershell
uv sync --extra fake --extra presidio
uv run --extra fake --extra presidio pytest -q
uv run ruff check .
```

## Using it from a workshop

Workshops depend on the library by path, the same way Workshop 9 depends on Workshop 4. In the
workshop's `pyproject.toml`:

```toml
[project.optional-dependencies]
privacy = ["synthdata[fake,presidio]"]

[tool.uv.sources]
synthdata = { path = "../../packages/synthdata", editable = true }
en-core-web-sm = { url = "https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl" }
```

Import `synthdata` lazily, so the workshop's base install still works without the extra. The
workshop is responsible for building the dictionary entries from its own data.

## Provenance

The design follows Workshop 9's synthetic-data pipeline:
[`docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md`](../../docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md)
and `workshops/090-prompt-evolution-lab/replyops/{pii.py,leakage.py,validation.py,synthesis.py}`.
That includes the offline Presidio setup and the high-risk codes (`PII_<ENTITY>`). It also
includes the leakage constants (12-token spans, 5-token shingles, Jaccard 0.30, protected
strings of at least 3 characters) and the reason codes (`PROTECTED_STRING_SURVIVED`,
`SOURCE_SPAN_COPIED`, `SOURCE_SHINGLE_OVERLAP`, `EXACT_DUPLICATE`, `RARE_SOURCE_TOKEN`). The code
is reimplemented here, not imported.

## Limitations

- Presidio coverage is English-only. `PresidioDetector` returns nothing for other languages and
  counts each skip in `entity_map.stats["presidio_skipped_non_english"]`. For other languages,
  callers must report that they rely on dictionaries and patterns.
- Detection and leakage checks are heuristic string matching. A clean result is not proof of
  anonymity: unknown names in non-English text, paraphrases, and homoglyphs outside the small
  map can slip through. Human review stays necessary.
- Postal-address and reference-number patterns are best-effort and tuned for European formats.
