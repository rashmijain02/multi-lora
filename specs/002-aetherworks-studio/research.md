# Phase 0 research: AetherWorks Studio (002)

**Date:** 2026-12-05 | **Scope:** slice A decisions; later slices noted only where A must not
foreclose them. Every finding below was observed in this checkout on 2026-12-05 unless labeled
*Inferred*. Pinned sources: `external/hermes-webui` @ `22d98402`, `external/hermes-agent` @
`710fa8a0` (both initialized for inspection; neither modified).

## Observed baseline

| Area | Finding | Evidence |
|---|---|---|
| Host | Windows 11; Docker Desktop 4.97, Linux engine 29.9.2 (`desktop-linux` context), Compose v5.6.1; 24 CPU / 32 GB. No user WSL distro. The repo note that Linux containers are unavailable is stale. | `docker info`, `docker compose version` |
| Workshop 2 | `uv sync --extra dev`; `pytest`: 133 passed, 9 skipped (CLM client, numpy); `ruff`: clean. | run from `workshops/personal-agent-multilora` |
| Real deterministic run | `personadesk --profile pd-priya --hermes-bin scripts/fake_hermes.py run --fixture priya-001`: 0.76 s, `awaiting_review`, draft `<job>-r1`, writer `template`, evidence `fixture:priya-001` + `policy:support-escalation` with hashes; body contains KI-2211, ESC-PRIYA-001 and next update `2026-10-20T19:00:00+00:00`; blocked `send_email`, `issue_refund`, `promise_fix_date`, `change_account`. | scratch DB under git-ignored `artifacts/` |
| Idempotency | Default source key is fixed per fixture/task (`hermes_plugin/commands.py:142`); a repeat returns the same job without executing (`store.py:115`). An explicit `--source-key` yields a new job with byte-identical body and evidence; `artifact_hash` differs because it covers `job_id`. | two-run comparison |
| Pre-execution binding | `run --no-execute --source-key K` creates a queued job; a later `run --source-key K` executes that queued job (`commands.py:56,148-149`). No Workshop 2 change needed to persist a job before execution. | source |
| State DB path | The CLI ignores an inherited `PERSONADESK_STATE_DB`; it uses `--state-db` or `artifacts/state/<profile>.db` and then exports it to workers (`commands.py:270-273`). Runner must pass `--state-db` explicitly. | observed |
| Workbench sidecar | GET-only, loopback, token-v1, `mode=ro` (`persona-portal/sidecar/personadesk_sidecar.py:109`). `/v1/drafts` and `/v1/evidence` return only `awaiting_review` jobs (`:127`); evidence accepts `?job_id=`, drafts does not. | source |
| Workbench UI | `extensions/personadesk/personadesk.js` is an injected drawer; no job selection, no URL/hash/event input; evidence fetched without `job_id` (`:142`). | source |
| WebUI server | stdlib `http.server`; one router `api/routes.py`; auth checked before routing (`api/auth.py:1211`); POSTs pass `_check_csrf` (`routes.py:6878`) before the extension sidecar proxy (`routes.py:18007`), which also requires same-origin provenance for every method (`routes.py:7156`), consent, and injects token-v1 while stripping client auth headers (`routes.py:7042,7187`). Proxy timeout 10 s (`routes.py:7197`). | source |
| WebUI extensions | Cannot register backend routes (`docs/EXTENSIONS.md:46`); can inject JS/CSS and reach a consented loopback sidecar for any method. | source |
| Rehearsal lockdown | No existing flag disables chat, terminal, extension install or settings writes. Boots without hermes-agent (warns, `api/config.py:1134`); may attempt `auto_install_agent_deps` if pointed at an agent dir (`server.py:628`). | source |
| Studio UI | No Focus, Catalog, split or rehearsal-frame code exists; `ux-workspace/playground-prototype/` is an empty directory. | search |

## Decisions

### R1. Control bridge location — **owner decision at Gate 2**

- **Option 1 (recommended): extension-owned control sidecar.** A new `aetherworks-studio`
  WebUI extension declares a token-v1 loopback sidecar. Browser calls
  `/api/extensions/aetherworks-studio/sidecar/v1/{catalog,readiness,runs,runs/<id>}`. Core
  already enforces login, CSRF token, same-origin provenance, consent and token injection on
  this path. The sidecar is a thin authenticated forwarder to the runner service, which holds a
  distinct service token. No WebUI core change for the bridge.
- **Option 2: core routes** at `/api/playground/*` in `api/routes.py`, as 001 contracts §1–2
  proposed before the source was inspected. Matches the 001 URL contract exactly; requires a
  reviewed core patch in a 35k-line router and keeping it rebased.
- **Why 1:** constitution VIII (minimal upstream change) and the existing proxy already provides
  every check 001 demanded. It deviates from 001's literal URLs and from 001's "not an
  extension-owned route" wording; the deviation is recorded here and in the contract, and the
  existing Hub/Workbench sidecars stay GET-only as 001 requires (the control sidecar is a third,
  separate sidecar). The 10 s proxy timeout is compatible: `POST /runs` returns 202 after
  persisting the run, and execution happens in the runner.

