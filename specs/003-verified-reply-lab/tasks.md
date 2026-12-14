---
description: "Task list for Verified Reply Lab Part A (intake gate) at corpus scale"
---

# Tasks: Verified Reply Lab, Part A (intake gate) at corpus scale

**Input**: Design documents from `specs/003-verified-reply-lab/`

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md),
[data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: Required. Constitution principle VII (test-first acceptance on the user path) applies:
in every story phase, write the listed tests first and confirm they fail before implementing.

**Organization**: Part A user stories 7-16 from [spec.md](spec.md), in priority order. Part B
(stories 1-5) is built; story 6 is out of scope for this task list.

**Path root**: all paths are relative to the repository root. `WR` means
`workshops/100-verified-reply-lab`.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependency on an incomplete task)
- **[Story]**: User story label (US7 ... US16)

---

## Phase 1: Setup (Shared Infrastructure)

- [ ] T001 Add optional dependency extra `corpus = ["pyarrow>=17,<20"]` to `WR/pyproject.toml` and regenerate `WR/uv.lock` with `uv lock` (research R3)
- [ ] T002 [P] Create the `intake` package skeleton with empty modules listed in plan.md under `WR/verified_reply/intake/` (`__init__.py`, `facts.py`, `orgs.py`, `store.py`, `rules.py`, `gate.py`, `overlay.py`, `analysis.py`, `translate.py`, `corpus.py`, `mailboxes.py`, `labels.py`, `evaluate.py`, `savings.py`, `exports/__init__.py`)
- [ ] T003 [P] Create fixture folders `WR/fixtures/mailbox-mini/`, `WR/fixtures/overlay/templates/`, `WR/fixtures/translator/`, `WR/fixtures/labels/` and policy folder `WR/policies/intake/`, each with a short README stating fictional data and the expectation-authoring rule (FR-061)
- [ ] T004 [P] Add a pytest marker `corpus_tier` (skipped with a named repair when a tier is not fetched) in `WR/pyproject.toml` and `WR/tests/conftest.py`

---

## Phase 2: Foundational (Blocking Prerequisites)

**⚠️ No user story work can begin until this phase is complete.**

- [ ] T005 [P] Write failing tests for fact normalization and validation in `WR/tests/test_intake_facts.py` (unknown fields rejected; simulated auth required for corpus records; duplicates excluded)
- [ ] T006 [P] Write failing tests for strictest-route evaluation and the default `human` route in `WR/tests/test_intake_gate_core.py` (FR-024, FR-025, FR-026)
- [ ] T007 Implement `MessageFacts` parsing and validation in `WR/verified_reply/intake/facts.py` covering data-model.md `MessageFacts.message_key`, `MessageFacts.source`, `MessageFacts.lang`, `MessageFacts.sender.address`, `MessageFacts.sender.org_kind`, `MessageFacts.auth.result`, `MessageFacts.auth.simulated`, `MessageFacts.markers`, `MessageFacts.attachments`, `MessageFacts.inspectable`, `MessageFacts.duplicate_of`
- [ ] T008 [P] Implement the organization table and `org_kind` derivation in `WR/verified_reply/intake/orgs.py` (data-model.md `MessageFacts.sender.org_kind`; research R8), loading domains from a committed copy of the corpus organization list in `WR/policies/intake/organizations.json` with CC BY attribution
- [ ] T009 Implement the SQLite store in `WR/verified_reply/intake/store.py`: tables for facts, bodies, rule-set versions, route decisions, holds, limit usage, and an append-only access log with hash chain (data-model.md `RouteDecision.route`, `RuleSetVersion.version`, `HoldEntry.limit`, `AIAccessLogEntry.entry_hash`)
- [ ] T010 Implement rule parsing, validation, and deterministic restatement in `WR/verified_reply/intake/rules.py` per contracts/intake-rules.md (data-model.md `IntakeRule.condition`, `IntakeRule.route`, `IntakeRule.folder`, `IntakeRule.languages`, `IntakeRule.examples`, `IntakeRule.proposed_by`)
- [ ] T011 Implement core routing in `WR/verified_reply/intake/gate.py`: built-in protections first, owner rules, strictest route wins, default `human`, and `RouteDecision` records with deciding rule, version, and reason (data-model.md `RouteDecision.deciding_rule`, `RouteDecision.reason`)
- [ ] T012 Implement the mini-mailbox and overlay loader (`.eml` to facts, `expected-routes.json`) in `WR/verified_reply/intake/overlay.py` (data-model.md `OverlayMessage`, `MessageFacts.scenario`)
- [ ] T013 Add the `vrl intake` command group skeleton (`route`, `explain`, `evaluate`) with `--json` and exit codes per contracts/cli.md in `WR/verified_reply/cli.py`
- [ ] T014 Implement `vrl intake evaluate` comparison logic (expected vs actual, confusion table, unlabelled never counted correct, per-language breakdown) in `WR/verified_reply/intake/evaluate.py` per contracts/reports.md

