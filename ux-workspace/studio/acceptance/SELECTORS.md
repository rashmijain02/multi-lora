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
| Service token | `service-token` in the `control-secret` volume; in review at `/run/studio/control-secret/service-token`, readable by user `studio-ctl` only, not by `hermes-webui` (T-A36/T-A39) |
| PersonaDesk DB | `pd-priya.db` at the root of `personadesk-state` (contract §3) |
| Run ledger | `ledger.sqlite3` at the root of `playground-state`, table `runs` with data-model column names (T-A10) |
| Failure injection | runner env `STUDIO_TEST_FAKE_HERMES_MODE` (`error`, `sleep`) → worker `FAKE_HERMES_MODE`, set only by `compose.runner-mode.yaml` (T-A12) |
| Review/runner images | contain `python` on `PATH` (probes are piped to `python -I -`) |
| `GET catalog` | entries under `entries`; KPIs under `kpis`; the `priya-review` entry carries `subject_revision` or `starter_revision` |
| `GET runs` | list, or `{"runs": [...]}`, newest first |
