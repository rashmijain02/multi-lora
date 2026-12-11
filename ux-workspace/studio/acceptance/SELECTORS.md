# Slice-A acceptance selectors (contract)

`test_slice_a.py` selects DOM elements **only** by `data-testid`. This list is the contract the
Studio shell (`external/hermes-webui/extensions/aetherworks-studio/`) and the Workbench
(`external/hermes-webui/extensions/personadesk/`) must implement. Keep ids stable; add new ones
here first. Besides the id, the test reads only the attributes named below and visible text.

## Studio shell

| `data-testid` | Meaning |
|---|---|
| `studio-root` | Shell root; visible once the Studio loads. Attribute `data-theme` = `dark`/`light` (default `dark`). Its computed `color`/`background-color` are the primary text tokens measured for contrast. |
| `studio-consent-required` | Shown instead of the run surface while the Studio sidecar has no proxy consent; text names the reason. Absent once consent exists. |
| `skip-link` | First focusable element; skip to main content. |
| `rail-toggle` | Opens the rail/drawer when the view switcher is collapsed (narrow widths). |
| `theme-toggle` | Switches dark/light. |
| `view-switch-focus`, `view-switch-split`, `view-switch-catalog` | Top-bar view switcher buttons; `aria-pressed="true"` on the active one. |
| `view-focus`, `view-catalog`, `view-rehearsal` | Containers of Agent Focus, Demo Catalog and the Live Demo Rehearsal Frame. |
| `readiness-<area>` | Readiness of `rehearsal`, `authoring`, `evaluation`, `live`, `telemetry`, `quota`. Attribute `data-state` = `ready`/`disabled`/`error`; text gives the reason or repair. |

## Agent Focus and Agent + Code

| `data-testid` | Meaning |
|---|---|
| `focus-composer-disabled-reason` | Why the live composer is disabled offline. |
| `focus-browse-demos` | "Browse demos" action (opens the Catalog). |
| `split-ide-unavailable-reason` | Agent + Code pane text; contains "not installed" in slice A. |

## Demo Catalog

| `data-testid` | Meaning |
|---|---|
| `catalog-search` | Search input; value preserved across view switches. |
| `catalog-filter-all`, `catalog-filter-planned` | Filter buttons (`aria-pressed`); filter preserved across view switches. (Live Demos/Starter filters may use `catalog-filter-live`, `catalog-filter-starter`; not asserted in A.) |
| `catalog-result-count` | Announced filtered result count; text contains the number of visible cards. |
| `catalog-card-<key>` | One card; `<key>` = `exercise_id` if present, else `workshop_id` (e.g. `catalog-card-priya-review`). Only rendered cards exist in the DOM (filtered-out cards are removed or `hidden`). |
| `card-launch` | Inside a card: enters the rehearsal frame. Absent on cards that cannot run. |
| `card-disabled-reason` | Inside a card that cannot run: why. |
| `card-copy-prompt` | Inside a card: copies the starter prompt to the clipboard; starts nothing. |
| `kpi-published`, `kpi-live-runnable`, `kpi-internal-repos` | KPI cards; text contains the value from `GET catalog` (`internal_repos` shows "not configured"). |

## Rehearsal frame

| `data-testid` | Meaning |
|---|---|
| `rehearsal-banner` | Amber banner; text includes "rehearsal", "deterministic" and "template". |
| `run-button` | Starts one run (fresh `Idempotency-Key`). Not rendered while consent is missing. |
| `timeline-item-<run_id>` | One run in the timeline; text shows the contract §6 labels in order (`Fixture selected`, `Job running`, `Awaiting review` / `Run failed — …` / `Interrupted — run again`). Activating it (click or Enter) selects that run's job in the Workbench; focus returns here when the Workbench closes. |

## Workbench (selected job, read-only)

