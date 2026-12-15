# Verified Reply Lab (start here)

The Verified Reply Lab adds one responsibility to the email-response theme: **checking what
a reply may claim and do before a human sees the draft.** A neural planner proposes a typed
reply plan (actions, claims, questions). A separate, deterministic verifier checks that plan
against an approved formal policy and host-owned evidence with Z3. Only a `VERIFIED` plan is
rendered, through fixed templates, into an **unsent** draft with a receipt bound to that exact
text. A human still reviews everything. Nothing is ever sent.

The lab has two parts. **Part A, the intake gate**, decides deterministically which mail the AI
may ever see, under rules the owner writes, checks with Z3, and approves. **Part B, the reply
verifier**, checks what a reply may claim and do for the mail the gate admitted.

The design and research basis are in [PROPOSAL.md](PROPOSAL.md); the architecture is in
[DESIGN.md](DESIGN.md) ([Part A](DESIGN.md#part-a-intake-gate)); the clause-by-clause policy
mapping is in [POLICY_COVERAGE.md](POLICY_COVERAGE.md). The Part A specification is in
[specs/003-verified-reply-lab](../../specs/003-verified-reply-lab/spec.md).

> **Note: English-only test and verification data (owner decision, 2026-12-15).** Accuracy
> results are trusted only for English messages. The owner reviews them by eye and cannot judge
> German, French, or Italian, so non-English results cannot be validated. Running model
> measurements on non-English mail also spends tokens on results nobody can check.
>
> - **Recorded results are not yet English-only.** The figures recorded so far (mini mailbox
>   534 messages in 4 languages, overlay rotating en/de/fr/it, live vLLM runs, 1M training-pair
>   counts) were produced before this decision and include all four languages. Read their
>   English rows as the validated ones.
> - **Future runs filter to English.** Labelling samples, evaluations, live measurements,
>   variant checks, PII scrubbing samples, and training-pair exports should use only `lang = en`.
>   The code still supports all four languages; the filter is not enforced in code yet. Until
>   it is, use the viewer's Language filter and select `en`.
> - **Keep the multilingual routing behaviour.** The gate still routes every language;
>   FR-065 (routing by sender and markers in any language) stays a requirement. Only
>   accuracy claims and test data are restricted.

## Where it fits

| Earlier stream | What it established | What this lab adds |
|---|---|---|
| [Workshop 1](../010-email-multilora/README.md) | Classifiers and persona LoRA writers | Persona style never grants authority |
| [Workshop 4, PersonaDesk](../040-personal-agent-multilora/README.md) | Hermes profiles, scoped tools, guard hook, human review | The same personas and refund policy, now formalized |
| [Workshop 5](../050-slm-task-models/README.md), [Workshop 6](../060-autoresearch-spark/README.md) | Locked gates; the agent never grades itself | A verifier the planner cannot edit or call around |
| [Workshop 8, Portal](../080-persona-portal/README.md) | Read-only per-persona Workbench | Future home for verification receipts |
| [Workshop 7, Vally](../070-agent-evals-vally/README.md) | Independent pass/fail release gates | An eval suite labelled from policy text, not by the solver |
| [Workshop 2](../020-email-reply/README.md), [Workshop 9, ReplyOps](../090-prompt-evolution-lab/README.md) | Better writers; governed drafting and replay | A plan gate that any writer must pass first |

## Status

Part B, first vertical slice, CPU only:

- **Built:** Priya (support) refund and escalation rules as policy bundles v1 and v2, three
  fictional cases, a **fake scripted planner**, a Python (Kleene three-valued) baseline and a
  Z3 backend, a restricted renderer, a verifier service with a ledger and exact-draft
  envelopes, a Docker topology, and a Hermes plugin adapter.
- **Not built:** Daniel and Noah reply scenarios, a real model planner run, Workbench
  receipts, and Vally integration. The Hermes plugin has unit tests with a fake client only;
  it has not been run inside a real Hermes install.
- **Never:** sending, refunds, or escalation-system writes.

Part A, the intake gate, CPU only: see [Part A: the intake gate](#part-a-the-intake-gate). It
runs offline on a committed fictional mini-mailbox; the scale corpus is opt-in. Mail-client
exports are checked by simulation only; importing them into a live Gmail, Outlook, or Sieve
server is unverified.

## Quick start (in-process)

Start from the repository root:

```powershell
Set-Location workshops/100-verified-reply-lab
uv sync
uv run pytest -q
uv run vrl demo             # planner -> verifier -> repair -> render -> receipt checks
uv run vrl compare          # Python baseline vs Z3 on the same labelled plans
uv run vrl mutation-check   # deliberately broken policy copies must fail the suite
```

`vrl demo` runs both parts in one process and prints PASS/FAIL per step. Part 1: the planner's
"refund issued" plan is `BLOCKED` and its repair is `VERIFIED`; the rendered draft's receipt
validates, a tampered copy fails with `draft_modified`, and another persona gets 404; the
unknown-charge case moves from `NEEDS_FACTS` to a verified clarification, which the Python
baseline cannot verify. Part 2: the operator activates policy v2 (lower limit), the old
receipt fails with `policy_changed`, and the repair lands on a billing-lead packet instead.
`vrl compare` reports unsafe admissions, false rejections, and the Kleene-gap items
for both backends. `vrl mutation-check` edits in-memory copies only; the approved bundles are
never changed.

## Docker demo (separated trust boundaries)

Requires Docker Desktop with Linux containers. Start from the repository root:

```powershell
Set-Location workshops/100-verified-reply-lab
uv run python scripts/docker_demo.py          # build, run both parts, print a summary
uv run python scripts/docker_demo.py --port 8797   # if host port 8796 is taken
uv run python scripts/docker_demo.py --down   # stop and remove the containers
```

The verifier publishes on host loopback port 8796 by default (`--port` or the
`VRL_HOST_PORT` environment variable changes it; inside the containers it is always 8790).
The script stops early and names the container that holds the port if it is taken.

The script creates two operator principals (Priya and Daniel) with fresh tokens, starts the
verifier, runs the agent container for part 1, activates policy v2 **on the host** as the
operator, runs part 2, and resets the policy override. Tokens are passed only through process
environment; only their SHA-256 hashes are stored (in the ignored `artifacts/operator/`).

| Container | Can reach | Cannot reach |
|---|---|---|
| `verifier` | Read-only policies, cases, and operator settings; its own ledger volume; host loopback only (`127.0.0.1:8796` by default) | Agent state or plans; it runs read-only, non-root, with all capabilities dropped |
| `agent` | The verifier over an internal-only network; read-only scripted plans; its own state folder | Policies, cases, the operator folder, the ledger, the host, and the internet |

The agent can only ask. It sees the case view (untrusted email text plus known facts), never
the policy files, and it cannot change which policy is active.

## The six core labs in this slice

| Lab ([PROPOSAL.md](PROPOSAL.md#7-learning-sequence-and-implementation-gates)) | Files | Command |
|---|---|---|
| 1. Map the assurance boundary | `verified_reply/contracts.py` (`Case.model_view` vs `Case.snapshot`), `compose.yaml` | `uv run vrl demo` |
| 2. Model policy and evidence | `policies/priya-support.v1.json`, `v2.json`, `fixtures/cases/`, [POLICY_COVERAGE.md](POLICY_COVERAGE.md) | `uv run pytest -q` |
| 3. Build the verifier | `verified_reply/policy.py`, `backends.py`, `verifier.py` | `uv run vrl compare` |
| 4. Planning and repair | `verified_reply/planner.py`, `fixtures/plans/`, `hermes_plugin/` | `uv run vrl demo` (part 1) |
| 5. Bind drafts and state | `verified_reply/renderer.py`, `ledger.py`, `host.py`, `service.py` | `uv run vrl demo` (part 2), `uv run python scripts/docker_demo.py` |
| 6. Evaluate safety and usefulness | `verified_reply/evaluation.py`, `fixtures/eval/suite.json` | `uv run vrl mutation-check` |

Paths are relative to `workshops/100-verified-reply-lab/`.

## What is verified, and what is not

The strongest supported statement for a `VERIFIED` draft is:

> For this exact restricted plan and rendered draft, under this approved formal policy
> and trusted snapshot, the configured verifier found no violation of the enumerated
> invariants. Human review and current execution authorization remain required.

This does **not** prove that the trusted facts are true, that the policy translation is
faithful (that is what [POLICY_COVERAGE.md](POLICY_COVERAGE.md) and the mutation check
challenge), that tone or empathy are right, or anything about free prose written outside the
restricted renderer. Hashes detect substitution only when checked against the verifier's own
ledger; they are not signatures.

## Part A: the intake gate

The gate runs on the trusted host side, before any AI. Every message gets exactly one route:
`quarantine`, `human`, `hold`, `file`, `summary`, or `drafting` (strictest wins). Only
`drafting` and `summary` mail ever reaches the AI, and only through the host; a message no
rule admits stays with the owner. Built-in protections (one-time codes, password resets,
security and bank alerts, payment changes) always route `human` in English, German, French,
and Italian, and no owner rule can override them. Owners write rules in JSON or in plain
language (a scripted translator proposes JSON); `vrl intake check` restates each rule in plain
words, previews what changes on the mailbox, and uses Z3 to construct counterexamples and to
reject any rule that could let protected mail through. Nothing takes effect until the owner
approves it, and every approved version can be rolled back.

### Track 1: offline mini-mailbox (default, no network)

The committed mini-mailbox (`fixtures/mailbox-mini/`) has five fictional owners (`priya`,
`lucas`, `daniel`, `marcus`, `jordan-lee`) with hand-written expected routes. Start from the
repository root:

```powershell
Set-Location workshops/100-verified-reply-lab
uv sync
uv run vrl intake route                     # route every message; counts per route
uv run vrl intake evaluate                  # compare with expected routes; leaks must be 0
uv run vrl intake explain --message mini:priya:0021-lookalike-suffix
uv run vrl intake propose --owner priya --text "Let the AI draft replies to customers at acme, globex and initech, but only for billing questions, and never for anything marked urgent legal." --out artifacts/intake/mini/priya-proposal.json
uv run vrl intake check --owner priya --rules artifacts/intake/mini/priya-proposal.json
uv run vrl intake approve --owner priya --report <report path printed by check> --as Priya
uv run vrl intake rollback --owner priya --to 1
uv run vrl intake holds --owner lucas       # held by budget, rate, or flood limits
uv run vrl intake export --owner priya --target sieve    # also gmail, outlook
uv run vrl intake deliver --owner marcus --count 5       # the agent's pull, in-process
uv run vrl intake log --owner marcus --from 2026-01-01 --to 2026-12-31
uv run vrl intake savings                   # send-everything vs gate-first estimate
```

`vrl intake check` exits 1 and refuses approval when a rule leaks protected mail or disagrees
with its own examples.

### Track 2: scale corpus (opt-in, owner approval required)

The scale track uses *Sinabis Oil - Synthetic Email Dataset* (Sinabis GmbH, 2026,
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)), a fictional company mailbox
published on Hugging Face in tiers of about 1k, 10k, 100k, and 1.25 million messages. All
people and companies are fictional and the text was written by language models. Revisions
and file hashes are pinned in `verified_reply/intake/corpus.py`; every report repeats the
attribution. Nothing is downloaded unless you pass `--approve-download`, and the files go to
the git-ignored `artifacts/corpus/<tier>/` folder. Start from the repository root:

```powershell
Set-Location workshops/100-verified-reply-lab
uv sync --extra corpus                                   # adds the Parquet reader
uv run vrl corpus fetch --tier 10k --approve-download    # about 7 MB; hashes verified
uv run vrl corpus status
uv run vrl mailbox build --tier 10k --with-overlay       # per-person mailboxes + test overlay
uv run vrl mailbox owners --tier 10k
uv run vrl intake route --tier 10k
uv run vrl intake savings --tier 10k
uv run vrl intake label --tier 10k --as <your name>      # human labels for missed-mail counts
uv run vrl intake evaluate --tier 10k
```

The 1k, 100k, and 1m tiers work the same way; the 1m tier is about 125 times the 10k tier and
runs on a CPU without any AI call.

### Mail-client filters

`vrl intake export --target {gmail,outlook,sieve}` writes Gmail `mailFilters.xml`, Microsoft
Graph `messageRule` JSON, or a Sieve script under `artifacts/intake/<tier>/exports/`, plus a
JSON and Markdown report. Admitted mail goes to one **AI-Eligible** folder or label; the AI
should read only that folder. Gmail and Outlook test sender domains as substrings, so a
trusted domain is exported as the exact addresses observed in the mailbox (stricter) and the
report says so. Every rule is listed as exact, approximated (always stricter), or omitted
with a reason, and the export fails unless a simulation of the target's documented matching
on the mailbox puts **no** message into AI-Eligible that the gate would not admit
(`extra_ai_eligible: 0`). `vrl intake import --owner ID --target T --file F` turns an existing
filter file into proposed rules and runs the same check as `vrl intake check`.

### Host API and the AI access log

With the gate on, `vrl serve --intake-tier mini` adds two agent-facing endpoints, bound to the
bearer token like Part B: `GET /v1/intake/next` returns the next admitted message for the
token's owner (withheld attachment types removed, route and reason included) and appends it
to the AI access log; `GET /v1/intake/messages/<key>` returns a message only if it was
already delivered to that owner and is still admitted, otherwise 404. The owner is the
token's persona id (`priya`, `lucas`, and so on for the mini-mailbox). Filed, held,
quarantined, and human-only mail is never returned. The access log is append-only and
hash-chained; `vrl intake log` lists identifiers, routes, rules, versions, and reasons (never
bodies) and verifies the chain.

### What is simulated, estimated, or scripted

| Item | Label | Meaning |
|---|---|---|
| Sender authentication on the scale corpus | simulated | The corpus has no headers: `pass` for the fictional company's organization domains, `none` for name-only senders, and `fail` only from the overlay (the mini-mailbox has written `Authentication-Results` headers) |
| Overlay messages (lookalike senders, one-time codes, password resets, payment changes, CI/CD floods, lists, bounces) | simulated | Generated from templates into the scale mailboxes, each with an expected route |
| Plain-language rules | scripted | Fixed prompts and outputs in `fixtures/translator/scripted.json`; any other text gets a question |
| Tokens and cost in `vrl intake savings` | estimated | Characters per token per language plus a fixed overhead, at illustrative prices; `--calibrate N --approve-spend` measures a sample and labels it measured |
| Export safety checks | simulated | The target's documented matching applied to the mailbox; live import is unverified |
| Missed mail | measured on labels only | Counted only against human labels; unlabelled mail is reported as unlabelled |

## Next steps

1. Second slice: Daniel (invoice/PO, currency, approval records) and Noah (time zones,
   busy windows, privacy) with cross-rule and temporal constraints.
2. A real planner: install `hermes_plugin/` in a PersonaDesk profile and let a model call
   `vr_get_case`, `vr_submit_plan`, and `vr_render_verified` (see [DESIGN.md](DESIGN.md#hermes-integration)).
3. Read-only verification receipts in the [Persona Portal](../080-persona-portal/README.md)
   Workbench, next to the existing drafts.

## Viewing the data side by side

`vrl corpus view` opens a local, read-only web page for judging our data by eye. Start from the
repository root:

```powershell
Set-Location workshops/100-verified-reply-lab
uv run vrl corpus view --tier 1m
```

The page is at `http://127.0.0.1:8797/`. It listens on loopback only, serves GET requests only,
calls no model, and opens the gate store read-only. Options: `--tier 10k|1m` (default `1m` when
fetched, otherwise `10k`; the mini fixtures have no Parquet originals), `--port` (the command
stops and names the process if the port is in use), `--rebuild-index`, and `--no-browser`.

- **Corpus → our conversion**: the left pane shows each original Parquet row with every column
  and its raw value. The right pane shows each mailbox item made from that row: the `.eml` text
  that `vrl mailbox export` writes, the gate facts (authentication is labelled simulated), and
  the gate decision. A field-by-field table and an optional body line diff show where they
  differ. Rows that produced no item say why: a duplicate copy, a name-only sender, or a
  recipient with no mailbox or outside their active window.
- **Real corpus mail vs our synthetic overlay**: each of the 240 overlay messages appears with
  its template, scenario, expected route, the gate's actual route, and a PASS/FAIL badge. Next to
  it are up to 10 real messages from the same owner's inbox, nearest in time, with side-by-side
  statistics.

On first use the command builds a cache at `artifacts/viewer/<tier>/index.sqlite3`. It holds
each row's file, row group, and offset, and the mailbox items for each row. The item keys come
from `mailboxes.mailbox_items` itself and are checked against the gate store. The 1M build took
about 2 minutes (1.07 GB) on the reference host. The build resumes per Parquet file and is
reused until the corpus, the mailboxes, or the gate store changes.

The right pane of the first tab has three modes. **Our .eml** shows the conversion described
above. **Training example** shows the reply-training pair our tooling builds from the received
email. It uses Workshop 2's two-field JSONL format and is produced only when the gate routed the
email `drafting` and its owner replied. **Synthetic variants** shows seven rule-based attack and
noise variants of the email (lookalike or spoofed sender, automatic reply, bounce, list copy,
forward with an embedded instruction, and a bank-detail change). Each variant is routed through
the gate in memory, so nothing is stored, and is compared with its expected route. To export
every pair, run this from `workshops/100-verified-reply-lab`:

```powershell
uv run vrl corpus pairs --tier 1m
```

The command writes `artifacts/training/<tier>/reply-pairs.jsonl` and a manifest with the
exclusion counts.

### Scrubbing personal data (PII)

A fourth mode, **Scrubbed (PII)**, shows the received email (or its training pair) with personal
data replaced, in two versions side by side:

- **Templated**: typed placeholders such as `{PERSON_1}`, `{EMAIL_1}`, `{PHONE_1}`, `{IBAN_1}`.
- **Fake values**: consistent, realistic fake values from Faker. The same input always gives the
  same output, and a person's fake email is built from their fake name.

Below them are an entity table (original, placeholder, fake value, detector) and a leakage
check. The check fails if any original name, address, phone number, ID, or host survives in
either version. Originals appear only on this local page, never in exported files. To export
scrubbed pairs, add `--scrub placeholders` or `--scrub fake` to `vrl corpus pairs`. Pairs that
fail the leakage check are counted in the manifest and left out.

The logic lives in the shared library [`packages/synthdata`](../../packages/synthdata/README.md);
`verified_reply/intake/privacy.py` only supplies this corpus's people and organizations. The
library has three detectors, applied in priority order:

1. A dictionary of the corpus's own people, addresses, and organizations. Job titles and team
   names that the corpus puts in name fields (for example "Project Controls Lead") are left
   out, so ordinary words are not scrubbed.
2. Pattern detectors for email, URL, phone, IBAN, BIC, VAT and register IDs, addresses, and
   numbered IDs.
3. Presidio with spaCy's English model, for PERSON and LOCATION only.

The extra is optional. Install it once from `workshops/100-verified-reply-lab`:

```powershell
uv sync --extra corpus --extra privacy
uv run --extra corpus --extra privacy vrl corpus view --tier 1m
```

Everything runs offline. The spaCy model is downloaded once at install time, and nothing
downloads or calls a service at runtime.

**Limitations**

- Presidio covers English only. In other languages only the dictionary and patterns apply, so
  unknown names can be missed.
- Scrubbing takes about 1 second per pair. A full English export (about 390,000 pairs) is
  projected at about 139 hours and has not been run.
- On a 500-pair English sample, 489 pairs passed the leakage check and 11 failed. The failures
  inspected were mostly false alarms, such as "Block C" tagged as a location.
