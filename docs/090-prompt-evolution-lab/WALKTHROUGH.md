# ReplyOps hands-on walkthrough (`replyops demo`)

Every ReplyOps approval needs a second operator, and an operator is an OS login (environment
variables cannot change it). One person on one machine therefore cannot finish the flow
alone. `replyops demo` runs the whole route for you in a throwaway home. A **simulated**
second operator exists only inside the demo runner. It uses the repository's fictional
fixtures and the offline fake LM, and sends nothing.

Background: [README](README.md) ("What runs today" and "Security boundaries and known
limitations"), [SYNTHETIC_DATA.md](SYNTHETIC_DATA.md) and
[HERMES_INTEGRATION.md](HERMES_INTEGRATION.md).

## Prerequisites

- [uv](https://docs.astral.sh/uv/) and Python 3.11 to 3.14.
- The workshop environment. Start at the repository root:

  ```powershell
  Set-Location workshops/090-prompt-evolution-lab
  uv sync
  ```

  `uv sync` installs the default groups from `pyproject.toml`: `dev`, `dspy` (DSPy 3.5.0),
  `synthesis` (Faker) and `presidio` (Presidio analyzer plus the pinned spaCy
  `en_core_web_sm` 3.8.0 wheel). It also installs PersonaDesk
  (`workshops/040-personal-agent-multilora`) as an editable path dependency, which supplies the
  job/draft/review ledger. The spaCy wheel (about 13 MB) is the only download, and it happens
  once at setup. The demo makes no network calls.
- You do **not** need `config/operators.json`, Hermes, a model or a mail server.

## Run the demo

From `workshops/090-prompt-evolution-lab`:

```powershell
uv run replyops demo --keep          # keep the demo home to explore it afterwards
uv run replyops demo --step --keep   # pause for Enter between steps (interactive terminals)
uv run replyops demo                 # run everything, then delete the demo home
uv run replyops demo --home mytry    # use artifacts/demo/mytry (reset if an earlier demo made it)
```

The demo home is `artifacts/demo/run-<UTC timestamp>` by default, or `artifacts/demo/<name>`
with `--home <name>`. It is git-ignored. Output is plain text. Each step prints what it
does, the gate it shows and the equivalent `replyops` commands. The output shows paths
relative to the repository and never shows your login name. The fake draft text is fictional
and is printed. Source fixture messages are never printed.

## What each step proves

| Step | What happens | What it proves |
|---|---|---|
| 1. Import | `fixtures/demo-export.csv` is imported with `fixtures/demo-mapping.json` and no declaration. A reply is drafted from it, then the same data is tried on learning paths: replay, and a correction of that draft declared synthetic. | Input is real unless declared otherwise and stays `quarantined` for learning. Production drafting of real mail is allowed (`input_class=real mode=production`, fake LM, unsent; the body is not printed). The learning paths refuse it (`REAL_INPUT_QUARANTINED`, `REAL_DRAFT_CORRECTION`) and `learning_cases` stays empty. |
| 2. Try to break it | The same bytes are imported "as `synthetic.csv`". The simulated approver tries to declare and to approve your import. The fixture is imported into a second account without `fictional_demo` and split there. | File names are never read (same dataset, still real). Only the importer may declare (`DECLARATION_NOT_BY_IMPORTER`). Real input cannot be approved as synthetic (`REAL_INPUT_QUARANTINED`). Conversion is locked except on `fictional_demo` accounts (`REAL_CONVERSION_LOCKED`). |
| 3. Split, convert, gates, approve | You split (6 families: 4 train, 1 validation, 1 sealed test) and convert the development scope. The gate report shows checks and failures per gate and the attempt budget. You try to approve your own conversion. Then the simulated approver approves it. | Splits are assigned before generation. Generation uses templates and Faker, with no LM. Every gate runs on every attempt (`lm_calls: 0`). Self-approval is refused (`SELF_APPROVAL`). Approval re-runs every gate and writes an immutable snapshot. The sealed test family is not converted. |
| 4. Draft, revise, review | The DSPy program with the fake LM drafts a reply for one converted thread. You revise it. The simulated approver approves revision 2. You edit again (revision 3). The approver re-presents the old hash. | Drafting the converted dataset reads only its approved synthetic snapshot, and the context ends at the target message. An approval binds one exact revision: after the edit `approval_valid=false` and `applies_to_latest=false`, and the old hash is refused (`STALE_REVISION`). |
| 5. Replay | Point-in-time replay of the approved converted dataset. | The hidden reference replies and later messages never reach a prompt (`leakage_free`, `hidden_text_in_prompt=0`). The sealed test is not exposed. The scores are pipeline checks only. |
| 6. Explore | The demo prints the home path, follow-up commands and how to delete the home. | See below. |

## Explore the demo home yourself

After `--keep`, run the follow-up commands the demo printed. They look like this, with real
handles, and run from `workshops/090-prompt-evolution-lab`:

```powershell
uv run replyops --profile ro-demo --home artifacts/demo/<name> list
uv run replyops --profile ro-demo --home artifacts/demo/<name> status <converted-dataset>
uv run replyops --profile ro-demo --home artifacts/demo/<name> gates <conversion>
uv run replyops --profile ro-demo --home artifacts/demo/<name> history <job>
uv run replyops --profile ro-demo --home artifacts/demo/<name> show <job>
uv run replyops --profile ro-demo --home artifacts/demo/<name> purge <real-import> --confirm-digest <file_digest>
```

On a demo home, the normal CLI reads the demo's own config (`<home>/config`). It allows only
`list`, `status`, `show`, `history`, `gates`/`conversion-status` and `purge`. Every other
command, including `config-pin`, is refused with `DEMO_HOME_READ_ONLY`.

Delete the home with `Remove-Item -Recurse -Force artifacts/demo/<name>` (POSIX:
`rm -rf artifacts/demo/<name>`). To delete every demo home, remove `artifacts/demo`.

## Try to break it

| Attempt | Where | Result |
|---|---|---|
| Rename the export `synthetic.csv` | Step 2 | Still the same real, quarantined dataset. Classification never reads file names, mapping keys or record fields. |
| Approve your own work | Step 3 (`approve-conversion` by the converter) | `SELF_APPROVAL`. The same rule covers `approve` and `approve-correction`. |
| Let the second operator vouch for real input | Step 2 | `DECLARATION_NOT_BY_IMPORTER`, `REAL_INPUT_QUARANTINED`. |
| Edit after approval | Step 4 | The edit creates a new revision and `approval_valid` becomes `false`. Re-approving the old hash fails with `STALE_REVISION`. |
| Convert real input on an ordinary account | Step 2 (`ro-locked-owner`) | `REAL_CONVERSION_LOCKED` until per-operator credentials exist. |
| Purge cascade | Follow-up `purge`, then `history <job>` | Purging the real import also deletes its split, conversions, converted dataset, snapshot and replay report. The job remains with `snapshot_integrity: SNAPSHOT_MISSING` and `approval_valid: false`, and `gates <conversion>` then reports `UNKNOWN_HANDLE`. |
| Use the demo home as a normal home | Follow-up `import`, `draft`, `review`, `replay`, `approve-conversion`, `config-pin` | `DEMO_HOME_READ_ONLY`. |
| Act as the simulated approver | Set `USER`/`USERNAME`/`LOGNAME` to `demo-approver (simulated)`, or list that name in `operators.json` | The OS identity ignores environment variables. Any principal carrying the `(simulated)` tag is refused everywhere except inside the demo runner (`SIMULATED_PRINCIPAL`). |
| Point Hermes or the lab config at a demo home | `REPLYOPS_HOME=<demo home>` with the lab `config/` | `CONFIG_CHANGED`. The demo registry pins its own config. |
| Feed the demo other data | `uv run replyops demo --export <file>` | `DEMO_INPUT_NOT_ALLOWED`. Only the fixtures pinned by SHA-256 in `replyops/demo.py` are accepted, and changed fixture bytes give `DEMO_FIXTURE_CHANGED`. |

## What is simulated and what is real

| Simulated | Real (the same code paths as the normal CLI) |
|---|---|
| The second operator, `demo-approver (simulated)`. It exists only as a constant in `replyops/demo.py` and acts only through a `DemoSession` bound to the demo registry. | Your identity: the OS login, read exactly as `replyops` reads it. |
| The "real" input. It is an original fictional fixture on reserved `.test`/`example.*` domains. The demo account is marked `fictional_demo: true`. | Classification, quarantine, split, conversion, every gate, the approval re-checks, snapshot integrity, the DSPy program, hash-bound reviews, replay and purge. These are the service functions the CLI calls. |
| The LM. The offline fake LM produces deterministic placeholder text. | The PersonaDesk job/draft/review ledger, in `<home>/state/ro-demo.db`. |

How the demo is kept separate from normal use:

- **Fresh home only.** The demo writes only under `artifacts/demo/`. It refuses the normal
  home (`artifacts/replyops` or `REPLYOPS_HOME`), any non-empty folder without its marker, and
  any new folder outside `artifacts/demo/`. A folder with a valid marker
  (`.replyops-demo.json`, whose token matches the registry's `demo_registry` row) is reset
  before reuse.
- **Its own pinned config.** `<home>/config` holds `ro-demo-owner` (`fictional_demo: true`),
  `ro-locked-owner` (not a demo account) and the operators "your OS login" and the simulated
  approver. It is pinned in the demo registry like any config.
- **Flagged registry.** The demo writes a `demo_registry` row, and only into a brand-new
  registry. Every action by the simulated approver is audited with `simulated = 1`. Every
  snapshot manifest, review receipt and dataset or conversion receipt it approved carries
  `demo_simulated_approval: true`. Outside the demo runner, a demo registry is read-only and
  refuses simulated principals. It never reports their approvals as `approval_valid`, and it
  refuses to load snapshots they approved (`SIMULATED_APPROVAL_UNTRUSTED`). Registries never
  import one another's snapshots, so a demo approval cannot reach a normal home.

## Limits

- **Fake LM.** Drafts and replay scores come from deterministic placeholder text. They say
  nothing about draft quality.
- **Synthetic-only evidence.** The converted dataset is generated from coarse scenario specs of
  six fictional threads. Gate passes are heuristics, not proof of anonymity, and the results
  are not evidence about real mail.
- **OS-identity four-eyes.** Outside the demo, the second operator is a different OS login
  listed in `config/operators.json`. That is still not real four-eyes approval: anyone who can
  run commands as two listed users can act as both. Converting real input stays locked until
  per-operator credentials exist. The demo's simulated approver makes this explicit; it is
  not a workaround.
- **Same-user tampering.** Your OS user can edit or delete a demo home's files, as with any
  runtime home. The demo flag protects against misuse through ReplyOps commands, not against
  editing the registry by hand.
- **Windows permissions.** On Windows, the demo home relies on your user profile's default
  ACLs (see the README).
