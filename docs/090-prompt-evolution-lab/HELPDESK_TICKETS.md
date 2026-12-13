# Helpdesk tickets dataset

**Status:** implemented offline. The adapter, the helpdesk conversion domain, the LM
spec-to-text generator and its gates run in the test suite with an offline fake generator LM.
A real generator LM uses the `litellm/<model>` factory in `replyops/dspy_program.py`
(frozen with the split, see [Gates](#gates)). No real-LM run has been done yet, so no
generated-quality or acceptance-rate claim is made here.

This page covers how ReplyOps uses the public Hugging Face support-ticket set as helpdesk input
for learning (converted into synthetic cases) and for production drafting (raw tickets, after a
program is released). Code lives in `workshops/090-prompt-evolution-lab`
(`scripts/prepare_hf_tickets.py`, `replyops/helpdesk.py`,
`scripts/smoke_helpdesk_generation.py`, `tests/test_helpdesk.py`).

## Provenance and license

| Item | Value |
|---|---|
| Source | <https://huggingface.co/buckets/s2pidape/customer-support-tickets-bucket> |
| File | `aa_dataset-tickets-multi-lang-5-2-50-version.csv` |
| SHA-256 | `f187c090e59581c2bbf3aa1377c8db4dd647464ecf2ae51bf8966e42e0ed6bc0` |
| Rows | 28,587 (English and German). Columns: subject, body, answer, type, queue, priority, language, version, tag_1..tag_8 |
| License | **CC-BY-NC-4.0: non-commercial use only**, with attribution |
| Origin | The dataset card says the tickets are generated and contain no PII. This is unconfirmed, so ReplyOps **imports the tickets as real input** (the default). |

The download is stored in `workshops/090-prompt-evolution-lab/artifacts/datasets/hf-support-tickets/`.
Everything the adapter writes goes to `artifacts/hf-helpdesk/`. Both folders are git-ignored.
Never commit or publish the dataset, the prepared files or anything converted from them. This
round uses English rows only.

## Two uses

1. **Synthetic generation for learning.** The prepared tickets go through the usual
   guardrails: import as real (quarantined), split, convert to synthetic, run the gates, then
   approval by a second operator. Only approved converted cases can feed replay, optimization
   or evaluation. The helpdesk domain differs from the email domain in one way: **a language
   model writes each case from the abstract spec alone** ("LM writes from spec"). No template
   is used.
2. **Production drafting on raw tickets**, after a program is released. The owner imports the
   prepared CSV (it stays real) and runs `draft <dataset> --thread <thread-id> --lm <name>` in
   production mode. This already works and needs no new code. Drafts stay unsent and
   human-reviewed, and are never used as learning material. The
   [baseline triage prompt](#baseline-triage-prompt---program-triage_reply) adds
   `--program triage_reply`, which also predicts the queue and priority.

## The adapter (`scripts/prepare_hf_tickets.py`)

The adapter filters to `language = en`, drops rows with an empty body or answer, and drops rows
whose queue, type or priority is not allowlisted. It then takes a seeded sample of N rows
(default 300, seed 20261205) and turns each ticket into a 2-message thread:

- the customer email (inbound);
- the agent's answer as the owner's reply, 1 to 4 hours later.

Other transformations:

- Message and thread IDs are deterministic (`<ticket-NNNNN-q|a@helpdesk.replyops.test>`).
- Addresses are fictional and use reserved `.test` domains. The owner is
  `support@helpdesk.replyops.test` (`--owner-address`).
- Literal `\n` escape sequences are unescaped.
- An empty subject (about 13% of rows) becomes `Support request`. That fallback has only two
  tokens, so it never merges families by subject.
- Tickets are **evenly spaced in sample order** (`--spacing-hours`, default 24). ReplyOps
  splits by time, so the train, validation and sealed-test split here is a split by sample
  position.

The adapter writes four files:

| File | Contents |
|---|---|
| `tickets.csv` + `mapping.json` | The import. The mapping follows the same contract as `fixtures/demo-mapping.json`. |
| `labels.json` (`replyops.helpdesk_labels/1`) | Queue, ticket type, priority and tags for each customer message ID, as **enums only**. Import mappings hold canonical message fields only and cannot carry metadata, so `convert --labels` passes this file to the converter. A tag is kept only if it occurs at least `--min-tag-count` (default 100) times in the filtered corpus and is in the frozen allowlist `replyops.helpdesk.TAGS`. |
| `provenance.json` | Source URL, file name, SHA-256 and whether it matches the pinned value, license, origin note, filters, seed, N, counts, tag allowlist, the transformations and the digests of the output files. |

## What is sent to the generator LM

The generator LM receives **only the enum spec, rendered as fixed prompt text, plus a per-case
nonce**:

- department (queue), ticket type, priority, up to four allowlisted topics (tags);
- tone, a length bucket, and whether the ticket leaves out a detail;
- the reply actions it must take and the claims it must not make.

No source subject, body, answer, name, number or identifier is ever part of the prompt.
`test_generator_prompt_contains_only_spec_and_nonce` proves this with a spy LM: every prompt
token is fixed prompt text, an enum phrase or the nonce.

The LM returns strict JSON (`subject`, `ticket`, `reply`) that uses the placeholders
`{customer_name}`, `{agent_name}` and `{ticket_ref}`. ReplyOps fills them with Faker names and
a `SYN-` reference, and builds the addresses on `.test` domains, the IDs and the dates
(a synthetic 2031 epoch) itself.

Calls are made with `cache=False` and temperature 0.8. The conversion report and each case
record:

- recipe `replyops.helpdesk_lm_spec` 1.0.0 and its digest;
- the generator LM id and network flag;
- LM calls (in total and per budget-ledger attempt), temperature and cache;
- each case's seed and nonce, and the labels digest.

## Spec, allowlist and rubric

- **Spec fields:** `domain`, `queue` (10 values), `ticket_type` (incident, request, problem,
  change), `priority` (low, medium, high), `tags` (at most 4, from the 53 tags with at least
  100 English occurrences), `tone` (formal, neutral, casual), `length` (short, medium, long),
  `missing_detail`, `language` (`en`) and `actions`. `validate_spec` rejects any other field
  or value, and tags outside the allowlist are dropped.
- **Expected actions:** derived from the enums.
  - Always: `acknowledge`, `provide_next_steps`, `keep_informed`.
  - Incidents and problems add `apologize`; requests and changes add `explain_process`.
  - High priority adds `escalate`.
  - A missing detail adds `ask_clarifying_question`.
- **Prohibited claims:** `FIX_TIME_PROMISED`, `REFUND_OR_CREDIT_OFFERED` (refunds or credits
  are not offered), `CREDENTIALS_REQUESTED` (no passwords, PINs or login details) and
  `ATTACHMENT_CLAIMED`.
- **Where the rubric applies:** the structure gate checks both lists on the reference reply.
  `replyops.metric.score_draft` scores drafts with them (rubric `replyops.helpdesk_rubric/1`),
  so drafting, replay and the optimizer handle helpdesk cases. Email cases score exactly as
  before.

## Gates

All six gates run on every attempt: structure, identifiers, protected_strings, copying,
distinctiveness and splits. Each family gets at most two attempts, and the run gets at most
`ceil(N/0.8)`.

- **Generator failures:** malformed LM output (`LM_OUTPUT_INVALID`) or a failed call
  (`LM_CALL_FAILED`) fails only that attempt and is counted under the structure gate.
- **Vocabulary:** the source index for helpdesk splits uses a helpdesk vocabulary: the email
  template words, the prompt and rubric text, the enum phrases, and a reviewed list of generic
  helpdesk words (`HELPDESK_WORDS`). These words are not treated as distinctive or protected.
  Any other source word of four or more characters still fails the case if it reappears, as
  does any source name or identifier.
- **Expected rejections:** a free-writing real LM will be rejected more often than the fake
  one. That is the gates working.

The split freezes the recipe **and the generator LM**: `split --domain helpdesk --generator-lm
<name>` (required; `fake` or `litellm/<model>`) records the name in the manifest
(`generator_lm`) and in the recipe digest. Both conversions and the approval derive the domain
and the LM from the manifest, so the development and sealed-test conversions always use the
same generator LM:

- `convert` without `--generator-lm` uses the frozen LM; the same name is accepted; any other
  name (or an injected LM object of another name) is refused with `GENERATOR_LM_MISMATCH`.
- A missing or malformed name at split time is `GENERATOR_LM_REQUIRED` /
  `GENERATOR_LM_INVALID`; the name is checked, not resolved, so splitting needs no key.
- `--labels` and `--generator-lm` are refused (`OPTION_NOT_APPLICABLE`) on an email split.
- **Older helpdesk splits** (made before the LM was frozen: no `generator_lm`, the 1.0.0
  recipe digest) are recognized but **refused** for both conversion and approval with
  `GENERATOR_LM_NOT_FROZEN`. A split is immutable, so the recovery is: `purge <dataset>
  --confirm-digest <file_digest>` the quarantined import, `import` it again (new dataset ID)
  and `split` it with `--generator-lm`. (The refusal is tested; the purge/re-import recovery
  uses the existing commands and is not separately exercised by the helpdesk tests.)

## Which account may convert

`REAL_CONVERSION_LOCKED`, the second-operator approvals and the sealed-test isolation rules are
unchanged. `config/accounts.json` now ships the account **`ro-helpdesk-owner`** (Hermes
profile `ro-helpdesk`, owned address `support@helpdesk.replyops.test`) with
**`"fictional_demo": false`**, so it cannot convert until two different pinned operators flip
the flag with `config-pin` (one proposes, another confirms the same digest).

**Side effect on existing homes.** The authorization config is shared by every runtime home,
and a re-pin can never add an account to an already pinned registry (the new account has no
pinned operators, and granting it to yourself is a self-grant). There is no way to add an
account without either touching existing homes or weakening that check, so the account is
added and existing homes are recovered as follows:

- **Demo homes** (`replyops demo`) carry their own config and are unaffected.
- **Tests** build their own config from the shipped file and are unaffected.
- **A normal home pinned before this change** refuses every command with `CONFIG_CHANGED`,
  and `config-pin` there is refused. To use it, temporarily put back the previous config
  (from `workshops/090-prompt-evolution-lab`: `git show 2855e1f:workshops/090-prompt-evolution-lab/config/accounts.json > config/accounts.json`,
  and remove the `ro-helpdesk-owner` lines from your git-ignored `config/operators.json`),
  work in it, then restore with `git checkout -- config/accounts.json`. Or start a new home.

## Single-person runbook on one Windows machine

The operator is the Windows user of the process token (`replyops/identity.py`:
`os.getlogin()`); there is no environment override and none should be added. One person
therefore needs **separate local Windows accounts** to act as separate operators:

| Step | Operator |
|---|---|
| propose the `fictional_demo` flip | A (your normal account) |
| confirm the flip | B |
| split, convert `development` | A |
| approve the development conversion | B |
| convert `sealed_test` | B (anyone but A) |
| approve the sealed-test conversion | C (neither A nor B) |

**Be clear about what this is:** the code enforces distinct OS identities, not distinct people.
One person holding three passwords gives procedural separation only, not genuine four-eyes
review (`identity.py` says the same). It is practical but laborious: every B/C step happens in a
separate `runas` window.

One-time setup (an elevated PowerShell for the first two commands):

```powershell
net user ro-op-b * /add          # prompts for a password; a standard (non-admin) user
net user ro-op-c * /add
# The lab venv's base Python is uv-managed under your profile; let the operators read it.
icacls "$env:APPDATA\uv\python" /grant "ro-op-b:(OI)(CI)RX" "ro-op-c:(OI)(CI)RX"
python -c "import os; print(os.getlogin())"   # your operator name for operators.json
```

The checkout must be readable and the runtime home writable by B and C (a drive whose root
grants Authenticated Users modify already allows this; check with `icacls .`). The same default ACL also means any
local account can read the private quarantine: the documented Windows limitation of
`paths.restrict_dir`.

`config/operators.json` (git-ignored) lists all three for the account:

```json
{"operators": {"<your-windows-user>": ["ro-demo-owner", "ro-helpdesk-owner"],
               "ro-op-b": ["ro-helpdesk-owner"], "ro-op-c": ["ro-helpdesk-owner"]}}
```

Open a window as another operator with `runas /user:ro-op-b pwsh` (or `powershell`), change to
the checkout and then `workshops/090-prompt-evolution-lab`. In every window run the CLI from the
lab venv directly, `.\.venv\Scripts\replyops.exe`, not `uv run` (B and C have no uv cache, and
`uv run` may try to sync). A window that converts with `litellm/<model>` needs the proxy key in
that session only, typed without echo: `$env:LITELLM_MASTER_KEY = Read-Host -MaskInput "key"`
(pwsh 7). The proxy is on loopback, so it is reachable from every local account.

## Commands, end to end

Start from the repository root. `RO` below stands for
`.\.venv\Scripts\replyops.exe --profile ro-helpdesk --home artifacts/replyops-helpdesk`;
the operator is the account of the window you type in.

```powershell
Set-Location workshops/090-prompt-evolution-lab
uv run python scripts/prepare_hf_tickets.py --sample 300 --seed 20261205      # A

RO list                                                    # A: first open pins the locked config
# edit config/accounts.json: "ro-helpdesk-owner" -> "fictional_demo": true
RO config-pin --confirm-digest <config_digest>             # A: pending (digest from CONFIG_CHANGED)
RO config-pin --confirm-digest <config_digest>             # B: pinned

RO import artifacts/hf-helpdesk/tickets.csv --mapping artifacts/hf-helpdesk/mapping.json   # A
RO split <dataset> --domain helpdesk --generator-lm litellm/<model>                          # A ("fake" offline)
RO convert <dataset> --scope development --labels artifacts/hf-helpdesk/labels.json          # A
RO gates <conversion>                                                                         # B reviews
RO approve-conversion <conversion> --confirm-digest <records_digest> --accept-incomplete     # B
RO convert <dataset> --scope sealed_test --labels artifacts/hf-helpdesk/labels.json          # B
RO approve-conversion <sealed-conversion> --confirm-digest <records_digest> --accept-incomplete   # C
RO draft <converted-dataset> --thread <thread-id>                                             # A
RO replay <converted-dataset>                                                                 # A or B
```

The `fictional_demo` edit leaves `config/accounts.json` modified in your working tree; do not
commit it. `--accept-incomplete` is needed only when some families were rejected. Inside Hermes
the same commands run as `hermes -p ro-helpdesk replyops <command>`. Production drafting on the
raw tickets (after a release) is `RO draft <imported-dataset> --thread <thread-id> --lm
litellm/<model>` on the real import.

## Baseline triage prompt (`--program triage_reply`)

**Status:** implemented offline (fake triage LM in the tests). No real-LM run has been done
yet, so no accuracy claim is made here.

A deliberately basic first reply prompt, as a baseline next to the default `plan_write`
program. Program `replyops.triage_reply` 2.0.0 (`replyops/triage_reply.py`) makes **one LM
call** whose single user message is the body of the prompt skill
`workshops/090-prompt-evolution-lab/prompts/replyops-triage-reply/SKILL.md` (version 3.0.0; its
YAML frontmatter is not sent; mapped through `prompts/programs.json`, see
[PROMPTS.md](PROMPTS.md)) filled with the two enum lists and the point-in-time thread: the
target message and the
earlier messages of its thread (sent time, direction, from, subject, body), nothing after the
cutoff. The instructions are in the user message because Copilot-backed LiteLLM models drop
the system message. No label, spec, reference or later message is ever part of the prompt.
Version 1 (`prompts/archive/triage_reply_v1.md`, no longer loaded) produced the first 20
helpdesk drafts; their writer records keep its file name and digest.

The model must answer with **strict JSON and nothing else**, the shared reply contract
(`replyops/reply_contract.py`, also used by `plan_write`):

```json
{"priority": "high", "tags": ["IT Support", "Technical Support"], "subject": "Re: ...", "body": "Hello, ..."}
```

- exactly the keys `priority`, `tags`, `subject` and `body`;
- `priority`: one of `low`, `medium`, `high`;
- `tags`: one or more different queue names from `replyops.helpdesk.QUEUES` ("Technical
  Support", "Product Support", "Customer Service", "IT Support", "Billing and Payments",
  "Returns and Exchanges", "Service Outages and Maintenance", "Sales and Pre-Sales",
  "Human Resources", "General Inquiry");
- `subject`: one non-empty line;
- `body`: a non-empty string (the reply).

Parsing is strict `json.loads` of the whole output. Code fences, prose before or after the
object, trailing text, a missing, extra or duplicate key, a wrong enum spelling, a duplicate
tag, a multi-line subject or an empty body are refused with `INVALID_PROGRAM_OUTPUT`, and no
draft is saved. A failed call is `LM_CALL_FAILED`. Nothing is repaired or retried.

Program `replyops.triage_reply` is version 2.0.0 since this contract (1.0.0 returned
`priority`, one `tag` and `body`; the first 20 helpdesk drafts use it).

The **program digest** covers the program ID and version, the output contract and the SHA-256
of the prompt file (line endings normalized), so editing the prompt changes the digest that
every draft and replay report records. Drafts record `program`, `program_version`,
`program_digest`, `prompt_digest`, `lm`, `network` and the predicted `priority` and `tags`
in
the writer record; `show`, `history`, `review` receipts and the sidecar job view show them, and
an operator revision keeps them. The triage evaluation counts a tag as correct when the
dataset queue is among the predicted `tags`. The plan_write program releases do not apply to this program
(its jobs record `program_release: null`). Sending stays disabled.

Commands (from `workshops/090-prompt-evolution-lab`, `RO` as in the runbook above):

```powershell
RO draft <dataset> --thread <thread-id> --program triage_reply                    # offline fake LM
RO draft <imported-dataset> --thread <thread-id> --program triage_reply --lm litellm/<model>
RO replay <converted-dataset> --program triage_reply                              # offline only
uv run python scripts/triage_tickets.py --profile ro-helpdesk --home artifacts/replyops-helpdesk `
    --dataset <imported-dataset> --labels artifacts/hf-helpdesk/labels.json --limit 20 `
    --program triage_reply --lm litellm/<model>
```

- **Replay** (`--program triage_reply`) runs the program with a fresh offline fake LM per case
  and, after the call, adds per case `priority_correct` and `tag_correct` against the helpdesk
  spec's gold priority and queue plus the frozen reply rubric (`replyops.metric.score_draft`)
  on the body. The report aggregates `priority_accuracy`, `tag_accuracy`, `labeled_cases`,
  `invalid_outputs` and `mean_rubric_score`; a contract violation is recorded per case and
  scored 0. `leakage_free` is checked as before.
- **The raw-ticket runner** (`scripts/triage_tickets.py`) drafts the first N threads of the
  **real import** of the prepared tickets in production mode, with the same guards as `draft`.
  Only after every model call does it compare each draft's labels with the adapter's
  `labels.json`. It writes `artifacts/hf-helpdesk/triage-report.json` and `.csv` (git-ignored,
  `--out` to change): message IDs, job IDs, enum labels, booleans and error codes only, no text.
  Re-running reuses each ticket's draft job (same program digest, LM and target).
- **GEPA** cannot target this program yet. It would need: a program artifact kind for a prompt
  file (instead of plan/write instructions) with its own compatibility check and release
  component, an optimizer metric that combines label accuracy with the rubric, and a reflection
  proposer that edits the prompt text while keeping the JSON contract fixed.

## Smoke run (not part of the tests)

`scripts/smoke_helpdesk_generation.py` converts a 20-ticket sample in a temporary home. It
uses a throwaway config and simulated operator names (in process, not OS accounts), freezes the
LM at split, flips `fictional_demo` through the two-operator re-pin, and prints metadata only.
From `workshops/090-prompt-evolution-lab`, with the LiteLLM proxy running and
`LITELLM_MASTER_KEY` set:

```powershell
uv run python scripts/smoke_helpdesk_generation.py --generator-lm litellm/<model> [--approve] [--keep]
```

`--generator-lm fake` runs the same route offline.

## Limits and open questions

- The gates are heuristics, not proof of anonymity. Results on converted data are
  synthetic-only evidence.
- Each generated case is single-turn, so there are no prior turns or follow-ups.
- `fictional_demo` is the only conversion unlock today, and it was named for repository
  fixtures. Using it for this dataset is an owner decision made through the two-operator
  re-pin.
- Separate Windows accounts held by one person are procedural separation, not four-eyes.