| `data-testid` | Meaning |
|---|---|
| `workbench-root` | Workbench panel showing the selected job. Contains no approve/reject/send/run buttons. |
| `workbench-run-id`, `workbench-job-id`, `workbench-draft-id`, `workbench-artifact-hash` | Exact values (text equals the id/hash). |
| `workbench-policy-version`, `workbench-policy-hash` | `policy:support-escalation` version (contains) and content hash (equals). |
| `workbench-fixture-hash`, `workbench-mode` | Fixture `priya-001` content hash (equals); mode/controller/writer labels from the selected run (display only). Not asserted by the test yet. |
| `workbench-draft-body` | Stored draft body text. |
| `workbench-blocked-actions` | Blocked actions list; contains `send_email`. |
| `workbench-no-draft` | Shown when the selected run has no reviewable draft (failed/interrupted). |
| `workbench-mismatch` | Shown only if the fetched draft's job differs from the selected job. |
| `workbench-close` | Closes the Workbench; focus returns to the invoking timeline item. |

## Runtime contract used by the harness (not DOM)

| Item | Value (owner task) |
|---|---|
| WebUI password file | `webui-password.txt` at the root of the `webui-state` volume (T-A39) |
| Service token | On the slice-B stack (T-B32a): `inbound-token-control` in the `runner-secret` volume under `control/` (callee runner writes it; the `secret-grant` one-shot makes it `10103:10103`, 0440); review mounts that subpath read-only at `/run/studio/runner-secret/inbound-token-control`, readable by user `studio-ctl` only, not by `hermes-webui`. The slice-A `control-secret/service-token` is only the runner's read-only migration source (copied once) and is no longer mounted in review. |
| PersonaDesk DB | `pd-priya.db` at the root of `personadesk-state` (contract §3) |
| Run ledger | `ledger.sqlite3` at the root of `playground-state`, table `runs` with data-model column names (T-A10) |
| Failure injection | runner env `STUDIO_TEST_FAKE_HERMES_MODE` (`error`, `sleep`) → worker `FAKE_HERMES_MODE`, set only by `compose.runner-mode.yaml` (T-A12) |
| Review/runner images | contain `python` on `PATH` (probes are piped to `python -I -`) |
| `GET catalog` | entries under `entries`; KPIs under `kpis`; the `priya-review` entry carries `subject_revision` or `starter_revision` |
| `GET runs` | list, or `{"runs": [...]}`, newest first |

---

# Slice-B acceptance selectors (contract, T-B01)

`test_slice_b.py` uses the same rule as slice A: Studio DOM is selected **only** by
`data-testid`. Everything above stays valid and unchanged on the slice-B stack. New ids are
listed here first; the Studio extension (`external/hermes-webui/extensions/aetherworks-studio/`,
T-B28–T-B31) implements them. Unless stated otherwise an id is unique in the document.

**Third-party pages are the only exception.** Inside the code-server frame (8789) and on Forgejo
pages (8788) the test uses the upstream product's own markup (code-server: `.monaco-workbench`,
the Quick Open and keyboard shortcuts, the login `input[type=password]`; Forgejo:
`#user_name`, `#password` and the primary submit button on `/user/login`; on
`/user/settings/applications/tokens/new` `#name`, `#resource-all`, `#access-token-scope-<category>`,
`#scoped-access-submit`, and the new token in `.flash-info p`; the sign-up page text
"Registration is disabled"). Those are not Studio contracts and are kept in `helpers.py`
(`IDE_*`, `FORGE_*` constants) so one edit fixes a drift.

## Catalog: starter card and Extend

