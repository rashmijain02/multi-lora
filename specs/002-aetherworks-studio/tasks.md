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
  non-awaiting → 404; no param unchanged) — `workshops/persona-portal/tests/test_sidecar.py`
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
- [x] T-A15 [US1] W Control sidecar: token-v1 check (persona-portal pattern), path and method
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
- [x] T-A23 [P] [US1] W `/v1/drafts?job_id=` filter — `workshops/persona-portal/sidecar/personadesk_sidecar.py`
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
- [x] T-A42 [US1] Regression, with output saved: Workshop 2 pytest and ruff, persona-portal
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
