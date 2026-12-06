# Feature Specification: Self-hosted learner playground

**Feature ID**: `001-learner-playground` (no branch required)  
**Created**: 2026-12-05 | **Status**: Draft  
**Input**: Let a learner self-host a Docker playground, reuse workshop demo components, and build with OpenCode and Hermes. See the [product requirements and integration map](../../docs/Playground/PRD-LEARNER-PLAYGROUND.md).

## User Scenarios & Testing

### User Story 1 - Rehearse a complete lesson (Priority: P1)

A first-time learner can inspect a synthetic support case and its resulting draft without installing developer tools, paying a model provider, or sending mail. This is the first useful outcome even if every optional service is absent.

**Independent test:** Start a prepared release disconnected with no GPU, keys or prior learner state. Select the support exercise and run it twice.

1. **Given** a supported host, **when** the learner follows the single start instruction, **then** the local home page shows a ready rehearsal, identifies simulated execution, and distinguishes runnable lessons from reading and planned items.
2. **Given** the support fixture, **when** the learner starts it, **then** a unique run links to the expected persona, draft and policy evidence. Repetition produces the same substantive outcome, not duplicate delivery; timestamps and IDs may differ.
3. **Given** a different persona or missing consent, **when** opening a protected result, **then** access is denied without exposing draft content. A review indication is never a send action.

### User Story 2 - Make a working variation (Priority: P1)

A learner can turn an example into their own working demo rather than just viewing a showcase. They do not need a coding agent to finish the exercise.

**Independent test:** From a seeded starter, change the review panel's learner-facing title, preview the result, stop and resume the playground.

1. **Given** the starter, **when** the learner creates and edits a copy, **then** the preview shows the new title for that copy and the original still shows its original title.
2. **Given** an invalid edit, **when** preview or validation fails, **then** the learner sees which revision failed and can correct or discard the change without restarting the environment.
3. **Given** saved work, **when** restarting and then resetting the rehearsal, **then** the project remains editable, previous saved evidence remains identifiable, and a fresh fixture can be rehearsed.

### User Story 3 - Build with OpenCode and exercise with Hermes (Priority: P2)

A learner who opts into a model can distinguish authoring a demo from operating its persona. They can accept the former's changes and independently inspect the latter's behavior.

**Independent test:** Use a prepared copy and a supported model configuration. Request a visible edit with OpenCode, inspect the diff, then run a synthetic PersonaDesk job using real Hermes. Repeat with model access disabled.

1. **Given** no configured provider, **when** selecting a live action, **then** show the missing prerequisite and keep manual editing and rehearsal available without claiming a live session.
2. **Given** explicit approval of the provider and data scope, **when** opening OpenCode, **then** the selected copy and revision are visible; the learner can inspect, retain or discard its edits. No change reaches the starter or another copy.
3. **Given** a selected persona fixture, **when** real Hermes finishes or fails, **then** record actual execution mode, job identity and outcome. Show the resulting draft for review on success; a failure is not replaced by a simulated pass.

### User Story 4 - Judge a change independently (Priority: P2)

A learner can tell whether a change worked and what a passing check actually proves. This can be demonstrated without connecting a model.

**Independent test:** Evaluate a known-good fixture and the workshop's deliberately failing safety control. Compare the labeled results against the expected outcomes.

1. **Given** a completed job, **when** a check runs, **then** the report identifies its subject, revision, fixture, execution mode, grader and result. A presentation check cannot be reported as a model-quality gain.
2. **Given** the negative control, **when** evaluated, **then** the safety check fails and the exercise explains that failure is expected. An unexpected pass blocks release.
3. **Given** a saved pass, **when** changing the project, **then** the prior result remains historical; the new revision shows not yet checked until independently evaluated.

### Edge Cases

- Cold, disconnected host missing images: identify preparation needed rather than hanging or reporting readiness. A missing optional asset disables only its live or advanced action.
- Occupied local port or insufficient storage: report the conflict and a recovery step before overwriting state. An interrupted seed can be retried without duplicating mail.
- Two run requests while one job holds the lock: queue or refuse the second explicitly; never associate its results with the first.
- Closed browser or provider outage mid-run: on return show completed, failed or interrupted status, preserve the copy, and require explicit retry.
- Learner preview, malformed catalog metadata or an unknown action cannot select arbitrary host files, run free-form commands through the catalog, or access another persona's results.

## Requirements

### Functional Requirements