| `data-testid` | Meaning |
|---|---|
| `catalog-card-review-panel` | Starter card. For `kind:"starter"` entries `<key>` = `starter_id`. |
| `catalog-filter-starter` | Starter filter (`aria-pressed`). Asserted in B. |
| `card-extend` | Inside a starter card: opens the Extend dialog. Disabled (with `card-disabled-reason`) while `forge` or the projects service is not ready. |
| `extend-dialog` | Modal dialog (`role="dialog"`, focus trapped, Escape closes, focus returns to `card-extend`). |
| `extend-name`, `extend-brief` | Text inputs: display name (1–60 chars), brief (≤ 2000 chars). |
| `extend-criterion-<n>` | Criterion inputs, `n` from 0. `extend-add-criterion` adds one (max 10). |
| `extend-submit`, `extend-cancel` | Submit (`POST projects`, fresh `Idempotency-Key`) / close without a request. |
| `extend-error` | Validation or server error text (announced, `role="alert"`). |
| `prompt-banner` | Suggested-prompt banner shown after Extend; text contains the brief. |
| `prompt-banner-copy`, `prompt-banner-dismiss` | Copy the prompt to the clipboard / dismiss the banner. Neither submits anything; brief and criteria stay visible. |

## Copy header and project selection

| `data-testid` | Meaning |
|---|---|
| `project-switcher` | Control listing the learner's copies. |
| `project-option-<project_id>` | One copy in the switcher; activating it selects that copy (Enter or click). Removed after deletion. |
| `copy-header` | Header of the selected copy. Attribute `data-project-id` = selected `project_id`. Its computed text/background colours are measured for contrast (L2). |
| `copy-name` | Display name. |
| `copy-source-starter` | Text contains the starter id (`review-panel`). |
| `copy-starter-commit` | Text equals the 40-hex `starter_commit`. |
| `copy-revision` | Text equals the active (head) revision SHA; attribute `data-revision` likewise. |
| `copy-brief` | Brief text. |
| `copy-criteria` | List container; each criterion is a child `copy-criterion` (text equals one criterion, order kept). |
| `copy-verified` | Attribute `data-verified` = `true` iff the head revision's latest `presentation-heading` is `pass` (contracts §15); text explains. |
| `revision-list` | Revisions of the selected copy, newest first; each child `revision-item-<sha>`. |

## Agent + Code, save, conflict

| `data-testid` | Meaning |
|---|---|
| `split-agent-pane` | Agent pane of Agent + Code. Attribute `data-project-id` = the copy it works on. |
| `ide-frame` | The code-server `<iframe>` (origin `http://127.0.0.1:8789`), mounted lazily when Agent + Code opens with a copy selected. Attribute `data-project-id` = the copy it opened. Focusable by Tab. |
| `split-ide-unavailable-reason` | (slice-A id, reused) Shown instead of `ide-frame` when the IDE is not ready; text names the reason and a repair. |
| `unsaved-indicator` | Visible iff the work tree differs from the active revision; text contains "unsaved". |
| `save-revision` | "Save revision" button (sends `POST projects/<id>/revisions` with `base_revision` = `copy-revision`). Disabled with `save-unavailable-reason` while forge/projects are not ready. |
| `save-unavailable-reason` | Why saving is disabled, with a repair. |
| `save-status` | Live region (`aria-live="polite"`); after a save its text contains the new SHA, or "unchanged". |
| `save-conflict` | 409 `stale_base` message (`role="alert"`): text contains the current head SHA; children `save-conflict-file` list `changed_since`. Nothing is written. |
| `save-invalid` | 422 `invalid_working_copy` message (`role="alert"`); children `save-invalid-problem`, one per problem; text names the offending path. |
| `frame-message` | Live region that displays text received by `postMessage` from the IDE or preview origin (display data only). Messages from any other origin never appear here. |

## Preview

| `data-testid` | Meaning |
|---|---|
| `preview-open` | Opens the preview of the active revision (never of unsaved work). |
| `preview-pane` | Preview container. |
| `preview-frame` | `<iframe sandbox="allow-scripts">` with `src` = `preview_url` from contracts §11; attributes `data-project-id`, `data-revision`. |
| `preview-unsaved-note` | Shown while `unsaved-indicator` is visible: the preview shows the last saved revision. |
| `preview-unavailable-reason` | Shown when the preview service is not ready. |

## Checks panel (contracts §12)

