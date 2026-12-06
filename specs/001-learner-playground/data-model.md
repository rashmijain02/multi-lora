# Phase 1 data model

Proposed persistence for [plan.md](plan.md). Preserve native PersonaDesk records; do not
rewrite workshop schemas merely to add playground metadata.

## Entities and validation

| Entity | Fields and relationships | Validation/ownership |
|---|---|---|
| Workshop | Existing manifest schema/id/order/status/docs/builds_on | Hub validates folder identity, declared docs and known dependencies. No execution authority from `commands`. |
| Exercise | `exercise_id`, `workshop_id`, starter revision, fixture id/hash, fixed persona/profile/task, action ids, required capabilities, expected result scope | Protected curated registry. A starts with `priya-review`, Workshop 2, `priya-001`, `pd-priya`. Browser never sets profile/path/executable. |
| Release inventory | source pins, image digests, lock/fixture/policy hashes, notices, supported host matrix | Immutable release asset. Readiness checks against it; no guessed compatibility. |
| Learner project (B) | generated `project_id`, display name, exercise/starter revision, current revision, created/updated times | Name is display text, not filesystem path. Only packaged starter files are copied; generated IDs map to private volume directories. |
| Project revision (B) | project id, content hash, relative file manifest, parent revision, timestamp | Immutable snapshot at save. Hash uses canonical path/byte manifest; reject traversal/symlinks, duplicate/ambiguous names and oversized content. UI-only A run uses immutable starter revision. |
| Fixture generation | exercise/project scope, integer generation, seed content hash, timestamp | Reset increments selected generation. No deletion of saved run/job/draft/check records. |
| Run | generated run id, idempotency key, exercise id, project id or null, subject revision, fixture hash/generation, persona/profile, mode/controller/writer identities, release id, status, job id, draft id/revision/hash, attempt records, timestamps, sanitized error code | Persist before execute. Unique request key bound to exact request hash; conflicting reuse rejected. Draft must belong to native job and bound persona. |
| Evaluation (B/C) | evaluation id, run or preview subject, revision/hash, fixture/mode, grader id/version/hash, expected outcome, actual verdict, timestamp, reason/error code | Exactly one immutable subject; selected draft hash verified before grade. Grader/key references come from protected registry, not learner input. |
| Provider authorization (C) | generated id, agent scope, approved endpoint/model, allowed data classes, enabled/revoked timestamps, request/token limits, server-side secret reference | Separate OpenCode/Hermes scopes. Never serialize keys into browser/project/evidence. Revocation denies future calls and interrupts authorized in-flight access where supported. |

Native PersonaDesk owns `jobs`, `drafts`, `reviews` in its SQLite store. Reuse source-key
uniqueness, persona ownership, revision and artifact hash. Ledger references them; it is
not a second authoritative draft writer. Snapshot/export for historical evaluation is
immutable, hash-bound and distinguishes partial from completed drafts.

## State machines

**Run:** `accepted -> queued -> running -> awaiting_review | failed | interrupted`.
Busy reservation is rejected before acceptance. `awaiting_review` requires a successful
terminal worker result and a canonical matching draft. It means reviewable, not approved,
evaluated or sent. Infrastructure failure must not collapse into a safety/behavior verdict.

**Retry:** explicit request on failed/interrupted run creates an attempt, preserves earlier
attempt evidence and never silently retries. If a partial draft exists, retry the native
job through valid state transitions; seal only the new successful draft revision. Native
`approved/rejected/cancelled` terminal jobs cannot be illegally requeued; create a new
linked run instead if the learner explicitly requests a fresh exercise.

**Native jobs:** retain existing `queued -> running -> awaiting_review/failed/cancelled`,
`failed -> queued`, and controlled `awaiting_review -> approved/rejected`. Playground A
exposes no review mutation. No state implies delivery. A persisted partial draft after a
crash does not satisfy successful worker completion.

**Evaluation:** `not_run -> queued -> running -> pass | fail | infrastructure_error`.
Expected negative-control `fail` is correct sensitivity evidence, not an environment
failure; unexpected `pass` blocks release. Editing revision R1 to R2 leaves R1's verdict
historical; R2 begins not run. UI checks and draft/policy/safety checks have distinct scopes.

**Project:** create copy -> explicit save/revision -> preview/check; invalid revision
remains editable with explicit failure. Discard restores a chosen saved snapshot, not
the immutable starter. Deletion requires confirmation of exact scope.

## Volume and filesystem ownership

| Volume/asset | Writer | Readers | Lifecycle |
|---|---|---|---|
| Packaged source, starters, fixtures, policies, manifests/docs | Image build only | Review, runner; learner receives only curated starter and safe fixture projection | Immutable per release; never bind host checkout or ignored data |
| `webui-state` | WebUI | Hub/Workbench token lookup in same review container | Persists login/consent; no authoring/evaluator mount |
| `personadesk-state` mounted at packaged root `artifacts` | Runner/native worker | Workbench read-only | Contains SQLite/WAL/shm and shared lock/binding; explicit shutdown/recovery |
| `playground-state` | Control/runner | Protected API projection | Run ledger/generations/correlation; survives restart |
| `learner-projects` (B) | Editor/scoped OpenCode | Isolated preview; evaluator only frozen selected input | Independent of reset; revision snapshots survive restart |
| `evaluation-state` (B/C) | Evaluator | Protected report projection | Append-only verdict records; no agent write mount |
| Protected grader/key assets | Build only | Evaluator | Hash/version included in results; not in learner workspace |
| Live secret storage (C) | Local operator/broker | Designated agent-scoped broker only | Separate from projects/release exports; revocation/backup policies explicit |

Logical volume names are proposed; actual Compose project prefixes isolate instances.
Container paths are internal paths, never host checkout literals. Set `PERSONADESK_ROOT`
and state DB explicitly; source-relative discovery still works in packaged tree.

SQLite needs its WAL/shared-memory directory as well as the DB. Keep writer connection
active and test the actual read-only mount, including restart. Do not use immutable
SQLite mode on a live DB or grant review write access to paper over reader failures.

## Recovery, retention and deletion

- Initialize with a versioned seed marker/transaction; interrupted initialization can retry
  without creating duplicate mail/jobs. Initialization does not start an exercise.
- Persist accepted run before native job creation; persist native job id before execute.
  On restart, join by protected source key to reconcile a crash between these steps.
- Acknowledge completion only after canonical artifact and ledger association are durable.
  Unknown interrupted outcome stays interrupted; presence of a draft alone is insufficient.
- Reset selected rehearsal generation, not DB truncation or `docker compose down -v`.
  Stop/start never removes volumes. Saved projects and evidence have no automatic TTL in MVP.
- Backup uses consistent SQLite snapshots plus revision/file manifests, excluding credentials
  from ordinary evidence exports. Restore/upgrade must preserve associations and hashes;
  offer backup/reversible migration before state schema upgrades.
- Project or all-state deletion requires explicit confirmation, lists affected volumes/data,
  and does not affect another project. No automatic prune or host-directory deletion.
- Logs/diagnostics contain versions, IDs, mode and sanitized error codes only; raw synthetic
  draft is available solely in authenticated review/evaluation paths, not general logs.
