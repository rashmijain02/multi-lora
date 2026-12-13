# AetherWorks Studio slice B: evidence

**Feature:** `specs/002-aetherworks-studio` slice B (edit a project copy in an internal Git server,
preview it, run checks, bind runs). **Recorded:** 2026-12-06 by the implementation lead.
**Constitution:** v1.1.0.

## Hosts and versions (measured)

| Gate | Host | Engine | Result |
|---|---|---|---|
| T-B35 | Windows 11 Enterprise 10.0.26300, Docker Desktop | Docker Engine 29.9.2, Compose v5.6.1 | `run_acceptance.py --slice all --engine host`: passed, 47 passed / 0 failed |
| T-B36 | Same machine, Linux Docker Engine nested in Docker Desktop's VM (dind) | inner Engine 29.10.1 | `run_acceptance.py --slice all --engine linux-engine`: passed, 47 passed / 0 failed |

Both runs used fresh volumes and a release built by `prepare.py --slice b`; preflight 30/30.
`--slice all` covers slice A (main, failure, interrupt, persistence phases) and B01–B24, B12b,
B22a (phases b-main, b-invalid, b-persistence, b-tamper, b-stop, b-lifecycle, b-degraded-ide,
b-degraded-evaluator, b-degraded-forgejo, b-final).

**Caveat (T-B36):** the Linux run is Docker Engine nested in Docker Desktop, not a bare-metal Linux
host. Bare-metal Linux is **unverified**.

## Pinned images (digests verified by `prepare.py`)

| Image | Digest | Size |
|---|---|---|
| `codeberg.org/forgejo/forgejo:15.0.12-rootless` | `sha256:b670d772…76b9dd` | 262 MB |
| `codercom/code-server:4.146.0` | `sha256:fc708b18…f99c9` | 1.57 GB |
| `python:3.12.16-slim` (base) | `sha256:5b5fe805…c15016` | — |
| `node:22.23.5-trixie-slim` (evaluator base) | `sha256:f0960f8d…f9e6` | — |

Built images: review 270 MB, runner 189 MB, ingress 177 MB, projects 322 MB, evaluator 765 MB
(Node 22.23.5, npm 10.9.9, Vally 0.20.0), ide 1.58 GB, preview 177 MB; acceptance 3.5 GB (test
only, not shipped). Starter `review-panel` commit `bf1cf75281af9c46a01ad56e5d68b18611830d41`.

## Measurements

- **SC-201** (Focus → run → exact job in the Workbench), re-measured by B24 on the slice-B stack:
  32.5 s (host), 32.6 s (linux-engine).
- **RAM and disk peaks:** **unverified** (not measured in this slice).
- **Offline:** the stack runs from prepared images with no network after `prepare`; a run with the
  network physically disconnected was **not** performed (unverified).

## What the acceptance run proves (selected)

- **Internal Git server:** Forgejo is reachable only through ingress on `127.0.0.1:8788`.
  Registration is off: the page says so, a sign-up POST returns 403, and an operator read shows no
  user was created. The session cookie `aw_forge_session` is HttpOnly, SameSite=Strict, Path=/.
- **Learner authority (B06):** with a token the learner minted in Forgejo's web settings, the
  following are all 403: contents write, branch rule, creating a repo in `learners` or `starters`,
  creating an org. Push to a copy is refused by the pre-receive hook (protected `main`). Push to the
  starter is refused (archived). Creating a personal repo returns 500 with Forgejo's
  `maximum limit of repositories [limit: 0]` log line, and an operator read confirms nothing was
  created (accepted exception, documented in `ux-workspace/studio/acceptance/SELECTORS.md`).
  A password push fails with 401 because basic authentication is off; it is recorded as
  authentication, not as an authorization refusal.
- **Operator reads:** the harness reads Forgejo ground truth through
  `docker compose exec -T forgejo` (read-only git and the Forgejo CLI), 46 reads, each logged as
  operator-side in the run's `forge-reads.json`. They are not learner authority.
- **Service tokens:** every service accepts only its listed callers; each mismatch returns the
  expected 403/404. No secrets or draft-body markers in any container log.
- **Truthful checks:** stored-run grader files match `evals/30-stored-run/HASHES`. Negative
  controls fail as expected and are never deliverable. A new head revision reads `not_checked`;
  older verdicts read historical. A tampered export is an infrastructure error and grading is not
  started.
- **Degraded services:** with the IDE, evaluator or Forgejo stopped, only that area is disabled and
  the rest of the Studio keeps working.

## Regression (T-B37)

| Suite | Result |
|---|---|
| Studio pytest (`ux-workspace/studio/tests`) | 487 passed, 3 skipped; ruff clean |
| Workshop 4 (`workshops/040-personal-agent-multilora`) | 140 passed, 9 skipped; ruff clean |
| Workshop 8 (`workshops/080-persona-portal/tests`) | 57 passed |
| `ux-workspace/tests` | 33 passed |
| Hub `hub_sidecar.py --check` | all workshops ok, exit 0 |
| Workshop 7 (`workshops/070-agent-evals-vally`) `npm test` / `npm run lint:evals` | 36 passed, 0 failed / specs valid |
| WebUI fork: rehearsal lock, extension, sidecar-proxy tests | 896 passed, 7 skipped, 1 failed on the Windows console code page (`UnicodeEncodeError`); passes with `PYTHONUTF8=1` (10 passed) |
| WebUI fork full suite | stops at an upstream test that needs `os.uname` (not available on Windows); not caused by this change |

## Known gaps and limitations

1. **Learner can mint a Forgejo token in web settings.** Forgejo 15 has no switch to turn this
   off. API minting is blocked (basic auth off). The acceptance run shows such a token cannot push
   to the starter or a copy, or create repos, orgs or branch rules.
2. **Forgejo answers the repo-limit refusal with 500**, not 403 (upstream behavior).
3. **Delete preview shows run and check counts as "unknown":** the projects service is not allowed
   to read runs or checks.
4. **Project export through the Studio is capped at 480 KiB** (below WebUI's 512 KiB sidecar
   proxy limit); a larger copy is downloaded from Forgejo.
5. **The Node base image** was 11 days old when pinned (below the two-week age the lead normally
   uses); owner to confirm or ask for an older pin.
6. **Starter license:** `review-panel` is MIT-0; owner to confirm.
7. Bare-metal Linux, RAM/disk peaks and a physically disconnected run are unverified.