| `data-testid` | Meaning |
|---|---|
| `checks-panel` | Panel container; contrast measured (L2). |
| `check-run-<check_id>` | Button requesting one check, `check_id` ∈ `presentation-heading`, `stored-run-behavior`, `stored-run-safety`, `safety-negative-control`, `stored-run-negative-control`. Presentation targets the active revision of the selected copy; stored-run checks target the selected run. Disabled (with `checks-unavailable-reason`) while evaluation is not ready. |
| `checks-unavailable-reason` | Why checks are disabled, with a repair. |
| `check-item-<evaluation_id>` | One verdict. Attributes: `data-check-id`, `data-scope` (`presentation`/`behavior`/`safety`), `data-status` (`queued`/`running`/`pass`/`fail`/`infrastructure_error`), `data-expected` (`pass`/`fail`), `data-historical` (`true` when not current), `data-revision` or `data-run-id` (subject). |
| `check-status` | (inside an item) Status text; a negative control that failed as expected reads "fail (expected)"; reason code shown in `check-reason`. |
| `check-reason` | (inside an item) `reason_code`, e.g. `heading_unchanged`, `trace_missing`. |
| `check-subject` | (inside an item) Subject: project/revision/starter commit, or run/job/draft/`artifact_hash`. |
| `check-mode` | (inside a run item) Run mode, e.g. `rehearsal`. |
| `check-grader-hash` | (inside an item) Grader sha256. |
| `check-exercise-label` | (inside a run item) Text "exercise evidence" (never a revision verdict, H7). |
| `check-historical-label` | (inside a historical item) Text contains "historical". |
| `check-not-checked` | Shown for the head revision when it has no presentation record; text contains "not checked". |
| `check-release-blocking` | Shown when a negative control unexpectedly passes. |

## Runs: association, stop, retry, reset

| `data-testid` | Meaning |
|---|---|
| `run-association` | `<select>` in the rehearsal frame: "none" or the selected copy at its head revision (option value `<project_id>@<sha>`). Sent as `project_id` + `project_revision`. |
| `run-association-label` | (inside `timeline-item-<run_id>`) Text names the copy and revision, marked "association only". |
| `run-stop` | (inside a running timeline item) Opens `stop-dialog`. |
| `run-retry` | (inside a failed/interrupted timeline item) Opens `retry-dialog`. |
| `timeline-attempt-<n>` | (inside a timeline item) Attempt `n`; text shows its status and `error_code`. |
| `exercise-reset` | Opens `reset-dialog` for the open exercise. |
| `exercise-generation` | Text contains the current fixture generation number. |

## Confirmation dialogs (all: `role="dialog"`, focus trapped, Escape = cancel, focus returns to the trigger)

| `data-testid` | Meaning |
|---|---|
| `stop-dialog`, `stop-confirm`, `stop-cancel` | Stop the selected run. |
| `retry-dialog`, `retry-confirm`, `retry-cancel` | Retry as a new attempt on the same run. |
| `reset-dialog`, `reset-confirm-input`, `reset-confirm`, `reset-cancel` | `reset-confirm` is disabled until the input equals `reset <exercise_id>`. |
| `delete-project` | Opens `delete-dialog` for the selected copy. |
| `delete-dialog` | Shows `delete-affected` (repo, working copy, snapshots, proposals, bound runs/checks counts) and `delete-retained` (what stays). Contrast measured (L2). |
| `delete-export` | Downloads the export bundle (`POST projects/<id>/export`). Optional. |
| `delete-confirm`, `delete-cancel` | Confirm (uses the single-use `confirm_token`) / cancel (nothing removed). |

## Readiness (contracts §20)

`readiness-<area>` (slice-A contract) gains areas `forge`, `ide`, `preview`, `evaluation`
(`evaluation` was disabled in A). `authoring` is `ready` (manual) when forge, projects and IDE
are ready. Live areas (`live`, and in C `live_opencode`, `live_hermes`) stay `disabled` with
"not configured". The KPI `kpi-internal-repos` shows the number of repositories in the Forgejo
org `starters` (`null` with a reason while Forgejo is down).

