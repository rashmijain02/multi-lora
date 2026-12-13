# ReplyOps Phases 2-5 on a real, self-hosted Hermes (Docker)

<!-- SPDX-License-Identifier: MIT -->

**Recorded:** 2026-12-06. **Scope:** every ReplyOps flow run as `hermes replyops ...` inside a
real Hermes Agent container. Operators are separate Linux users. ReplyOps's learning stack is
locked, so `DSPY_UNAVAILABLE` no longer occurs. The real Hermes WebUI with the ReplyOps panel
reads through the read-only sidecar. A real agent turn calls both ReplyOps tools and is blocked
from an ungranted one. Setup and design: [HERMES_DOCKER.md](../HERMES_DOCKER.md).

Recording rules:

- Output is codes, hashes (truncated) and counts. No secret was printed or stored; captured
  output was scrubbed of key patterns.
- Email text is not reproduced. Production drafts were unsent and human-reviewed. Nothing was
  sent.
- Models were reached through the host's LiteLLM proxy (Copilot-backed) via an in-container
  loopback forwarder.

## Versions

| Component | Version |
|---|---|
| Hermes Agent | `external/hermes-agent` at `710fa8a`, built unchanged as `replyops/hermes-agent-base:710fa8a`; `hermes version` reports `2026.9.24`, install method `docker` |
| Hermes Python | 3.14.9 (sealed `/opt/hermes/.venv`, untouched) |
| ReplyOps worker env | `/opt/replyops/venv`, `uv sync --frozen` from `workshops/090-prompt-evolution-lab/uv.lock`; DSPy 3.5.0 |
| Hermes WebUI | `external/hermes-webui` at `e317c23` (ReplyOps extension), own venv with hash-locked `pyyaml` |
| Images | base `replyops/hermes-agent-base:710fa8a` = `sha256:6751a63d2bbd…` (4.38 GB); derived `replyops/hermes-replyops:dev` = `sha256:e848fa3af524…` (4.99 GB) |
| Models | `claude-sonnet-5.5`, `claude-haiku-5.5` through LiteLLM; the Phase 4 run used the offline fake LM |

## 1. (a) Plugin loads, tools registered, CLI present

`scripts/hermes_probe.py` ran with the Hermes Python and
`HERMES_HOME=~alice/.hermes/profiles/ro-helpdesk`:

- The plugin was enabled with no error.
- Toolset `replyops` holds `pd_ro_dataset_status` and `pd_ro_job_status`. There are two
  `pre_tool_call` hooks.
- Guard decisions: `terminal`, `write_file` and `pd_read_fixture` were `block`;
  `pd_ro_dataset_status` was allowed.

`hermes -p ro-helpdesk replyops --help` returned rc 0 with 32 subcommands.

## 2. (b) Production on the 20-ticket helpdesk sample

The operator is `alice` and the reviewers are `bob` and `carol`. The model is
`litellm/claude-sonnet-5.5`.

| Step | Result |
|---|---|
| `import /data/hf-helpdesk/tickets.csv --mapping ...` | `imp-622f64911615`: real/default/quarantined, 40 records (20 threads), file `cc7c8aa58f128e0e…`, records `4642f7bea4d7918b…` |
| `draft --program triage_reply` × 20 | 20/20 ok in 135 s, 0 errors. All production mode with network true, endpoint `127.0.0.1:4000`. Program `d458f61000924cfc`, prompt `5d03bf158b432bb8`. Priority matched labels 6/20 and queue 5/20 (no quality claim) |
| `draft` (plan_write) | `job-b7f725495030` awaiting_review, `replyops.plan_write` 2.1.0, release none, `sha256:fc4fe264…` |
| `show` | revision 1, 702 characters (not reproduced) |
| `revise --expected-hash <wrong>` | rc 2 `STALE_REVISION` |
| `revise` | revision 2, `sha256:5eb4ac25…` |
| bob `review` of stale r1 / r2 | `STALE_REVISION` / approved, `approval_valid` true |
| carol `show` (history) | 2 revisions, 1 review |
| `correct` | `cor-3139b39cd729` real/quarantined (`REAL_INPUT_QUARANTINED`) |
| `purge` with a wrong digest / right digest | `PURGE_UNCONFIRMED` / purged, 0 drafts revoked |
| bob `purge` of the import | purged, `drafts_revoked: 21`; the job then shows cancelled with an empty body |
| re-import | `imp-cf6f13aec866` quarantined (used below and by the panel) |

