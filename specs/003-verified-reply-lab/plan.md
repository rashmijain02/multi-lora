# Implementation Plan: Verified Reply Lab, Part A (intake gate) at corpus scale

**Branch**: `003-verified-reply-lab` (spec directory; work is on `main`) | **Date**: 2026-12-13 |
**Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/003-verified-reply-lab/spec.md`

## Summary

Add Part A, an **intake gate**, in front of the built Part B reply verifier. Every message is routed
by deterministic owner rules (drafting, summary only, file, human only, hold, quarantine) before
any AI is invoked; the default never invokes the AI. Owners write rules in plain language; an
untrusted translator proposes precise rules; a solver-backed checker shows restatements, previews,
counterexamples, conflicts, and protected-mail leaks before the owner approves; approved rules
export to Gmail, Outlook, and Sieve with only-stricter approximations. The gate runs on a committed
offline mini-mailbox by default and, opt-in, on per-person mailboxes built from the **Sinabis Oil
synthetic email corpus** (1k to 1.25M fictional enterprise emails, four languages), where it
reports the AI work avoided versus "send everything" and the mail it would miss, without paid AI
calls. Technical decisions are in [research.md](research.md).

## Technical Context

**Language/Version**: Python 3.11-3.13 (same workshop package as Part B)

**Primary Dependencies**: z3-solver (existing; Boolean, integer, and string theory); pyarrow
(new, Apache-2.0, optional `corpus` extra) for streaming Parquet; standard library for HTTPS
download and hashing, `email` for `.eml`, SQLite for state

**Storage**: SQLite per tier under git-ignored `artifacts/intake/<tier>/` (facts, routes, rule
versions, holds, append-only access log); message bodies stored separately; downloaded corpus under
`artifacts/corpus/<tier>/`; committed fixtures under `fixtures/mailbox-mini/`

**Testing**: pytest and ruff (existing); acceptance tests per user story on the mini-mailbox; tier
tests behind an opt-in marker that skips with a named repair when the tier is not fetched

**Target Platform**: CPU-only Windows (PowerShell) and Linux laptops; Docker Desktop or Docker
Engine for the container topology

**Project Type**: CLI and local host service inside the existing workshop package

**Performance Goals**: route the 10k tier and write its savings report in under 5 minutes, and the
full corpus in under 2 hours, on a CPU-only laptop (SC-023); rule check with counterexamples in
under 30 seconds on the mini-mailbox

**Constraints**: offline by default; no AI call unless an approved rule admits a message or an
owner opts into translation or calibration; never send mail; downloaded corpus and derived
mailboxes never committed; CC BY 4.0 attribution in every report

**Scale/Scope**: up to 1,238,894 unique messages, about 200 corpus people, 5 mapped story roles,
about 250 mini-mailbox messages, about 800 hand-labelled corpus messages, 3 export targets

## Constitution Check

*GATE: evaluated before Phase 0 and re-checked after Phase 1 design.*

| Principle | Assessment | Status |
|---|---|---|
| I. Portable paths | All paths resolve from the workshop folder at runtime; docs use repository-relative links; corpus and artifacts live under the workshop's ignored `artifacts/` | Pass |
| II. Offline-first, keyless | Default track is the committed mini-mailbox with a scripted translator; corpus fetch, model translation, and calibration are explicit opt-ins with stated data scope; missing tiers name the repair | Pass |
| III. Truthful execution | Scripted translator, simulated authentication, estimated savings, and measured calibration are each labelled in facts and reports; unlabelled corpus mail is never counted as correct | Pass |
| IV. Agent never grades itself | Expected routes are hand-written (mini, overlay) or hand-labelled (sample) and have no write path from the gate or translator; built-in protections are owner-immutable; rule checks reject on example disagreement | Pass |
| V. Never send | No sending path exists; exports write local files; the agent receives only admitted mail through the host API | Pass |
| VI. Least authority, loopback | Gate runs on the trusted host side; agent container never reads mailboxes; host API stays loopback and token-bound | Pass |
| VII. Test-first acceptance | Each slice starts with a failing acceptance test on the user path (quickstart scenarios), then the implementation | Pass (enforced in tasks) |
| VIII. Upstream respect, reuse | Extends the existing `verified_reply` package, ledger, host, and CLI; reuses PersonaDesk persona roles; no `external/` changes | Pass |
| Delivery constraints | Docker topology unchanged except new host endpoints; local-only data never committed | Pass |
| Workflow gates | Corpus download needs the owner's explicit approval at run time; implementation starts only after the owner approves this plan and the tasks | Pending owner approval |

No violations; Complexity Tracking is empty.

**Post-design re-check (after Phase 1):** the data model keeps bodies out of routing and logs,
the rule contract forces only-stricter exports and immutable built-in protections, and the CLI
contract has no network command without an explicit approval flag. All principles still pass.

## Project Structure

### Documentation (this feature)

```text
specs/003-verified-reply-lab/
├── spec.md
├── plan.md              # this file
├── research.md          # Phase 0
├── data-model.md        # Phase 1
├── quickstart.md        # Phase 1
├── contracts/
│   ├── intake-rules.md  # rule language, built-in protections, checking, export mapping
│   ├── cli.md           # vrl commands and host API additions
│   └── reports.md       # routing, evaluation, savings, check, export reports
├── checklists/
│   └── requirements.md
└── tasks.md             # Phase 2 (/speckit-tasks; not created here)
```

### Source Code (repository root)

```text
workshops/100-verified-reply-lab/
├── pyproject.toml                 # add optional extra: corpus = ["pyarrow"]
├── verified_reply/                # existing Part B modules unchanged
│   ├── cli.py                     # add corpus, mailbox, intake subcommands
│   ├── host.py, service.py        # add /v1/intake/next and /v1/intake/messages/<key>
│   └── intake/
│       ├── facts.py               # MessageFacts normalization and validation
│       ├── orgs.py                # organization table and org_kind (from corpus config)
│       ├── corpus.py              # tier registry, pinned fetch, hash verification, manifest
│       ├── mailboxes.py           # per-person build, role mapping, eml/mbox export
│       ├── overlay.py             # template-driven overlay and mini-mailbox loader
│       ├── rules.py               # rule language parse, validate, restate
│       ├── gate.py                # strictest-route evaluation, forced routes, limits, holds
│       ├── analysis.py            # Z3 checks: protected leak, counterexamples, conflicts, dead rules
│       ├── translate.py           # translator interface; scripted translator; adapter hook
│       ├── exports/               # gmail.py, outlook.py, sieve.py, importers, safety check
│       ├── store.py               # SQLite schema; append-only access log with hash chain
│       ├── labels.py              # stratified sample and human labelling tool
│       ├── evaluate.py            # expectation comparison, per-language results
│       └── savings.py             # estimation, price scenarios, opt-in calibration
├── fixtures/
│   ├── mailbox-mini/<owner>/Inbox/*.eml + expected-routes.json
│   ├── overlay/templates/*.json   # scenario templates with expected routes
│   ├── translator/*.json          # scripted translator prompts and outputs
│   └── labels/sinabis-10k.json    # hand labels: message keys, routes, reasons (ids only)
├── policies/intake/               # built-in protections and price scenarios (versioned)
└── tests/
    ├── test_intake_*.py           # unit and acceptance tests on the mini-mailbox
    └── test_corpus_tier.py        # opt-in, skipped with a named repair if a tier is absent

docs/100-verified-reply-lab/       # README, DESIGN gain Part A sections; attribution added
```

**Structure Decision**: extend the existing single workshop package with an `intake` subpackage.
Part A and Part B share principals, host, ledger patterns, CLI, and the container topology, and
Part B consumes Part A's admitted messages, so a separate project would duplicate the trust
boundary.

## Delivery slices (input to /speckit-tasks)

Each slice ends with its quickstart scenarios passing, tests and lint green, and a stop for owner
review.

| Slice | Stories | Deliverable | Quickstart |
|---|---|---|---|
| A1 | 7, 8, 9 | Facts, mini-mailbox with expected routes, gate with built-in protections and forced routes, explain, evaluate | 1-3, 12 |
| A2 | 10 | Rule language, scripted translator, Z3 checks, approve and rollback | 4-8 |
| A3 | 16 | Corpus fetch (owner-approved), mailbox build and export, overlay injection, savings report, labelling tool | 13-16, 18 |
| A4 | 11 | Gmail, Outlook, Sieve export and import with safety check | 9 |
| A5 | 12, 13, 14, 15 | CI/CD digests, limits and holds, business-risk routes, access log, host API, labelled evaluation | 10, 11, 17 |

## Complexity Tracking

None.
