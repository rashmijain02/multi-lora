# ReplyOps API: one interface for the WebUI, the CLI and other systems

**Status:** implemented offline and exercised in the Hermes WebUI against a running server
(`workshops/090-prompt-evolution-lab/replyops/api.py`, tests in `tests/test_api.py` and
`tests/test_prompt_variants.py`). Hosted-model
runs through the API use the same `litellm/<model>` path as `replyops draft --lm`.

ReplyOps is a Hermes extension first. Its product interface is one versioned **operation
catalog** over the core service layer. The WebUI panel, the CLI and any other local system are
clients of that catalog; none of them calls a model or reaches the registry directly.

```text
 WebUI ReplyOps panel      hermes replyops ... / replyops ...      other local systems
 (WebUI proxy, token-v1)   (in-process: replyops api <op>)        (HTTP, token-v1)
            \                        |                                  /
             +------------ ReplyOps API: /v1 operation catalog -------+
                           scopes: read (always) | draft | prompts | evals (opt-in)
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
| `read` | Always | `overview`, `imports.*`, `jobs.*`, `triage.evaluation`, `corrections.list`, `learning.*`, `audit.list`, `programs.*`, `variants.list`, `variants.get`, `variants.revision`, `evals.options`, `evals.definitions.list`, `evals.definitions.get`, `evals.definitions.revision`, `evals.runs.list`, `evals.runs.get`, `api.describe`. Registry and ledger are opened read-only (`mode=ro`, `query_only`) |
| `draft` | `serve --scope draft --model <m> [--model <m> ...] [--max-limit N]` | `runs.options`, `runs.list`, `runs.get`, `runs.start`, `runs.cancel` |
| `prompts` | `serve --scope prompts` | `variants.create` (`POST`), `variants.update` (`PUT`), `variants.delete` (`DELETE`) |
| `evals` | `serve --scope evals` (judge models: `--model`, `--models-from-proxy`) | `evals.definitions.create`, `.update`, `.approve`, `.delete`, `evals.runs.start` |

A server without `--scope draft`, `--scope prompts` or `--scope evals` answers `GET` only (other
methods get 405); `PUT` and `DELETE` need `--scope prompts` or `--scope evals`. An operation of a
scope the server did not enable returns `403 SCOPE_NOT_ENABLED`.

Approvals, reviews, corrections, conversion, optimization and releases are **not** in the API.
They stay on the CLI because the two-operator rule needs a second authorized OS identity, and
one API server acts as one OS user. Exposing them needs per-operator credentials first.

## Drafting runs

`POST /v1/runs` with JSON:

```json
{"dataset_id": "imp-…", "program": "triage_reply", "lm": "litellm/claude-haiku-5.5",
 "scope": "batch", "limit": 20}
