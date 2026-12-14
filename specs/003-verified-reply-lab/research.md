# Phase 0 Research: Verified Reply Lab, Part A (intake gate) at corpus scale

**Feature:** [spec.md](spec.md) · **Plan:** [plan.md](plan.md) · **Date:** 2026-12-13

Each entry records a decision, why it was chosen, and what else was considered. Facts about the
corpus were read on 2026-12-13 from its dataset card, file listing, generator configuration, and
sample rows; nothing was downloaded. Anything not yet measured is marked **unverified**.

## R1. Scale corpus and tiers

**Decision:** Use *Sinabis Oil – Synthetic Email Dataset* (Sinabis GmbH, 2026, CC BY 4.0) as the
opt-in scale corpus, read from its Parquet files. Tiers: 1k, 10k, 100k editions (continuous time
windows of the same corpus) and the full 1M edition, each pinned to an exact revision.

| Tier | Dataset | Rows | Parquet size | Pinned revision |
|---|---|---:|---:|---|
| `1k` | `sinabis-group/sinabis-1k-synthetic-emails` | about 1k | small | pin at implementation (unverified) |
| `10k` | `sinabis-group/sinabis-10k-synthetic-emails` | 10,100 | about 76 MB repo storage | `4b8e73e28074c94b9c70934501bee1ed8c98e395` |
| `100k` | `sinabis-group/sinabis-100k-synthetic-emails` | about 100k | unverified | pin at implementation |
| `1m` | `sinabis-group/sinabis-1m-synthetic-emails` | 1,251,102 (1,238,894 unique) | 881 MB in 13 files | `147b6c501c2910fb06626b9bbb9f109e1c2a6340` |

**Rationale:** Parquet rows already hold every routing fact (sender, recipients, CC, date, language,
thread links, calendar method, attachment metadata, word and byte counts, duplicate marker) plus
`text` and `body`. The 8.25 GB `.eml` ZIP is unnecessary for routing or savings. The 10k tier is the
default learner tier: big enough to show real proportions, small enough for a laptop.

**Alternatives:** the `.eml` ZIP (13 GB unpacked; slow on NTFS with 1.25M small files, not needed);
the 10M "Green Energy" corpus (29 languages; too large for a workshop default); the existing
2,103-email persona dataset (no headers, threads, or noise; kept for Part B).

**Known limits (from the card):** no spam, phishing, lookalike attacks, authentication headers,
one-time codes, password resets, bounces, automatic replies, list markers, or CI/CD mail; about 4%
of messages have names without addresses; about 1% of internal addresses are spelling variants;
12,208 duplicate calendar copies (`duplicate_of`); 127 emails dated late 2017. Content was written by
language models (Qwen 3.6 variants and DeepSeek V4 Flash) with rule-based calendar emails.

## R2. Download, integrity, and attribution

**Decision:** `vrl corpus fetch --tier <t>` downloads only the Parquet files of the pinned revision
using the standard library over HTTPS, verifies each file's SHA-256 against the LFS object ID
published in the dataset's file tree for that revision, and writes a corpus manifest (tier,
revision, files, sizes, hashes, attribution text, fetch time). It refuses to run without
`--approve-download` and prints the total size first. Output goes to the git-ignored
`artifacts/corpus/<tier>/`.

**Rationale:** Constitution gates require explicit owner permission for network-dependent
preparation; pinning plus hash checks makes runs reproducible; no new download dependency.

**Alternatives:** `huggingface_hub` or `datasets` (heavier dependency tree; less transparent
integrity record); downloading at test time (violates offline-first).

## R3. Reading Parquet

**Decision:** Add `pyarrow` (Apache-2.0) as a dependency of the scale track only (optional extra
`corpus`), streaming row groups with projected columns.

**Rationale:** Streams 1.25M rows without loading 881 MB of text into memory; permissive license;
widely used.

**Alternatives:** `polars` (MIT, fast, but a second dataframe model to teach); `duckdb` (MIT,
excellent, but adds SQL engine semantics to the lesson); pure-Python Parquet readers (too slow).

## R4. Message facts and storage

**Decision:** Normalize every message (corpus, overlay, mini-mailbox) into one **message facts**
record, stored in SQLite (`artifacts/intake/<tier>/gate.sqlite3`): identifiers, mailbox owner,
folder, date, language, sender address/name/domain, recipients, CC counts and external flags,
thread position and links, calendar method, attachment types, list/bulk/automatic markers,
authentication result, quoted-history flag, overlay/scenario tags, size metrics. Message bodies are
kept separately and read only when a message is admitted or a human opens it.

**Rationale:** Routing reads facts, not prose; this keeps the gate deterministic and fast, and makes
"what the AI saw" auditable. SQLite is in the standard library and already used by the ledger.

**Alternatives:** routing straight from Parquet each run (repeats normalization; harder to audit);
`.eml` files as the store (slow at 1M; still useful as an export, see R6).

## R5. Per-person mailboxes and role mapping