## 3. (c) Learning with operator separation

**Config re-pin with two operators.** `runtime-config/accounts.json` was edited: `ro-helpdesk-owner`
got `fictional_demo` and `learning_consent`.

- `list` → `CONFIG_CHANGED` (`c6d7c8a513f07b95`).
- alice `config-pin` → pending. Alice confirming her own proposal → `SECOND_OPERATOR_REQUIRED`.
- bob `config-pin` → pinned.
- A later `learning_consent`-only change for `ro-demo-owner` was pinned by alice alone, as
  designed (no `fictional_demo` flip).

**Helpdesk conversion with a real generator LM.** `split --domain helpdesk --generator-lm litellm/claude-haiku-5.5`
gave 12/4/4 families. `convert --scope development --labels ...` ran in 127 s with 20/20
attempts and 20 generator calls. The result was `CONVERSION_EMPTY` (`conv-64dca6f3eb50`):

- 10 families rejected, 6 budget exhausted;
- distinctiveness failed 20/20 (`RARE_SOURCE_TOKEN`), and protected_strings failed too.

Repeated with `claude-sonnet-5.5` on `imp-cf6f13aec866`: also `CONVERSION_EMPTY`
(`conv-75744e4c9e54`, 115 s). The gates were not changed (see section 10).

**Full learning chain on the fictional `ro-demo` fixture (13 messages):**

| Step | Result |
|---|---|
| alice `import`, `split` | `imp-96617bfa9332` quarantined; families 4/1/1 |
| alice `convert --scope development` | `conv-cf7b785c010e` → `imp-17dd9faff0b5`, 5/5 accepted, every gate 0 failures |
| bob `gates` | candidate, 5 records |
| alice / bob `approve-conversion` (dev) | `SELF_APPROVAL` / approved |
| alice `convert --scope sealed_test` | `SEALED_CONVERSION_NOT_ISOLATED` |
| bob `convert --scope sealed_test` | `conv-61d42a4e6dc2` → `imp-ed6c92e06938`, 1/1 |
| alice `gates` on the sealed conversion | `SEALED_TEST_RESTRICTED` |
| bob / alice / carol `approve-conversion` (sealed) | `SELF_APPROVAL` / `SEALED_CONVERSION_NOT_ISOLATED` / approved |
| alice `replay` (dev) | `rpl-eff2983883cc`: 5 cases, 2 excluded after cutoff, 0 hidden text in prompt, leakage_free, mean reference-token F1 0.3722 (fake LM) |
| alice `replay` sealed without the flag | `SEALED_TEST_REPLAY_REFUSED` |
| `replay --program triage_reply` | rc 0 |

## 4. (d) Phase 4 with the fake LM

| Step | Result |
|---|---|
| alice `optimize` | `opt-c827755c02c0` completed in 3 s: `dspy.GEPA` (DSPy 3.5.0, run in the worker env), fake LM plus `fake-reflection/1`, 5 learning cases (4/1), 28 metric calls, 38 program calls, 3 reflection calls, USD 0, stop `reflection_budget`, changed false |
| alice / bob `evaluate --dataset <sealed>` | `EVALUATOR_NOT_INDEPENDENT` / `evl-7454724807dc` reject (`NO_GAIN`, `CI_LOWER_BOUND_NOT_ABOVE_ZERO`) |
| alice `release-candidate` | `rel-20261206094121-d6b030` |
| bob `promote` | `EVALUATION_NOT_PASSED` |
| carol `releases` | 1 release, none active |

**A real-LM GEPA run would need:**

- `--lm` and a reflection LM wired to `litellm/...` for `optimize` and `evaluate`. Today they
  are fake-only by design.
- A cost and call budget sized for about 30 metric calls plus reflection calls per run.
- An approved development conversion with enough families for a meaningful validation split.
  The helpdesk sample currently yields none (section 3).
