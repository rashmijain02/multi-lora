# Phase 5: Read-only ReplyOps Panels in Hermes WebUI

**Status:** implemented offline. A read-only loopback sidecar
(`workshops/prompt-evolution-lab/replyops/sidecar.py`, console script `replyops-sidecar`) and
a **ReplyOps** extension in the Hermes WebUI fork (`external/hermes-webui/extensions/replyops/`,
branch `replyops-panels`) show one ReplyOps account. Its gates are offline tests
(`workshops/prompt-evolution-lab/tests/test_sidecar.py`); the panel was not exercised in a
browser against a running WebUI for this phase. Scheduling, revocation/restart drills and any
write interface from [HERMES_INTEGRATION.md](HERMES_INTEGRATION.md#4-phased-implementation-with-hard-exit-gates)
Phase 5 remain design.

Commands below start from the repository root unless a step says otherwise.

## What it shows

| Tab | Content | Source |
|---|---|---|
| Overview | Account binding (profile, `fictional_demo`, `learning_consent`, number of owned addresses), counts per side, active program release | Pinned configuration and registry rows |
| Imports | Class, stage, source (`class_source`), record/duplicate counts, digests, blocking codes, snapshot integrity | `service.dataset_view` (metadata only) |
| Production drafting | Jobs (mode, status, review state, revisions, source integrity, release); per job a revision timeline with hashes, draft text, plan, citations, receipts (LM id, network flag, program release and digest, context digest, cutoff), reviews with approval-binding validity and `STALE_REVISION`, correction metadata | PersonaDesk job ledger + `drafter.job_receipt` |
| Source context (in a job) | The messages the program could see, up to and including the target message (point in time); later messages stay hidden | `drafter.resolve_draft_source` + `context.build_context`, only after the source re-verifies |
| Learning (synthetic) | Conversions with gate codes and counts, approved snapshots (sealed-test, learning-eligible, revoked flags), source-family splits (opaque handles), replay summaries, optimization jobs, evaluations (decision, gain, 95% CI, reasons; no per-case rows), program releases and history | Registry rows and digest-checked reports |
| Audit | Content-free audit trail: time, actor, action, handle, outcome, code | `audit` table |

Production drafts of your own real mail are labelled **production · real**; learning views are
labelled synthetic. Every draft is labelled **not sent**. The panel has no approve, reject,
revise, correct, promote or send controls: those stay on the `replyops` CLI.

## Guarantees and how they are tested

| Rule | Test (`tests/test_sidecar.py`) |
|---|---|
| Binds to `127.0.0.1` only; any other host is refused before a socket opens | `test_non_loopback_bind_is_refused`, `test_binds_to_loopback_and_health_is_data_free` |
| token-v1 header required on every data route (503 before consent, 401 when wrong, rotation picked up) | `test_token_is_required`, `test_absent_token_file_is_503_and_rotation_is_picked_up` |
| `GET` only; `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `HEAD`, `TRACE` get 405 | `test_write_methods_are_refused` |
| `Cache-Control: no-store`, `nosniff` and a `default-src 'none'` CSP on every response | `test_every_response_is_no_store` |
| Registry and ledger opened read-only (`mode=ro`, `query_only`); no data is written (SQLite may recreate a WAL ledger's `-wal`/`-shm` coordination files); no audit write, re-pin or handle-key read | `test_registry_and_ledger_are_opened_read_only`, `test_read_only_workspace_refuses_writes`, `test_missing_registry_is_503_and_nothing_is_created` |
| Only a pinned operator of the account (the OS user running the sidecar) gets data | `test_operator_outside_the_pinned_allowlist_is_403` |
| Lists never carry source or draft text; the detail view carries draft text but no source bodies | `test_lists_never_carry_source_or_draft_text`, `test_job_detail_has_revision_chain_reviews_and_draft_text` |
| Source text only in the context view, cut off at the target; refused once the source changed | `test_context_view_is_point_in_time`, `test_context_of_a_changed_source_is_refused` |
| No sealed-test text, hidden references or handle key in any response | `test_learning_views_expose_no_sealed_or_hidden_content` |

The sidecar logs nothing unless `REPLYOPS_SIDECAR_VERBOSE` is set, and then only the request
line (routes carry job handles, never content). Source text reaches the browser only when you
press **Show source context**; the panel keeps it in memory and drops it when it closes.
Browser storage holds only the last opened tab.

## Launch: the fictional demo account

1. Install the workshop environment and the WebUI environment (both need the network once):

   ```powershell
   Set-Location workshops/prompt-evolution-lab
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

   This runs `workshops/prompt-evolution-lab/.venv` Python with `-m replyops.sidecar` on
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
Set-Location workshops/prompt-evolution-lab
$env:HERMES_WEBUI_STATE_DIR = "<webui-state-dir>"
uv run replyops-sidecar --profile <profile> --home <replyops-home>
```

Opening the sidecar never migrates a registry: a registry from an older phase that the CLI
has not opened since is shown as it is, and one that was never created gives 503.

## Limits

- Offline evidence only: the panel's JavaScript was syntax-checked and its manifest validated
  with the fork's loader; it was not driven in a browser here.
- One account per sidecar process; the panel shows at most 200 rows per list and the latest
  200 audit entries.
- Approval validity is recomputed from the stored records on every request (as the CLI's
  `show` does); production jobs re-hash the private import, so very large imports make the
  job list slower.
- Windows has no POSIX file modes: private files rely on the user profile's ACLs (see
  [README.md](README.md)).
