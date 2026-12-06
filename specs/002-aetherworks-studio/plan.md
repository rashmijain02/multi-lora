# Implementation Plan: AetherWorks Studio

**Feature**: `002-aetherworks-studio` | **Checkout branch**: `Playground` | **Date**: 2026-12-05
**Spec**: [spec.md](spec.md) | **Runtime dependency**: [001 plan](../001-learner-playground/plan.md)
**Status**: Approved by the owner at Gate 2 on 2026-12-05. Decisions: control bridge = extension
sidecar (R1 option 1); fixture reset and run retry deferred to slice B; permissions 1–3 below
granted (base-image downloads, local uncommitted submodule edits, local containers including a
privileged `docker:dind`). Implementation of slice A in progress.

## Summary

Build the AetherWorks Studio shell (Agent Focus, Agent + Code, Demo Catalog, Live Demo
Rehearsal Frame) as a Hermes WebUI extension around 001's offline runtime. **This plan
implements slice A only:** on a prepared, disconnected CPU host with empty state, the learner
goes Focus → Catalog → Support Triage, explicitly runs `priya-001` through the real PersonaDesk
driver and deterministic worker, and opens that exact job's canonical draft and
`policy:support-escalation` evidence in the read-only Priya Workbench, within five minutes.

002's slice A **is** 001's slice A (A1–A4) with the Studio shell as its front end. 001's tasks
were never generated, so the 001 A1–A4 work items appear here once, tagged `[001-A*]`, rather
than being duplicated later. Slices B–D are listed for traceability only.

Decisions and evidence: [research.md](research.md). State: [data-model.md](data-model.md).
Interfaces: [contracts/studio.md](contracts/studio.md). Acceptance: [quickstart.md](quickstart.md).

## Technical Context

**Language/Version**: Python 3.12 (runner, control sidecar, Workbench sidecar, tests); plain
browser JavaScript, no bundler (Studio extension, Workbench extension).
**Primary Dependencies**: stdlib `http.server`/`sqlite3` for new services (matching Hub and
Workbench sidecars); Workshop 2 package via its `uv.lock`; Hermes WebUI fork @ `22d98402`;
Playwright (acceptance only).
**Storage**: Named volumes — `personadesk-state` (native SQLite/WAL, locks), `playground-state`
(run ledger SQLite), `webui-state` (login/consent/token files).
**Testing**: pytest for runner/sidecar contracts; WebUI pytest for the rehearsal lock; Playwright
user-path acceptance in the `acceptance` Compose profile; existing Workshop 2 and persona-portal
suites must stay green.
**Target Platform**: Docker Compose v2, Linux containers. Hosts: Windows Docker Desktop (direct)
and Linux Docker Engine (`docker:dind` on this machine, labeled nested; research R7).
**Project Type**: Local web application: extension frontend + loopback services + container stack.
**Performance Goals**: SC-201: first reviewable stored draft ≤ 300 s from `compose up` on each host.
**Constraints**: No keys, GPU, outbound traffic, mail, runtime installs or seeded success
artifacts. Browsing starts nothing. Loopback-only publication. Browser chooses no command, path,
persona or fixture.
**Scale/Scope**: One learner; one runnable exercise (`priya-review`); serial runs.

## Constitution Check

*Constitution v1.0.0, ratified 2026-12-05.*

| Principle | Before design | After design |
|---|---|---|
| I Portable paths | Pass | Pass: Compose paths relative to `ux-workspace/studio/`; services resolve from `__file__`; container paths are internal. |
| II Offline-first, keyless | Required | Pass by design: `--pull never --no-build`; live composer disabled with reason; readiness reports missing assets. |
| III Truthful execution | Required | Pass by design: mode/controller/writer recorded by runner; success requires terminal result + recomputed hash; fresh volume has zero jobs (test). |
| IV Never grades itself | N/A in A | No grading in A; Vally untouched. |
| V Never send; explicit side effects | Required | Pass by design: only `POST /runs` mutates; Hub/Workbench stay GET-only; no mail service in stack. |
| VI Least authority, loopback | Required | Pass with **one core change**: R2 rehearsal lock is a write *allowlist* plus sensitive-read denylist, tested against every write route in the router. Service token readable only by the control sidecar UID; ledger not mounted in review. Only ingress publishes `127.0.0.1:8787`; review and runner are on an internal-only network. Browser input is an exercise id only. |
| VII Test-first user path | Required | Pass by plan: T-A01 fails on real assertions against a stub stack (T-A05) before implementation tasks. |
| VIII Upstream respect | Required | Deviation recorded: four submodule changes (R2 lock; R5 Workbench selection; new Studio extension; manifest entry). Bridge uses existing extension proxy (R1 option 1) to avoid a router patch. |

