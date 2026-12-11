# Feature specification: AetherWorks Studio

**Feature:** 002 | **Date:** 2026-12-05 | **Status:** specified for planning; not shipped.
**Amendments:** 2026-12-06, owner decision: (1) an internal Git system, **Forgejo**, is part of the Studio stack (FR-213); starters are immutable repositories, each learner copy is its own repository and each saved revision is a real commit SHA. (2) Live models for slice C go only through the owner's LiteLLM proxy on the host, with an owner-supplied scoped key. (3) Slice D delivers to a local mock destination inside the stack; the live external-platform gate stays explicitly unverified.
**Baseline:** [interactive layout](../../docs/Playground/ux-product-layout-spec.html) · [design companion](../../docs/Playground/UX-PRODUCT-LAYOUT-SPEC.md).

One learner takes a requirement from a demo brief to a changed project, a verified rehearsal and an explicitly authorized handoff, on their own computer. The learner should always be able to answer: *What am I editing? What actually ran? What would leave my machine?*

002 defines the Studio experience around the [001 offline runtime](../001-learner-playground/spec.md); it does not replace that feature or assert it exists. The HTML is authoritative for layout. The [learner PRD](../../docs/Playground/PRD-LEARNER-PLAYGROUND.md) governs deployment and safety; the enterprise PRD is reference only.

## User Scenarios & Testing

### US1 — Discover and rehearse a real exercise (P1)

**Independent test:** On a prepared disconnected CPU host, start with empty learner state and no provider keys. Open the catalog from Agent Focus, search for support and run `priya-001`.

- **Given** live authoring is unavailable, **when** Studio opens, **then** it explains why and offers the catalog and manual editing; it never strands the learner at a sign-in or model prompt.
- **Given** a runnable support exercise, **when** the learner starts it, **then** the rehearsal frame identifies its mode and run. The read-only Priya Workbench shows the stored draft and `support-escalation` evidence for that same job.
- **Given** a planned or illustrative card, **when** inspecting it, **then** the reason it cannot run is visible; browsing, copying a prompt or previewing a case starts no job.

### US2 — Turn a spec into a revision (P1)

**Independent test:** Extend support-triage, retain the brief “change the review heading” with criterion “the copy shows the new title; the starter does not,” and satisfy it manually with the network disconnected.

- **Given** an immutable starter, **when** extending it, **then** a named learner copy opens with source starter, active revision, brief and acceptance criteria visible. Dismissing the suggested prompt does not lose that context or submit it.
- **Given** an open copy, **when** switching between agent and code views, **then** both identify the same project; changing its heading affects neither the starter nor a second copy. Restart preserves the saved revision and brief.
- **Given** authorized live authoring, **when** OpenCode proposes changes, **then** the learner sees the changed files and diff, and may retain or discard the proposal without modifying another project.

### US3 — Run and judge the selected revision (P1 rehearsal; P2 live)

**Independent test:** Rehearse one revision twice, verify one stored result, then edit the copy and inspect its verification status.

- **Given** a completed job, **when** requesting verification, **then** the independent result names that job, draft and revision, not a freshly regenerated example. A presentation check is labeled separately from a behavior or safety check.
- **Given** an edited revision, **when** reviewing an earlier pass, **then** it remains historical; the new revision is unchecked. An intentionally unsafe control must fail, explicitly as expected.
- **Given** explicit live model consent, **when** Hermes runs the persona, **then** report actual controller and writer identities. Provider failure never substitutes a simulated pass. OpenCode authoring is not persona execution.

### US4 — Deliver with an explicit external boundary (P2)

**Independent test:** Preview a handoff disconnected. Later, against an approved nonproduction destination, submit one reviewed metadata record, inspect the receipt, and repeat the same request.

- **Given** a verified revision, **when** previewing delivery, **then** the learner sees destination, operation, exact outgoing fields and mode. Preview and rejection have zero external effects.
- **Given** a configured connector and current approval, **when** confirming live submission, **then** one record is created at that destination and its receipt is attached to the revision. Repeating confirmation must not create another.
- **Given** a changed subject, destination, permission or payload, **when** using old approval, **then** delivery is blocked until newly reviewed. No delivery option sends mail.

### Edge Cases