```

or `"scope": "thread", "thread_id": "<message-id-of-the-thread-root>"`. Add
`"variant": "<name>"` to draft with a prompt variant (omit it, or pass `"baseline"`, for the
shipped prompt files). The answer is `202`
with a run record; poll `GET /v1/runs/<run-id>` and cancel with `POST /v1/runs/<run-id>/cancel`.

- A run calls `replyops.drafting.draft_reply` per thread: the function behind `replyops draft`
  and `hermes replyops draft`, so authorization, source resolution, point-in-time context,
  strict output checks and audit are the CLI's. Drafts are unsent and await human review.
- `lm` must be on the server's allowlist: the `--model` values, plus, with
  `--models-from-proxy`, every model the LiteLLM proxy serves. The server lists those itself
  (`GET <proxy>/v1/models` with its own key, refreshed at most every minute; on failure it keeps
  the last list and `runs.options` reports `proxy_error`). `limit` is capped by `--max-limit`.
  Unknown fields are refused, so a client cannot pass a proxy address or any other setting.
- The model key (`LITELLM_MASTER_KEY`) and proxy address (`REPLYOPS_LITELLM_BASE`) are read only
  from the server's environment. `runs.options` reports whether the key is set, never its value.
- One run at a time (`409 RUN_IN_PROGRESS`); cancellation takes effect between threads.
- Re-running the same dataset, program, model and prompt reuses existing jobs (no new model
  calls). A different model or prompt variant creates its own jobs, and the triage evaluation
  scores each model and variant pair separately (`by_model`, with `variant`).
- Run records are metadata only (job IDs, statuses, error codes) and are kept in memory; the
  drafts are in the job ledger.

## Programs and prompt variants

Programs and their prompts are resources, read like the rest of the catalog and changed
only through the `prompts` scope:

| Operation | Method and path | What it does |
|---|---|---|
| `programs.list` | `GET /v1/programs` | Each program's shipped skill and reference files (name, version, description, path, SHA-256), prompt digest, variant names and active release |
| `programs.get` | `GET /v1/programs/{program}` | The same, with the text of every shipped file |
| `variants.list` | `GET /v1/programs/{program}/variants` | Variants: current revision, digest, changed files, who and when |
| `variants.get` | `GET /v1/programs/{program}/variants/{name}` | One variant: its files, prompt summary and revision history |
| `variants.revision` | `GET /v1/programs/{program}/variants/{name}/revisions/{n}` | One stored revision (also of a deleted variant) |
| `variants.create` | `POST /v1/programs/{program}/variants` | `{name, description?, from?: "baseline" \| <variant>, files?: {path: text}}`; `201` |
| `variants.update` | `PUT /v1/programs/{program}/variants/{name}` | `{base_revision, description?, files?: {path: text}}`; a new immutable revision |
| `variants.delete` | `DELETE /v1/programs/{program}/variants/{name}` | Retires the variant; its revisions stay |

- The **baseline** is the shipped files under `prompts/` and is read-only through the API.
  A variant holds the program's full file set (keys are paths relative to `prompts/`, such
  as `replyops-triage-reply/SKILL.md`); `files` in a request replaces only the files it names.
- Every write is validated exactly like the shipped files before it is stored (frontmatter
  rules, the code-owned field contract, the triage placeholders). A refusal returns its code
  and a `detail` naming the rule, for example `422 PROMPT_CONFIG_INVALID`.
- Revisions are immutable and digest-checked on every read. `base_revision` must be the
  current revision (`409 VARIANT_STALE_REVISION` otherwise; reload and apply the change again).
  A deleted variant cannot run (`VARIANT_DELETED`) and its name is not reused.
- Variants are stored per account in the runtime home
  (`<home>/prompt-variants/<account>/<program>/<name>/`), never in the repository. Each write
  is authorized for the operator and audited without content (`prompt_variant_create`,
  `prompt_variant_update`, `prompt_variant_delete`).
- A draft made with a variant records `prompt_variant` (name, revision, digest) in its writer
  record, and the variant is part of the job key. A plan_write variant runs its own skills
  instead of the active release; releases still come only from the learning pipeline.
- A variant changes prompt text only. The reply contract, output checks, cutoff, quarantine
  and human review are unchanged, and dataset labels never reach a prompt. Variants may draft
  from real (quarantined) mail like the baseline; those drafts are never learning material.

## Evaluation definitions and runs

Evaluation criteria are resources too ([EVALS.md](EVALS.md)): versioned definitions that a
non-technical author edits in the panel, approved (self-approval allowed) before a run uses them.

| Operation | Method and path | What it does |
|---|---|---|
| `evals.options` | `GET /v1/evals/options` | Rubric dimensions and default weights, claim codes, text-check rules, limits, judge models (with the evals scope) and run filters |
| `evals.definitions.list` | `GET /v1/evals/definitions` | The built-in `default` and every definition: latest and approved revision |
| `evals.definitions.get` | `GET /v1/evals/definitions/{name}` | One definition: content and revision/approval history |
| `evals.definitions.revision` | `GET /v1/evals/definitions/{name}/revisions/{n}` | One stored revision (also of a deleted definition) |
| `evals.definitions.create` | `POST /v1/evals/definitions` | `{name, description?, from?: "default" \| <name>, definition?}`; `201`, unapproved |
| `evals.definitions.update` | `PUT /v1/evals/definitions/{name}` | `{base_revision, description?, definition?}`; a new unapproved revision |
| `evals.definitions.approve` | `POST /v1/evals/definitions/{name}/revisions/{n}/approve` | Approve one revision; recorded as `self_approved` when the author approves |
| `evals.definitions.delete` | `DELETE /v1/evals/definitions/{name}` | Retire; revisions and reports stay |
| `evals.runs.start` | `POST /v1/evals/runs` | `{definition, revision?, dataset_id?, program?, lm?, variant?, judge_lm?, limit?}`; `202` |
| `evals.runs.list`, `evals.runs.get` | `GET /v1/evals/runs[/{run-id}]` | Summaries, and one report with per-job codes and numbers |

- A refused definition returns its code and a `detail` naming the rule (for example
  `400 EVAL_INVALID_WEIGHTS`). Running an unapproved definition returns `409 EVAL_NOT_APPROVED`.
- `judge_lm` must be on the server's model allowlist. The judge receives approved synthetic
  drafts only; real drafts are reported as `REAL_DATA_NOT_JUDGED`. Results are advisory and
  never change a draft or a release; the release gate keeps its frozen rubric.

## Running it

From the repository root, the workspace launcher starts WebUI and the API with drafting runs
enabled for the listed models:

```powershell
python ux-workspace/scripts/start_workspace.py --replyops-profile <profile> `
    --replyops-home <replyops-home> --replyops-draft-model fake `
    --replyops-draft-model litellm/claude-haiku-5.5 --replyops-prompt-variants --grant-consent
```

`--replyops-prompt-variants` adds the `prompts` scope, so the panel's **Programs & prompts**
tab can create, edit and delete variants; without it the tab is view-only.

Or start the server on its own (from `workshops/090-prompt-evolution-lab`). A hosted model needs
the key in this shell only, typed without echo. `REPLYOPS_LITELLM_BASE` selects the proxy
(default `http://127.0.0.1:4000`; for example `http://127.0.0.1:4001` for the experiments
endpoint). Embedding models the proxy lists are left out of the drafting choices:

```powershell
$env:HERMES_WEBUI_STATE_DIR = "<webui-state-dir>"
$env:LITELLM_MASTER_KEY = Read-Host -MaskInput "LiteLLM key"
uv run replyops --profile <profile> --home <replyops-home> serve --scope draft `
    --scope prompts --model fake --models-from-proxy --labels <labels.json>
```

Calling an operation in-process:

```powershell
uv run replyops --profile <profile> api runs.start --json '{"dataset_id": "<dataset>", "lm": "fake", "scope": "batch", "limit": 5}'
uv run replyops --profile <profile> api jobs.list
uv run replyops --profile <profile> api variants.create triage_reply --json '{"name": "strict-high"}' `
    --prompt-file replyops-triage-reply/SKILL.md=<edited-SKILL.md>
uv run replyops --profile <profile> draft <dataset> --thread <thread> --program triage_reply --variant strict-high
```

`--prompt-file PATH=FILE` (repeatable) puts the text of `FILE` into the request's `files`;
`--json-file` reads a whole request body from a file.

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
