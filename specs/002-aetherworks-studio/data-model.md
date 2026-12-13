# Data model: AetherWorks Studio (slice A)

Uses [001 data model](../001-learner-playground/data-model.md) as authoritative. Slice A
implements only the subset below; B–D entities (learner copy, revision, brief, check,
approval, receipt) are deferred and must not be faked with placeholders.

## Implemented in A

| Entity | Fields | Rules |
|---|---|---|
| Exercise (registry, read-only file) | `exercise_id`, `workshop_id`, `title`, `kind` (`live-demo`/`starter`), `fixture_id`, `profile`, `task`, `starter_revision`, `runnable` | Only `priya-review` → `040-personal-agent-multilora`, `priya-001`, `pd-priya`, `draft_reply` is runnable. `starter_revision` per contracts §1. |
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

Native PersonaDesk `jobs`/`drafts`/`reviews` are unchanged in A and remain authoritative. The ledger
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

---

# Slices B–D entities (planned 2026-12-06)

Slice A above is implemented and unchanged. New ledgers are separate SQLite files, each with a
single writer service; no service writes another service's ledger. Field formats follow
contracts §9.

## Projects ledger (`project-state/projects.sqlite3`, writer: projects service)

| Entity | Fields | Rules |
|---|---|---|
| Starter | `starter_id`, `repo` (`starters/<id>`), `starter_commit`, `file_allowlist[]`, `heading_id`, `seeded_at` | Seeded once at first start from the image; `starter_commit` also in release inventory. Learner read-only in Forgejo. |
| Learner copy | `project_id`, `display_name`, `starter_id`, `starter_commit`, `repo` (`learners/<project_id>`), `head_revision`, `created_at`, `deleted_at?` | Separate repo per copy (FR-213). Name is display text only; never a path. |
| Revision | `project_id`, `sha` (PK with project), `parent_sha`, `tree_sha`, `brief_snapshot_id`, `starter_head_at_save` (starter repo head SHA observed at save, M9), `author` (`learner-save`/`opencode-keep`/`initial`), `created_at`, `snapshot_path` | Immutable. `sha` is the Forgejo head after a successful push; recorded only after the push succeeds. |
| Brief / criteria snapshot | `brief_snapshot_id`, `project_id`, `brief`, `criteria[]`, `brief_hash` (sha256 canonical JSON) | One per revision (shared when unchanged). Also committed as `.aetherworks/brief.json`; the ledger copy is authoritative. |
| Working state | `project_id`, `base_revision`, `stale_base` (bool), `last_scan_at` | Derived from the work tree on request; never stored as a revision. |
| Proposal (C) | `proposal_id`, `project_id`, `base_revision`, `authorization_id`, `opencode_session_id`, `status`, `changed_files[]`, `outside_allowlist[]`, `kept_revision?`, timestamps | Workspace `agent-workspace/<proposal_id>/` deleted on discard/keep. |
| Deletion token | `token_hash`, `project_id`, `affected_json`, `expires_at`, `used_at?` | Single use, 10 min. |
| Deletion record (M9) | `project_id`, `deleted_at`, `affected_json`, `exported` (bool: export offered and taken, L1) | Append-only. Evaluations are never mutated; the evaluator keeps its own `deleted_subjects` table. |

## Run ledger additions (`playground-state/ledger.sqlite3`, writer: runner)

