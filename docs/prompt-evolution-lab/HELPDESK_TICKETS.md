# Helpdesk tickets dataset

**Status:** implemented offline. The adapter, the helpdesk conversion domain, the LM
spec-to-text generator and its gates run in the test suite with an offline fake generator LM.
A run with a real generator LM needs the `litellm/<model>` factory in
`replyops/dspy_program.py`, which is being added on a separate branch. That run has not been
done yet, so no generated-quality or acceptance-rate claim is made here.

This page covers how ReplyOps uses the public Hugging Face support-ticket set as helpdesk input
for learning (converted into synthetic cases) and for production drafting (raw tickets, after a
program is released). Code lives in `workshops/prompt-evolution-lab`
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

The download is stored in `workshops/prompt-evolution-lab/artifacts/datasets/hf-support-tickets/`.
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
   human-reviewed, and are never used as learning material.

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

The split freezes the recipe: `split --domain helpdesk` records the helpdesk recipe digest.
Both conversions and the approval derive the domain from that digest. `--labels` and
`--generator-lm` are refused (`OPTION_NOT_APPLICABLE`) on an email split.

## Which account may convert

`REAL_CONVERSION_LOCKED`, the second-operator approvals and the sealed-test isolation rules are
unchanged. Only an account with `fictional_demo: true` may split or convert real input, and
setting that flag on an existing registry needs **two different pinned operators**
(`config-pin`: one proposes, the other confirms). The legitimate route is a dedicated account in
a dedicated runtime home:

1. Add the account to `config/accounts.json` with `"fictional_demo": false` and grant it to
   your operators in `config/operators.json`. Use three OS accounts if you also convert the
   sealed test.

   ```json
   "ro-helpdesk-owner": {"enabled": true, "hermes_profile": "ro-helpdesk",
     "fictional_demo": false, "owned_addresses": ["support@helpdesk.replyops.test"],
     "tools": ["pd_ro_dataset_status", "pd_ro_job_status"]}
   ```

2. Open a fresh home once so it pins that (locked) config. A re-pin cannot add an account to an
   existing registry, so use a new home.
3. Set `"fictional_demo": true`. Operator A runs `config-pin` (the result is pending), then
   operator B confirms with the same digest.

The authorization config is shared by every home. While the new account is in it, existing
homes report `CONFIG_CHANGED` and cannot re-pin it (see open questions).

## Commands, end to end

Start from the repository root:

```powershell
Set-Location workshops/prompt-evolution-lab
uv run python scripts/prepare_hf_tickets.py --sample 300 --seed 20261205

# Config steps 1-3 above (the first command pins the locked config in the new home)
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk list
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk config-pin --confirm-digest <config_digest>   # A, then B

uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk import artifacts/hf-helpdesk/tickets.csv --mapping artifacts/hf-helpdesk/mapping.json
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk split <dataset> --domain helpdesk
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk convert <dataset> --scope development --labels artifacts/hf-helpdesk/labels.json --generator-lm litellm/<model>   # operator A; "fake" for offline
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk gates <conversion>
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk approve-conversion <conversion> --confirm-digest <records_digest> --accept-incomplete   # operator B
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk convert <dataset> --scope sealed_test --labels artifacts/hf-helpdesk/labels.json --generator-lm litellm/<model>   # operator B
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk approve-conversion <sealed-conversion> --confirm-digest <records_digest> --accept-incomplete   # operator C
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk draft <converted-dataset> --thread <thread-id>
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk replay <converted-dataset>
```

`--accept-incomplete` is needed only when some families were rejected. Inside Hermes the same
commands run as `hermes -p ro-helpdesk replyops <command>`. Production drafting on the raw
tickets is
`draft <imported-dataset> --thread <thread-id> --lm <name>` on the real import.

## Smoke run (not part of the tests)

`scripts/smoke_helpdesk_generation.py` converts a 20-ticket sample in a temporary home. It
uses a throwaway config and simulated operator names, flips `fictional_demo` through the
two-operator re-pin, and prints metadata only. Start it from `workshops/prompt-evolution-lab`,
with the LiteLLM proxy running and the `litellm/<model>` factory registered:

```powershell
uv run python scripts/smoke_helpdesk_generation.py --generator-lm litellm/<model> [--approve] [--keep]
```

`--generator-lm fake` runs the same route offline. Until the factory branch is merged, any
other name is refused with `LM_NOT_CONFIGURED`.

## Limits and open questions

- The gates are heuristics, not proof of anonymity. Results on converted data are
  synthetic-only evidence.
- Each generated case is single-turn, so there are no prior turns or follow-ups.
- The generator LM is recorded per conversion but not frozen with the split. The development
  and sealed-test conversions could use different LMs.
- `fictional_demo` is the only conversion unlock today, and it was named for repository
  fixtures. Using it for this dataset is an owner decision made through the two-operator
  re-pin.
- Adding an account changes the shared config, which affects existing homes (see above).
