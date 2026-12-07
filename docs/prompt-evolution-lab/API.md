# ReplyOps API: one interface for the WebUI, the CLI and other systems

**Status:** implemented offline and exercised in the Hermes WebUI against a running server
(`workshops/prompt-evolution-lab/replyops/api.py`, tests in `tests/test_api.py`). Hosted-model
runs through the API use the same `litellm/<model>` path as `replyops draft --lm`.

ReplyOps is a Hermes extension first. Its product interface is one versioned **operation
catalog** over the core service layer. The WebUI panel, the CLI and any other local system are
clients of that catalog; none of them calls a model or reaches the registry directly.

```text
 WebUI ReplyOps panel      hermes replyops ... / replyops ...      other local systems
 (WebUI proxy, token-v1)   (in-process: replyops api <op>)        (HTTP, token-v1)
            \                        |                                  /
             +------------ ReplyOps API: /v1 operation catalog -------+
                           scopes: read (always) | draft (opt-in)
                                       |
             core service layer: import, draft, revise, review, convert,
             replay, optimize, release  (operator identity, quarantine,
             consent, cutoff and audit are enforced here)
                                       |
             registry + PersonaDesk job ledger      LLM (only the server calls it)
```

## Surfaces

| Surface | How | Notes |
|---|---|---|
| HTTP server | `hermes -p <profile> replyops serve`, `replyops --profile <profile> serve`, or the console script `replyops-sidecar` | Binds to `127.0.0.1` only; every route except `/health` needs the token-v1 header (`X-Hermes-Sidecar-Token`) from WebUI's `sidecar-auth/replyops.token` |
| In-process call | `replyops --profile <profile> api <operation> [ID ...] [--json BODY]` (or `hermes ... replyops api ...`) | Same catalog, no HTTP; `runs.start` waits for the run unless `--no-wait` |
| Catalog | `GET /v1/api` or `replyops api api.describe` | Operation names, methods, paths, scopes and the scopes this server enabled |
| WebUI | The ReplyOps panel (`external/hermes-webui/extensions/replyops/`) | Calls `/api/extensions/replyops/sidecar/v1/...`; WebUI checks the session and same-origin provenance and injects the token |

## Scopes

| Scope | Enabled by | Operations |
|---|---|---|
| `read` | Always | `overview`, `imports.*`, `jobs.*`, `triage.evaluation`, `corrections.list`, `learning.*`, `audit.list`, `api.describe`. Registry and ledger are opened read-only (`mode=ro`, `query_only`) |
| `draft` | `serve --scope draft --model <m> [--model <m> ...] [--max-limit N]` | `runs.options`, `runs.list`, `runs.get`, `runs.start`, `runs.cancel` |

A server without `--scope draft` answers `GET` only (`POST` gets 405) and every draft-scope
operation returns `403 SCOPE_NOT_ENABLED`.

Approvals, reviews, corrections, conversion, optimization and releases are **not** in the API.
They stay on the CLI because the two-operator rule needs a second authorized OS identity, and
one API server acts as one OS user. Exposing them needs per-operator credentials first.

## Drafting runs

`POST /v1/runs` with JSON:

```json
{"dataset_id": "imp-…", "program": "triage_reply", "lm": "litellm/claude-haiku-5.5",
 "scope": "batch", "limit": 20}
```

or `"scope": "thread", "thread_id": "<message-id-of-the-thread-root>"`. The answer is `202`
with a run record; poll `GET /v1/runs/<run-id>` and cancel with `POST /v1/runs/<run-id>/cancel`.

- A run calls `replyops.drafting.draft_reply` per thread: the function behind `replyops draft`
  and `hermes replyops draft`, so authorization, source resolution, point-in-time context,
  strict output checks and audit are the CLI's. Drafts are unsent and await human review.
- `lm` must be on the server's allowlist (`--model`); `limit` is capped by `--max-limit`.
  Unknown fields are refused, so a client cannot pass a proxy address or any other setting.
- The model key (`LITELLM_MASTER_KEY`) and proxy address (`REPLYOPS_LITELLM_BASE`) are read only
  from the server's environment. `runs.options` reports whether the key is set, never its value.
- One run at a time (`409 RUN_IN_PROGRESS`); cancellation takes effect between threads.
- Re-running the same dataset, program and model reuses existing jobs (no new model calls). A
  different model creates its own jobs, and the triage evaluation scores each model separately
  (`by_model`).
- Run records are metadata only (job IDs, statuses, error codes) and are kept in memory; the
  drafts are in the job ledger.

## Running it

From the repository root, the workspace launcher starts WebUI and the API with drafting runs
enabled for the listed models:

```powershell
python ux-workspace/scripts/start_workspace.py --replyops-profile <profile> `
    --replyops-home <replyops-home> --replyops-draft-model fake `
    --replyops-draft-model litellm/claude-haiku-5.5 --grant-consent
```

Or start the server on its own (from `workshops/prompt-evolution-lab`). A hosted model needs
the key in this shell only, typed without echo:

```powershell
$env:HERMES_WEBUI_STATE_DIR = "<webui-state-dir>"
$env:LITELLM_MASTER_KEY = Read-Host -MaskInput "LiteLLM key"
uv run replyops --profile <profile> --home <replyops-home> serve --scope draft `
    --model fake --model litellm/claude-sonnet-5.5 --labels <labels.json>
```

Calling an operation in-process:

```powershell
uv run replyops --profile <profile> api runs.start --json '{"dataset_id": "<dataset>", "lm": "fake", "scope": "batch", "limit": 5}'
uv run replyops --profile <profile> api jobs.list
```

Inside Hermes the same commands run as `hermes -p <profile> replyops serve ...` and
`hermes -p <profile> replyops api ...`. Read operations work in the Hermes environment. A
draft-scope server with a `litellm/` model needs DSPy; `serve` refuses to start without it
(`DSPY_UNAVAILABLE`), so serve drafting runs from the workshop environment or install its
`dspy` dependency group into Hermes.

## Limits

- One account per server process, as before; lists show at most 200 rows.
- Runs are in memory: a server restart forgets run records (not the drafts). Persistent runs,
  scoped tokens for other systems and an OpenAPI document generated from the catalog are the
  next steps.
- The token protects against other-user and sandboxed local callers, not against code running
  as the same OS user (see WebUI `docs/EXTENSIONS.md`).
