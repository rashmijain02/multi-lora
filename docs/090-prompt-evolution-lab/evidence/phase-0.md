# ReplyOps Phase 0 and Phase 1: real Hermes registration evidence

**Recorded:** 2026-12-05. **Scope:** the PersonaDesk baseline, real Hermes discovery and
registration of the PersonaDesk plugin, and the opt-in ReplyOps Phase 1 path through the same
plugin. No model was configured or called, no network connection was made by the probe, and
nothing was sent. Machine-specific paths are redacted as `<isolated-home>`,
`<hermes-python>`, and `<checkout>`.

## Versions

| Component | Version |
|---|---|
| Hermes Agent | v0.22.5 (2026.9.24), stable, local commit `bf0203a794a0`, git install method |
| Hermes Python | 3.14.9 (the install's committed dependency environment) |
| PersonaDesk plugin | `personadesk` 0.1.0 (`workshops/040-personal-agent-multilora/hermes_plugin`) |
| ReplyOps | `replyops` 0.1.0 (`workshops/090-prompt-evolution-lab/replyops`) |

## 1. PersonaDesk baseline (before any change)

From `workshops/040-personal-agent-multilora`:

```text
uv sync --extra dev --extra classification
uv run pytest -q        -> 134 passed, 8 skipped
uv run ruff check .     -> All checks passed!
```

The same commands after the Phase 1 changes give the same counts (see section 5).

## 2. Isolated Hermes home

- `hermes_constants.get_hermes_home()` resolves a context override, then the `HERMES_HOME`
  environment variable, then the platform default. Setting `HERMES_HOME` in the subprocess
  environment only was therefore enough; no default config was read or written.
- With `HERMES_HOME` set, the default root becomes that directory (`get_default_hermes_root`),
  so `hermes profile create` placed profiles under `<isolated-home>/profiles/`.
- The `hermes` launcher refused to start under a foreign `HERMES_HOME` ("no dependency
  environment is committed for this install"): dependency state is scoped per data root
  (`pm/environments.py`). The commands below therefore ran the install's existing committed
  environment directly, as `<hermes-python> -m hermes_cli.main ...`, with `HERMES_HOME` set.
  This reads the installed packages and writes nothing to the default home.
- `<isolated-home>` is `workshops/090-prompt-evolution-lab/artifacts/hermes-home`, which is
  git-ignored. A modification-time check after every step found no new or changed files in
  the default Hermes home.
- Plugin discovery (`hermes_cli/plugins.py`, `PluginManager._scan_directory`) reads each
  profile's `plugins/<name>/plugin.yaml`; enablement and settings live in that profile's
  `config.yaml` under `plugins.enabled` and `plugins.entries.<name>.settings`. Following
  `scripts/setup_hermes.py`, the plugin folder was linked (a junction) into each isolated
  profile, then enabled and configured through Hermes's own CLI.

```text
HERMES_HOME=<isolated-home>
<hermes-python> -m hermes_cli.main profile create pd-priya --no-skills --no-alias
<hermes-python> -m hermes_cli.main profile create ro-demo  --no-skills --no-alias
# link <checkout>/workshops/040-personal-agent-multilora/hermes_plugin into each
# <isolated-home>/profiles/<profile>/plugins/personadesk, then for each profile:
<hermes-python> -m hermes_cli.main -p <profile> plugins enable personadesk
<hermes-python> -m hermes_cli.main -p <profile> config set \
    plugins.entries.personadesk.settings.workshop_root <checkout>/workshops/040-personal-agent-multilora
<hermes-python> -m hermes_cli.main -p <profile> config set \
    plugins.entries.personadesk.settings.writer_backend template
# ro-demo only (the opt-in):
<hermes-python> -m hermes_cli.main -p ro-demo config set plugins.entries.personadesk.settings.replyops true
<hermes-python> -m hermes_cli.main -p ro-demo config set \
    plugins.entries.personadesk.settings.replyops_home <isolated ReplyOps home>
```

## 3. Phase 0: real discovery and registration (legacy PersonaDesk)

`hermes plugins list` listed `personadesk 0.1.0` from source `user`, first `not enabled`,
then `enabled` after `plugins enable`.

`hermes plugins doctor personadesk` loads the plugin through the real runtime in a temporary
home with outbound sockets blocked. Without settings it failed exactly as designed
(`Cannot locate the PersonaDesk workshop. Set PERSONADESK_ROOT or the plugin setting
'workshop_root'`), because Doctor copies the plugin out of the checkout. With
`PERSONADESK_ROOT=<checkout>/workshops/040-personal-agent-multilora` in the environment:

```text
manifest: personadesk 0.1.0 (standalone)
OK: runtime discovery, manifest parsing, import, and registration passed
registrations: 5 tool(s), 1 hook(s)
```

`hermes tools list` shows `personadesk` as an enabled plugin toolset. The registration probe
(`workshops/090-prompt-evolution-lab/scripts/hermes_probe.py`, run with `<hermes-python>` and
`HERMES_HOME=<isolated-home>/profiles/pd-priya`) loaded the plugin through
`hermes_cli.plugins.discover_plugins` and reported:

- profile `pd-priya`; plugin enabled, no error; tools `pd_classify_message`,
  `pd_draft_reply`, `pd_get_policy`, `pd_read_fixture`, `pd_run_check` in toolset
  `personadesk`; one `pre_tool_call` hook; no ReplyOps tool (`Unknown tool:
  pd_ro_dataset_status`) and no `hermes replyops` command (`'replyops' is not a hermes
  command`): the default stays unchanged.
- `pre_tool_call` through `hermes_cli.plugins.invoke_hook`: `terminal`, `write_file`, and
  `pd_ro_dataset_status` blocked for `priya-raman-support`; `pd_read_fixture` allowed.

## 4. Phase 1: opt-in ReplyOps through the real plugin

In profile `ro-demo` (setting `replyops: true`), `hermes tools list` shows a separate enabled
`replyops` toolset and `hermes -p ro-demo replyops --help` lists `digest, import, declare,
approve, list, status, fake-draft, show, review`. The probe reported:

- tools `pd_ro_dataset_status` and `pd_ro_job_status` in toolset `replyops`, plus the
  unchanged PersonaDesk tools in `personadesk`; two `pre_tool_call` hooks.
- `pre_tool_call`: `terminal`, `write_file`, and `pd_read_fixture` blocked ("not granted to
  this account"); `pd_ro_dataset_status` allowed.
- Both tools dispatched through Hermes's tool registry returned metadata-only receipts:
  stage, class, counts, digests, snapshot ID, job status, and draft artifact hash. No subject,
  body, or address appeared.

The operator flow ran through `hermes -p ro-demo replyops ...` on the original fictional
fixture (`workshops/090-prompt-evolution-lab/fixtures/demo-export.csv`), with an isolated
> Note (later change): the fixture was later extended to 13 messages in 6 threads so that
> `replyops demo` has train, validation and sealed-test families. This run used the original
> 4 messages in 2 threads.

> Note (later hardening): the `REPLYOPS_CONFIG_DIR` override used in this run was removed;
> authorization config is now pinned in the registry. The run below records the Phase 0/1 state.

operator allowlist supplied through `REPLYOPS_CONFIG_DIR`:

| Step | Result |
|---|---|
| `import` without a declaration | `input_class: real`, `class_source: default`, `stage: quarantined`, `REAL_INPUT_QUARANTINED` |
| `fake-draft` on that dataset | `REAL_INPUT_QUARANTINED` (refused) |
| `declare --class synthetic --confirm-digest <sha256> --provenance ...` by the importer | `stage: pending_approval`, `APPROVAL_REQUIRED` |
| `approve` by the same operator | `SELF_APPROVAL` (refused) |
| `approve` by a second allowlisted operator | `stage: approved`; snapshot of 4 messages, 2 threads |
| `fake-draft --thread <demo-001@mailbox.replyops.test>` | job `awaiting_review`, `source_type: replyops_snapshot`, writer `replyops-fake` (`model: null`, `network: false`) |
| `show`, then `review --decision approve` by the second operator | deterministic unsent draft; job `approved` |

The job ledger was Hermes's own `plugin_db("personadesk")` in the isolated profile (opened
with foreign keys on). After the run it held schema migration 1, the new
`source_type`/`source_ref`/`source_digest` columns, and the ReplyOps job with a NULL
`fixture_id`.

The second operator was simulated by setting `USERNAME` for that one subprocess:
PersonaDesk and ReplyOps take the principal from `getpass.getuser()`, which reads
environment variables first. This shows the separation logic, not strong identity (see the
open questions in section 6).

## 5. Test and check results after the changes

```text
workshops/090-prompt-evolution-lab:     uv run pytest -q -> 96 passed; uv run ruff check . -> clean
workshops/040-personal-agent-multilora: uv run pytest -q -> 134 passed, 8 skipped; ruff clean
persona-portal tests (Workshop 2 venv): 46 passed
ux-workspace tests (Workshop 2 venv): 33 passed
python ux-workspace/hub/hub_sidecar.py --check -> ok for all 11 workshops
```

## 6. What this does not prove, and open questions

- No agent turn ran: no model is configured in the isolated profiles, so a model actually
  choosing and calling the ReplyOps tools in a chat session is not shown. Tool calls went
  through Hermes's registry and hook dispatcher directly.
- `plugins doctor` cannot exercise the opt-in ReplyOps path: it loads with an empty
  temporary config. The probe and the real CLI cover that path instead.
- Operator identity is the OS account name from `getpass.getuser()`, which can be overridden
  by environment variables. Creator/approver separation is only as strong as that identity,
  an inherited PersonaDesk limitation that needs an authenticated principal before any
  real-data phase.
- Real/default imports are quarantined, never converted: conversion and SYNTHETIC_DATA
  section 5 gates are Phase 3. The Phase 1 synthetic checks are regex heuristics, not
  Presidio, copying, or human-review gates.