| Field / entity | Change |
|---|---|
| Run `project_id`, `project_revision` | Optional pair; set at acceptance; immutable. |
| Run `mode` | Enum adds `live` (C). |
| Run `controller`, `writer`, `model_alias`, `authorization_id` | Live: controller `hermes`; `writer` pinned `template` and must equal the stored draft's `writer.backend` (else `failed`); alias and authorization from the broker check; per-run Hermes home and broker token (H6). |
| Run `attempts` | ≥ 1; see Attempt. |
| Attempt (new table) | `run_id`, `attempt` (1..n), `source_key`, `job_id`, `status`, `error_code`, timestamps. Run's sealed fields come from the attempt that succeeded. |
| Fixture generation | `generation` increments on confirmed reset; history row per increment (`generation`, `reset_at`). |
| Export | `run_id`, `artifact_hash`, `export_path`, `exported_at`; written only after hash recomputation matches. Includes `tool_calls` from the native job (NULL → safety check `infrastructure_error`). |
| Association (H7) | `project_id`/`project_revision` on a run is context only; it never makes a run verdict evidence about the revision. |
| Run status | Adds `error_code` values `stopped_by_learner`, `provider_error`, `authorization_revoked`. |

## Workshop 4 additive change (H1)

`jobs.tool_calls` TEXT NULL: JSON array of sanitized tool names (`^[a-z_][a-z0-9_]{0,63}$`, no
arguments), written once when the worker's stream is parsed (`StreamOutcome.tool_calls`,
`hermes_plugin/tasks.py`). Migration: additive `ALTER TABLE jobs ADD COLUMN tool_calls TEXT`
guarded by a `PRAGMA table_info` check in `hermes_plugin/store.py`; existing rows stay NULL;
`artifact_hash` definition unchanged. NULL means "no trace recorded", never "no tool calls".

## Evaluation ledger (`evaluation-state/evaluations.sqlite3`, writer: evaluator)

| Field | Constraint |
|---|---|
| `evaluation_id`, `check_id`, `scope` | `scope` ∈ `presentation`, `behavior`, `safety` |
| `subject_kind` | `revision` / `run` / `control` (`fresh-control`, `stored-run-control`) |
| `project_id`, `revision`, `starter_commit` | for `revision` subjects |
| `run_id`, `attempt`, `job_id`, `draft_id`, `artifact_hash`, `mode` | for `run` subjects; `artifact_hash` re-verified from the export |
| `grader_id`, `grader_version`, `grader_sha256` | from the evaluator image's protected asset inventory |
| `expected` | `pass`, or `fail` for the negative control |
| `status` | `queued → running → pass | fail | infrastructure_error` |
| `reason_code`, `created_at`, `finished_at` | sanitized |

`not_checked` is not stored: it is the absence of a record for the head revision. Records are
immutable; subject deletion is recorded in a separate `deleted_subjects` table (M9). Hidden-key
entries used per check are listed in contracts §12; `grader_sha256` covers the hash-locked
`evals/30-stored-run/` files. "Historical"
is computed (revision ≠ head, or run re-sealed); records are never mutated after finishing.

## Broker ledger (`broker-state/broker.sqlite3`, writer: broker) — C

| Entity | Fields | Rules |
|---|---|---|
| Provider authorization | `authorization_id`, `agent` (`opencode`/`hermes`), `model_alias`, `data_scope[]`, `project_id?`, `caps_requests`, `caps_tokens`, `used_requests`, `used_tokens`, `created_at`, `expires_at`, `revoked_at?` | One active per agent. Key never in this ledger (it is a Compose secret). Caps/usage feed `quota` readiness (M10). |
| Use token (H6) | `token_hash`, `authorization_id`, `use_kind` (`run`/`proposal`), `use_id`, `issued_at`, `revoked_at?` | Plaintext handed once to the runner (per run) or opencode supervisor (per proposal); invalid on authorization revoke/expiry or use end. |
| Call record | `authorization_id`, `at`, `alias`, `status`, `prompt_tokens`, `completion_tokens`, `duration_ms` | Metadata only. |

## Delivery ledger (`delivery-state/delivery.sqlite3`, writer: connector) — D