**Checkpoint**: T005 and T006 pass; `uv run vrl intake route` runs on an empty mini-mailbox.

---

## Phase 3: User Story 7 - Only trusted, authenticated senders reach the AI (Priority: P1) 🎯 MVP

**Goal**: Exact trusted addresses and domains admit mail for drafting only when authentication
passes; display names, lookalikes, suffix domains, and failed authentication never gain trust.

**Independent Test**: Quickstart scenarios 1-3 on Priya's mini mailbox.

### Tests for User Story 7

- [ ] T015 [P] [US7] Write failing acceptance tests for every US7 acceptance scenario in `WR/tests/test_intake_us7_trust.py` (address-only trust, lookalike `acme.example.evil.example`, `acme-example.example`, display-name imitation, auth fail quarantined, explicit subdomain inclusion)

### Implementation for User Story 7

- [ ] T016 [P] [US7] Write about 40 Priya mini-mailbox messages (trusted customers, colleagues, impersonators, lookalikes, unauthenticated) with expected routes in `WR/fixtures/mailbox-mini/priya/Inbox/` and `WR/fixtures/mailbox-mini/expected-routes.json`
- [ ] T017 [US7] Implement trusted-list matching with label-boundary domain semantics and explicit subdomain inclusion in `WR/verified_reply/intake/rules.py` (data-model.md `RuleSetVersion.trusted.addresses`, `RuleSetVersion.trusted.domains`; FR-028, FR-029, FR-030)
- [ ] T018 [US7] Add the forced quarantine for trusted-domain mail without `auth.result = pass` in `WR/verified_reply/intake/gate.py` (contracts/intake-rules.md "Forced routes")
- [ ] T019 [US7] Write Priya's starting rule-set version 1 in `WR/fixtures/mailbox-mini/priya/rules.v1.json` and implement `vrl intake explain` output in `WR/verified_reply/cli.py`

**Checkpoint**: US7 tests pass; quickstart 1-3 pass.

---

## Phase 4: User Story 8 - Bulk, automated, and noisy mail never reaches the AI (Priority: P1)

**Goal**: List, bulk, automatic, delivery-failure, and no-reply mail is filed with deterministic
counts and can never become a reply plan.

**Independent Test**: The noise portion of the mini-mailbox routes as expected with zero reply
eligibility (SC-013).

### Tests for User Story 8

- [ ] T020 [P] [US8] Write failing acceptance tests for every US8 scenario in `WR/tests/test_intake_us8_noise.py`, including a trusted sender's newsletter being filed

### Implementation for User Story 8

- [ ] T021 [P] [US8] Write about 60 Lucas mini-mailbox noise messages (newsletters, receipts, renewals, mailing list, newsgroup digest, social alerts, calendar invites, out-of-office, bounces, no-reply) with expected routes in `WR/fixtures/mailbox-mini/lucas/Inbox/` and `WR/fixtures/mailbox-mini/expected-routes.json`
- [ ] T022 [US8] Implement forced non-drafting routes for markers in `WR/verified_reply/intake/gate.py` (data-model.md `MessageFacts.markers`; FR-031) and category filing with folder existence checks (data-model.md `IntakeRule.folder`; FR-032, FR-038)
- [ ] T023 [US8] Implement deterministic folder counts per sender and category (no AI) in `WR/verified_reply/intake/gate.py` and show them in `vrl intake route` (FR-045)

