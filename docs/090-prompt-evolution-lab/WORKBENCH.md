# Phase 5: ReplyOps Panels in Hermes WebUI

**Status:** implemented and exercised in the Hermes WebUI. The panel is a client of the
[ReplyOps API](API.md) (`workshops/090-prompt-evolution-lab/replyops/api.py`; served by
`replyops serve`, `hermes replyops serve` or the console script `replyops-sidecar`) through a
**ReplyOps** extension in the Hermes WebUI fork (`external/hermes-webui/extensions/replyops/`,
branch `replyops-panels`) and shows one ReplyOps account. Its gates are offline tests
(`workshops/090-prompt-evolution-lab/tests/test_sidecar.py`, `tests/test_api.py`). The panel is
read-only unless the server runs with the `draft` scope, which adds **Start a new run** to
Production drafting. Scheduling and revocation/restart drills from
[HERMES_INTEGRATION.md](HERMES_INTEGRATION.md#4-phased-implementation-with-hard-exit-gates)
Phase 5 remain design.

Commands below start from the repository root unless a step says otherwise.

## What it shows

| Tab | Content | Source |
|---|---|---|
| Overview | Account binding (profile, `fictional_demo`, `learning_consent`, number of owned addresses), counts per side, active program release | Pinned configuration and registry rows |
| Imports | Metadata list (class, stage, source, record/duplicate counts, digests, blocking codes, snapshot integrity) plus an integrity-checked **Messages** view per import (threads and messages with from, to, cc, date, subject and full body; sealed-test imports are refused) | `service.dataset_view` and `/v1/imports/<id>/messages` (`drafter.resolve_draft_source`) |
| Production drafting | **Start a new run** (only when the server has the `draft` scope): dataset, program, a model from the server's allowlist, and either the first N threads or one thread; progress, cancel and recent runs (API `runs.*`). Jobs list with target message preview (subject, sender, short body preview up to 140 chars — never post-cutoff messages or draft text), triage labels, model, mode, status, review state, revisions, source integrity; **job detail** shows the point-in-time input email thread and model output (priority, tag and reply body for `triage_reply`, or plan and reply body for `plan_write`) side by side, plus the revision timeline, hashes, receipts, reviews (`STALE_REVISION`) and correction metadata | PersonaDesk job ledger, `drafter.job_receipt`, `/v1/jobs/<id>/context` (`context.build_context`, only after source re-verification), `/v1/runs` (`drafting.draft_reply`) |
| Triage eval | Predicted versus dataset priority and tag per `triage_reply` job, accuracy totals, **accuracy by model**, and per-label priority/tag confusion tables. Dataset labels come only from the optional server flag `--labels <labels.json>` (`--replyops-labels` in `start_workspace.py`) and never reach any prompt | `/v1/triage` (ledger + optional read-only `--labels` JSON) |
| Eval definitions | Author-editable evaluation criteria ([EVALS.md](EVALS.md)): label checks, rubric weights and ignored claims, phrase checks and advisory AI-judge questions (synthetic drafts only); revisions with (self-)approval; runs over existing drafts with per-job results. Writes need the `evals` scope (`--replyops-evals`) | `/v1/evals/*` |
| Learning (synthetic) | Conversions with gate codes/counts plus a per-case **Conversion view** (abstract enum spec, generated fictional thread, gate outcome/codes, and read-only real source thread for the owner's own real import in the same account; sealed-test conversions stay hidden); approved snapshots with a **Messages** view for non-sealed snapshots; source-family splits (opaque handles); replay summaries plus a per-case **Replay view** (draft, hidden reference, token F1 and prohibited claim codes for **development splits only** — train and validation; sealed-test references and drafts stay hidden); optimization jobs; evaluations (decision, gain, 95% CI, reasons; totals only, never per-case rows); program releases and history | Registry rows, digest-checked reports, `/v1/learning/snapshots/<id>/messages`, `/v1/learning/conversions/<id>`, `/v1/learning/replays/<id>` |
| Audit | Content-free audit trail: time, actor, action, handle, outcome, code | `audit` table |

Production drafts of your own real mail are labelled **production · real**; learning views are
labelled synthetic. Every draft is labelled **not sent**. The panel's only action is
**Start a new run**: the browser never calls a model; the ReplyOps server runs the same drafting
code as `replyops draft` with a server-side model allowlist (see [API.md](API.md)). It has no
approve, reject, revise, correct, promote or send controls: those stay on the `replyops` CLI.
All email values
are rendered as plain text (`textContent` only, no `innerHTML` and no links built from mail
content).

## Guarantees and how they are tested

| Rule | Test (`tests/test_sidecar.py`) |
|---|---|
| Binds to `127.0.0.1` only; any other host is refused before a socket opens | `test_non_loopback_bind_is_refused`, `test_binds_to_loopback_and_health_is_data_free` |
| token-v1 header required on every data route (503 before consent, 401 when wrong, rotation picked up) | `test_token_is_required`, `test_absent_token_file_is_503_and_rotation_is_picked_up` |
| `GET` only without the `draft` scope; `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `HEAD`, `TRACE` get 405. With `--scope draft`, `POST` is accepted only for `runs.start` and `runs.cancel` | `test_write_methods_are_refused`, `test_read_only_server_refuses_runs` (`tests/test_api.py`) |
| Runs: model allowlist, capped batch size, strict request fields, a pinned operator only, one run at a time, cancel between threads, the CLI's drafting path | `tests/test_api.py` |
| `Cache-Control: no-store`, `nosniff` and a `default-src 'none'` CSP on every response | `test_every_response_is_no_store`, `test_html_payload_in_email_has_safe_headers_and_stays_data` |
| Registry and ledger opened read-only (`mode=ro`, `query_only`); no data is written (SQLite may recreate a WAL ledger's `-wal`/`-shm` coordination files); no audit write, re-pin or handle-key read | `test_registry_and_ledger_are_opened_read_only`, `test_read_only_workspace_refuses_writes`, `test_missing_registry_is_503_and_nothing_is_created` |
| Only a pinned operator of the account (the OS user running the sidecar) gets data | `test_operator_outside_the_pinned_allowlist_is_403` |
| Non-job lists carry no source or draft text; `/v1/jobs` carries only the target message's subject, sender and short body preview (never post-cutoff messages or draft text); message/context views re-verify source integrity first | `test_lists_never_carry_source_or_draft_text`, `test_job_detail_has_revision_chain_reviews_and_draft_text`, `test_import_messages_view_checks_integrity`, `test_context_view_is_point_in_time`, `test_context_of_a_changed_source_is_refused` |
| Rendering safety: panel uses `textContent` only (no `innerHTML` or content-built links); HTML payloads in mail are escaped as text | `test_panel_js_uses_text_content_only_no_inner_html_or_content_links`, `test_html_payload_in_email_has_safe_headers_and_stays_data` |
| No sealed-test text, sealed-test references or handle key in any response; dev-split replay references and conversion cases stay scoped to development splits only | `test_learning_views_expose_no_sealed_or_hidden_content`, `test_snapshot_messages_allows_dev_and_blocks_sealed`, `test_replay_detail_shows_dev_draft_and_ref_and_hides_sealed`, `test_conversion_detail_shows_spec_fictional_gates_and_source_and_blocks_sealed`, `test_sealed_test_content_never_appears_in_any_route` |
| Optional `--labels <labels.json>` is read only by the sidecar for `/v1/triage` and never enters any prompt | `test_triage_eval_view_with_and_without_labels` |

The sidecar logs nothing unless `REPLYOPS_SIDECAR_VERBOSE` is set, and then only the request
line (routes carry job handles, never content). Source text reaches the browser only when you
press **Show source context**; the panel keeps it in memory and drops it when it closes.
Browser storage holds only the last opened tab.

## Launch: the fictional demo account

1. Install the workshop environment and the WebUI environment (both need the network once):

   ```powershell
   Set-Location workshops/090-prompt-evolution-lab
   uv sync
   Set-Location ../..
   python ux-workspace/scripts/start_workspace.py --setup
   ```

2. Create some state, for example with the operator commands in
   [WALKTHROUGH.md](WALKTHROUGH.md) under the `ro-demo` profile (`replyops demo` homes work
   too: pass `--replyops-home` pointing at that demo home).
3. Start WebUI, the Workshop Hub sidecar and the ReplyOps sidecar together:

   ```powershell
   python ux-workspace/scripts/start_workspace.py --replyops-profile ro-demo --grant-consent
   ```

   This runs `workshops/090-prompt-evolution-lab/.venv` Python with `-m replyops.sidecar` on
   `127.0.0.1:8767`, with the same `HERMES_WEBUI_STATE_DIR` as WebUI so it finds the proxy
   token. Without `--grant-consent`, grant proxy consent for `replyops` in
   **Settings → Extensions**.
4. Open `http://127.0.0.1:8787/`, sign in with the password from
   `ux-workspace/.state/webui-password.txt`, and click **ReplyOps** (top right).

## Launch: your own ReplyOps home and profile

The sidecar reads the registry at `<home>/registry.db` and the job ledger the `replyops`
command used:

- `--replyops-home <dir>` (or `REPLYOPS_HOME`): the runtime home you ran `replyops` with.
  The default is the workshop's git-ignored `artifacts/replyops`.
- `--replyops-profile <profile>`: the account profile, as in `replyops --profile <profile>`
  or `hermes -p <profile>`. The account is bound through the configuration pinned in the
  registry, so the sidecar sees exactly what the CLI is authorized against.
- `--replyops-state-db <path>`: only if the job ledger is not `<home>/state/<profile>.db`
  (the standalone CLI's default). Inside Hermes the ledger is the PersonaDesk plugin
  database of that profile; pass its path.
- Run it as the same OS user that operates the account: that user must be listed for the
  account in the pinned `config/operators.json` (403 otherwise).

```powershell
python ux-workspace/scripts/start_workspace.py --replyops-profile <profile> --replyops-home <replyops-home> --grant-consent
```

Or run the sidecar on its own (for a WebUI you start yourself with
`HERMES_WEBUI_EXTENSION_MANIFEST=multilora-manifest.json` or `replyops/manifest.json`; see
`external/hermes-webui/extensions/replyops/README.md`):

```powershell
Set-Location workshops/090-prompt-evolution-lab
$env:HERMES_WEBUI_STATE_DIR = "<webui-state-dir>"
uv run replyops-sidecar --profile <profile> --home <replyops-home>
```

To enable **Start a new run**, add `--scope draft` and the models to allow (for example
`--model fake --model litellm/claude-haiku-5.5`), or pass `--replyops-draft-model` (repeatable)
to `start_workspace.py`. Hosted models also need `LITELLM_MASTER_KEY` in the server's
environment; see [API.md](API.md#running-it).

Opening the sidecar never migrates a registry: a registry from an older phase that the CLI
has not opened since is shown as it is, and one that was never created gives 503.

## Limits

- Exercised in the Hermes WebUI against a running server (tabs, run form, model allowlist,
  missing-key warning, single-thread picker); hosted-model runs from the panel depend on the
  LiteLLM proxy and the server's key.
- One account per server process; the panel shows at most 200 rows per list and the latest
  200 audit entries. Run records are kept in memory by the server.
- Approval validity is recomputed from the stored records on every request (as the CLI's
  `show` does); production jobs re-hash the private import, so very large imports make the
  job list slower.
- Windows has no POSIX file modes: private files rely on the user profile's ACLs (see
  [README.md](README.md)).