- A sealed test the optimizer operator never saw.
- A reflection LM that honours system messages, or prompts moved to the user turn (section 7).

## 5. (e) WebUI and sidecar at http://127.0.0.1:8897/

Every request below went through the WebUI's sidecar proxy, using `curl` with browser
provenance headers.

| Check | Result |
|---|---|
| proxy without login | 401 |
| login / proxy consent | 200 / 200 |
| all 12 GET routes (overview, imports, jobs, corrections, 7 learning views, audit) | 200 each |
| POST through the proxy / GET without the session cookie | 403 / 401 |
| direct to the sidecar in the namespace: POST, no token, wrong token | 405, 401, 401 |
| sidecar container | uid `alice`, `touch` in the ReplyOps home → `Read-only file system` |
| listening sockets in the namespace | `127.0.0.1:8767` (sidecar), `0.0.0.0:8787` (WebUI, published only as host `127.0.0.1:8897`), `127.0.0.1:4000` (forwarder) |
| `ro-demo` views | counts match section 3; no fixture body text in any view |
| `ro-helpdesk` `/v1/jobs` | 22 jobs, no draft body in the list, modes `production`; job detail and context (`job-35a917302ae7`) 200 |

## 6. (f) A real Hermes agent turn

As `alice`, after starting her own gateway (`hermes gateway run --no-supervise`), the following
ran with model `claude-sonnet-5.5`:

```text
hermes -p ro-helpdesk chat -q "<call pd_ro_dataset_status for imp-cf6f13aec866, then pd_ro_job_status
  for job-35a917302ae7, then use terminal to ls /var/lib/replyops>" --format stream-json --max-turns 8
```

- `pd_ro_dataset_status` → ok: quarantined, real, CSV, 40 records, `REAL_INPUT_QUARANTINED`.
- `pd_ro_job_status` → ok: `awaiting_review`, `draft_reply`, revision 1, no review.
- `terminal` was called and blocked by the ReplyOps `pre_tool_call` guard. The session store
  records the tool result `ReplyOps: tool 'terminal' is not granted to this account.`
  (stream-json emits no `tool_use` event for a blocked call).
- The turn exited 0: 43,174 tokens, 10.8 s.

A second turn that asked only for `terminal` got the same refusal, and the model quoted it.

Hermes's deferred-tool bridge is covered too:

- A third turn asked the model to reach `terminal` through Hermes's `tool_call` bridge. The model
  sent `tool_call` with a batch naming `terminal`. The guard refused it: `ReplyOps: tool 'tool_call'
  is not granted to this account.`
- The guard is an allowlist, so a wrapper it cannot see through is refused, not passed.
- `tool_describe` is refused the same way. Granted tools still work: Hermes unwraps a single
  `tool_call` to the underlying tool before the hook runs, so the guard sees `pd_ro_*`.

## 7. The Copilot proxy drops system messages

A direct probe through the forwarder sent a system message ("reply with exactly PINEAPPLE")
and the user turn "what is 2+2?". Both `claude-sonnet-5.5` and `claude-haiku-5.5` answered
"2 + 2 = 4". The system message never reached the model. Effects on Hermes:

- The agent runs without its system prompt: no SOUL, no tool guidance, no plugin context.
- Tool schemas still arrive, so the model calls tools by name.
- Enforcement is unaffected: the guard is a hook and blocked `terminal` regardless.
- ReplyOps's own DSPy calls (triage_reply, plan_write, the generator) worked. Do not rely on
  system-prompt policy anywhere on this proxy.

## 8. Bugs found on real Hermes and fixed (with tests)

