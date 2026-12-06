# Data model: AetherWorks Studio (slice A)

Uses [001 data model](../001-learner-playground/data-model.md) as authoritative. Slice A
implements only the subset below; B–D entities (learner copy, revision, brief, check,
approval, receipt) are deferred and must not be faked with placeholders.

## Implemented in A

| Entity | Fields | Rules |
|---|---|---|
| Exercise (registry, read-only file) | `exercise_id`, `workshop_id`, `title`, `kind` (`live-demo`/`starter`), `fixture_id`, `profile`, `task`, `starter_revision`, `runnable` | Only `priya-review` → `personal-agent-multilora`, `priya-001`, `pd-priya`, `draft_reply` is runnable. `starter_revision` per contracts §1. |
| Fixture generation | `exercise_id`, `generation`, `created_at` | `generation` integer ≥ 1, starts at 1. A never changes it (reset is B). |
| Run | see below | Persist before invoking PersonaDesk; persist `job_id` before execution. |

### Run fields and constraints

| Field | Constraint |
|---|---|
| `run_id` | `^run-[0-9a-f]{12}$`, generated, primary key |
| `idempotency_key` | `^[A-Za-z0-9-]{8,64}$`, unique |
| `request_hash` | sha256 of canonical request body; same key + different hash → conflict |
| `exercise_id`, `subject_revision`, `generation`, `release_id`, `persona` | copied from registry/release at acceptance |
| `mode` | enum `rehearsal` (A); `live` rejected |
| `controller`, `writer` | `fake-hermes`, `template` (A); from runner config, never from output prose |
| `status` | enum `accepted, queued, running, awaiting_review, failed, interrupted` |
| `accepted_at`, `queued_at`, `running_at`, `finished_at` | set once per transition |
| `job_id` | `^job-[0-9a-f]{12}$`, unique when set |
| `draft_id`, `draft_revision`, `artifact_hash`, `fixture_hash`, `policy_refs` | all set iff `status = awaiting_review`; hash recomputed from DB row |
| `attempts` | 1 in A (retry deferred) |
| `error_code` | sanitized enum; set iff `failed`/`interrupted` |

Native PersonaDesk `jobs`/`drafts`/`reviews` are unchanged and remain authoritative. The ledger
references them and never writes a draft. Source key = `run:<run_id>:g<generation>:draft_reply`.

## Run state machine

`accepted → queued → running → awaiting_review | failed | interrupted`.
Busy is rejected before `accepted`. Startup recovery per contracts §3: ledger nonterminal →
`interrupted`; native `queued/running` → `failed`. `reconcile` is never used. Retry is B.

## Volumes

| Volume | Writer | Mounted read-only in |
|---|---|---|
| `personadesk-state` | runner | review (Workbench sidecar `mode=ro`; WAL/shm readable) |
| `playground-state` (ledger) | runner | — (not mounted in review) |
| `control-secret` (service token) | runner | review, readable only by UID `studio-ctl` |
| `webui-state` | WebUI | Hub/Workbench/control sidecars read their token-v1 files |
