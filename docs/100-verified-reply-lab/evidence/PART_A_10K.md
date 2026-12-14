# Part A at corpus scale: 10k tier evidence

**Feature:** [spec](../../../specs/003-verified-reply-lab/spec.md) User Story 16 ·
**Tasks:** T037-T045 · **Run date:** 2026-12-13 · **Owner approval:** the owner approved the 10k
download for this run.

Commands start in `workshops/100-verified-reply-lab/`. All outputs are under the git-ignored
`artifacts/` folder; nothing from the corpus is committed.

## Corpus and attribution

Sinabis GmbH (2026). *Sinabis Oil – Synthetic Email Dataset*.
https://huggingface.co/datasets/sinabis-group/sinabis-10k-synthetic-emails, revision
`4b8e73e28074c94b9c70934501bee1ed8c98e395`, licensed CC BY 4.0. All people and companies are
fictional; content was written by language models.

| Item | Value |
|---|---|
| File | `data/train-00000-of-00001.parquet`, 7,133,232 bytes (the "about 76 MB" figure is repository storage, not the Parquet size) |
| SHA-256 (pinned; LFS object ID of the pinned tree) | `4c016783ff5f69211f869448d8d87f24044e055deed0304d48793401383f4175`, verified after download and again before every build |
| Rows | 10,100 (0 `duplicate_of` copies in this tier; 369 name-only senders) |
| Date range | 2024-01-02 to 2024-02-12 (UTC) |
| Languages (rows) | en 5,600 · de 2,618 · fr 1,052 · it 830 |
| Other tiers pinned in the registry | 1k `cb5225000e9afc08dbca839f7ecd768178be4ba8`, 100k `c2bfc90f30da0ea99491a07938830882e07c31fe`, 1m `147b6c501c2910fb06626b9bbb9f109e1c2a6340` (read from the Hugging Face API on 2026-12-13) |

## Measured timings

Host: AMD Ryzen 9 7900X (12 cores), 63 GB RAM, Windows, Python 3.13.14, pyarrow 22.0.0; CPU only,
no AI calls. Wall-clock time of each `uv run vrl ...` command, including `uv` start-up. This is a
desktop-class CPU, faster than a typical laptop; SC-023 targets a laptop.

| Step | Command | Wall time | Result |
|---|---|---:|---|
| Fetch | `uv run vrl corpus fetch --tier 10k --approve-download` | 1.4 s first download; 0.3 s re-run (file present, hash re-verified) | size printed first, SHA-256 verified, manifest written |
| Build | `uv run vrl mailbox build --tier 10k --with-overlay` | 2.8 s (scan 0.33 s, normalize and store 1.94 s) | 170 owners, 26,948 Inbox items (including 240 overlay), 9,731 Sent items |
| Owners | `uv run vrl mailbox owners --tier 10k` | 0.3 s | owners with role, department, story role, counts, window |
| Export | `uv run vrl mailbox export --tier 10k --owner lucas --format eml` | 0.8-1.2 s | `artifacts/mailboxes/10k/carl.keller/`: after routing, `Inbox/` 109, `Sent/` 19, `Calendar/` 2, `Circulars/` 6 `.eml` files (mbox also tested) |
| Route | `uv run vrl intake route --tier 10k` (W1) | 19.8 s | 26,948 decisions for 170 owners |
| Savings | `uv run vrl intake savings --tier 10k` | 1.9 s (1.6 s in process) | totals reconcile; well under the SC-023 target of 5 minutes |
| Evaluate | `uv run vrl intake evaluate --tier 10k` (W1) | 1.8 s | overlay 240/240 correct, per language |
| Sample | `uv run vrl intake label --tier 10k --sample-only` | 0.4 s | 818 messages, 96 strata, seed 20261213 |

The gate store `artifacts/intake/10k/gate.sqlite3` is 153 MB (facts plus one body copy per
mailbox item).

## Mailboxes and story-role mapping

Inbox = messages where the person is in To or CC; Sent = messages they sent; only inside each
person's active window (first to last sent message); duplicate copies (`duplicate_of`, and repeated
Message-IDs per owner) removed. Sent mail is stored beside the gate's table and is never routed.
A person's role is the most frequent role line in their own sent signatures (text before any
quoted history), matched against the generator's `ROLE_LABELS` in en/de/fr/it
(`docs/generation/company.json` of the pinned 1M revision); ties across departments are reported
as ambiguous, never guessed.

| Story role | Department | Mapped person (most sent mail in department) | Role line | Inbox | Sent | Active window |
|---|---|---|---|---:|---:|---|
| lucas | IT & Digitalisation | `carl.keller` | Cybersecurity Analyst | 117 | 19 | 2024-01-04 to 2024-01-26 |
| daniel | Finance & Controlling | `valentin.ludwig` | Financial Analyst | 183 | 68 | 2024-01-02 to 2024-01-31 |
| marcus | Legal & Compliance | `oskar.werner` | Contract Lawyer | 446 | 125 | 2024-01-03 to 2024-02-05 |
| jordan-lee | Human Resources | `walter.seidel` | Head of HR | 957 | 327 | 2024-01-02 to 2024-02-01 |
| priya | Sales & Trading | `ben.mayer` | Head of Trading | 1,174 | 442 | 2024-01-02 to 2024-02-06 |