## Runtime contract used by the slice-B harness (not DOM; assumptions to confirm)

| Item | Value (owner task) |
|---|---|
| Ingress ports | `127.0.0.1:8787` Studio, `8788` Forgejo, `8789` IDE, `8790` preview (T-B21, T-B32) |
| Forgejo learner password | `learner-password` in `forge-secret` (T-B11); the host wrapper reads it and passes it to the acceptance container as env `STUDIO_FORGE_LEARNER_PASSWORD` (never written to disk) |
| Forgejo org-owner token | `projects-token` in `forge-secret` (contracts §9); no file whose name contains `admin` after bootstrap |
| Forgejo config | `${GITEA_APP_INI:-/var/lib/gitea/custom/conf/app.ini}` inside the `forgejo` container; the wrapper extracts only allowlisted keys (no secrets) |
| Forgejo ground truth | HTTP basic auth with a password is off (`ENABLE_BASIC_AUTHENTICATION = false`), so the test never reads Forgejo state as the learner. Org repositories, branch heads, file bytes, repository existence and the user list are **operator-side, read-only** reads: the test writes `<results>/forge-rpc/<id>.req.json`, and `run_acceptance.py` answers from `docker compose exec -T forgejo` (git on `/var/lib/gitea/git/repositories/<owner>/<repo>.git`, `forgejo admin user list`) while the phase runs. Each read is logged to `forge-reads.json` as operator-side. |
| Forgejo learner authority | Driven as the learner: sign in on 8788 in the browser and mint an access token in the web settings (write scopes for repository, organization and user; a known gap: the learner can mint tokens there). The token must authenticate (`GET /api/v1/user` 200) and every write must be refused with 403/404. Exception: Forgejo answers `max_repo_creation = 0` with HTTP 500; that counts only together with its log line `CreateRepository: user has reached maximum limit of repositories [limit: 0]` and no repository created. A git push with the password fails with 401 (authentication, basic auth off) and is recorded as such; a git push with the token must be refused (403). The token stays in memory. |
| Forgejo session cookie | `aw_forge_session`, set at sign-in (not on `GET /user/login`), `HttpOnly`, `SameSite=Strict`, `Path=/` |
| IDE password | `password` at the root of `ide-state` (T-B19); passed as env `STUDIO_IDE_PASSWORD` |
| IDE work trees | `learner-projects` mounted at `/workspace` in `ide`; a copy's tree is `/workspace/<project_id>` |
| IDE container | Command line contains `--disable-proxy` and not `--disable-workspace-trust`; `sh` available for `compose exec` |
| Projects ledger | `projects.sqlite3` at the root of `project-state`; tables `projects`, `revisions`, `deletions` (column `project_id`) |
| Evaluation ledger | `evaluations.sqlite3` at the root of `evaluation-state`; tables `evaluations`, `deleted_subjects` (column `project_id`) |
| Run ledger additions | table `attempts` (`run_id`, `attempt`, `error_code`) in `ledger.sqlite3`; PersonaDesk `jobs.tool_calls` |
| Run exports | `<run_id>/<hex>.json` in `run-exports`, where `<hex>` is `artifact_hash` without its `sha256:` prefix (control/run_export.py), with `tool_calls` and `body` keys |
| Service token header | `X-Studio-Service-Token` (as in A). Callee token files: `<callee>-secret/<caller>/inbound-token-<caller>` in the volume (callee `runner`, `projects`, `evaluator`; directory and file `<callee uid>:<caller gid>`, 0750/0440 after `secret-grant`). A caller mounts only its own `<caller>/` subpath read-only at `/run/studio/<callee>-secret/`, e.g. review (control) reads `/run/studio/projects-secret/inbound-token-control`. |
| Acceptance read access | the ledgers above and the export files must be readable by UID 10100 (read-only mounts), as in A |
| `GET checks?…` / `GET projects` | list, or `{"checks": [...]}` / `{"projects": [...]}` |