**Gate result:** no unjustified violation. R1 (bridge location) is an owner decision at Gate 2.

## Project Structure

### Documentation (this feature)

```text
specs/002-aetherworks-studio/
├── spec.md, implementation-handoff.md, checklists/requirements.md   (existing)
├── plan.md, research.md, data-model.md, quickstart.md                (this plan)
├── contracts/studio.md
└── tasks.md                                                          (next step)
docs/Playground/evidence/slice-a/                                     (measured results, created by T-A40)
```

### Source code (owned paths for slice A)

```text
ux-workspace/studio/                       NEW — all slice-A platform code
  compose.yaml                             review + runner (+ acceptance profile) services
  images/review.Dockerfile                 WebUI + Hub + Workbench sidecar + control sidecar
  images/runner.Dockerfile                 Workshop 2 package + runner service
  images/acceptance.Dockerfile             pinned Playwright + test harness
  control/registry.json                    curated exercises (priya-review only runnable)
  control/ledger.py                        run ledger (SQLite), state machine
  control/runner_service.py                internal HTTP service, drives PersonaDesk CLI
  control/control_sidecar.py               token-v1 loopback forwarder (GET + POST /runs)
  control/catalog.py                       Hub manifests ⨝ registry ⨝ readiness
  tests/                                   unit/contract tests (pytest)
  acceptance/test_slice_a.py               user-path test (Playwright), failing first
  scripts/prepare.py                       online preparation + inventory (owner-approved run)
  scripts/preflight.py                     offline readiness check, never pulls
external/hermes-webui/extensions/aetherworks-studio/   NEW extension (submodule)
  studio.js, studio.css                    four-view shell, keyboard, themes
external/hermes-webui/extensions/multilora-manifest.json   + studio entry (submodule)
external/hermes-webui/extensions/personadesk/personadesk.js   job selection (submodule, R5)
external/hermes-webui/api/  (+ tests)       rehearsal lock flag (submodule, R2)
workshops/persona-portal/sidecar/personadesk_sidecar.py   `/v1/drafts?job_id=` (R5)
workshops/persona-portal/tests/            test for the new filter
```

Not touched in A: Workshop 2 source (CLI already sufficient, research R4), Hub sidecar, Vally,
`external/hermes-agent`, `external/CLM`, any other workshop.

## Architecture (slice A)

```text
Browser ─ 127.0.0.1:8787 ─► ingress container (fixed TCP forward to review; only publish-network member)
                              │ internal-only network (no egress)
                              ▼
                            review container
   WebUI (auth, CSRF, consent, REHEARSAL_LOCK)
     ├ /api/extensions/workshop-hub/sidecar/v1/*   ─► Hub sidecar :8766 (GET)
     ├ /api/extensions/personadesk/sidecar/v1/*    ─► Workbench sidecar :8765 (GET, ro DB)
     └ /api/extensions/aetherworks-studio/sidecar/v1/* ─► control sidecar :8767
                                                         │ service token, internal network
runner container ◄──────────────────────────────────────┘
   runner_service ─ ledger (playground-state)
     └ personadesk CLI ─ fake_hermes.py ─ template writer ─► personadesk-state (rw)
review mounts personadesk-state read-only
```

Run sequence: Studio `Run` → `POST runs` (Idempotency-Key) → control sidecar validates and
forwards → runner persists run `accepted` → `--no-execute` creates job, persists `job_id`
(`queued`) → execute (`running`) → verify terminal JSON, job status, recompute draft hash →
seal `awaiting_review` → Studio polls `GET runs/<id>` → timeline item dispatches
`aetherworks:select-job` → Workbench shows that job's draft and evidence via `?job_id=`.

## Requirement → task/test map (slice A)

