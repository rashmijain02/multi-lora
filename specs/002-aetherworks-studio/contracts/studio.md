# Studio interface contracts (slice A)

Interfaces to build, not existing APIs. Extends [001 contracts](../../001-learner-playground/contracts/playground.md).
Differences from 001 are listed in §7 and justified in [research](../research.md).

## 1. Browser-facing control API (via existing extension proxy)

Base: `/api/extensions/aetherworks-studio/sidecar/v1/`. WebUI core enforces login, consent,
same-origin provenance on every method (`routes.py:7156`) and `X-Hermes-CSRF-Token` on writes
(`routes.py:18001`) before proxying; it strips client auth headers and injects token-v1, and
token-v1 fails closed when WebUI auth is off. **A WebUI password is always set** (T-A39).
The control sidecar allowlists its own paths and methods; the proxy forwards any path.

| Method/path | Purpose | Notes |
|---|---|---|
| `GET catalog` | Hub workshops ⨝ curated registry ⨝ installed capability | Entry: `exercise_id?`, `workshop_id`, `title`, `maturity` (Hub `status`: built/partial/planned), `kind` (`live-demo` = registry entry with `runnable:true`; `starter` = registry entry with `kind:"starter"`, none in A; otherwise `workshop`), `capabilities`, `launchable`, `disabled_reason`, `mode`. KPIs: `published` = all Hub workshops, `live_runnable` = launchable entries, `internal_repos` = `null` with reason "not configured". Filters: All; Live Demos = `kind=live-demo`; Starter = `kind=starter`; Planned = `maturity=planned`. No illustrative baseline cards. |
| `GET readiness` | `release_id` + `rehearsal`, `authoring`, `evaluation`, `live`, `telemetry`, `quota` | Each `ready`/`disabled`/`error` + sanitized code + repair text. In A: authoring/evaluation/live/telemetry/quota = `disabled` "not part of this release slice" / "not configured"; telemetry unknown is never shown as zero. |
| `POST runs` | Start one curated run | Headers: `Content-Type: application/json`, `Idempotency-Key` matching `^[A-Za-z0-9-]{8,64}$`. Body exactly `{"exercise_id":"priya-review","subject_revision":"<starter-revision>","mode":"rehearsal"}`; unknown fields, unknown exercise, non-`rehearsal` mode → 400; `subject_revision` ≠ current registry `starter_revision` → 409 `stale_revision`. 202 `{run_id, status:"queued", status_url, release_id, exercise_id, persona:"pd-priya", mode, controller, writer, subject}`. Replay same key+body → same 202 body. Same key, different body → 409 `idempotency_conflict`; **the key check runs first**, before body validation, revision and busy checks (a replay of an accepted request must succeed even if the revision has since changed). Runner busy → 409 `runner_busy` (no run created). Runner unavailable → 503 with reason. |
| `GET runs/<run_id>` | Run status | 001 §2 fields incl. `release_id`, `persona`, `attempts`, per-transition timestamps `{accepted_at, queued_at, running_at, finished_at}`, `timeline` (§6). `job_id` whenever bound, in any state (last known job id; a reference, not a result). On `awaiting_review` also: `draft_id`, `draft_revision`, `artifact_hash`, `fixture_hash`, `policy_refs[{id,version,hash}]`. No body text, stdout or job token. |
| `GET runs?limit=N` | Recent runs for the timeline | Newest first, N ≤ 50. |

Any other method/path → 404/405. Response < 64 KiB (proxy cap 512 KiB). `POST runs` returns before
execution (proxy timeout 10 s).

**Starter revision (A):** `sha256` over the canonical manifest (sorted relative path + byte hash)
of the packaged Workshop 2 fixture `priya-001`, `policies/`, `profiles/pd-priya/`,
`config/persona_permissions.json` and `scripts/fake_hermes.py`. Computed by `prepare.py`, stored in
the registry and release inventory. Studio reads it from `GET catalog`.

## 2. Control sidecar → runner (internal)

`http://runner:8780/v1/...` on the internal network only. Header `X-Studio-Service-Token`.
The token is generated once by the runner into the `control-secret` volume; in the review
container it is mounted at a path readable **only by the control sidecar's dedicated UID**
(file mode 0400, owner `studio-ctl`); WebUI, Hub and Workbench sidecars run as other UIDs. The
ledger (`playground-state`) is **not** mounted in review. Runner re-validates every request.

