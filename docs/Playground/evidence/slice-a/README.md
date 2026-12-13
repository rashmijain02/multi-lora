# AetherWorks Studio slice A: evidence and lead report

**Feature:** `specs/002-aetherworks-studio` | **Date:** 2026-12-06 | **Status:** slice A complete
for owner review. Nothing is committed.

This file records measured results only. "Prepared runtime" here means the prepared release
started with `--pull never --no-build` on internal-only networks. It is **not** a live-model or
live-integration result: every run used the deterministic fake worker and the template writer.

## Verdict per gate

| Gate | Result | Evidence |
|---|---|---|
| User-path acceptance, Windows Docker Desktop (Linux engine) | **Pass**: 19/19 tests | [windows-docker-desktop.md](windows-docker-desktop.md) |
| User-path acceptance, Linux Docker Engine | **Pass**: 19/19 tests, **nested** in Docker Desktop's VM (docker:dind), not bare-metal Linux | [linux-engine-dind.md](linux-engine-dind.md) |
| SC-201: first reviewable draft ≤ 300 s from `compose up` | **Pass**: 24.3 s (Windows), 27.2 s (nested Linux) | both host files |
| No external requests | **Pass** within the stack: egress probes from review and runner fail; 956 and 954 browser requests, all to `127.0.0.1:8787` | both host files |
| Physically disconnected run (owner unplugs network) | **Not run** | owner step, see below |
| Regression of existing suites | **Pass**: no new failures | [regression.md](regression.md) |
| Bare-metal Linux host | **Unverified**: no such host available | owner decision R7 |
| RAM and disk peak floors | **Not measured** | image sizes only, below |
| Usability (SC-202), live agents, grading, delivery | Out of slice A | slices B–D |

## What changed (all uncommitted)

| Path | Change |
|---|---|
| `.specify/memory/constitution.md` | v1.0.0, ratified by the owner 2026-12-05 |
| `specs/002-aetherworks-studio/` | plan, research, data model, contract, quickstart, tasks (spec, handoff and checklist were pre-existing; checklist note updated) |
| `ux-workspace/studio/control/` | new: run ledger, registry, runner service, control sidecar, catalog/readiness |
| `ux-workspace/studio/tests/` | new: 87 contract/unit tests |
| `ux-workspace/studio/acceptance/` | new: 19-step user-path test, host harness, selector contract |
| `ux-workspace/studio/images/`, `compose.yaml`, `scripts/`, `.dockerignore` | new: images, supervisor, prepare/preflight/show_login |
| `ux-workspace/.gitignore` | `.ruff_cache/` added |
| `workshops/080-persona-portal/sidecar/personadesk_sidecar.py` + tests | `/v1/drafts?job_id=` |
| `external/hermes-webui` (submodule, uncommitted) | rehearsal lock (`api/rehearsal_lock.py`, 14-line guard in `api/routes.py`/`server.py`, tests); new `extensions/aetherworks-studio/`; Workbench job selection in `extensions/personadesk/`; manifest entry |

Workshop 2, the Hub sidecar, Vally, `external/hermes-agent` and `external/CLM` are unchanged.

## Deviations from 001, recorded and approved

- Control bridge is an extension sidecar, not core `/api/playground/*` routes (owner, Gate 2).
- Fixture reset and run retry moved to slice B (owner, Gate 2).
- Startup recovery cancels never-started native jobs (`queued → cancelled`) because Workshop 2
  forbids `queued → failed`; running jobs become `failed`. `reconcile` is never used.
- WebUI's CDN assets are vendored into the review image at build time from npm tarballs verified
  against registry integrity; the page's own SRI hashes validate the local bytes. WebUI source
  itself is not changed for this.

## Known limits and open items

1. **Offline proof is network isolation, not an unplugged host.** Recommended owner step:
   unplug the network, `docker compose -f ux-workspace/studio/compose.yaml up -d --pull never --no-build`, repeat the user path.
2. Port check: the host's LAN addresses time out (Windows firewall drops) instead of refusing;
   accepted as "not reachable". Through `host.docker.internal` (Docker Desktop's loopback proxy)
   the port is reachable; recorded as an observation.
3. 34 pre-existing WebUI tests fail on this Windows host with or without these changes (WSL
   bash and POSIX-permission checks).
4. WebUI logs every 10-second healthcheck call; noisy but contains no secrets (verified).
5. The repository has no license file; the image ships WebUI's LICENSE and a generated NOTICE.
6. `CLAUDE.md` still says Docker Linux containers are unavailable on this host; that is stale.
7. Submodule edits need a commit on the fork's `multilora-ux` branch and a pointer update here,
   only when the owner asks.

## Image sizes (release `rel-…-d2788f4118` rebuilt 2026-12-06)

runner 188 MB, review 269 MB, ingress 177 MB, acceptance 3,504 MB (test-only, includes Chromium).