Inbox counts include 48 overlay messages per mapped owner, dated inside each owner's active
window; overlay languages rotate over en/de/fr/it. No story role is unmapped. Of 129
internal owners, 33 have no parsable role line (for example the functional mailboxes `hr-admin`,
`hse-team`, `it.support`, and the address spelling variant `ingowitt`); they are listed as
`unparsed_internal_roles` in `artifacts/intake/10k/mailboxes.json` with department `unknown`.

## Rules used for corpus owners

No corpus owner has approved rules, so routing used `mailboxes.default_corpus_ruleset(owner)`
(version 1; a workshop default, not an owner's reviewed sign-off):

- trusted: `sinabis-oil.com` without subdomains; folders `Circulars` and `Calendar`;
- `internal-colleagues`: trusted sender, organization kind `internal`, auth `pass` → drafting;
- `broadcast-circulars`: more than 8 recipients → file to Circulars;
- `calendar-file`: calendar marker → file to Calendar;
- limits: at most 5 admitted messages per sender per hour (the overlay baseline in
  `fixtures/overlay/README.md`, so the flood template's expectations hold); allowed attachment
  types `pdf` and `ics`;
- everything else (group companies, suppliers, customers, authorities, unknown and name-only
  senders) routes human by default. Built-in protections and markers apply first.

## Routing (all 170 owners)

| Route | Messages |
|---|---:|
| drafting | 22,652 |
| summary | 0 |
| file | 2,115 |
| hold | 256 (125 overlay flood + 131 corpus messages over the per-sender rate) |
| human | 1,915 |
| quarantine | 10 (overlay only) |
| **Total** | **26,948** |

For the mapped owners, the share of received mail reaching the AI ranges from 55.6%
(`carl.keller`) to 82.0% (`walter.seidel`).

## Savings (all figures estimated)

Method: `tokens = ceil((len(subject) + len(body)) / 4.0) + 300` per received message (same ratio
for en/de/fr/it); bodies include quoted history. Prices in
`policies/intake/price-scenarios.v1.json` are **illustrative**: low 0.15 USD and high 3.00 USD per
million input tokens.

| Policy | Messages to AI | Estimated input tokens | Cost, low (USD, estimated) | Cost, high (USD, estimated) |
|---|---:|---:|---:|---:|
| Send everything | 26,948 | 27,717,753 | 4.1577 | 83.1533 |
| Gate first | 22,652 | 24,297,518 | 3.6446 | 72.8926 |
| Avoided | 4,296 (15.9%) | 3,420,235 (12.3%) | 0.5130 | 10.2607 |

By language (messages, send everything → gate first): en 14,704 → 12,367; de 7,193 → 6,043;
fr 2,642 → 2,234; it 2,409 → 2,008. By organization kind: internal 25,187 → 22,652; group
850 → 0; supplier 585 → 0; external-unknown 309 → 0; customer 14 → 0; authority 3 → 0. Every
breakdown (owner, month, language, organization kind, route) sums to the totals; reconciliation
`ok`.

**Missed mail:** 0 of 25 overlay messages expected to be admitted were kept from the AI;
unexpected admissions 0. Only the 240 overlay messages have expectations; the other 26,708 corpus
messages are **unlabelled** and are counted neither as correct nor as missed.

## Evaluation

`uv run vrl intake evaluate --tier 10k`: overlay 240/240 correct (de 60, en 59, fr 61, it 60);
protected leaks 0, automated mail drafted 0, impersonation admitted 0, missed mail 0. Overlay
languages rotate per owner and message, so each protection is exercised in every language.

The labelled sample (818 of the 2,637 received corpus messages of the five mapped owners; strata
owner × organization kind × language × single/thread/meeting; seed 20261213) is drawn but **not
labelled**: `fixtures/labels/sinabis-10k.json` does not exist yet. A human must write the labels
with `uv run vrl intake label --tier 10k --as "Name"`, which shows facts and text but never the
gate's route. Until then SC-021 and SC-024 are unverified for corpus mail and quickstart scenario
17 is pending.

## Caveats

- Every cost and token figure is **estimated** from character counts and illustrative prices; no
  calibration was run (`--calibrate` reports "not configured").
- Corpus authentication is **simulated** (`pass` for organization-table domains, `none` for
  name-only senders); the corpus has no real authentication results.
- Routing quality on corpus mail is unmeasured until humans label the sample. The high admitted
  share reflects the default rule set's trust in internal colleagues, not a judgment that the mail
  should be drafted.
- Overlay expectations were written for the overlay baseline rules; they hold under the default
  corpus rule set because it trusts the same domain and uses the same per-sender limit.
- Savings count received mail per mailbox, so a message sent to three owners is three AI inputs
  under each policy; duplicate copies are excluded.
- Timings come from one run on a desktop CPU and include `uv` start-up.