## 3. Runner → PersonaDesk (fixed argv, cwd = packaged Workshop 2 root)

```text
personadesk --profile pd-priya --state-db <state>/pd-priya.db --hermes-bin scripts/fake_hermes.py \
  run --fixture priya-001 --task draft_reply --source-key run:<run_id>:g<generation>:draft_reply [--no-execute]
```

Environment: `PERSONADESK_WRITER_BACKEND=template`; `FAKE_HERMES_MODE` only in failure tests; no
inherited proxies/keys. All values come from registry and ledger. Runner never calls
`reconcile` (it promotes a crashed job with any draft to `awaiting_review`; `tasks.py:243-251`).

**Startup recovery:** the runner is the only process that launches workers, so at runner start no
worker can be alive in its container. It then (1) removes a stale global lock file, (2) marks each
ledger run in `accepted/queued/running` as `interrupted`, (3) moves its native job out of nonterminal states through the Workshop 2
`Store.transition` API: `running` → `failed` and `queued` → `cancelled` (Workshop 2 forbids
`queued → failed`), both with error `interrupted_by_restart`. Jobs created before their `job_id`
was persisted are found by their exact source key. A partial draft therefore never reaches
`awaiting_review` and never appears in the Workbench.

Catalog and readiness are computed by the control sidecar in the review container (where the Hub
manifests and the read-only PersonaDesk DB are); it asks the runner only for `GET /v1/status`.

## 4. Workbench additions

- Sidecar: `GET /v1/drafts?job_id=<job-id>`. Format per existing `JOB_ID_RE`; job must belong to
  `priya-raman-support` **and** be `awaiting_review` (same rule as today's list); otherwise 404.
  Without the parameter, behavior unchanged.
- Event (same page): `document.dispatchEvent(new CustomEvent('aetherworks:select-job',
  {detail:{run_id, job_id, mode, controller, writer}}))`. Display-only fields come from the Studio,
  which read them from `GET runs/<run_id>`; the Workbench never calls the Studio sidecar. The
  Workbench opens, fetches `drafts?job_id=` and `evidence?job_id=`, and shows run id, job id, draft
  id, artifact hash, fixture hash, `policy:support-escalation` version/hash and mode labels. It
  flags a mismatch if the fetched draft's job id differs from the event's. No approve, reject,
  send or run controls.

## 5. WebUI rehearsal lock (core)

`HERMES_WEBUI_REHEARSAL_LOCK=1`:
- **Writes are allowlisted.** Every POST/PUT/PATCH/DELETE returns 403
  `{"error":"disabled_in_rehearsal"}` before any side effect, except: login/logout/auth routes,
  `/api/extensions/sidecar-proxy-consent`, and `/api/extensions/<id>/sidecar/...` for consented
  extensions. (Exact list fixed in T-A26 after reading `handle_post/put/patch/delete`.)
- **Sensitive reads are denied:** terminal output, file read/raw/list, git status/diff/log,
  `/api/escape/file/read`, crons output/history, session transcripts, settings and profile
  detail. All other GETs needed to render the UI remain.
- Boot: `auto_install_agent_deps` is never attempted (no agent dir configured; lock also
  short-circuits it). Test asserts no install subprocess at boot.

## 6. Timeline labels

`accepted`/`queued` → "Fixture selected"; `running` → "Job running"; `awaiting_review` →
"Awaiting review"; `failed` → "Run failed — <sanitized reason>"; `interrupted` →
"Interrupted — run again". Built from stored transition timestamps, so it survives reload.
No "sent" state exists.

## 7. Deviations from 001 contracts

| 001 | 002 slice A | Reason |
|---|---|---|
| Core routes `/api/playground/*` | Extension sidecar path (§1) | Research R1; no router patch; same checks enforced by existing proxy |
| Readiness rehearsal/authoring/evaluation/live | Adds telemetry, quota | FR-212 |
| Retry of failed/interrupted run; fixture reset | Deferred to slice B | Spec maps FR-210 to B; owner to confirm at Gate 2 |

## 8. Invariants tested

Fresh volumes: zero jobs and zero runs. Catalog/readiness/Hub/doc GETs and prompt copy never change
job or run counts. Timeline selection reads the run's sealed `job_id`, never "latest". Failure or
interruption never yields `awaiting_review` and never shows a draft.
