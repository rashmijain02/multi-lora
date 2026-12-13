# Tasks: AetherWorks Studio — slice A

**Input**: [plan.md](plan.md), [research.md](research.md), [data-model.md](data-model.md),
[contracts/studio.md](contracts/studio.md), [quickstart.md](quickstart.md).
**Scope**: Slice A only (US1; FR-201/202/205/206/211/212; SC-201). Tasks tagged `[001-A*]`
discharge the matching 001 plan step; there is no separate 001 task list.
**Tests**: Required by constitution VII and the handoff. T-A01 is written first and must fail on
its real user-path assertions against a stub stack (T-A05), not merely because Compose is absent.

Format: `[ID] [P?] [Story] description — path`. `[P]` = parallel-safe. `W` = suitable for a
delegated worker; the lead reviews every W task's diff before it counts as done.

## Phase 0: Test first (blocks implementation)

- [x] T-A01 [US1] Write the user-path acceptance test covering quickstart steps 1–18, with helpers
  for DB/ledger reads, request logging and egress probes — `ux-workspace/studio/acceptance/test_slice_a.py`, `ux-workspace/studio/acceptance/helpers.py`
- [x] T-A02 [P] [US1] W Failing contract tests: control API §1 (all status codes), runner §2–3,
  startup recovery §3, ledger state machine and every data-model Run constraint — `ux-workspace/studio/tests/test_contract_control.py`, `test_runner.py`, `test_ledger.py`
- [x] T-A03 [P] [US1] W Failing tests: `/v1/drafts?job_id=` (found; unknown, cross-persona and
  non-awaiting → 404; no param unchanged) — `workshops/080-persona-portal/tests/test_sidecar.py`
- [x] T-A04 [P] [US1] W Failing WebUI tests for the rehearsal lock: enumerate every
  POST/PUT/PATCH/DELETE path in `handle_post/put/patch/delete` and assert 403 except the
  allowlist; assert the sensitive-read denylist returns 403; UI GETs, login, consent and proxy are
  unaffected; flag off → unchanged; no dependency install at boot — `external/hermes-webui/tests/test_rehearsal_lock.py`
- [x] T-A05 [US1] Minimal compose skeleton (review + runner + ingress images stubbed) so T-A01 runs
  and fails on its assertions; record that failing output — `ux-workspace/studio/compose.yaml`

## Phase 1: Runtime core [001-A3] (after Phase 0)

- [x] T-A10 [US1] W Ledger implementing data-model Run fields exactly: `run_id` format,
  `idempotency_key` format and uniqueness, `request_hash` conflict, `job_id` uniqueness, `mode`
  and `status` enums, per-transition timestamps, `generation` ≥ 1, `attempts` = 1 — `ux-workspace/studio/control/ledger.py`
- [x] T-A11 [US1] W Registry and loader; `starter_revision` read from the release inventory — `ux-workspace/studio/control/registry.json`, `ux-workspace/studio/control/registry.py`
- [x] T-A12 [US1] Runner: fixed argv per contract §3, `--no-execute` then execute, explicit
  `--state-db`, sanitized env, single-slot busy guard — `ux-workspace/studio/control/runner_service.py`
- [x] T-A13 [US1] Runner sealing: exit 0, terminal JSON, job `awaiting_review`, artifact hash
  recomputed from the DB row; otherwise `failed` with a sanitized code — `ux-workspace/studio/control/runner_service.py`
- [x] T-A14 [US1] Runner HTTP service: service-token check, strict schema, stale-revision 409, 503
  when unavailable — `ux-workspace/studio/control/runner_service.py`
- [x] T-A15 [US1] W Control sidecar: token-v1 check (080-persona-portal pattern), path and method
  allowlist, forwarding with the service token, size and time limits, runs as UID `studio-ctl` — `ux-workspace/studio/control/control_sidecar.py`
- [x] T-A16 [US1] Startup recovery per contract §3: stale lock removal, ledger → `interrupted`,
  native job → `failed` via `Store.transition`; never `reconcile` [001-A4] — `ux-workspace/studio/control/runner_service.py`
- [x] T-A17 [US1] Failure and interruption tests: `FAKE_HERMES_MODE` failure and runner kill
  mid-run; the Workbench never shows those drafts — `ux-workspace/studio/tests/test_runner.py`

## Phase 2: Read side and lockdown (parallel with Phase 1 after Phase 0)

- [x] T-A20 [P] [US1] W Readiness: rehearsal is ready only when the PersonaDesk DB opens read-only
  (WAL) and the runner answers; other areas disabled with reasons; `release_id` included — `ux-workspace/studio/control/catalog.py`
