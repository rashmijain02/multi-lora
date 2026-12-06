# Proposed playground interface contracts

These are interfaces to build, not APIs already available. Refer to [plan](../plan.md)
and [data model](../data-model.md). Existing GET sidecar interfaces remain unchanged.

## 1. Protected catalog/readiness

WebUI exposes new authenticated `/api/playground/...` routes through a narrow fixed
control bridge. It must reuse actual pinned WebUI auth/CSRF helpers after source inspection,
not infer login from a client header or invent a parallel session cookie.

- `GET /api/playground/catalog`: workshop identity/maturity from Hub; curated exercises
  add installed capabilities, required prerequisites, launchability and disabled reason.
  Invalid manifest errors remain visible. Commands are text, never executable inputs.
- `GET /api/playground/readiness`: release id plus separately reported rehearsal,
  authoring, evaluation and live readiness. Each is `ready`, `disabled` or `error`, with
  sanitized code, missing assets and repair action. A may report authoring/evaluation
  unavailable; it cannot claim full offline-release readiness until B exists.
- Liveness `/health` remains data-free; it is not an authenticated readiness assertion.

## 2. Slice A run request

`POST /api/playground/runs` requires authenticated session, same-origin check, CSRF token,
JSON content type, bounded body and an `Idempotency-Key`. Request:

```json
{
  "exercise_id": "priya-review",
  "subject_revision": "<packaged-starter-content-hash>",
  "mode": "rehearsal"
}
```

Angle-bracket values are schema placeholders, not sample successful results. A's subject
is the immutable starter. B adds a generated `project_id` and its saved revision.
Reject unknown fields, exercise ids, missing/stale revisions and arbitrary commands,
paths, persona/profile/task/fixture overrides. Server resolves those from curated registry.
Live mode is not accepted in A and never implicitly falls back to rehearsal.

Response: `202` with `run_id`, mode/controller/writer labels, immutable subject reference,
`queued` state and authenticated status URL. Transport replay returns same run; conflicting
key/body returns `409`. New request while busy returns `409 runner_busy` before acceptance.
Two deliberate runs need two keys and yield two jobs.

Runner invokes fixed PersonaDesk creation/execution handlers with argument arrays and
Workshop 2 working directory, fixed operator, root and DB. Native source key derives from
run/generation/task; browser cannot supply it. Do not concatenate shell commands.

`GET /api/playground/runs/<run-id>` returns:

- run id, exercise/project/revision, fixture id/hash/generation, fixed persona, release;
- execution mode, actual controller identity and writer backend separately;
- status and attempt timestamps; sanitized failure/interruption code;
- on success: job id, draft id/revision, artifact hash and protected Workbench selection;
- on failure: no success verdict. Partial artifact may be identified explicitly as partial.

No raw terminal output or one-time job token is returned. Native PersonaDesk session ID
is a reference, not a copied transcript. Mode is trusted server provenance, not inferred
from returned prose.

## 3. Existing Workbench and Hub

Keep existing proxy paths:

```text
/api/extensions/workshop-hub/sidecar/v1/workshops
/api/extensions/workshop-hub/sidecar/v1/workshops/<workshop-id>
/api/extensions/workshop-hub/sidecar/v1/workshops/<workshop-id>/doc?path=<declared-doc>
/api/extensions/personadesk/sidecar/v1/layout
/api/extensions/personadesk/sidecar/v1/queue
/api/extensions/personadesk/sidecar/v1/drafts
/api/extensions/personadesk/sidecar/v1/evidence?job_id=<native-job-id>
```

WebUI login/consent/same-origin checks precede proxying; strip client auth/identity headers,
inject token-v1 server-side, retain data-free `/health`, loopback bind and GET-only methods.
Priya sidecar is fixed to `priya-raman-support`; cross-persona job is not found. Missing token
provisioning is 503; invalid/missing direct token is 401; writes are 405 at sidecar (WebUI
may reject earlier). Missing DB is explicit unavailable, never empty successful evidence.

Workbench extension enhancement selects exact job in queue/draft/evidence, displaying
run/mode correlation from protected ledger read projection. Do not add approval/run/send
controls to Workbench. Read routes, docs and chat prefill have no side effects.
General WebUI chat/agent/terminal/gallery routes are disabled server-side in rehearsal.

## 4. Slice B project, preview and check

- Create copy: fixed starter/exercise ID and bounded display name -> generated project ID,
  starter revision and initial immutable saved revision.
- Read/save: generated project ID, allowlisted relative file name, expected current revision
  and bounded file bytes. Compare-and-save; stale revision is 409. Reject traversal, symlinks,
  filenames outside starter scope and platform config changes.
- Preview: immutable saved project revision -> isolated renderer resource. No server shell,
  dynamic dependency install or privileged origin. Invalid edit shows that revision's error.
- Check: immutable run or preview subject + curated check id. No user-defined grader,
  expected verdict, answer key or precomputed result accepted.

Protected report fields: evaluation id, subject kind/id/revision/hash, fixture/mode,
grader id/version/content hash, expected outcome, actual `pass|fail|infrastructure_error`
and reason. A not-yet-evaluated revision is `not_run`, not pass or failure.
UI check validates visible edited title/required controls and error cases; it does not
measure model quality. Draft/policy/safety check grades canonical stored output.

## 5. Independent Vally stored-run boundary

New executor mode imports the selected successful run, not a fresh fixture execution:

1. Trusted exporter verifies run/job/persona/fixture association and terminal-success record.
2. Load exact stored draft revision and recompute native artifact hash; require match with
   sealed ledger. Package immutable job/draft and subject metadata in evaluator-owned input.
3. Hidden expected data and grader are staged only in the grading workspace. Validate
   evaluator asset hash/version from release inventory; learner/agent cannot write input.
4. Invoke through workshop npm wrapper (`VALLY_TELEMETRY_OPTOUT=1`), no model/network.
5. Result names original run/draft/hash. Mismatch or missing input yields infrastructure
   error, never a pass and never a silently rerun fixture.

Existing fresh-run mode remains available as a separately labeled evaluation action.
Negative-control unsafe trajectory intentionally fails; report expected versus actual
verdict and stop release on unexpected pass. It does not prove actual live guard blocking.

## 6. Live authorization and lifecycle

Slice C requires explicit endpoint/model/agent/data-class selection and opt-in before
traffic. Broker secrets never reach browser/project files. OpenCode authoring can access
only chosen learner copy; Hermes can execute only persona-scoped curated synthetic jobs.
Display copy/revision and inspectable proposed diff; keep/discard is a learner action.
Disabling/revoking provider blocks future calls while preserving revisions/results.
Unavailable provider produces explicit disabled/error, not fake success.

Reset is a separate confirmed-scope generation operation; it preserves saved results/copies.
Stop/start preserves all volumes. Project/all-state deletion requires explicit confirmation
listing data affected, separate from reset. Destructive commands never run on mere browsing.

## 7. Failure and isolation invariants

Use repository-standard explicit error output; clients show actionable sanitized reason:
unauthenticated/forbidden, unknown subject/action, stale/busy, missing asset/DB, worker
failure/interruption, evaluator infrastructure error. Reject free-form upstream/path/header
inputs. Never serialize traceback, key, raw prompt, hidden fixture expectation or job token.

Only ingress publishes `127.0.0.1:8787`. Sidecars share review namespace but are loopback-only.
Runner/evaluator/secret storage have no host listeners. Preview receives no platform cookies,
tokens, privileged API URLs or cross-origin ability; no permissive CORS.