**Decision:** Build a mailbox for every corpus person with an address: **Inbox** = messages where
the person is in To or CC, **Sent** = messages they sent; threads keep their links; duplicates
dropped; messages outside a person's active date range (first to last sent message) are not
assigned. Story roles map to corpus people by department, using the most frequent role line in
each person's own sent signatures (for example "Head of HR"):

| Story role | Corpus department | Selection |
|---|---|---|
| Lucas (engineering) | IT & Digitalisation | Most active person whose signature role is an IT role |
| Daniel (finance) | Finance & Controlling | Most active Finance role |
| Marcus (legal) | Legal & Compliance | Most active Legal or Data Protection role |
| Jordan Lee (people operations) | Human Resources | Most active HR role |
| Priya (customer-facing) | Sales & Trading | Most active Sales or Commercial role (energy customers) |

The mapping is computed per tier, written to the corpus manifest, and shown to the learner;
ambiguous or unparsable signatures are reported, not guessed.

**Rationale:** The corpus does not publish a staff table with departments, but every generated
signature carries name, role, and company. Department-level mapping keeps the story names
meaningful without pretending a corpus person *is* Priya.

**Alternatives:** random people (loses the story); hand-picked people (not reproducible across
tiers); replacing corpus names with story names (alters the corpus; attribution confusion).

## R6. `.eml` export of mailboxes

**Decision:** `vrl mailbox export --tier <t> --owner <id> [--format eml|mbox]` writes
`artifacts/mailboxes/<tier>/<owner>/{Inbox,Sent,<filed folders>}/NNNNNN-<slug>.eml` using the
standard `email` package, preserving Message-ID, In-Reply-To, References, Date, and adding
`X-VRL-*` headers for overlay and simulated facts. Maildir is not used by default because its file
names contain `:`, which Windows does not allow.

**Rationale:** Answers "a folder per user with Inbox and Sent" directly; `.eml` opens in Outlook,
Thunderbird, and Windows Mail; small tiers export in seconds.

**Alternatives:** Maildir (portable on Linux, awkward on Windows); one mbox per folder (kept as an
option for client import).

## R7. Authentication results for corpus mail

**Decision:** The corpus has no authentication results. The builder records a **simulated**
result: `pass` for senders whose domain is one of the corpus organization domains listed in the
generator configuration (`docs/generation/company.json`), `none` for name-only senders, and the
overlay supplies `fail` and spoofed cases. Every simulated value is labelled `simulated` in the
facts and in reports.

**Rationale:** FR-029 requires authentication for trust; without a simulated stamp no corpus mail
could ever be trusted. Labelling keeps constitution principle III (truthful provenance).

**Alternatives:** treat all corpus mail as unauthenticated (gate would admit nothing; useless);
compute real DKIM (no keys; out of scope).

## R8. Categories and markers on corpus mail

**Decision:** The gate never reads model-guessed categories. It routes on deterministic facts:
markers (overlay only: list, bulk, auto-submitted, delivery-failure), sender organization
(internal, group company, supplier, authority, customer from `company.json`), recipient count
(broadcast threshold), calendar method, attachment types, thread position, and language. Corpus
"newsletters, memos, circulars, payment reminders, maintenance notices" are routed by owner rules
over those facts (for example "internal mail to more than 8 recipients goes to Circulars"); the
labelled sample measures how well such rules work. An AI may suggest a category for unlabelled
mail, but a suggestion can only make a route stricter (spec, "Where AI is used").

**Rationale:** Keeps routing explainable and reproducible, and makes the corpus's lack of markers a
teaching point rather than something silently invented.

**Alternatives:** synthesizing list headers onto corpus newsletters (alters the corpus and hides
the real difficulty); an ML classifier as the gate (violates "AI never decides").

## R9. Intake rule language and checking

**Decision:** A small typed rule language (JSON): conditions over message facts (`sender.address`
equals/in, `sender.domain` is/is-or-subdomain-of, `auth` is, `marker` present, `org.kind` is,
`recipients.count` comparisons, `lang` in, `subject.words` any-of per language, `attachment.type`
in, `calendar.method` is) combined with all/any/not, and one route. Evaluation order is "strictest
route wins" (FR-026). Checking uses Z3:

- **Protected leak:** satisfiable(rule admits ∧ message is protected) → reject with the model as a
  constructed example (FR-038).
- **Counterexamples:** string-theory constraints over `sender.address` find addresses that match a
  rule but are not exact matches of its intended domains, or vice versa (FR-037), for example
  `x@acme.example.evil.example` against a substring rule.
- **Conflicts and dead rules:** satisfiable(A ∧ B ∧ different routes) and unsatisfiable(A) (FR-039).
- **Examples:** each owner example message is evaluated; any disagreement rejects the rule (FR-038).

**Rationale:** This is the neurosymbolic core of Part A: the proposer is untrusted, the solver
proves consequences, the human approves.

**Alternatives:** regex-only rules (undecidable overlap questions in general; poor explanations);
sampling-based checks only (cannot show absence of counterexamples).

## R10. Plain-language translation

