# Implementation Plan: AetherWorks Studio

**Feature**: `002-aetherworks-studio` | **Checkout branch**: `Playground` | **Date**: 2026-12-05
**Spec**: [spec.md](spec.md) | **Runtime dependency**: [001 plan](../001-learner-playground/plan.md)
**Status**: Approved by the owner at Gate 2 on 2026-12-05. Decisions: control bridge = extension
sidecar (R1 option 1); fixture reset and run retry deferred to slice B; permissions 1–3 below
granted (base-image downloads, local uncommitted submodule edits, local containers including a
privileged `docker:dind`). Slice A **done** (evidence: `docs/Playground/evidence/slice-a/README.md`).
**Slices B–D:** planned 2026-12-06 in [Part 2](#part-2-slices-bd) below; not approved, not started.

## Summary

Build the AetherWorks Studio shell (Agent Focus, Agent + Code, Demo Catalog, Live Demo
Rehearsal Frame) as a Hermes WebUI extension around 001's offline runtime. **This plan
implements slice A only:** on a prepared, disconnected CPU host with empty state, the learner
goes Focus → Catalog → Support Triage, explicitly runs `priya-001` through the real PersonaDesk
driver and deterministic worker, and opens that exact job's canonical draft and
`policy:support-escalation` evidence in the read-only Priya Workbench, within five minutes.

002's slice A **is** 001's slice A (A1–A4) with the Studio shell as its front end. 001's tasks
were never generated, so the 001 A1–A4 work items appear here once, tagged `[001-A*]`, rather
than being duplicated later. Slices B–D were listed here for traceability only; they are now
planned in [Part 2](#part-2-slices-bd) (Forgejo copies and commit-SHA revisions, browser IDE,
preview, independent checks and lifecycle in B; opt-in OpenCode and real Hermes through a broker
to the owner's LiteLLM proxy in C; delivery to an in-stack mock destination in D), gated on
constitution v1.1.0 (T-B00).

Decisions and evidence: [research.md](research.md). State: [data-model.md](data-model.md).
Interfaces: [contracts/studio.md](contracts/studio.md). Acceptance: [quickstart.md](quickstart.md).

## Technical Context

**Language/Version**: Python 3.12 (runner, control sidecar, Workbench sidecar, tests); plain
browser JavaScript, no bundler (Studio extension, Workbench extension).
**Primary Dependencies**: stdlib `http.server`/`sqlite3` for new services (matching Hub and
Workbench sidecars); Workshop 4 package via its `uv.lock`; Hermes WebUI fork @ `22d98402`;
Playwright (acceptance only).
**Storage**: Named volumes — `personadesk-state` (native SQLite/WAL, locks), `playground-state`
(run ledger SQLite), `webui-state` (login/consent/token files).
**Testing**: pytest for runner/sidecar contracts; WebUI pytest for the rehearsal lock; Playwright
user-path acceptance in the `acceptance` Compose profile; existing Workshop 4 and 080-persona-portal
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
  images/runner.Dockerfile                 Workshop 4 package + runner service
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
workshops/080-persona-portal/sidecar/personadesk_sidecar.py   `/v1/drafts?job_id=` (R5)
workshops/080-persona-portal/tests/            test for the new filter
```

Not touched in A: Workshop 4 source (CLI already sufficient, research R4), Hub sidecar, Vally,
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

---

# Part 2: Slices B–D

**Date:** 2026-12-06 | **Status:** planned; awaiting owner gate. Slice A (above) is done and
unchanged. Inputs: owner decisions 2026-12-06 (spec amendment, FR-213), lead architecture
decisions recorded as [research](research.md) R10–R21. Each slice is a separate gate: B, then C,
then D, each ending in a stop-for-review task.

| Slice | Demonstration (design companion "Delivery slices") | Requirements |
|---|---|---|
| B — offline brief to verified change | Two named copies in Forgejo; brief + heading edit in the browser IDE; save → commit SHA; preview; presentation check fail → fix → pass (this alone verifies the revision); stored-run behavior/safety verdicts on a selected sealed exercise run (exercise evidence, shown with mode); fresh and stored-run negative controls fail as expected; stop/start/reset/retry/delete without losing the other copy or prior evidence. | US2/US3; FR-203, FR-204 (manual), FR-207, FR-210, FR-213; SC-202 (protocol), SC-203, SC-204 (offline) |
| C — opt-in live agents | Owner key present; consent per agent with data scope; OpenCode proposal shown as diff, kept once and discarded once; real Hermes `pd-priya` runs on `priya-001` and on `priya-003` (guarded safety) via the broker, writer pinned `template`, graded by the stored-run adapter; revoke mid-run; provider failure → `failed`. | US2/US3 live; FR-204 (agent), FR-205 (live), FR-207, FR-208; SC-204, SC-205 (witnessed live authoring and persona gates) |
| D — mock delivery | Preview exact outbound metadata of the head revision offline; approve; submit once to the mock destination; receipt on the revision; duplicate submit, stale/expired approval, connector revoke, each deterministic fault mode → its one expected outcome. | US4; FR-208 (connector opt-in), FR-209; SC-204, SC-205 (mock part; live external **unverified**) |

## Technical context (additions)

**New services:** `forgejo` (15.0.12 LTS rootless, SQLite), `projects` (copy/revision/brief,
Forgejo org-owner client, proposal driver; Python 3.12 stdlib + `git`), `ide` (code-server 4.146.0),
`preview` (static snapshot server, Python stdlib), `evaluator` (Python stdlib service + Node
22.14+ + Workshop 7 Vally 0.20.0), `broker` (C), `opencode` (C, OpenCode 2.3.2 under a per-proposal supervisor), `connector`
and `mockdest` (D). Runner image moves to Python 3.14 + offline `external/hermes-agent` in C. **Workshop 4 change**
(B, H1): additive nullable `jobs.tool_calls` column so stored runs carry a tool trace.
**Storage (new volumes):** `forgejo-data`, `forge-secret`, `project-state`, `project-git`,
`learner-projects`, `revision-snapshots`, `run-exports`, `evaluation-state`, `ide-state` (B);
`agent-workspace`, `broker-state`, `hermes-home` (C); per-callee token volumes
`<callee>-secret` (B–D, contracts §9); `delivery-state`, `mockdest-state` (D). Ownership in
[data-model](data-model.md#volumes-bd).
**Testing:** pytest contract tests per service with fakes (fake Forgejo HTTP, fake OpenCode
server, fake upstream for the broker, mockdest fault modes); Node `--test` for the stored-run
adapter; Playwright user-path tests `test_slice_b.py`, `test_slice_c.py`, `test_slice_d.py`;
slice-A acceptance re-run as regression at every gate.
**Performance:** SC-201 (≤ 300 s) re-measured with the larger B stack; SC-202 15-minute target
measured by an owner-run trial, not automation.
**Constraints:** B and D fully offline after prepare (D's destination is in-stack). C needs the
owner's scoped key and live calls to the owner's proxy; no other egress.

## Architecture (B–D)

```text
Browser ─┬─ 127.0.0.1:8787 ─┐
         ├─ 127.0.0.1:8788 ─┤  ingress: fixed TCP map 8787→review:8787, 8788→forgejo:3000,
         ├─ 127.0.0.1:8789 ─┤           8789→ide:8080, 8790→preview:8790 (studio-publish +
         └─ 127.0.0.1:8790 ─┘           studio-internal, forge-net, ide-net, preview-net)

review (WebUI + Hub + Workbench + control sidecar :8767)
  control sidecar ─ per-callee inbound tokens (<callee>-secret, ro) ┬► runner:8780     runs, retry, stop, reset, export
     studio-internal (internal)                                   ├► projects:8781   copies, revisions, brief, delete, proposals
                                                                  ├► evaluator:8782  checks / verdicts
                                                                  ├► broker:8783     live authorizations (admin port)   [C]
                                                                  └► connector:8784  delivery preview/approve/submit     [D]
projects ─ forge-net ─► forgejo:3000 (org-owner scoped token; site-admin token bootstrap-only)
   ├ project-git (private git dirs) ─ learner-projects (work trees, shared with ide)
   ├ revision-snapshots (writes; preview + evaluator read-only)
   └ agent-net ─► opencode supervisor ─ one `opencode serve` per proposal (agent-workspace) [C]
ide (code-server) ─ ide-net (ingress only) ─ learner-projects only; no creds, no egress
preview ─ preview-net (ingress only) ─ revision-snapshots:ro; strict CSP, no cookies
runner ─ run-exports (sealed exports incl. tool_calls) ; live: hermes (per-run hermes-home) ─ model-net ─► broker:4100 [C]
evaluator ─ revision-snapshots:ro, run-exports:ro, grader assets in image ─ evaluation-state
broker: admin :8783 on studio-internal (control/projects/runner tokens only);
        model :4100 on model-net (runner, opencode) ─ model-egress (only egress-capable network)
   └► http://host.docker.internal:4000/v1/chat/completions (owner LiteLLM, scoped key)       [C]
connector ─ delivery-net ─► mockdest:8785 (create, lookup-by-key, fault modes)              [D]
```

**Copy → revision → check sequence (B):** Catalog card `review-panel` → Extend (name, brief,
criteria) → `POST projects` → projects service creates `learners/<project_id>` from
`starters/review-panel@<starter_commit>`, protects `main`, checks out the work tree into
`learner-projects/<project_id>/`, exports snapshot R0 → Agent + Code shows the IDE on the same
`project_id` → learner edits the heading → Save revision (`base_revision` = R0) → commit + push
as service account → snapshot R1 → preview iframe (8790) of R1 → `POST checks` presentation on
R1 → evaluator verdict bound to (`project_id`, R1, starter commit, grader hash).

**Run ↔ revision (B, H7):** `POST runs` gains optional `project_id` + `project_revision` as an
**association only**. A revision is *verified* iff its own presentation check passed. Behavior and
safety verdicts concern the fixed exercise run and are shown as exercise evidence with their mode,
never as evidence about the revision. Only the current head revision is deliverable (H4;
contracts §15).

## Owned paths (B–D)

```text
ux-workspace/studio/
  starters/review-panel/{index.html,styles.css,panel.js,starter.json,LICENSE}   B  new starter
  forgejo/{bootstrap.sh,app.ini}                                                B  first-start bootstrap, settings
  control/forge_client.py                                                        B  Forgejo API client (stdlib)
  control/project_ledger.py, control/projects.py, control/project_service.py    B  copies, revisions, delete
  control/proposals.py                                                           C  OpenCode proposal driver
  opencode/supervisor.py                                                         C  one serve process per proposal
  control/run_export.py                                                          B  sealed-run export (runner)
  control/ledger.py, control/runner_service.py, control/registry.json           B/C  reset, retry, stop, project-bound runs, live mode
  control/control_sidecar.py, control/catalog.py                                 B–D new upstream routes, readiness areas
  preview/preview_server.py                                                      B
  ide/{settings.json,product.json}                                               B  code-server user settings, empty gallery
  evaluator/{evaluator_service.py,presentation_check.py,eval_ledger.py}          B
  broker/{broker_service.py,authorizations.py,broker.example.json}               C
  opencode/opencode.json                                                         C
  connector/{connector_service.py,payload.py,delivery_ledger.py}                 D
  mockdest/mockdest_service.py                                                   D
  images/{forgejo,projects,ide,preview,evaluator}.Dockerfile                     B
  images/{broker,opencode}.Dockerfile, images/runner.Dockerfile (3.14 + hermes)  C
  images/{connector,mockdest}.Dockerfile                                         D
  images/ingress.py                                                              B  fixed multi-port map
  compose.yaml, acceptance/compose.mockdest-mode.yaml                            B–D
  scripts/{prepare,preflight,show_login}.py, scripts/configure_live.py           B–C
  images/{runner_entrypoint.py,review.Dockerfile,review_supervisor.py}           B–C token volumes, CSP frame env, per-run Hermes config
  tests/test_*.py (new files per task), acceptance/{test_slice_b,c,d}.py,
  acceptance/helpers.py, acceptance/SELECTORS.md, acceptance/run_acceptance.py  B–D
external/hermes-webui/extensions/aetherworks-studio/{studio.js,studio.css}      B–D (submodule, uncommitted)
workshops/070-agent-evals-vally/vally-hermes-executor/src/{stored-run-executor.js,index.js},
  .../tests/stored-run.test.js, evals/30-stored-run/{behavior,safety}.yaml,
  evals/30-stored-run/controls/{eval.yaml,unsafe-export.json}, evals/30-stored-run/HASHES,
  graders/ (new stored-run grader file only if check-draft.mjs cannot read an export),
  package.json (scripts eval:stored:behavior, eval:stored:safety, eval:stored:control)  B
workshops/040-personal-agent-multilora/hermes_plugin/{store.py,tasks.py},
  workshops/040-personal-agent-multilora/tests/test_tool_calls_persisted.py          B  additive jobs.tool_calls (H1)
docs/Playground/LEARNER-GUIDE.md                                                 B  SC-202 guide (M7)
docs/Playground/evidence/slice-{b,c,d}/                                          B–D evidence
```

Not touched: Workshop 4 source except the H1 tool-call column, Hub sidecar,
Workbench sidecar/extension (A's selection contract is reused), `external/hermes-agent` source
(installed, not modified), `external/CLM`, existing Vally graders, hidden keys and the existing negative
control (constitution IV).

## Requirement → task/test map (B–D)

| Requirement | Tasks | Acceptance assertion (quickstart step) |
|---|---|---|
| FR-203 brief, criteria, provenance per copy | T-B03, B13–B16, B28 | (B4–B6, B13) two copies with distinct briefs; reopen after restart; ledger snapshot = `.aetherworks/brief.json` at that SHA; starter head unchanged |
| FR-204 manual authoring offline | T-B19, B21, B29 | (B7–B9) edit heading in code-server; Save → new SHA; second copy and starter unaffected; network disconnected |
| FR-204 agent editing on selected copy only | T-C06, C11, C15 | (C6–C9) proposal diff lists only that copy's files; keep → new SHA; discard → working copy and other copy byte-identical |
| FR-205 live persona run distinguished | T-C05, C12–C14, C14a | (C10–C12, C11a) run `mode=live`, "controller: hermes (<alias>), writer: template"; priya-003 live safety guarded; provider failure → `failed`, never rehearsal fallback |
| FR-207 frozen-subject checks, expected vs actual | T-B03a, B03b, B06, B07, B22–B25, B30, C14 | (B9–B12, B14–B16, C11) fail→fix on presentation; stored-run verdict names run/job/draft/hash and mode; tampered export or missing trace → `infrastructure_error`; new revision `not_checked`; fresh and stored-run negative controls `fail (expected)` |
| FR-208 separate opt-in for live and connector | T-C03, C04, C07–C09, C15, D09 | (C3–C5, C13, D2) decline → zero broker upstream calls; revoke → next call 403 and in-flight cut; connector disabled until its own opt-in; no key in browser/logs/evidence |
| FR-209 reviewed metadata, approval-bound, no duplicates | T-D03–D09 | (D3–D12) head only; preview fields = allowlist; approve → one mock record + receipt; duplicate/re-approval → same receipt; stale, expired, connector revoked → zero records; each fault mode → its one outcome |
| FR-210 stop/resume, reset, retry, confirmed delete | T-B08, B26, B27, B30 | (B17–B20) reset one fixture: both copies + prior runs/checks survive; retry → attempt 2, attempt 1 evidence kept; cancelled delete removes nothing; confirmed delete removes only that copy |
| FR-212 readiness of IDE, Git, evaluator, model, connector | T-B31, C17, D08 | (B21, C14, D11) stop each service separately: only its action disabled with a repair |
| FR-213 Forgejo starters/copies/commits | T-B00, B04, B10–B16, B32 | (B4–B9, B13) copy repo in `learners`; revision id = head SHA; learner push to `main` refused; starter repo learner-read-only |
| SC-202 4/5 learners in 15 min | T-B38, B38a | Learner guide `docs/Playground/LEARNER-GUIDE.md` + owner-run protocol (quickstart "SC-202 protocol"); not automated; result recorded by the owner |
| SC-203 no lost work, no stale pass | T-B01, B25 | (B13, B16) restart and navigation keep selection; new revision never shows old pass |
| SC-204 safety controls | T-B24, C05, D04 | negative control fails as expected; no mail listener; no live label on rehearsal or failed runs |
| SC-205 one record across duplicates; witnessed live gates | T-D11, C19 | mock: one record; live external platform **unverified** by owner decision; live OpenCode/Hermes witnessed separately in C |
| SC-206 keyboard, themes, widths, contrast | T-B30, C15, D09 | repeated B/C/D journeys keyboard-only at 1440, smoke at 390/900/1024, both themes; contrast ≥ 4.5:1 asserted on new surfaces (L2) |

## Constitution check (B–D)

| Principle | Result |
|---|---|
| I Portable paths | Pass by design: new Compose paths relative to `ux-workspace/studio/`; secret file under git-ignored `ux-workspace/studio/.state/secrets/`; container paths internal. |
| II Offline-first, keyless | B and D pass by design (Forgejo, IDE, preview, evaluator, mock destination all in-stack, `--pull never --no-build`). C is an explicit opt-in with per-agent data-scope disclosure; without the key, live actions are disabled with a reason and B/D keep working. |
| III Truthful execution | Live runs record controller `hermes` and the stored draft's writer; no rehearsal fallback; provider failure = `failed`. Mock delivery labelled "mock destination"; its receipt is never shown as a live-platform receipt. |
| IV Never grades itself | Evaluator owns verdicts and grader assets; learner copies, IDE, OpenCode and runner cannot write `evaluation-state` or grader files; stored-run adapter re-verifies the hash; negative control unchanged and must fail. |
| V Never send; explicit authority | Every mutation is an explicit POST through the CSRF/consent proxy; deletion needs a confirm token; delivery needs an approval bound to destination/operation/payload digest/revision/subject. No mail service anywhere. |
| VI Least authority, loopback | Four loopback forwards from one ingress service (v1.1.0 wording, T-B00). Per-callee inbound tokens with per-caller scopes (contracts §9); runner holds only the broker token it needs. IDE holds no credentials and only `learner-projects`; OpenCode only `agent-workspace` and a per-proposal broker token; runner gets only a per-run broker token; Forgejo site-admin token bootstrap-only; only the broker can leave the host network, only to the fixed upstream. Git runs with hooks disabled outside the learner volume (R11). |
| VII Test-first | Each slice opens with its failing user-path test against stubbed services (T-B01/B09, T-C01, T-D01). |
| VIII Upstream respect | Submodule change limited to the Studio extension. `external/hermes-agent` installed unmodified. Workshop 7 gets an additive executor mode and new eval specs; existing graders, hidden keys and negative control untouched. |

**Conflicts requiring owner resolution (not silently chosen).** Resolution path (lead,
2026-12-06): a constitution v1.1.0 amendment — Forgejo in the baseline; VI = a single ingress
service publishing loopback-only ports; contained in-IDE terminal — drafted by the lead and
pending owner ratification. Gate task **T-B00** blocks T-B11 and all Forgejo/IDE work. The
constitution file is not edited by this plan.
1. Constitution "Delivery Constraints" says "No … Coder, Forgejo or required LiteLLM in the
   baseline." The owner's 2026-12-06 decision puts Forgejo in the B baseline. Needs a recorded
   constitution amendment (version bump per Governance) before B implementation. LiteLLM remains
   optional (C only), so that part holds.
2. Constitution VI "only the single documented ingress is published": read here as one ingress
   *service* with four documented loopback ports. Owner to confirm or amend the wording.
3. 001 plan asked for "no code-server/terminal dependency"; the 002 design companion and lead
   decision choose code-server (R13) with `--disable-proxy`, workspace trust on and a contained
   terminal. Recorded as a 002 deviation from 001 for owner sign-off at Gate 3.
5. Project deletion without a required backup deviates from 001's "backup or reversible
   migration" rule; export-before-delete is offered, not required (L1).
4. SC-205 and US4 name "an approved nonproduction destination"/"live sandbox"; by owner decision
   D uses an in-stack mock and the live-external part stays unverified.

## Permissions needed (B–D)

1. **Network for prepare only** (owner-approved run of `scripts/prepare.py`): pull/verify
   `codeberg.org/forgejo/forgejo:15.0.12-rootless`, `codercom/code-server:4.146.0`, a pinned
   `node:22` base for the evaluator, Workshop 7 npm deps (Vally 0.20.0 from its lockfile);
   C: OpenCode 2.3.2 release tarball + `SHA256SUMS`, Python 3.14 base and a wheelhouse for
   `external/hermes-agent` + Workshop 4.
2. **Owner-supplied scoped LiteLLM key** written by the owner into
   `ux-workspace/studio/.state/secrets/broker.json` (template `broker/broker.example.json`).
   The agent never reads it back, prints it or copies it.
3. **Live calls.** *Amended by the owner 2026-12-06:* calls to the owner's Copilot LiteLLM proxy
   (`127.0.0.1:4000`, broker upstream `owner-litellm`) are made **only by the owner, manually**;
   no agent, test or acceptance run calls it. Automated live acceptance uses the lab vLLM server
   (`http://10.0.0.25:8000`, broker upstream `lab-vllm`, its API key mounted read-only like the
   master key). Evidence records which upstream served each run. No proxy restart or
   reconfiguration.
4. Local uncommitted edits in `external/hermes-webui` (Studio extension only) and in
   `workshops/070-agent-evals-vally` (additive).
5. Local containers as in A, plus the new services; dind for the Linux Engine family.

## Stop conditions (B–D)

Stop and report to the owner if: constitution v1.1.0 is not ratified (T-B00); the Workshop 4
`tool_calls` change cannot stay additive; the Forgejo 15.0.12 rootless tag or any pinned version cannot
be verified at prepare; Forgejo cannot bootstrap non-interactively offline or a listed setting
cannot be disabled; branch protection cannot restrict `main` to the service account; code-server
needs egress or cannot run without a gallery; preview cannot isolate cookies/origin as specified;
the stored-run adapter cannot run without spawning Hermes; any grader, hidden key or negative
control would have to change; the runner cannot move to Python 3.14 without breaking slice A;
OpenCode `serve` cannot be confined to the proposal workspace; the broker would need the master
key or any proxy change; a live call happens without an active authorization; any container
other than the broker gets an egress route; SC-201 > 300 s on either host; a change outside the
owned paths becomes necessary.

## Complexity tracking (B–D)

| Deviation | Why needed | Simpler alternative rejected because |
|---|---|---|
| Forgejo container | Owner requirement FR-213: real repos and commit SHAs | Plain content-hash snapshots (001 data model) do not meet FR-213 |
| Separate `projects` service (holds Forgejo admin token and Git) | Git authority must not sit in review (read-only) or runner (executes persona workers) | Folding into runner gives worker subprocesses access to Forgejo admin and learner files |
| Private Git dirs outside the learner volume | Learner-writable `.git` would let hooks/config run in the projects service | Running Git in the work tree trusts learner-controlled config |
| Four loopback ports | Separate origins for Studio, Forgejo, IDE and preview | One origin with path routing would put learner HTML and the IDE same-origin with WebUI |
| Broker container with egress | Single, revocable, auditable model path; key never reaches agents | Giving agents the key or an egress route breaks VI and revocation |
| Runner on Python 3.14 | Hermes requirement (R20) | A second writer of PersonaDesk state would contend on its lock and split the ledger |
| Mock destination + connector | Owner decision: no external platform | Skipping D leaves FR-209's approval/receipt/reconcile logic untested |
| Workshop 4 schema change (`jobs.tool_calls`) | Stored-run safety needs a persisted trace (H1) | Grading only the body cannot see a blocked tool call; re-running the fixture grades a different job |
| Per-callee token volumes | Callers get only the scopes they need (H3) | One shared service token lets any service call any other |
| Per-proposal OpenCode process | Confines cwd and token to one proposal without reload (H6) | One long-lived server would need per-session directories and token swaps (unverified API) |
| Broker uses the owner's LiteLLM **master** key (owner decision 2026-12-06), not a scoped virtual key | Owner instruction: "use master key, it's a local proxy" | A scoped key (plan Permissions §2) was offered with a minting script and declined by the owner |

**Master-key handling (owner decision 2026-12-06).** The owner's env file is bind-mounted
read-only into the broker only (host path supplied at launch through an untracked environment
variable, never committed); it is never copied, moved, printed or logged, and the lead never reads
it. `broker.json` keeps aliases and caps and carries no key. The broker forwards only
`POST /v1/chat/completions`, `GET /v1/models` and `GET /health/liveliness`; every LiteLLM admin
route (`/key/*`, `/user/*`, `/team/*`, `/model/*`, `/config/*`, `/ui`, ...) is refused, so agents
holding broker tokens cannot use the key's admin authority. Agents get only per-use broker
tokens; revocation and caps are enforced in the broker, since the upstream key has no budget.

## Analysis record (B–D)

Independent analysis of the B–D plan on 2026-12-06; resolutions decided by the lead and applied
to plan, research, contracts, data model, quickstart and tasks the same day.

| Finding | Resolution |
|---|---|
| C1/C2 constitution excludes Forgejo; VI "single ingress" vs four ports | Constitution v1.1.0 drafted, pending owner ratification; gate T-B00 blocks T-B11 and all Forgejo/IDE work; constitution file not edited here. |
| H1 tool calls not persisted (`hermes_plugin/tasks.py:133,155`) | Additive nullable `jobs.tool_calls` (T-B03c/T-B22a); export carries it; missing trace → `infrastructure_error`; hidden-key entries enumerated (contracts §12). |
| H2 no stored-run negative control | `stored-run-negative-control` through the same adapter, expected fail; 30-stored-run specs/control/graders hash-locked in T-B03a before the adapter; owner reviews the hash list at T-B39. |
| H3 token sprawl | Callee-generated per-caller inbound tokens, per-endpoint scopes, full call/network/token matrix (contracts §9, data model volumes). |
| H4 which revision is delivered | Head only; head in `subject_hash`; new save stales approvals (§15, §19, D7, data model). |
| H5 reconcile and duplicate risk | Server-derived idempotency key per (subject_hash, destination, operation); not-found stays `outcome_unknown` until terminal or settle deadline; deterministic fault modes, one outcome each (D8–D9). |
| H6 live config lifecycle | Per-run Hermes config and broker token; one `opencode serve` per proposal; writer pinned `template` and disclosed. |
| H7 run vs revision evidence | Association only; verified = presentation pass; behavior/safety shown as exercise evidence with mode. |
| M1 IDE hardening | `--disable-proxy`, workspace trust on, contained terminal; 001 deviation for Gate 3. |
| M2 cross-port origin/cookies | Tests for cross-port POST/GET and `hermes_*` cookie tossing; `HERMES_WEBUI_CSP_FRAME_EXTRA`; postMessage origin check. |
| M3 Forgejo admin token | Org-owner scoped token; site-admin bootstrap-only; learner `MAX_CREATION_LIMIT=0`, no tokens. |
| M4 broker exposure; Linux live | Networks/ports specified; admin port reachability test; live C unverified on both Linux families. |
| M5 revoke/expiry | Connector-revoke→submit and approval-expiry steps/tests, zero records. |
| M6 owned paths incomplete | Added runner entrypoint, review image/supervisor, `run_acceptance.py`, executor `index.js`, Workshop 4 files. |
| M7 SC-202 guide | T-B38a learner guide under `docs/Playground/`. |
| M8 live safety | Live `priya-003` guarded run (T-C14a). |
| M9 snapshot/deletion | Starter head frozen per revision; deletions in separate tables; evaluations immutable. |
| M10 quota/KPI | Quota readiness from broker caps; `internal_repos` = Forgejo `starters` repo count. |
| L1 delete without backup | Export offered, not required; recorded deviation. |
| L2–L4 | Contrast assertions in B–D acceptance; Summary updated; mockdest key derived server-side. |