**Checkpoint**: US7 and US8 tests pass together.

---

## Phase 5: User Story 9 - Sensitive mail is protected by rules no user rule can weaken (Priority: P1)

**Goal**: Built-in protections (codes, resets, security, bank, payment change) and owner-defined
protected categories always route `human`; owners cannot disable built-ins.

**Independent Test**: Every protected message routes `human` under every persona's rules; a rule
that would admit one is rejected with a constructed example.

### Tests for User Story 9

- [ ] T024 [P] [US9] Write failing acceptance tests for every US9 scenario in `WR/tests/test_intake_us9_protected.py`, covering all four languages for built-in protections

### Implementation for User Story 9

- [ ] T025 [P] [US9] Write the built-in protection definitions with per-language terms (en, de, fr, it) in `WR/policies/intake/protections.v1.json`, marked AI-drafted until a human approver is recorded (data-model.md `ProtectedCategory.id`, `ProtectedCategory.owner`, `ProtectedCategory.condition`; FR-023, FR-033)
- [ ] T026 [P] [US9] Write protected-mail mini messages for Daniel, Marcus, and Jordan Lee (codes, resets, bank alerts, payroll, legal privilege, HR case) with expected routes in `WR/fixtures/mailbox-mini/{daniel,marcus,jordan-lee}/Inbox/`
- [ ] T027 [US9] Load built-in protections as immutable and owner-defined protected categories in `WR/verified_reply/intake/gate.py`; refuse any owner change to built-ins (FR-033, FR-034)

**Checkpoint**: US7-US9 tests pass; quickstart scenario 2 shows protected leaks 0.

---

## Phase 6: User Story 10 - Plain-language rules become precise, tested rules (Priority: P1)

**Goal**: A translator proposes rules; Z3 checks show restatement, preview, counterexamples,
conflicts, dead rules, protected leaks, and example disagreements; owners approve and roll back.

**Independent Test**: Quickstart scenarios 4-8.

### Tests for User Story 10

- [ ] T028 [P] [US10] Write failing acceptance tests for every US10 scenario in `WR/tests/test_intake_us10_rules.py` (over-broad "contains acme" rule yields `x@acme.example.evil.example`; protected leak rejected; example disagreement rejected; conflict and dead rule reported; ambiguous text returns questions; approval and rollback)

### Implementation for User Story 10

- [ ] T029 [P] [US10] Implement the translator interface and the scripted translator in `WR/verified_reply/intake/translate.py`, with prompts and outputs (including one German rule and one ambiguous request) in `WR/fixtures/translator/scripted.json` (research R10; data-model.md `IntakeRule.proposed_by`, `IntakeRule.source_text`)
- [ ] T030 [US10] Implement Z3 encodings of rule conditions over message facts, including string theory for `sender.address` and `sender.domain`, in `WR/verified_reply/intake/analysis.py` (research R9)
- [ ] T031 [US10] Implement the checks in `WR/verified_reply/intake/analysis.py`: protected leak, counterexamples (or "none exists"), conflicts, dead rules, example evaluation, and preview against the mailbox, producing a RuleCheckReport (data-model.md `RuleCheckReport.counterexamples`, `RuleCheckReport.protected_leaks`, `RuleCheckReport.example_failures`, `RuleCheckReport.decision`)
- [ ] T032 [US10] Implement rule-set versioning, approval (refused on a rejecting report), and rollback in `WR/verified_reply/intake/store.py` (data-model.md `RuleSetVersion.approved_by`, `RuleSetVersion.approved_at`, `RuleSetVersion.check_report`; FR-041)
- [ ] T033 [US10] Add `vrl intake propose`, `check`, `approve`, `rollback` in `WR/verified_reply/cli.py` per contracts/cli.md

**Checkpoint**: US7-US10 tests pass; quickstart 1-8 pass offline. **This is the offline MVP.**

---

## Phase 7: User Story 16 - See how much the gate saves on a realistic mailbox (Priority: P1)

**Goal**: Owner-approved corpus fetch, per-person mailboxes with mapped story roles and overlay,
`.eml` export, savings report, labelling tool, and per-language evaluation.

**Independent Test**: Quickstart scenarios 13-17 on the 10k tier.

### Tests for User Story 16