| Entity | Fields | Rules |
|---|---|---|
| Delivery authorization | `granted_at`, `revoked_at?`, `data_scope[]` | Connector opt-in, separate from model consent. |
| Delivery preview | `preview_id`, `project_id`, `revision` (= head at preview), `run_id`, `destination_id`, `operation`, `fields_json`, `payload_digest`, `subject_hash`, `created_at` | `subject_hash` = sha256 over (head revision, run `artifact_hash`, check evaluation ids and statuses) (H4). |
| Approval | `approval_id`, `preview_id`, `destination_id`, `operation`, `payload_digest`, `revision`, `subject_hash`, `decision` (`approved`/`rejected`), `decided_at`, `expires_at`, `consumed_by?` | Valid only while not expired, connector authorized, revision is still head, and recomputed digest and subject hash still match. |
| Delivery attempt / receipt | `attempt_id`, `approval_id`, `idempotency_key`, `status`, `record_id?`, `receipt_json?`, `error_code?`, `persisted_at`, `called_at?`, `settle_deadline?`, `resolved_at?` | Row committed before the outbound call. `idempotency_key` = sha256(subject_hash ‖ destination ‖ operation), derived server-side (H5); unique, so a re-approval of the same subject returns the existing attempt. |

## State machines (B–D)

**Revision save:** `edit (work tree) → save request → [base == head?] → validate → commit+push →
snapshot → recorded`. Base ≠ head → `conflict` (409, no write). Validation fail → 422, work
tree unchanged. Push failure → no ledger row; error shown.

**Check:** `not_checked → queued → running → pass | fail | infrastructure_error`; a new head
revision makes the previous revision's results `historical` (computed).

**Run (B/C additions):** `running → interrupted` on learner stop; `failed | interrupted →
(retry) → queued` as attempt n+1, earlier attempt kept; live `running → failed` on provider
error or revoke — never `awaiting_review` from a fallback.

**Fixture generation:** `g → g+1` on confirmed reset only; never decrements; never deletes.

**Proposal (C):** `running → ready | failed`; `ready → kept (new revision) | discarded`;
`ready → stale` if head moved (keep → 409).

**Provider authorization (C):** `active → revoked | expired | exhausted`; terminal states never
return to active; a new grant is a new authorization.

**Delivery (D):** `preview → approved | rejected`; `approved → stale` (head moved or any bound
value changed) `| expired | blocked (connector revoked)`; `approved → pending (persisted) →
accepted(receipt) | failed | outcome_unknown`; `outcome_unknown → (reconcile) → accepted (record
found) | failed (destination terminal without record, or settle deadline passed) | outcome_unknown
(not found, before deadline)`. No transition re-calls the destination for the same subject key.

**Project deletion:** `active → delete_previewed (token) → deleted`; token expiry or cancel →
`active`, nothing removed.

## Volumes (B–D)

| Volume | Writer | Read-only in | Never mounted in |
|---|---|---|---|
| `forgejo-data` | forgejo | — | all others |
| `forge-secret` (org-owner scoped token, learner password; site-admin token deleted after bootstrap) | forgejo bootstrap | projects | review, ide, preview, runner, agents |
| `<callee>-secret` for runner, projects, evaluator, broker, connector, opencode, mockdest (inbound tokens per caller, H3) | that callee | each caller, only its own `inbound-token-<caller>` file (contracts §9) | everyone else |
| `project-state`, `project-git` | projects | — | ide, opencode, evaluator |
| `learner-projects` (work trees) | ide, projects | — | runner, evaluator, opencode |
| `revision-snapshots` | projects | preview, evaluator | ide, opencode |
| `run-exports` | runner | evaluator | ide, opencode, projects |
| `evaluation-state` | evaluator | — | all others |
| `ide-state` (password, user data) | ide | — | others |
| `agent-workspace` (C) | projects, opencode | — | ide, runner |
| `broker-state` (C) | broker | — | others |
| `hermes-home` (C; per-run subdirectory with profile config + use token, removed after run) | runner | — | others |
| `delivery-state` / `mockdest-state` (D) | connector / mockdest | — | others |
| Compose secret `broker.json` (C) | owner (host file) | broker | all others |