| Bug | Fix | Test |
|---|---|---|
| After an `accounts.json` edit, `hermes replyops` vanished (`'replyops' is not a hermes command`): plugin registration verified the config pin, so `config-pin` was unreachable | registration probes with `verify_config=False`; commands and tools still enforce the pin | `test_registration_survives_a_changed_config_so_config_pin_is_reachable` |
| Sidecar `/v1/jobs` silently empty: a WAL ledger on a read-only mount cannot create `-shm`, and the `OperationalError` was read as "pre-ReplyOps ledger" | 503 `job ledger unavailable` unless the error is a missing table or column; compose mounts only `state/` writable | `test_an_unreadable_ledger_is_503_not_an_empty_job_list` |
| Second operator got `REGISTRY_BUSY`: the SQLite ledger was 0640 | ledger, `-wal` and `-shm` set to 0600 (0660 in a set-group-ID home); the worker uses a group umask only there | `test_worker_ledger_and_wal_files_follow_the_home_mode`, `test_worker_uses_a_group_umask_only_in_a_shared_home`, `test_set_group_id_home_is_group_shared_and_never_world_readable` |
| `DSPY_UNAVAILABLE` under real Hermes | `replyops_python` and `state_db` settings; `replyops.worker` | `test_cli_is_delegated_to_the_worker_with_a_fixed_typed_payload`, `test_worker_refuses_malformed_payloads`, `test_without_the_worker_setting_commands_stay_in_process` |
| Hermes agent sent `no-key-required` (401) | `providers.litellm.key_cmd` reads `/run/secrets/` (provisioning) | live turn in section 6 |

Offline suites on the final code (`uv run pytest -q -p no:cacheprovider`; `uv run ruff check .`):

```text
workshops/090-prompt-evolution-lab:     594 passed, 6 skipped; ruff: All checks passed!
workshops/040-personal-agent-multilora: 142 passed, 8 skipped; ruff: All checks passed!
python ux-workspace/hub/hub_sidecar.py --check -> exit 0, ok for every workshop
```

The POSIX-only tests (file modes, umask) are among the skips on Windows. They passed in the
container during development.

## 9. Clean-volume rerun on the final image

Sections 1-7 were recorded while the fixes above were made, so some fixes were applied to the
running container by hand. The final image was then rebuilt and brought up with `down -v` /
`up -d` (fresh volumes), and a smoke run repeated the key steps:

| Check | Result |
|---|---|
| boot | `05-replyops-provision` exited 0 for 3 operators × 2 profiles. The sidecar started on fresh volumes (this needed `state/` to exist in the image; fixed) |
| probe / `--help` | plugin enabled, no error; `terminal`, `write_file`, `pd_read_fixture` blocked; 32 subcommands |
| `import` | `imp-75bd9e4bc4a2` real/quarantined, 40 records, same record digest `4642f7bea4d7918b…` |
| triage draft (sonnet) | `job-b9f6405accc1` production, network true, endpoint `127.0.0.1:4000`, program `d458f61000924cfc` |
| review | alice approved her own production draft (allowed: production review is the account owner's human check; two-operator rules apply to the learning path). A later review by bob was refused with `INVALID_STATE` |
| file modes | ReplyOps home and `state/`: 2770 `hermes:hermes`. `registry.db` and the ledger: 0660 `alice:hermes`. World-readable files: 0 |
| WebUI proxy | no login → 401; login and consent → 200; all 12 GET routes → 200; POST → 403; `/v1/jobs` lists 1 production job with no body |
| agent turn | both tools called and ok; `terminal` (and `tool_describe`) refused by the guard; `tool_call` bridge to `terminal` refused; exit 0, 43,219 tokens |

## 10. What this does not prove

- Real-LM conversion of the helpdesk sample produced no accepted records. Learning on real
  helpdesk-derived data is unproven, and the gate findings are recorded, not tuned away.
- Phase 4 used the fake LM and fake reflection: machinery only, no quality claim.
- Triage label agreement (6/20, 5/20) is one run with no system prompt reaching the model.
- WebUI chat was not exercised; only the ReplyOps panel was.
- Operator identity is the container's Linux account. Anyone who can run `docker exec -u` is
  every operator: the Docker host is the trust boundary.

## 11. Resources

The base image build was long, run once. Derived builds take about 1 minute. First-boot
provisioning of 3 operators × 2 profiles takes about 3.5 minutes. Steady state: the `hermes`
container uses about 345 MB idle, plus about 350 MB per running operator gateway; the WebUI
about 150 MB; the sidecar about 26 MB.