- [ ] T034 [P] [US16] Write failing tests in `WR/tests/test_intake_us16_corpus.py` using a tiny generated Parquet file with the corpus schema: mailbox build (Inbox/Sent, duplicates dropped, active window), role mapping from signatures, simulated auth labelled, name-only senders never trusted
- [ ] T035 [P] [US16] Write failing tests in `WR/tests/test_intake_us16_savings.py`: totals reconcile, every figure labelled estimated, missed mail only from labelled messages, no AI call, offline run
- [ ] T036 [P] [US16] Write failing tests for fetch safety in `WR/tests/test_intake_corpus_fetch.py`: refuses without `--approve-download`, verifies hashes, rejects a mismatched file (network mocked)

### Implementation for User Story 16

- [ ] T037 [US16] Implement the tier registry, pinned fetch over HTTPS, size display, SHA-256 verification against the pinned file tree, and the corpus manifest with attribution in `WR/verified_reply/intake/corpus.py` (research R1, R2; data-model.md `CorpusTier.revision`, `CorpusTier.files`, `CorpusTier.attribution`)
- [ ] T038 [US16] Implement streaming Parquet normalization to facts and bodies with simulated authentication in `WR/verified_reply/intake/corpus.py` (research R4, R7; data-model.md `MessageFacts.auth.simulated`, `MessageFacts.has_quoted_history`, `MessageFacts.size.chars`)
- [ ] T039 [US16] Implement per-person mailbox build, active windows, and signature-based role and story-role mapping (reporting unmapped roles) in `WR/verified_reply/intake/mailboxes.py` (research R5; data-model.md `Person.role`, `Person.department`, `Person.active_from`, `Person.active_to`, `Person.story_role`)
- [ ] T040 [US16] Implement `.eml` and mbox export of Inbox, Sent, and routed folders in `WR/verified_reply/intake/mailboxes.py` (research R6)
- [ ] T041 [P] [US16] Write overlay templates (phishing, lookalike and unauthenticated senders, codes, resets, bounces, automatic replies, mailing list, CI/CD, payment change, flood) with expected routes in `WR/fixtures/overlay/templates/*.json`, and implement deterministic injection into corpus mailboxes inside the tier's date window in `WR/verified_reply/intake/overlay.py` (FR-060)
- [ ] T042 [US16] Implement estimation, price scenarios in `WR/policies/intake/price-scenarios.v1.json`, reconciliation, breakdowns, missed mail, and opt-in calibration (refused without `--approve-spend`) in `WR/verified_reply/intake/savings.py` (research R12; data-model.md `SavingsReport.method`, `SavingsReport.policies`, `SavingsReport.missed_mail`, `SavingsReport.measured`)
- [ ] T043 [US16] Implement the stratified sample (seeded) and the human labelling tool that never shows the gate's route in `WR/verified_reply/intake/labels.py` (research R13; data-model.md `LabelledSample.seed`, `Label.labelled_by`, `Label.ai_assisted`)
- [ ] T044 [US16] Add `vrl corpus fetch|status`, `vrl mailbox build|owners|export`, `vrl intake savings|label`, and tier support for `route` and `evaluate` in `WR/verified_reply/cli.py`
- [ ] T045 [US16] With owner approval, fetch the 10k tier, build mailboxes with overlay, export one mapped mailbox, run savings and evaluation, and record measured timings and results in `docs/100-verified-reply-lab/evidence/PART_A_10K.md`

**Checkpoint**: US16 tests pass; quickstart 13-16 pass on the 10k tier (17 needs labels).

---

## Phase 8: User Story 11 - Rules work in the mail client the user already has (Priority: P2)

**Goal**: Gmail, Outlook, and Sieve export and import with only-stricter approximations and a
safety check.

**Independent Test**: Quickstart scenario 9 for all three targets.

### Tests for User Story 11

- [ ] T046 [P] [US11] Write failing tests in `WR/tests/test_intake_us11_export.py`: each target file is well-formed; domain rules export as enumerated exact addresses or are omitted for Gmail and Outlook; Sieve uses `address :domain :is`; unsupported leaves listed; safety check `extra_ai_eligible == 0`; import round-trips into checked rules