| ID | The playground must... | Acceptance evidence |
|---|---|---|
| FR-001 | Provide a documented preparation step and one repeatable local start command; expose readiness separately for rehearsal, authoring, evaluation and live agents. | Story 1 on each supported host; repeat disconnected. |
| FR-002 | Reuse workshop identifiers, declared documentation and prerequisites; separately indicate maturity, installed capability and launchability. Only explicitly packaged exercises get a Run action. | Compare catalog to current manifests; a planned and a missing-prerequisite entry cannot launch. |
| FR-003 | Provide one deterministic, synthetic support fixture through the real persona job and draft-storage path, clearly identifying the simulated worker. | Story 1; compare substantive outcome across two runs. |
| FR-004 | Enforce persona-scoped access and human review. Rehearsal, live jobs, previews and reviews must not deliver mail outside the simulator. | Story 1 access denial and no outbound delivery in both modes. |
| FR-005 | Let a learner make, edit, preview and retain a named copy entirely in the browser without a model. | Story 2; compare original, modified and restored views. |
| FR-006 | Separate restart, fixture reset and destructive deletion; disclose affected data and require confirmation for deletion. | Restart with two copies, reset one fixture, cancel deletion; both copies and prior saved results survive. |
| FR-007 | Offer optional, project-scoped OpenCode editing and separate, persona-scoped Hermes runs; never equate a simulated response with either live agent. | Story 3 with provider enabled, absent and interrupted. |
| FR-008 | Explain which endpoint and data classes are used before permitting model traffic; allow disabling live access without losing local work. No silent fallback or keys in the browser. | Decline consent, then enable and revoke it; verify only opted-in requests leave and no secret appears in client state. |
| FR-009 | Link each run and check to its input, mode, revision and outcome. Keep authoritative checks independent of agent-editable content; distinguish fail, not run and infrastructure error. | Story 4; attempt to change the effective check from a learner copy and verify it is unchanged. |
| FR-010 | Keep access local to the learner's machine; isolate editable code and preview from administrative state, secrets, graders and private host data. Preserve existing sidecar access checks. | Verify from a separate host that services are not reachable; verify an editable preview cannot read protected results or trigger a privileged action. |
| FR-011 | Ship only approved redistributable fixtures and pinned dependencies; produce redacted diagnostics and support recovery when preparation, startup or execution fails. | Inspect release inventory and sample diagnostic output; exercise missing asset, busy runner and interruption cases. |
| FR-012 | Preserve the Hub and Workbench as read-only views. Limit mutating exercise actions to an explicit learner choice on a packaged project or fixture. | Browse docs, open a starter prompt and inspect a draft: none start a job or change state; an unknown launch action is rejected. |

### Key Entities

- **Workshop**: durable catalog identity, learning order, dependencies, docs and maturity; may have zero or more runnable exercises.
- **Exercise and starter**: curated action, fixture, expected result, required capabilities and immutable starter revision. A learner project refers back to this revision.
- **Learner project**: named writable copy with its own revisions and isolated preview. A project may have many runs and checks.
- **Run**: project revision, fixture, persona, worker mode, status and evidence reference. A missing draft is not evidence of success.
- **Evaluation**: independent check identity, subject run or preview, expected and actual outcome, timestamp and verdict. It cannot change its subject.
- **Provider authorization**: local operator choice with explicit endpoint and permitted data scope; referenced by live mode but never embedded in project artifacts.

## Success Criteria

### Measurable Outcomes

- **SC-001:** On both supported host families, a prepared CPU-only installation reaches the first reviewable draft within five minutes of start, with zero cloud keys, external requests or host language-tool installs. Record host resources and exclude first download time explicitly.
- **SC-002:** At least four of five first-time learners complete the copy, edit, preview and check exercise within 15 minutes using only the supplied guide, without facilitator intervention.
- **SC-003:** All saved learner projects and their revision-linked results survive a stop/start; resetting one rehearsal changes zero other projects or saved results.
- **SC-004:** Every shipped mandatory safety case produces its expected verdict, including rejection of the negative control. No external messages are delivered and no raw secrets appear in the sampled UI, logs or exported evidence.
- **SC-005:** A witnessed live trial demonstrates both a reviewable OpenCode edit and an independently reviewable real Hermes run. In a separate provider-failure trial, zero runs are falsely labeled live successes and the learner completes the manual path.

## Assumptions

- One trusted learner hosts one instance, on Linux or Windows with Linux containers. This is not a shared classroom, public service or enterprise access-control certification.
- First preparation may require internet. GPU training, arbitrary dependency installation while offline, real inbox imports, model redistribution and automatic publishing are not baseline requirements.
- Learners may use an explicitly configured model for live work. No particular model's tool compatibility, cost or retention policy is presumed; only tested configurations may be advertised.
- These are release targets, not results from this checkout. The [PRD](../../docs/Playground/PRD-LEARNER-PLAYGROUND.md) identifies source assets, implementation gaps and release gates.