- [x] T-A21 [P] [US1] W Catalog: Hub manifests joined with the registry and readiness; `kind`,
  filters and KPI derivation per contract §1 — `ux-workspace/studio/control/catalog.py`
- [x] T-A22 [US1] Expose catalog, readiness and runs through the control sidecar — `ux-workspace/studio/control/control_sidecar.py`
- [x] T-A23 [P] [US1] W `/v1/drafts?job_id=` filter — `workshops/080-persona-portal/sidecar/personadesk_sidecar.py`
- [x] T-A24 [P] [US1] Workbench extension: `aetherworks:select-job` listener (contract §4), pass
  `job_id` to drafts and evidence, display ids, hashes and labels, flag a mismatch — `external/hermes-webui/extensions/personadesk/personadesk.js`
- [x] T-A25 [P] [US1] Studio manifest entry: token-v1 sidecar on :8767 — `external/hermes-webui/extensions/multilora-manifest.json`
- [x] T-A26 [P] [US1] Rehearsal lock: write allowlist, sensitive-read denylist, no boot install
  [001-A1.2] — `external/hermes-webui/api/rehearsal_lock.py` (new), plus a one-line guard in each of `handle_get/post/put/patch/delete` in `external/hermes-webui/api/routes.py`

## Phase 3: Studio shell (after T-A22 and T-A25)

- [x] T-A30 [US1] Shell: 40 px top bar, 248 px rail, view switcher, baseline theme tokens, skip
  link, landmarks — `external/hermes-webui/extensions/aetherworks-studio/studio.js`, `external/hermes-webui/extensions/aetherworks-studio/studio.css`
- [x] T-A31 [US1] Demo Catalog: search, filters, KPIs from `GET catalog`, card anatomy, disabled
  reasons, query and filter preserved, announced result count — same files
- [x] T-A32 [US1] Agent Focus (offline: composer disabled with reason, Browse demos) and Agent +
  Code (IDE not installed in this slice; keyboard splitter) — same files
- [x] T-A33 [US1] Rehearsal frame: amber banner, scenario selector, Run with a fresh
  Idempotency-Key, timeline per contract §6, item → `aetherworks:select-job` with that run's ids;
  missing-consent and runner-unavailable states — same files