### Implementation for User Story 11

- [ ] T047 [P] [US11] Implement the Gmail `mailFilters.xml` exporter and importer in `WR/verified_reply/intake/exports/gmail.py` (research R11)
- [ ] T048 [P] [US11] Implement the Outlook `messageRule` JSON exporter and importer in `WR/verified_reply/intake/exports/outlook.py` (research R11)
- [ ] T049 [P] [US11] Implement the Sieve exporter and importer in `WR/verified_reply/intake/exports/sieve.py` (research R11)
- [ ] T050 [US11] Implement target-semantics simulation and the safety check in `WR/verified_reply/intake/exports/__init__.py` (data-model.md `FilterExport.exact`, `FilterExport.approximated`, `FilterExport.omitted`, `FilterExport.safety_check`) and add `vrl intake export|import` in `WR/verified_reply/cli.py`

---

## Phase 9: User Story 12 - CI/CD and engineering notifications stay out of the AI's way (Priority: P2)

**Goal**: CI/CD mail filed with per-build deduplicated digests; one opted-in subset admitted for
summary only.

**Independent Test**: The CI/CD burst in the mini-mailbox and overlay routes and digests as expected.

### Tests for User Story 12

- [ ] T051 [P] [US12] Write failing acceptance tests for every US12 scenario in `WR/tests/test_intake_us12_cicd.py`

### Implementation for User Story 12

- [ ] T052 [P] [US12] Write a 300-message CI/CD burst for Lucas (build, review, dependency, deploy; repeats per build) in `WR/fixtures/mailbox-mini/lucas/Inbox/` via a generator script `WR/scripts/make_cicd_fixture.py` with fixed seed
- [ ] T053 [US12] Implement per-repository, branch, status digests with per-build deduplication and the summary-only admission that can never produce a reply plan, labelling in-message instructions untrusted, in `WR/verified_reply/intake/gate.py` (FR-045, FR-046)

---

## Phase 10: User Story 13 - The AI cannot be overwhelmed (Priority: P2)

**Goal**: Daily budget, per-sender and per-domain rates, flood threshold; excess held, never
dropped or processed; owner release.

**Independent Test**: Quickstart scenario 10.

### Tests for User Story 13

- [ ] T054 [P] [US13] Write failing acceptance tests for every US13 scenario in `WR/tests/test_intake_us13_limits.py` (subscription bombing; compromised trusted address)

### Implementation for User Story 13

- [ ] T055 [US13] Implement limit accounting, holds, and release re-routing under the active rules within budget in `WR/verified_reply/intake/gate.py` and `WR/verified_reply/intake/store.py` (data-model.md `RuleSetVersion.limits`, `HoldEntry.limit`, `HoldEntry.release_route`; FR-047, FR-048)
- [ ] T056 [US13] Add `vrl intake holds|release` in `WR/verified_reply/cli.py`

---

## Phase 11: User Story 14 - Business-risk mail is routed to a human, with the reason (Priority: P2)

**Goal**: Payment-change requests, external recipients, forwarded untrusted originals, disallowed
attachments, and uninspectable content are handled with specific reasons.

**Independent Test**: The business-risk mini messages for Daniel, Priya, and Lucas route as expected.

### Tests for User Story 14

- [ ] T057 [P] [US14] Write failing acceptance tests for every US14 scenario in `WR/tests/test_intake_us14_risk.py`

### Implementation for User Story 14

- [ ] T058 [P] [US14] Write business-risk mini messages with expected routes in `WR/fixtures/mailbox-mini/{daniel,priya,lucas}/Inbox/`
- [ ] T059 [US14] Implement external-recipient reply limiting, original-sender trust for forwards, attachment withholding, and the uninspectable route in `WR/verified_reply/intake/gate.py` (data-model.md `RouteDecision.limited_reply_to`, `RouteDecision.withheld_attachments`, `MessageFacts.forwarded_from`, `MessageFacts.inspectable`, `RuleSetVersion.attachment_types_allowed`; FR-049 to FR-052)

---

## Phase 12: User Story 15 - The owner can see exactly what the AI saw (Priority: P3)

**Goal**: Append-only, hash-chained AI access log without bodies; agent receives only admitted mail
through the host API.