**Decision:** A translator interface proposes rules from plain language. The offline default is a
**scripted translator** with fixed fixture prompts and outputs (like the Part B scripted planner),
clearly labelled scripted. A model-backed translator is an opt-in adapter (Hermes plugin tool or a
local endpoint) that must emit the same rule JSON; its output is always checked and previewed.
Ambiguous inputs return questions, not rules (FR-040). Owners can always write rule JSON directly
(FR-055).

**Rationale:** Offline-first and truthful; keeps the model strictly in the proposer role.

**Alternatives:** require a live model (breaks offline default); grammar-only parser (does not teach
the neurosymbolic split).

## R11. Mail-client export semantics

**Decision:** Export rules route mail into folders the client understands; the AI only ever reads
the dedicated **AI-Eligible** folder. Admit rules export only when the target can express them at
least as strictly:

| Target | Exact address | Exact domain | Subdomain | List/bulk marker | Auth result |
|---|---|---|---|---|---|
| Gmail filter XML (`mailFilters.xml`) | yes (`from:` full address) | **no**: `from:@acme.example` is a search match and may include lookalikes → export enumerated addresses seen in the mailbox, or omit | no | `list:` (partial) | no |
| Outlook rule (Microsoft Graph `messageRule`) | yes (`fromAddresses`) | **no**: `senderContains` is a substring test → enumerate addresses or omit | no | `headerContains` | `headerContains` on Authentication-Results (forgeable unless the server strips it; flagged) |
| Sieve (RFC 5228 + `fileinto`) | yes (`address :all :is`) | yes (`address :domain :is`) | yes (`address :domain :matches "*.x"`) | `header :contains "List-Id"` | `header :contains` (same caveat) |

Every export carries a report of rules expressed exactly, approximated (stricter), or omitted, and a
check that applies the target's documented semantics to the mailbox and confirms no extra message
reaches AI-Eligible (FR-042/043, SC-018). Semantics are taken from each target's documentation and
community references; **live import is unverified** (spec assumption).

**Rationale:** Substring-matching clients would turn a careful domain rule into a lookalike leak;
folder-based admission keeps every approximation on the safe side.

**Alternatives:** exporting domain rules as substrings (unsafe); not exporting (fails US11).

## R12. Savings estimation

**Decision:** For each message, estimated AI input = tokens of what the AI would receive (subject +
`body`, which includes quoted history) at a declared characters-per-token ratio per language
(default 4.0 for all four; configurable) plus a fixed per-message instruction overhead. Two price
scenarios are declared in a versioned config (an illustrative low and high cost per million input
tokens). The report compares "send everything" and "gate first" on the same deduplicated messages,
broken down by mailbox, month, language, organization kind, and route. All figures are labelled
**estimated**. An opt-in calibration run sends a small sample to a configured model to measure
real token counts and replaces the ratio for that run only, labelled **measured**.

**Rationale:** No paid calls by default (constitution II); transparent arithmetic learners can
check; calibration available when an owner approves spend.

**Alternatives:** tokenizer libraries (model-specific; new dependencies); word counts only (ignores
quoted history, which a "send everything" assistant would also pay for).

## R13. Labelled sample

**Decision:** Draw a stratified sample of about 800 messages from the pinned 10k tier (strata:
mapped owner × organization kind × language × single/thread/meeting), with a fixed seed recorded in
the sample file. Labels (message ID, expected route, short reason) are written by humans with
`vrl intake label`, which shows message facts and text but never the gate's route. Labels are
committed as a small JSON file of IDs and routes (CC BY attribution kept); the gate and any AI under
evaluation cannot write it. Until labelled, accuracy is reported as "unlabelled", never inferred.

**Rationale:** FR-061 and constitution principle IV; IDs-only files avoid redistributing text.

**Alternatives:** labels drafted by an AI (allowed only as a proposal reviewed by a human, and
recorded as such); labelling the full corpus (unnecessary for volume and savings).

## R14. Offline mini-mailbox and overlay

**Decision:** Commit about 250 hand-written fictional `.eml` messages under
`fixtures/mailbox-mini/<owner>/Inbox/` with `expected-routes.json`, covering every Part A scenario.
The same templates generate the **overlay** injected into corpus mailboxes, using corpus-style
domains (for example `sinabiszon.de` versus `sinabiszon.com`, `services.sinabis-oil.com`), with
deterministic dates inside the tier's time window and `X-VRL-Overlay` marking.

**Rationale:** Offline default (constitution II) with full scenario coverage; the overlay supplies
exactly what the corpus lacks (R1 limits).

**Alternatives:** overlay only at scale (no offline path); generating overlay with an LLM (not
reproducible; would need labelling).

## R15. Where the gate runs

**Decision:** The gate is part of the trusted host side (same process family as the verifier
service, separate from the agent). In the container topology, the agent never reads mailboxes; it
requests the next admitted message through the host API, receives only admitted content (with
withheld attachments removed), and every delivery is written to the append-only AI access log.

**Rationale:** Same trust boundary as Part B (Hermes security policy: the OS boundary is the only
real one); FR-025 and FR-053 enforced on the trusted side.

**Alternatives:** gate as a Hermes `pre_tool_call` hook only (in-process; advisory), or inside the
agent container (agent could read raw mail).