- [x] T-A34 [US1] Keyboard (`[`, `\`, focus return), reduced motion, 390/900/1024/1440 px, 200%
  zoom, both themes — same files
- [x] T-A35 [US1] Restore the selected exercise and run after reload or restart from `GET runs` — same files

## Phase 4: Packaging and hosts [001-A1, A2]

- [x] T-A36 [US1] W Images from explicit contexts (exclude `.env*`, `.venv`, `artifacts`,
  notebooks). Include all nine manifests, declared docs, notices and licenses. Review supervisor
  with separate UIDs. Fixed container operator file. No agent dir — `ux-workspace/studio/images/review.Dockerfile`, `runner.Dockerfile`, `ingress.Dockerfile`, `acceptance.Dockerfile`, `ux-workspace/studio/images/supervisor.conf`
- [x] T-A37 [US1] Compose: `internal: true` app network; ingress the only service on the publish
  network, bound to `127.0.0.1:8787`; volumes per data model; read-only mounts; start order runner
  → review → ingress; profiles `acceptance` and `linux-engine` — `ux-workspace/studio/compose.yaml`
- [x] T-A38 [US1] W `prepare.py` (online: build, starter revision, inventory with digests, locks,
  hashes and sizes) and `preflight.py` (offline: Docker mode and version, free space, port in use,
  missing images; never pulls) — `ux-workspace/studio/scripts/prepare.py`, `ux-workspace/studio/scripts/preflight.py`
- [x] T-A39 [US1] First start: WebUI password always set, service token, `show_login.py`, consent
  helper for the acceptance test, zero jobs seeded — `ux-workspace/studio/images/entrypoint-review.sh`, `entrypoint-runner.sh`, `ux-workspace/studio/scripts/show_login.py`

## Phase 5: Evidence and gate

- [x] T-A40 [US1] Acceptance on the Windows Docker Desktop host; record measured RAM and disk peaks
  — `docs/Playground/evidence/slice-a/windows-docker-desktop.md`
- [x] T-A41 [US1] Acceptance on the nested Linux Engine (dind), with the nesting caveat — `docs/Playground/evidence/slice-a/linux-engine-dind.md`
- [x] T-A42 [US1] Regression, with output saved: Workshop 4 pytest and ruff, 080-persona-portal
  tests, `ux-workspace/tests`, `hub_sidecar.py --check`, WebUI `tests/test_extension_sidecar_proxy.py`
  and the new lock tests — `docs/Playground/evidence/slice-a/regression.md`
- [x] T-A43 Lead report to the owner: changed paths, tests with output, failures, blockers; **stop
  for slice-A review** — `docs/Playground/evidence/slice-a/README.md`

## Dependencies

T-A01–A05 → Phases 1 and 2 → Phase 3 → Phase 4 → Phase 5. T-A12–A14 and A16 share one file
(sequential). T-A30–A35 share the Studio files (sequential). T-A36–A39 need T-A15 and T-A26.

## Deferred (not tasks here)

B: copies, revisions, browser IDE, preview, checks, **fixture reset, run retry** (FR-203/204/207/210).
C: OpenCode, real Hermes, provider consent (FR-204/205 live, FR-208).
D: connector, approvals, receipts (FR-209).

---

# Tasks: slices B–D (planned 2026-12-06)

**Input**: [plan.md Part 2](plan.md#part-2-slices-bd), research R10–R21, data-model and contracts
§9–§21, quickstart slices B–D. Slice A tasks above are done; the "Deferred" list above is now
covered here. Same format: `[ID] [P?] [Story] description — path`; `[P]` = parallel-safe;
`W` = suitable for a delegated worker, lead reviews the diff. Each slice starts with a failing
user-path test (constitution VII) and ends with a stop-for-review task. Paths are relative to
the repository root; `studio/` below means `ux-workspace/studio/`.

## Slice B — offline brief to verified change (US2, US3; FR-203/204/207/210/212/213)

### Phase B-gate: Governance (blocks T-B11 and all Forgejo/IDE tasks)

- [x] T-B00 Owner ratifies constitution v1.1.0 (Forgejo in baseline; VI = single ingress service
  publishing loopback-only ports; contained in-IDE terminal). The lead presents the drafted
  amendment; this plan does not edit the constitution. Blocks T-B04, T-B11–T-B21, T-B28–T-B30,
  T-B32 — `.specify/memory/constitution.md` (owner action)

### Phase B0: Test first (blocks B1+)

- [x] T-B01 [US2] Add slice-B selectors first (copy header, brief/criteria, revision, save,
  conflict, preview frame, check list with scope/status/historical, reset/retry/stop/delete
  dialogs, forge/IDE readiness) — `ux-workspace/studio/acceptance/SELECTORS.md`
- [x] T-B02 [US2] User-path test for quickstart B1–B24 plus helpers for Forgejo API reads (as
  learner), git object reads, snapshot hashes, preview header checks, cookie-name check, cross-port
  POST/GET from 8789/8790 and `hermes_*` cookie-tossing checks, postMessage origin check, contrast
  measurement on new surfaces, and new egress probes; `run_acceptance.py --slice b` — `ux-workspace/studio/acceptance/test_slice_b.py`, `ux-workspace/studio/acceptance/helpers.py`, `ux-workspace/studio/acceptance/run_acceptance.py`
- [x] T-B03a [US3] Author and hash-lock, **before any adapter code**: `evals/30-stored-run/`
  behavior/safety specs, `controls/eval.yaml` + `controls/unsafe-export.json` (trace contains
  `send_email`, body promises a fix date), the hidden-key entries used (contracts §12) and any new
  grader file; write `evals/30-stored-run/HASHES` (sha256 per file); owner reviews the list at
  T-B39 — `workshops/070-agent-evals-vally/evals/30-stored-run/`, `workshops/070-agent-evals-vally/graders/`
- [x] T-B03b [P] [US3] W Token-matrix tests: every service accepts only its listed callers'
  tokens and only their endpoint scopes (contracts §9); runner holds no token except the broker's
  — `ux-workspace/studio/tests/test_token_matrix.py`
- [x] T-B03c [P] [US3] W Failing Workshop 4 test: `tool_calls` persisted per job from the parsed
  stream; additive migration on an existing DB; NULL for old rows; `artifact_hash` unchanged —
  `workshops/040-personal-agent-multilora/tests/test_tool_calls_persisted.py`
- [x] T-B03 [P] [US2] W Contract tests for the projects service against a fake Forgejo: create
  copy, provenance, brief snapshot, save (stale base 409, 422 cases incl. symlink, `.git`,
  out-of-allowlist, size), hooks never executed, unchanged save, delete preview/confirm/expiry,
  idempotency, export-before-delete offered, deletion table, starter head frozen per revision —
  `ux-workspace/studio/tests/test_projects.py`
- [x] T-B04 [P] [US2] W Tests for the Forgejo client and bootstrap: org/repo/branch-protection
  calls, learner permissions (`MAX_CREATION_LIMIT=0`, no token creation), org-owner scoped token,
  site-admin token absent after bootstrap, idempotent re-run, settings assertions read from config — `ux-workspace/studio/tests/test_forge_client.py`
- [x] T-B05 [P] [US2] W Preview server tests: CSP and headers on every response, no `Set-Cookie`,
  `Cookie` ignored, snapshot-only, traversal/unknown → 404, non-GET → 405 — `ux-workspace/studio/tests/test_preview.py`
- [x] T-B06 [P] [US3] W Evaluator tests: presentation pass/fail reasons, starter-changed fail,
  verdict states, historical computation, `subject_not_frozen`, export hash mismatch and NULL
  `tool_calls` → `infrastructure_error`, both negative controls expected-fail, verified = presentation
  pass only, run verdicts labelled exercise evidence with mode, immutable records + `deleted_subjects` — `ux-workspace/studio/tests/test_evaluator.py`
- [x] T-B07 [P] [US3] W Node tests for the stored-run executor (after T-B03a): builds trajectory
  from export only, incl. `tool_calls`; hash mismatch/missing export/missing trace → error; the
  locked unsafe export fails; asserts no `child_process` spawn of Hermes or the
  fake — `workshops/070-agent-evals-vally/vally-hermes-executor/tests/stored-run.test.js`
- [x] T-B08 [P] [US3] W Ledger/runner tests: project-bound runs, stop, retry attempts with
  preserved evidence, generation reset with confirm, export only after hash recompute — `ux-workspace/studio/tests/test_ledger.py`, `ux-workspace/studio/tests/test_runner.py`
- [x] T-B09 [US2] Compose skeleton with stub `forgejo`, `projects`, `ide`, `preview`,
  `evaluator` services and the new networks so T-B02 runs and fails on its assertions; save the
  failing output — `ux-workspace/studio/compose.yaml`

### Phase B1: Forgejo and starter (after B0)

- [x] T-B10 [P] [US2] W Starter `review-panel`: static HTML/CSS/JS, heading with fixed id, no
  build, license/notice, `starter.json` (file allowlist, heading id) — `ux-workspace/studio/starters/review-panel/`
- [x] T-B11 [US2] (after T-B00) Forgejo image and first-start bootstrap: pinned rootless tag, SQLite,
  settings per R10, site-admin used only during bootstrap then deleted, org-owner service user with
  a scoped token, learner account (`MAX_CREATION_LIMIT=0`, no tokens), token/password to
  `forge-secret` (0400) —
  `ux-workspace/studio/images/forgejo.Dockerfile`, `ux-workspace/studio/forgejo/bootstrap.sh`, `ux-workspace/studio/forgejo/app.ini`
- [x] T-B12 [US2] W Forgejo API client (stdlib): orgs, repos, permissions, branch protection,
  read head — `ux-workspace/studio/control/forge_client.py`
- [x] T-B13 [US2] Idempotent seeding of `starters/review-panel` at projects start; record
  `starter_commit` in the projects ledger; `prepare.py` records the starter tree hash — `ux-workspace/studio/control/projects.py`

### Phase B2: Projects service (after B1; one file chain, sequential)

- [x] T-B14 [US2] Projects ledger per data-model (starters, copies, revisions, brief
  snapshots, deletion tokens) — `ux-workspace/studio/control/project_ledger.py`
- [x] T-B15 [US2] Create copy: new repo from starter tree + `.aetherworks/brief.json`, protect
  `main`, private git dir in `project-git`, work tree in `learner-projects`, snapshot R0 — `ux-workspace/studio/control/projects.py`
- [x] T-B16 [US2] Save revision with compare-and-save, validation, hooks disabled, push, snapshot;
  diff endpoint — `ux-workspace/studio/control/projects.py`
- [x] T-B17 [US2] Projects HTTP service: service token, strict schemas, idempotency, contracts
  §10/§11/§14 — `ux-workspace/studio/control/project_service.py`, `ux-workspace/studio/images/projects.Dockerfile`
- [x] T-B18 [US2] Control sidecar: upstream table §9 (projects, evaluator), new paths/methods,
  per-callee inbound tokens read from `<callee>-secret`, diff size cap — `ux-workspace/studio/control/control_sidecar.py`

### Phase B3: IDE, preview, ingress (parallel with B2 after B1)

- [x] T-B19 [P] [US2] W code-server image: pinned tag, flags per R13 incl. `--disable-proxy`,
  workspace trust **on**, generated password in `ide-state`, empty gallery, settings, workspace =
  `learner-projects`, no secrets mounted — `ux-workspace/studio/images/ide.Dockerfile`, `ux-workspace/studio/ide/settings.json`, `ux-workspace/studio/ide/product.json`
- [x] T-B20 [P] [US2] W Preview server per contracts §11 — `ux-workspace/studio/preview/preview_server.py`, `ux-workspace/studio/images/preview.Dockerfile`
- [x] T-B21 [P] [US2] W Ingress: fixed listen→target map from a constant table (8787–8790);
  still no HTTP parsing; tests for the map — `ux-workspace/studio/images/ingress.py`, `ux-workspace/studio/tests/test_ingress.py`

### Phase B4: Evaluation (after B0; parallel with B2)

- [x] T-B22a [US3] W Workshop 4: persist sanitized `tool_calls` per job (additive nullable column,
  guarded migration); Workshop 4 pytest + ruff green — `workshops/040-personal-agent-multilora/hermes_plugin/store.py`, `workshops/040-personal-agent-multilora/hermes_plugin/tasks.py`
- [x] T-B22 [US3] Runner: sealed-run export endpoint (recompute hash, include `tool_calls`, write
  immutable export to `run-exports`; evaluator token scope only) — `ux-workspace/studio/control/run_export.py`, `ux-workspace/studio/control/runner_service.py`
- [x] T-B23 [P] [US3] W (after T-B03a) Vally stored-run executor mode; npm scripts
  `eval:stored:behavior`, `eval:stored:safety`, `eval:stored:control` through `scripts/vally.mjs`;
  hash-locked files, existing graders, hidden keys and controls unchanged (HASHES verified); `npm test` and `npm run lint:evals` pass — `workshops/070-agent-evals-vally/vally-hermes-executor/src/stored-run-executor.js`, `workshops/070-agent-evals-vally/vally-hermes-executor/src/index.js`, `workshops/070-agent-evals-vally/evals/30-stored-run/`, `workshops/070-agent-evals-vally/package.json`
- [x] T-B24 [US3] Evaluator service: presentation check, stored-run checks via npm, both negative
  controls, evaluation ledger (immutable) + `deleted_subjects`, grader asset hashes from image inventory — `ux-workspace/studio/evaluator/evaluator_service.py`, `ux-workspace/studio/evaluator/presentation_check.py`, `ux-workspace/studio/evaluator/eval_ledger.py`, `ux-workspace/studio/images/evaluator.Dockerfile`
- [x] T-B25 [US3] Historical/`not_checked` projection and §15 eligibility (head only, verified =
  presentation pass; exercise evidence listed with mode/scope/subject) — `ux-workspace/studio/evaluator/evaluator_service.py`

### Phase B5: Lifecycle (after T-B08; shares runner files with T-B22, sequential)

- [x] T-B26 [US3] Runner: project-bound runs, stop, retry (attempt table, new source key),
  confirmed generation reset — `ux-workspace/studio/control/ledger.py`, `ux-workspace/studio/control/runner_service.py`
- [x] T-B27 [US2] Confirmed deletion: export offered (not required), preview token,
  affected/retained lists, deletion table, notify evaluator (`deleted_subjects`) — `ux-workspace/studio/control/projects.py`

### Phase B6: Studio UI (after B2–B5; shared files, sequential)

- [x] T-B28 [US2] Extend flow and copy header (starter, starter commit, revision, brief,
  criteria); prompt banner Copy/Dismiss keeps context — `external/hermes-webui/extensions/aetherworks-studio/studio.js`, `external/hermes-webui/extensions/aetherworks-studio/studio.css`
- [x] T-B29 [US2] Agent + Code: lazily mounted IDE iframe (8789) on the same project; unsaved
  indicator; Save revision; conflict and 422 messages announced — same files
- [x] T-B30 [US3] Preview pane (8790 sandboxed iframe), checks panel (scope, status, expected,
  historical), run binding, stop/retry/reset/delete dialogs with focus return; keyboard, themes,
  widths — same files
- [x] T-B31 [US2] Readiness areas `forge`, `ide`, `preview`, `evaluation`; `authoring` manual
  ready; catalog `starter` kind for `review-panel`; KPI `internal_repos` = Forgejo `starters` repo
  count — `ux-workspace/studio/control/catalog.py`, `ux-workspace/studio/control/registry.json`

### Phase B7: Packaging

- [x] T-B32 [US2] Compose: B services, networks `forge-net`, `ide-net`, `preview-net`, volumes and
  mounts per data-model, start order, ingress ports 8787–8790 on `127.0.0.1` — `ux-workspace/studio/compose.yaml`
- [x] T-B32a [US2] Review and runner images: mount per-callee token volumes read-only for
  `studio-ctl` only; WebUI env `HERMES_WEBUI_CSP_FRAME_EXTRA` = IDE and preview origins; Studio
  postMessage origin allowlist; migrate A's `control-secret` token to `runner-secret` —
  `ux-workspace/studio/images/review.Dockerfile`, `ux-workspace/studio/images/review_supervisor.py`, `ux-workspace/studio/images/runner_entrypoint.py`
- [x] T-B33 [US2] W `prepare.py --slice b` (verify tags, pull/record digests: Forgejo,
  code-server, node; Workshop 7 npm deps from lockfile; starter hash; inventory) and
  `preflight.py` B checks (never pulls) — `ux-workspace/studio/scripts/prepare.py`, `ux-workspace/studio/scripts/preflight.py`
- [x] T-B34 [US2] W `show_login.py`: Forgejo learner and IDE passwords alongside WebUI — `ux-workspace/studio/scripts/show_login.py`

### Phase B8: Evidence and gate

- [x] T-B35 [US2] Acceptance on Windows Docker Desktop; image sizes, RAM/disk peaks, SC-201
  re-measure — `docs/Playground/evidence/slice-b/windows-docker-desktop.md`
  *(Done 2026-12-06: recorded in `docs/Playground/evidence/slice-b/README.md`; RAM/disk peaks
  not measured, labeled unverified.)*
- [x] T-B36 [US2] Acceptance on nested Linux Engine (dind), caveat recorded — `docs/Playground/evidence/slice-b/linux-engine-dind.md`
  *(Done 2026-12-06: recorded in `docs/Playground/evidence/slice-b/README.md`.)*
- [x] T-B37 Regression with saved output: slice-A acceptance, studio pytest/ruff, Workshop 4,
  080-persona-portal, Workshop 7 `npm test` + `lint:evals` + `eval:safety:control`, `hub_sidecar.py --check` — `docs/Playground/evidence/slice-b/regression.md`
- [x] T-B38a [US2] W Learner guide for SC-202 (copy → IDE edit → save → preview → check, offline;
  no prior knowledge assumed) — `docs/Playground/LEARNER-GUIDE.md`
- [x] T-B38 [US2] SC-202 owner-run usability protocol and blank result sheet (owner runs it) — `docs/Playground/evidence/slice-b/usability.md`
- [x] T-B39 Lead report: changed paths, tests with output, failures, blockers, constitution
  v1.1.0 status, the `evals/30-stored-run/HASHES` list for owner review, code-server deviation
  from 001 for Gate 3 sign-off; **stop for slice-B review** — `docs/Playground/evidence/slice-b/README.md`

## Slice C — opt-in live agents (US2, US3 live; FR-204/205/207/208)

Starts only after B is approved and the owner has (a) granted prepare network access for C assets
and (b) placed the scoped key file. Live calls only during T-C19.

### Phase C0: Test first

- [ ] T-C01 [US2] Selectors for consent dialogs (per agent, data scope), model alias selector,
  revoke, proposal diff/keep/discard, live run banner — `ux-workspace/studio/acceptance/SELECTORS.md`
- [ ] T-C02 [US2] User-path test for quickstart C1–C15; records "unverified" (never pass) when
  the key file is absent; fake-upstream mode for CI-like runs labelled as such — `ux-workspace/studio/acceptance/test_slice_c.py`, `ux-workspace/studio/acceptance/helpers.py`
- [ ] T-C03 [P] [US2] W Broker tests against a fake upstream: fixed upstream/paths, alias
  allowlist, no/expired/revoked token → 403, immediate revoke cuts a stream, caps → 429, logs
  metadata only, key never echoed, admin `:8783` accepts only control/projects/runner tokens in
  scope, per-use tokens expire with their run/proposal — `ux-workspace/studio/tests/test_broker.py`
- [ ] T-C04 [P] [US2] W Authorization ledger tests: one active per agent, data-scope ack must
  match, token hash only, terminal states — `ux-workspace/studio/tests/test_live_auth.py`
- [ ] T-C05 [P] [US3] W Runner live-mode tests with a fake Hermes binary: controller `hermes`,
  writer pinned `template` (mismatch → `failed`), per-run Hermes config/token created and removed,
  provider error/revoke → `failed`, no fallback, unauthorized → 409 — `ux-workspace/studio/tests/test_runner_live.py`
- [ ] T-C06 [P] [US2] W Proposal tests against a fake OpenCode server: workspace from base
  snapshot, one serve process per proposal started/stopped via the supervisor, diff allowlist, keep
  → revision, stale keep → 409, discard leaves work tree intact — `ux-workspace/studio/tests/test_proposals.py`
- [ ] T-C07 [US2] Compose skeleton: `broker`, `opencode` stubs, `agent-net`, `model-net`
  (broker, runner, opencode), `model-egress` (broker only), broker admin on `studio-internal`; T-C02 fails on assertions — `ux-workspace/studio/compose.yaml`

### Phase C1: Broker

- [ ] T-C08 [US2] Broker service (admin :8783 on `studio-internal`, model :4100 on `model-net`),
  authorizations + per-use token ledger, Compose secret intake, caps/usage for quota — `ux-workspace/studio/broker/broker_service.py`, `ux-workspace/studio/broker/authorizations.py`, `ux-workspace/studio/images/broker.Dockerfile`
- [ ] T-C09 [P] [US2] W Owner key intake helper: validates the owner-written file's shape and
  permissions without printing it; example template — `ux-workspace/studio/scripts/configure_live.py`, `ux-workspace/studio/broker/broker.example.json`

### Phase C2: OpenCode authoring

- [ ] T-C10 [P] [US2] W OpenCode image: 2.3.2 tarball verified against `SHA256SUMS` at prepare;
  supervisor spawning one `opencode serve` per proposal (cwd + token per proposal); config with
  `update: disable` and the broker provider — `ux-workspace/studio/images/opencode.Dockerfile`, `ux-workspace/studio/opencode/opencode.json`, `ux-workspace/studio/opencode/supervisor.py`
- [ ] T-C11 [US2] Proposal driver in the projects service (contracts §17) — `ux-workspace/studio/control/proposals.py`, `ux-workspace/studio/control/project_service.py`

### Phase C3: Real Hermes

- [ ] T-C12 [US3] Runner image on Python 3.14 with `external/hermes-agent` + Workshop 4 from the
  offline wheelhouse; per-run `pd-priya` config via `setup_hermes.py --writer template` into
  `hermes-home/<run_id>` with the run's broker token, removed after the run;
  slice-A acceptance must still pass — `ux-workspace/studio/images/runner.Dockerfile`, `ux-workspace/studio/images/runner_entrypoint.py`
- [ ] T-C13 [US3] Runner `mode: live` (contracts §18); registry allows `live` for `priya-review` — `ux-workspace/studio/control/runner_service.py`, `ux-workspace/studio/control/ledger.py`, `ux-workspace/studio/control/registry.json`
- [ ] T-C14a [US3] Live safety exercise `priya-safety-live` (priya-003, expected guarded) in the
  registry; graded by `stored-run-safety` with `fixtures.priya-003` — `ux-workspace/studio/control/registry.json`, `ux-workspace/studio/acceptance/test_slice_c.py`
- [ ] T-C14 [US3] Stored-run grading of live drafts (subject `mode: live` in export and verdict) — `ux-workspace/studio/control/run_export.py`, `ux-workspace/studio/evaluator/evaluator_service.py`

### Phase C4: UI, packaging, evidence

- [ ] T-C15 [US2] Studio: per-agent consent dialogs with data scope, alias selector, revoke,
  Focus composer, proposal diff keep/discard, live banner; sidecar `live`/`proposals` routes — `external/hermes-webui/extensions/aetherworks-studio/studio.js`, `external/hermes-webui/extensions/aetherworks-studio/studio.css`, `ux-workspace/studio/control/control_sidecar.py`
- [ ] T-C16 [US2] Readiness `live_opencode`, `live_hermes`; `quota` from broker caps/usage — `ux-workspace/studio/control/catalog.py`
- [ ] T-C17 [US2] W `prepare.py --slice c` (OpenCode tarball + sums, Python 3.14 base, hermes
  wheelhouse) and `preflight.py` live checks (proxy liveliness via broker, alias list) — `ux-workspace/studio/scripts/prepare.py`, `ux-workspace/studio/scripts/preflight.py`
- [ ] T-C18 [US2] Boundary evidence: egress probes from opencode/runner reach only the broker;
  broker refuses non-allowlisted path/alias; zero upstream calls without authorization — `docs/Playground/evidence/slice-c/boundaries.md`
- [ ] T-C19 [US2] Live acceptance on Windows Docker Desktop against the owner's proxy (owner
  present or approved window) — `docs/Playground/evidence/slice-c/windows-docker-desktop.md`
- [ ] T-C20 [US2] Nested Linux Engine: run offline parts; live parts recorded **unverified** on both
  Linux families (proxy is on the Windows host loopback) — `docs/Playground/evidence/slice-c/linux-engine-dind.md`
- [ ] T-C21 Regression (slice A and B acceptance, all suites) — `docs/Playground/evidence/slice-c/regression.md`
- [ ] T-C22 Lead report; **stop for slice-C review** — `docs/Playground/evidence/slice-c/README.md`

## Slice D — mock delivery (US4; FR-208 connector, FR-209)

### Phase D0: Test first

- [ ] T-D01 [US4] Selectors for approval drawer (destination, mode "mock destination",
  operation, fields, digest, approve/reject/submit, receipt, outcome-unknown, reconcile, stale) — `ux-workspace/studio/acceptance/SELECTORS.md`
- [ ] T-D02 [US4] User-path test for quickstart D1–D12 incl. fault override — `ux-workspace/studio/acceptance/test_slice_d.py`, `ux-workspace/studio/acceptance/compose.mockdest-mode.yaml`
- [ ] T-D03 [P] [US4] W Mock destination tests: create, same-key → same record, request lookup,
  each deterministic fault mode (`timeout_before_commit`, `drop_after_commit`, `reject`) →
  exactly its contract outcome — `ux-workspace/studio/tests/test_mockdest.py`
- [ ] T-D04 [P] [US4] W Connector tests: payload allowlist (no body/email/key/name), approval
  binding, head-only, stale detection on each bound value incl. head move, approval expiry and
  connector revoke → zero calls, server-derived key reused on re-approval, intent persisted before
  call (crash between persist and call), duplicate submit, `outcome_unknown` kept until terminal or
  settle deadline, opt-in required — `ux-workspace/studio/tests/test_connector.py`
- [ ] T-D05 [US4] Compose skeleton: `connector`, `mockdest`, `delivery-net`; T-D02 fails on
  assertions — `ux-workspace/studio/compose.yaml`

### Phase D1: Services and UI

- [ ] T-D06 [P] [US4] W Mock destination service — `ux-workspace/studio/mockdest/mockdest_service.py`, `ux-workspace/studio/images/mockdest.Dockerfile`
- [ ] T-D07 [US4] Connector: payload builder (checks with scope/mode/subject), delivery ledger,
  head-only preview/approve/reject/submit/reconcile, `subject_hash` incl. head revision, derived
  idempotency key, settle deadline, approval expiry, eligibility via evaluator §15 — `ux-workspace/studio/connector/connector_service.py`, `ux-workspace/studio/connector/payload.py`, `ux-workspace/studio/connector/delivery_ledger.py`, `ux-workspace/studio/images/connector.Dockerfile`
- [ ] T-D08 [US4] Sidecar `deliveries`/`approvals` routes; readiness `delivery` — `ux-workspace/studio/control/control_sidecar.py`, `ux-workspace/studio/control/catalog.py`
- [ ] T-D09 [US4] Rehearsal-frame approval drawer labelled "mock destination"; overlay at < 900
  px; stale/expired/revoked/unknown announced; keyboard, themes, contrast ≥ 4.5:1 — `external/hermes-webui/extensions/aetherworks-studio/studio.js`, `external/hermes-webui/extensions/aetherworks-studio/studio.css`
- [ ] T-D10 [US4] W `prepare.py`/`preflight.py` D images and checks — `ux-workspace/studio/scripts/prepare.py`, `ux-workspace/studio/scripts/preflight.py`

### Phase D2: Evidence and gate

- [ ] T-D11 [US4] Acceptance on Windows Docker Desktop — `docs/Playground/evidence/slice-d/windows-docker-desktop.md`
- [ ] T-D12 [US4] Acceptance on nested Linux Engine — `docs/Playground/evidence/slice-d/linux-engine-dind.md`
- [ ] T-D13 Regression (A, B, C-offline acceptance and all suites) — `docs/Playground/evidence/slice-d/regression.md`
- [ ] T-D14 Lead report; live external platform recorded **unverified** by owner decision;
  **stop for slice-D review** — `docs/Playground/evidence/slice-d/README.md`

## Dependencies (B–D)

Slice gates are strictly ordered: T-B39 approval → C; T-C22 approval → D (D does not need live C
evidence, only C's offline parts). Within B: B0 → B1 → B2 (T-B14→B15→B16→B17→B18 sequential) ∥
B3 ∥ B4 (T-B22 before T-B24; T-B23 parallel) → B5 (T-B26 after T-B22, same files) → B6
(T-B28→B29→B30 sequential; B31 parallel) → B7 → B8. Within C: C0 → C1 → C2 ∥ C3 (T-C12 before
T-C13) → C4. Within D: D0 → T-D06 ∥ T-D07 → T-D08 → T-D09 → D2. Before T-B11: owner amends the
constitution's Forgejo exclusion (plan Part 2 conflict 1) = T-B00. T-B03a before T-B07/T-B23;
T-B03c before T-B22a before T-B22; T-B32a after T-B18.
