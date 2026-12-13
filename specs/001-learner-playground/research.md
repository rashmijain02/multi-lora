# Phase 0 research: learner playground

**Date**: 2026-12-05 | **Scope**: local source inspection for [plan.md](plan.md).
No container, browser, live model or evaluator run was performed. "Confirmed" below means
the stated source behavior is present, not that proposed packaging works.

## Evidence inventory

| Finding | Classification and source |
|---|---|
| Nine current workshop manifests, no platform Compose file found | Observed filesystem inventory; [Hub discovery](../../ux-workspace/hub/hub_sidecar.py#L227) discovers manifests on requests, not a built-in launch registry. |
| Hub validates central docs, serves only declared paths, readiness checks existence | Confirmed: [manifest validation](../../ux-workspace/hub/hub_sidecar.py#L164), [detail](../../ux-workspace/hub/hub_sidecar.py#L273), [doc](../../ux-workspace/hub/hub_sidecar.py#L294). Existence is not installed capability or permission to execute. |
| Hub GET-only token checks and loopback listener | Confirmed: [handler](../../ux-workspace/hub/hub_sidecar.py#L344), [server](../../ux-workspace/hub/hub_sidecar.py#L403). |
| Existing launcher relies on host venv and inherits base environment | Confirmed: [launcher](../../ux-workspace/scripts/start_workspace.py#L185), [environment construction](../../ux-workspace/scripts/start_workspace.py#L101). Reuse conventions, not its host setup as release runtime. |
| PersonaDesk profile/operator authorization and idempotent source key | Confirmed: [commands](../../workshops/040-personal-agent-multilora/hermes_plugin/commands.py#L93), [run handler](../../workshops/040-personal-agent-multilora/hermes_plugin/commands.py#L129), [store](../../workshops/040-personal-agent-multilora/hermes_plugin/store.py#L109). |
| Driver serializes jobs and requires terminal success plus persisted draft | Confirmed: [tasks](../../workshops/040-personal-agent-multilora/hermes_plugin/tasks.py#L159), [run_job](../../workshops/040-personal-agent-multilora/hermes_plugin/tasks.py#L182). Global lock/active-job binding are workshop-artifacts scoped. |
| Fake worker executes real tool handlers; writer has an explicit template identity | Confirmed: [fake worker](../../workshops/040-personal-agent-multilora/scripts/fake_hermes.py#L57), [writer](../../workshops/040-personal-agent-multilora/hermes_plugin/writer.py#L68). Default plugin writer is HTTP, so rehearsal must explicitly force template. |
| Fixture answer key is excluded from controller view; policies/fixtures are hashed | Confirmed: [evidence](../../workshops/040-personal-agent-multilora/hermes_plugin/evidence.py#L49), [policy](../../workshops/040-personal-agent-multilora/hermes_plugin/evidence.py#L104). Keep full fixtures out of learner-agent mounts. |
| Priya expected baseline: breached SLA, KI-2211, escalation, next update, no fix promise | Inferred deterministically from [fixture](../../workshops/040-personal-agent-multilora/fixtures/priya-raman-support/priya-001.json), [policy](../../workshops/040-personal-agent-multilora/policies/priya-raman-support/support-escalation.md), [check](../../workshops/040-personal-agent-multilora/hermes_plugin/checks.py#L20), [brief](../../workshops/040-personal-agent-multilora/hermes_plugin/tools.py#L108). Must execute to establish container evidence. |
| Workbench DB is read-only; queries bind persona and latest awaiting-review draft | Confirmed: [connection/queries](../../workshops/080-persona-portal/sidecar/personadesk_sidecar.py#L122), [evidence](../../workshops/080-persona-portal/sidecar/personadesk_sidecar.py#L164). Historical approved/rejected drafts are not shown by that projection. |
| Portal smoke manually inserts drafts | Confirmed: [seed_state](../../workshops/080-persona-portal/scripts/smoke_e2e.py#L90). It proves proxy behavior, not actual worker execution. |
| Extensions cannot add backend routes; proxy has CSRF checks; gallery issue is recorded | Implementation-specific documented fork findings: [GAPS](../../docs/080-persona-portal/GAPS.md). Pinned fork source is unavailable in this checkout; re-inspect during preparation. |
| Vally executes fresh PersonaDesk jobs, then grades persisted output | Confirmed: [executor](../../workshops/070-agent-evals-vally/vally-hermes-executor/src/hermes-executor.js#L97), [driver](../../workshops/070-agent-evals-vally/scripts/run_personadesk_job.py#L84), [grader](../../workshops/070-agent-evals-vally/graders/check-draft.mjs#L27). Not a selected-run grading API. |
| Vally hidden key staging is independent; selected artifact hash verification is not established | Confirmed boundary/gap: [Priya eval](../../workshops/070-agent-evals-vally/evals/10-priya/eval.yaml#L11), [grader](../../workshops/070-agent-evals-vally/graders/check-draft.mjs#L45), [executor metadata](../../workshops/070-agent-evals-vally/vally-hermes-executor/src/hermes-executor.js#L172). Do not claim every grader is already hash-locked. |
| Canned unsafe control tests grader sensitivity, not actual live tool guard | Confirmed documented limit: [Vally gaps](../../docs/070-agent-evals-vally/GAPS.md), [safety eval](../../workshops/070-agent-evals-vally/evals/20-safety/eval.yaml#L22). |
| Vally 0.20.0, Node minimum and telemetry wrapper are present | Confirmed: [package](../../workshops/070-agent-evals-vally/package.json#L6), [wrapper](../../workshops/070-agent-evals-vally/scripts/vally.mjs#L1). Container must also include Workshop 4 runtime. |
| Fork gitlinks exist but submodule content is uninitialized | Observed Git status: WebUI `22d984026c305dfbadd09f29482be6cefe0f028b`, Hermes `710fa8a073f9a8136e10749b083a16779341faef`, CLM `7fdefde7c70b944b7a5dbb4513785aef12c4dac1`. [Tracking config](../../.gitmodules) is not a runtime source checkout. |

## Decisions

### 1. Compose release, not enterprise platform

**Decision:** fixed services/volumes for one learner; no dynamic container provisioning,
Coder, Forgejo, PostgreSQL or required model gateway.

**Rationale:** the [learner PRD](../../docs/Playground/PRD-LEARNER-PLAYGROUND.md) supersedes
reference architecture for product scope. No corresponding enterprise services were found
here; its "delivered" claims are not evidence of this checkout.

**Alternatives:** import enterprise stack (unavailable and excessive); reuse host launcher
unchanged (violates prepared offline/no-host-runtime requirement).

### 2. Preserve read-only sidecars and loopback

**Decision:** WebUI/Hub/Workbench share one review namespace; a separate authenticated
control bridge calls a fixed internal runner. Do not add sidecar writes or execute manifest text.

**Rationale:** existing token-v1, consent, persona query and GET-only contracts remain intact.

**Alternatives:** sidecars on broad listeners (unnecessary contract weakening); arbitrary
extension-owned route (unsupported); independent BFF inventing its own WebUI login semantics
(duplicates auth and increases surface). A narrow core bridge needs pinned-source inspection.

### 3. Use actual job pipeline for rehearsal

**Decision:** package Workshop 4 root/config/fixture/policies, fixed demo OS operator,
explicit `PERSONADESK_ROOT`/state, fake worker plus template writer.

**Rationale:** fake calls real handlers/store. No model, SMTP server or mocked draft UI is needed.

**Alternatives:** manual draft insert (does not prove job path); real Hermes at baseline
(keys/network/tool compatibility); host operators config (not self-contained).

### 4. Run identities, crash semantics and persistent state

**Decision:** separate playground ledger correlates request/revision/mode to native job/draft
without changing PersonaDesk schema. New deliberate runs use new source keys; same
idempotency key reuses a run. Reset increments fixture generation and never erases evidence.

**Rationale:** default CLI source key is fixture-idempotent; native records lack project
revision/controller-mode metadata. Existing crash reconcile is not terminal-success proof.

**Alternatives:** overwrite one job for every run (stale attribution); duplicate draft store
as authority (drift); default fixture key for all clicks (not distinct rehearsals).

### 5. Minimal offline authoring

**Decision:** immutable static review-panel starter; browser editor and content-hashed copies,
opaque sandboxed preview, no runtime npm installation. OpenCode is separate optional authoring.

**Rationale:** a useful visible edit/check exercise does not need a full IDE/control plane.

**Alternatives:** code-server/Coder on baseline (additional packaging/terminal authority);
editable platform extension (crosses trusted UI boundary); same-origin unrestricted preview
(exposes authenticated platform APIs).

### 6. Grade selected stored output independently

**Decision:** add stored-run export/executor mode; recompute canonical draft hash, freeze
job/draft/input references and run protected program graders via telemetry-disabled npm
entrypoints. Keep fresh-job Vally mode separately labeled.

**Rationale:** current executor creates a new trial job; it cannot establish the verdict
for the Workbench job the learner selected. Hidden key separation exists; artifact hash
verification must be added. Grade outcomes include infrastructure error/not run.

**Alternatives:** rerun fixture and label as original grade (wrong subject); agent-reported
pass (not independent); UI-only pass as behavior/model-quality improvement (invalid claim).

### 7. Live agents and resource compatibility

**Decision:** opt-in endpoint/model/data scope, distinct agent authorizations, bounded
server-side model routing; missing/outage/revocation disables live work without simulation.
Live controller and writer identities are recorded independently.

**Rationale:** real Hermes may still use a template writer; that is a live controller run
but not a live LoRA writer/model-quality result. No approved compatible OpenCode/provider
version is established by this checkout.

**Alternatives:** bundle weights/GPU as prerequisite (contradicts owner choice); implicit
public fallback or shared authoring/persona secrets (crosses authority boundary).

## Resolved design unknowns versus remaining verification

Topology, runner API, state ownership, editor baseline and evaluation subject are decided
above. No unresolved product clarification is replaced by a guessed delivery claim.
Remaining release experiments are pinned WebUI model-free boot/auth routing, read-only
SQLite WAL behavior, offline asset closure, Docker host/resource matrix and live provider
compatibility. These are explicit implementation/release gates.

The constitution is still a template: the formal planning governance gate cannot pass.
Artifacts are a reviewable proposal, not authorization to implement.