| Requirement | Tasks | Acceptance test assertion (T-A01 unless noted) |
|---|---|---|
| FR-201 four views, active workspace preserved | T-A30–A32 | Focus → Split → Catalog → Rehearsal → Focus keeps selected exercise; Split shows "IDE not installed (slice B)" reason |
| FR-202 maturity / capability / mode separated; counts from data | T-A21, A31 | KPIs equal registry ⨝ Hub counts; search `support` + Planned filter; planned card has disabled reason, no launch |
| FR-205 explicit, curated, distinct runs, replay-safe | T-A10–A15, A22 | (quickstart 2, 6, 11–13) zero jobs before Run; browsing/doc/prompt copy create none; two Runs → two ids, identical body & policy hashes; key replay → same run; key conflict/busy/stale → 409 |
| FR-206 read-only review of same job; denial | T-A23–A25, A33 | (10, 11, 13) DOM run/job/draft/hash = ledger = DB; older run selects older job; no consent / wrong persona → no draft; no token → 401; sidecar POST → 405 |
| FR-211 keyboard, themes, narrow | T-A32, A34 | (18) keyboard-only at 1440; smoke at 1024/900/390; both themes; 200% zoom; contrast ≥ 4.5:1 |
| FR-212 truthful readiness | T-A20, A21 | (3, 4) consent missing / runner unavailable / authoring, live, telemetry, quota disabled with reason |
| SC-201 ≤ 5 min, no egress, no keys/GPU | T-A37, A40–A42 | (1, 10, 16) timer ≤ 300 s; egress probes from review and runner fail; browser log loopback-only; both hosts |
| Constitution VI lock and secrets | T-A04, A15, A26 | (13, 17) every non-allowlisted write and denied read → 403; token unreadable by WebUI UID; no secrets in logs |
| Restart persistence (001 A4) | T-A16, A35 | (15) same run reopened; hash unchanged; WAL read-only works after restart |
| Failure honesty (001 A3.5, A4) | T-A16, A17 | (14) failure → `failed`; kill → `interrupted` + native `failed`; no draft shown for either |

FR-203/204/207–210 and US2–US4 belong to slices B–D; not in this plan's tasks.

## Permissions and stop conditions

**Needed from owner before/during implementation:**
1. Network for online preparation only: pull base images (`python:3.12-slim`, `docker:dind`,
   a pinned Playwright image) and resolve locks. One run of `scripts/prepare.py`.
2. Edits inside `external/hermes-webui` (R2, R5, studio extension) as local uncommitted changes;
   committing/pushing the submodule and updating the pointer happen only when you say so.
3. Starting local containers on loopback; a privileged `docker:dind` container for the Linux
   Engine host (privileged is required by dind).

**Stop and report to owner if:** WebUI cannot boot agent-less inside the image; the proxy cannot
carry the run POST under the existing checks; any test needs a gate/grader/fixture weakened; any
container needs outbound access after preparation; the 300 s target fails on either host; a
change outside the owned paths above becomes necessary.

## Complexity Tracking

| Deviation | Why needed | Simpler alternative rejected because |
|---|---|---|
| Core patch to WebUI (rehearsal lock) | Terminal/chat/install routes give shell/agent authority in review container | Hiding buttons does not disable routes (001 A1.2, constitution VI) |
| Third sidecar that accepts POST | Mutation must cross a separate authenticated boundary from GET-only review sidecars | Core `/api/playground/*` routes = larger upstream patch (R1); POST on Hub/Workbench sidecar violates 001 |
| Separate runner container | Writer of PersonaDesk state must not share the review namespace | Single container gives review surfaces write authority |
| Separate ingress container | Review must have no egress route, yet the host port must be published | Publishing from review needs a non-internal network, which gives it egress (analysis G2) |
| **Deviation from 001 A:** fixture reset (001 A4) and run retry (001 acceptance 7) deferred to slice B | 002 maps FR-210 (reset) to slice B; retry needs the same generation/attempt model | Implementing them in A duplicates B's design; **owner confirms at Gate 2** |

## Analysis record

Independent `/speckit-analyze` pass on 2026-12-05 found 1 critical, 7 high, 7 medium and 3 low
issues. All were fixed in these files. The critical issue (rehearsal lock as a denylist left
`/api/commands/exec`, file writes and `git push` open) and the `reconcile` promotion risk were
re-verified in source by the lead before the fix.