Missing assets on a cold disconnected host: show preparation steps, not a spinner. Concurrent requests: report busy or queued and never mix run IDs. Lost session: recover context after sign-in without resubmitting a prompt, job or handoff. Unknown remote outcome: show unresolved until reconciled; no blind retry. Cross-persona access returns no content. Missing telemetry is unknown, not zero. See [design failure states](../../docs/Playground/UX-PRODUCT-LAYOUT-SPEC.md#failure-and-recovery).

## Requirements

### Functional Requirements

| ID | Observable requirement | Acceptance evidence |
|---|---|---|
| FR-201 | Provide the four baseline views, preserving active workspace across navigation. | Switch Focus → Split → Catalog → rehearsal and back; same saved copy accessible. |
| FR-202 | Separate workshop maturity, installed capability and execution mode. Search/filter and counts reflect catalog data, not static examples. | Search known slug, combine with Planned, clear empty results; no launch for missing packages. |
| FR-203 | Bind a brief, acceptance criteria and starter provenance to each learner copy. | Create two copies, save distinct criteria, reopen after restart; neither changes the starter. |
| FR-204 | Provide manual browser authoring without a model and optional project-scoped agent editing. | US2 succeeds offline; live diff can be accepted or discarded only on selected copy. |
| FR-205 | Run only curated, explicitly requested synthetic exercises; distinguish deterministic and live runs. | US1 twice: distinct deliberate runs, same substantive rehearsal; no duplicate on request replay. |
| FR-206 | Preserve protected read-only persona review. Review is not execution, grading, delivery or sending. | Stored body/hash and evidence match job; denied consent or wrong persona reveals no draft. |
| FR-207 | Bind independent checks to frozen subjects and show expected versus actual outcomes. | US3 plus negative control; fail, unchecked and infrastructure error are distinguishable. |
| FR-208 | Require separate opt-in and data-scope disclosure for live models and external connectors. | Decline/revoke either; offline work survives, no unapproved calls or secret disclosure. |
| FR-209 | Permit external handoff only of reviewed metadata on the verified revision; record outcome without duplicate effects. | US4 including stale approval, duplicate submit, timeout and reconciliation. |
| FR-210 | Separate stop, resume, scoped rehearsal reset and confirmed deletion. | Two saved projects and prior results survive reset of one fixture; cancelled deletion removes nothing. |
| FR-211 | Keep every primary journey keyboard-operable and usable in both themes and narrow layouts. | Walk navigation, split, filter, approval and recovery without pointer; focus returns to trigger. |
| FR-212 | Show local readiness, optional-service and quota states truthfully. | Disconnect model, IDE, telemetry and connector separately; affected action explains recovery, unaffected functions remain available. |
| FR-213 | Keep starters and learner copies in an internal Git system (Forgejo) inside the stack: starters are immutable repositories the learner can only read; each learner copy is its own repository recording its source starter and starter commit; each saved revision is a real commit whose SHA is the revision identifier. Only the Studio's explicit save or keep action writes a copy's main branch. Works with the network disconnected. | Create two copies of one starter, save in each, restart: each copy's history in Forgejo shows its own commits; the starter repository is unchanged and refuses learner pushes; the Studio's revision id equals the copy's head commit SHA; a direct push to a copy's `main` by the learner account is refused. |

### Key Entities

Workshop → exercise → starter → learner copy → saved revision. A **brief** belongs to the copy; a saved revision captures its criteria. A **run** binds revision, fixture, persona, mode and native job. A **check** references a frozen run/draft or preview and its grader. An **approval** binds subject, destination, operation and payload; a **receipt** describes a handoff attempt, not a grade or a mail action. Never equate a mutable project name with a revision identifier.

**Internal Git (FR-213):** a **starter repository** is immutable for the learner; a **learner copy** is a separate repository (not a fork) created from a recorded starter commit; a **saved revision** is a commit on the copy's protected `main` and its commit SHA is the revision id. The brief and criteria live in the Studio's ledger and are snapshotted per revision; Git history alone is not the source of a brief.

## Success Criteria

- **SC-201 (US1):** On Windows with Linux containers and on Linux, reach the first reviewable stored draft within five minutes of prepared start, with zero external requests, keys or GPU.
- **SC-202 (US2):** At least four of five first-time learners complete copy → manual edit → preview → check in 15 minutes using the guide alone.
- **SC-203 (US2–3):** Every tested navigation/restart preserves the selected saved work; zero incorrect job/draft associations and zero stale passes for new revisions.
- **SC-204 (US3–4):** All mandatory safety controls yield expected outcomes. No external mail, secret exposure or live success labels for simulated or failed executions.
- **SC-205 (US4):** One approved live sandbox operation produces one verifiable remote record across duplicate submissions; declined, revoked or stale approvals produce none. Witnessed live authoring and persona execution are separate release gates.
- **SC-206 (US1–4):** Keyboard-only completion at desktop and narrow widths in both themes, no inaccessible primary action; normal text contrast at least 4.5:1.

## Assumptions

One trusted local operator; preparation may download pinned, redistributable assets. No shared classroom, arbitrary shell-from-catalog, public or externally reachable Git deployment, hosted identity, GPU training or enterprise spend service prerequisite. An internal, loopback-only Forgejo inside the stack is in scope (FR-213, owner amendment 2026-12-06); it requires no external account. Technical choices and exact layout belong in the design companion. The external target/vendor, approved model and credentials are release-specific decisions before live testing, not prerequisites for offline acceptance. Metadata-only record delivery is the first connector contract, not authorization to contact any platform.