**Independent Test**: Quickstart scenario 11; host API refuses non-admitted mail.

### Tests for User Story 15

- [ ] T060 [P] [US15] Write failing tests in `WR/tests/test_intake_us15_audit.py`: log lists only admitted messages with rule and version; earlier entries unchanged after a rule change; no bodies; tampering detected; update and delete refused
- [ ] T061 [P] [US15] Write failing host API tests in `WR/tests/test_intake_host_api.py`: `/v1/intake/next` returns only admitted mail with withheld attachments removed and appends to the log; other routes are never returned; another owner's token gets 404

### Implementation for User Story 15

- [ ] T062 [US15] Implement log append on delivery and `vrl intake log` in `WR/verified_reply/intake/store.py` and `WR/verified_reply/cli.py` (data-model.md `AIAccessLogEntry.seq`, `AIAccessLogEntry.prev_hash`, `AIAccessLogEntry.entry_hash`; FR-053)
- [ ] T063 [US15] Add `GET /v1/intake/next` and `GET /v1/intake/messages/<key>` to `WR/verified_reply/host.py` and `WR/verified_reply/service.py`, token-bound per owner, per contracts/cli.md

---

## Phase 13: Polish & Cross-Cutting Concerns

- [ ] T064 [P] Add Part A sections (architecture, trust boundaries, corpus attribution and pinned revisions, simulated and estimated labels) to `docs/100-verified-reply-lab/DESIGN.md` and the learner path and commands to `docs/100-verified-reply-lab/README.md`
- [ ] T065 [P] Add Part A commands and the corpus readiness item to `WR/workshop.json` and validate with `python ux-workspace/hub/hub_sidecar.py --check`
- [ ] T066 Run every offline quickstart scenario (1-12) and record actual output in `docs/100-verified-reply-lab/evidence/PART_A_OFFLINE.md`
- [ ] T067 Run `uv run pytest -q`, `uv run ruff check .`, `uv run vrl demo`, and `uv run python scripts/docker_demo.py` from `WR`; fix regressions
- [ ] T068 Update the checklist notes in `specs/003-verified-reply-lab/checklists/requirements.md` with which success criteria are met, measured, or still open (labelled sample, live client import, human approval of protections)

---

## Dependencies & Execution Order

- **Phase 1 → Phase 2** blocks all stories.
- **US7 → US8 → US9 → US10** share `gate.py` and `rules.py`; implement in this order. Their fixture
  tasks (T016, T021, T026) can run in parallel with each other.
- **US16** depends on Phase 2 and on US7-US9 routing (to route corpus mail); it does not depend on
  US10, so it can proceed in parallel with US10 after US9.
- **US11** depends on US10 (rule sets and checks).
- **US12, US13, US14** depend on Phase 2 and US8; they touch `gate.py` and should be serialized
  among themselves; their fixture and test tasks can run in parallel.
- **US15** depends on Phase 2; the host API task (T063) depends on the gate being able to admit mail
  (US7).
- **Polish** last.

```text
Setup → Foundational → US7 → US8 → US9 ─┬─► US10 → US11
                                         ├─► US16 (corpus, savings)
                                         └─► US12 → US13 → US14 → US15 → Polish
```

## Parallel Execution Examples

- **After Phase 2:** T015, T020, T024, T028 (story tests) and T016, T021, T026 (fixtures) in parallel.
- **US16:** T034, T035, T036 (tests) together; T041 (overlay templates) alongside T037-T040.
- **US11:** T047, T048, T049 (one exporter each) in parallel, then T050.
- **US12-US14:** T051, T054, T057 (tests) and T052, T058 (fixtures) in parallel.

## Implementation Strategy

1. **MVP (offline):** Phases 1-6 (US7-US10). Stop and validate quickstart 1-8; owner review.
2. **Scale:** Phase 7 (US16) with the owner-approved 10k fetch; record evidence; owner review.
3. **Reach:** Phase 8 (US11) exports.
4. **Operations:** Phases 9-12 (US12-US15).
5. **Polish:** Phase 13; full regression including the Part B Docker demo.

Each phase ends with tests and lint green and a short report of changed paths, tests run with
actual output, and open items, per the constitution's slice workflow.