### R2. Rehearsal lockdown needs one small core change

An extension cannot disable WebUI routes. Add one env flag (proposed
`HERMES_WEBUI_REHEARSAL_LOCK=1`) that makes **writes an allowlist** (auth, consent, consented
extension proxy) and denies sensitive reads (terminal, files, git, crons output, transcripts,
settings). A denylist is not enough: the router also exposes `/api/commands/exec`
(`routes.py:19950`), `/api/file/save` and `/api/file/delete` (`:19885`, `:19882`) and
`/api/git/push` (`:19872`), among others. Without the lock the review container keeps shell, file
and git authority (violates constitution VI). Tests enumerate every write route. The change is a
submodule commit on `multilora-ux` with a pointer update here, made only when the owner permits.

### R3. Studio shell as an extension overlay, not core panels

Agent Focus, Agent + Code, Demo Catalog and Live Demo Rehearsal Frame are rendered by the
`aetherworks-studio` extension as a full-viewport shell injected over WebUI (as `hub.js` already
does with an overlay). Core `index.html`/`panels.js` stay untouched. Trade-off: no first-class
rail entry; acceptable for A. Plain JS, no bundler, local assets only, CSP-safe.

### R4. Runner drives the PersonaDesk CLI, not its internals

Per run: `personadesk --profile pd-priya --state-db <db> --hermes-bin scripts/fake_hermes.py run
--fixture priya-001 --source-key run:<run_id>:g<generation>:draft_reply --no-execute`, persist the
returned `job_id` in the ledger, then the same command without `--no-execute`. Argument arrays,
cwd = packaged Workshop 2 root, fixed operator file, `PERSONADESK_WRITER_BACKEND=template`.
Success = exit 0, terminal JSON `ok`, job `awaiting_review`, and a draft row whose
`artifact_hash` recomputes. Anything else is `failed`/`interrupted`.

### R5. Workbench exact-job selection

- Sidecar (`workshops/persona-portal`, our code): add optional `?job_id=` to `/v1/drafts`
  (validated by existing `JOB_ID_RE`), still persona-scoped and read-only; unknown or
  cross-persona job → 404. Keep the awaiting-review default.
- Extension (`external/hermes-webui/extensions/personadesk`): accept a selected job from the
  Studio via a same-page `CustomEvent` (`aetherworks:select-job`) and pass `job_id` to drafts and
  evidence; show the selected job, draft id, artifact hash and policy version/hash. No new write
  controls. The Studio never reads the PersonaDesk DB itself.
- Ledger stores the sealed job/draft/hash; the Workbench display is checked against it.

### R6. Packaging: three containers plus acceptance

- `ingress`: fixed TCP forward from host `127.0.0.1:8787` to `review`; the only container with a
  published port (see R8).
- `review`: WebUI + Hub sidecar + Workbench sidecar + Studio control sidecar in one network
  namespace, each sidecar under its own UID; internal network only.
  PersonaDesk state mounted read-only.
- `runner`: Workshop 2 package + runner service; owns PersonaDesk state and the run ledger;
  reachable only on an internal Compose network; no host port.
- `acceptance` (profile): Python + Playwright browser prepared during online preparation; runs
  the user-path test against the stack. *Inferred:* a pinned Playwright Python image is the
  smallest way to keep the browser offline-capable; to be confirmed during preparation.
- Images built from explicit contexts; `--pull never --no-build` at start.

### R7. Hosts and the "Linux Engine" family

Owner decision (2026-12-05): use this machine's Docker for both families. Windows family =
Docker Desktop Linux engine directly. Linux Engine family = a `docker:dind` engine container on
this host running the same Compose project. Recorded as **"Linux Docker Engine, nested in Docker
Desktop's VM"** — not equivalent to bare-metal Linux; any difference stays labeled.

### R8. Proving "no external requests"

- `review` and `runner` attach only to an `internal: true` Compose network, so they have no
  egress route. A tiny `ingress` container (fixed TCP forward to `review`, stdlib Python, no
  configuration from the browser) is the only member of the publish network and publishes
  `127.0.0.1:8787`. Pass criterion: DNS and TCP egress probes from `review` and `runner` fail.
  A physically disconnected run (owner unplugs the network) is recorded separately as the
  strongest check.
- Browser CSP forbids external loads; the acceptance browser records every request URL and fails
  on any non-loopback one.

### R9. Five-minute target

Measured from `docker compose up` to the Workbench showing the selected job's draft, including
scripted login, consent and Run; excluding preparation. Real run is ~1 s, so container start
dominates. Measured per host, raw timings recorded under `docs/Playground/evidence/`.

## Open items (do not block planning)

- Exact Playwright image/tag and size; WebUI Python dependency set for an agent-less boot.
- Whether `multilora-ux` branch accepts the R2 core patch (owner pushes, per constitution VIII).
- Seeded-success guard: test that a fresh volume has zero jobs before Run (FR-205, no seeded
  success artifact).
