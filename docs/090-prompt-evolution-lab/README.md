# ReplyOps: Bring Your Own Email, Build Better Drafts

**Status:** Phases 0 and 1 implemented offline; Phase 2 drafting/revision runs offline with a
deterministic fake LM by default, and production drafting can opt into a model on a LiteLLM
proxy (`--lm litellm/<model>`; no sending; its live smoke run is still open); Phase 3 conversion of real input into approved synthetic data, its gates, and
point-in-time replay run offline (template + Faker generator, local Presidio, fake LM);
Phase 4 (bounded `dspy.GEPA` job, independent sealed-test evaluator, DSPy program releases
and rollback) runs offline with a fake LM and a fake reflection proposer: it proves the
machinery and its gates only, and no quality improvement is or can be claimed. Phase 5's
ReplyOps panels in Hermes WebUI are implemented as one client of the **ReplyOps API**
([API.md](API.md)): one operation catalog served by `hermes replyops serve` / `replyops serve`
for the WebUI, the CLI (`replyops api <operation>`) and other local systems, read-only unless
the server enables drafting runs (`--scope draft` with a model allowlist)
([WORKBENCH.md](WORKBENCH.md)); Phase 5 scheduling and drills remain
design. See [What runs today](#what-runs-today-phases-1-4) and the
[Phase 0/1 evidence](evidence/phase-0.md).
**Theme:** personal email drafting, replay, and governed continuous improvement with DSPy/GEPA.
This lab is Workshop 9 in the learning path (formerly the provisional label "Theme G"); the official
theme wording has not been supplied yet.

ReplyOps is an account-agnostic framework: users provide their own authorized email exports
as CSV, JSON, JSONL, or later an account connector. It creates personalized unsent replies,
captures explicit user corrections, replays historical threads, and proposes versioned
improvements. It has **two modes** (owner decision 2026-12-05):

- **Production drafting** may use the account's real imported mail directly, with any
  configured model (local or hosted; this repository wires the offline fake LM and models on
  a LiteLLM proxy, see "Production drafting with a LiteLLM model"), and
  needs no extra consent step. Drafts stay unsent and human-reviewed; purging the import
  blanks them.
- **Learning** (training, optimization, evaluation, replay datasets, feedback) always goes
  through the guardrails: **input defaults to real and must be converted into approved
  synthetic data before any learning use.** Only an authorized explicit "already synthetic"
  declaration skips regeneration; validation and approval still apply. Nothing drafted from
  real mail, nor its revisions or corrections, is learning material.

**Hermes/PersonaDesk is the harness from the first phase.** It is not limited to fictional
personas, one mail provider, or enterprise scale. Sending stays disabled.

## The product loop

1. **Bind identity:** use an explicitly provisioned Hermes/PersonaDesk profile and authorized
   operator. Arbitrary owned accounts are supported in the design, not just fictional personas.
2. **Import and declare:** select a CSV/JSON/JSONL file, mapping and consent. Omitted
   classification means real; filenames and embedded flags cannot change it.
3. **Convert or validate:** real/default input undergoes local abstraction and synthetic
   generation. Explicitly synthetic input skips regeneration only. Both require privacy,
   quality, license, split-provenance and approval checks.
4. **Draft and revise:** draft from a real import (production mode) or an approved
   synthetic dataset, inspect evidence, edit or reject, and retain every version. Corrections
   are real by default and reach learning only through conversion.
5. **Replay and improve:** replay approved synthetic threads without future leakage, run
   bounded GEPA, evaluate on sealed synthetic cases, and require operator release approval.
6. **Operate and roll back:** preserve PersonaDesk's scoped jobs/reviews and release controls.
   No raw mail reaches a learning-path model (synthesis verification, replay, optimization,
   reflection, evaluation), even a local one; the production drafting model may read the
   account's real mail. No automatic sending.

Scope of the core design: production drafting of real imported mail and every learning path
over approved synthetic data. Projecting drafts into a real mailbox (a connector), shadow/
canary runs on live traffic, and any sending require a separate future design and are out of
scope for phases 0-5.

Continuous improvement means repeated reviewed cycles, not continuous unapproved self-modification.
Automatic generation can produce drafts; **actual automatic sending is a separate later,
opt-in capability and is disabled in the core design**.

## Framework surfaces

- **Core:** source adapters, canonical message store, context/profile snapshots, two-stage
  DSPy drafting, review/feedback ledger, synthetic-data builder and approval registry,
  replay runner, GEPA jobs, and release registry.
- **First delivery:** Hermes-native PersonaDesk plugin/operator workflow, backed by directly
  testable library/worker services. Hermes integration is not postponed to a later adapter.
- **Planned Workbench:** extend existing Hermes WebUI/PersonaDesk Portal read views for
  Import/Consent, Draft Studio, Synthetic Data Studio, Replay Lab, and Learning Center.
  Editing/approval stays operator-only until a separately reviewed write interface exists.
- **Extension points:** mailbox readers, draft sinks, retrieval, models, evaluators,
  bounded DSPy/GEPA workers, and separately authorized future delivery.
- **Enterprise tier:** delegated identity, tenant isolation, governed datasets, independent
  evaluation, signed releases, shadow/canary (future real-mail design; not in phases 0-5),
  and operational rollback.

The [eleven-section proposal](PROPOSAL.md) defines contracts, consent, temporal leakage
defenses, data tiers, metrics, costs, operating controls, and implementation gates.
The [planning-agent input](../../workshops/090-prompt-evolution-lab/prompts/planning-agent.md)
keeps future plans aligned with the framework rather than a triage-only demonstration.

## Hermes-first delivery phases

The [integration design](HERMES_INTEGRATION.md) maps actual existing plugin code to reuse
and gaps. It preserves profile-bound identity, hook/handler checks, one job/review ledger,
consent filtering, creator/approver separation, immutable releases and rollback.

| Phase | Deliverable | Blocking gate |
|---|---|---|
| 0 | Existing PersonaDesk baseline and pinned real Hermes registration | Existing workflows remain intact; fake tests alone do not prove integration |
| 1 | Hermes-native file import, explicit classification, versioned source-reference migration (fixture vs imported snapshot), and fake draft for declared synthetic/original fictional fixtures only | Real/default imports are classified and quarantined (blocked from drafting) until SYNTHETIC_DATA §5 identifier/secret, copying and review gates pass in Phase 3; synthetic declarations do not bypass checks; legacy PersonaDesk fixture jobs unchanged |
| 2 | DSPy drafting/revision worker over approved synthetic context | Hash-bound reviews, no lost edits, real corrections reconverted, scoped receipts |
| 3 | Richer Faker/Presidio generation, SYNTHETIC_DATA §5 gates that release quarantined real/default imports, and point-in-time synthetic replay | No leaks, source-family contamination or forged approvals |
| 4 | Bounded GEPA, independent evaluation and explicit DSPy release components (implemented offline: fake LM and fake reflection) | Passing evidence, separate approver, budget/consent checks and compatible rollback |
| 5 | Existing Portal read views and scoped scheduling over approved synthetic data; mailbox draft projection is future real-mail design, not in phases 0-5 | No UI/cron permission escalation; operational and revocation tests |

Phases 0 and 1 are implemented, Phase 2 runs with a fake LM by default (production drafting
may opt into a LiteLLM-proxy model), Phase 3 conversion, gates and replay run offline,
Phase 4 optimization, evaluation and releases run offline with fakes (see
[What runs today](#what-runs-today-phases-1-4)), and Phase 5 read-only WebUI panels are
implemented ([WORKBENCH.md](WORKBENCH.md)); its scheduling remains a plan. The only real model
call is opt-in production drafting; `dspy.GEPA` runs only against the fake LM.

## Synthetic-data tools and licensing

The [synthetic-data specification](SYNTHETIC_DATA.md) defines a mandatory, non-bypassable
input-conversion stage using **Faker** (fictional entities), **Presidio** (local detection/
redaction support), and original scenario templates. An optional local DSPy generator is
allowed only after model/resource review. Hermes Agent, Faker, Presidio, DSPy, and GEPA upstream licenses
were checked as MIT (branch-tip LICENSE files); pinned dependencies and model assets still need their own audit.
The default template generator requires no downloaded model or hosted API.

Original ReplyOps materials use the scoped [MIT license](../../workshops/090-prompt-evolution-lab/LICENSE).
The default dependency/resource policy permits MIT/BSD/Apache-style permissive licenses,
with notices preserved; unknown, copyleft, research-only, and restricted-use assets are blocked.
This does not relicense private emails, third-party data, the whole repository, or model weights.

Replacing names alone is insufficient. For learning, real email stays in a private local
boundary, generation reconstructs fictional facts and replies, and optimizer identities cannot
read the raw store (production drafting reads it, and its output never becomes learning data). Source-derived synthetic data remains private by default: it is not
automatically anonymous, safe to publish, or newly licensed. Sealed source emails also
undergo isolated conversion before evaluation. Results are synthetic-only, not evidence
that a model processed real mail safely. No raw-data evaluation exception is provided.

## Workshop agenda

**Audience:** advanced ML/application engineers, platform/SRE engineers, and evaluation
practitioners. Prerequisites: typed Python services, data contracts, IAM, testing, model APIs,
and basic statistical evaluation. Six three-hour labs plus a two-week integration capstone.

| Lab | Engineering exercise | Required artifact and exit |
|---|---|---|
| 1. Hermes-native ingress | Establish existing PersonaDesk baseline; register scoped file jobs, explicit input declaration, conversion and fake drafting | Actual plugin-path evidence; default-real and synthetic-declaration gates; legacy profiles unchanged |
| 2. Drafting and corrections | Use typed DSPy workers on approved synthetic snapshots; revise drafts and handle new input | Existing ledger extended safely; stale approvals/lost edits prevented; new real text reconverted |
| 3. Synthetic history and replay | Expand Faker/Presidio generation; isolate source families, profiles and future answers | Approved manifest; hidden-answer rejection; no raw-store access from downstream tools |
| 4. Personalization and GEPA | Transform corrections into approved fictional cases; optimize writer instructions within budget | Synthetic-only eligibility evidence, candidate diffs, regression replay and synthesis/optimization cost ledger |
| 5. Evaluate improvement honestly | Calibrate a judge, blind paired draft review, measure material edits and critical failures | Independent report with denominators, uncertainty, and retain/reject decision |
| 6. Operate the framework | Revoke consent, crash/restart jobs, reconcile simulated draft projection (mailsim only), roll back a release | Recovery/deletion/isolation evidence and an operating runbook |

Each lab reserves 30 minutes for design review, 110 for implementation/experiments, and
40 for evidence review. Long optimizations run between sessions. The capstone demonstrates:
Hermes profile -> import/declaration -> conversion or validated synthetic input -> approval ->
draft/revision -> validated feedback -> replay/optimization -> independent synthetic
evaluation -> operator release or rejection -> rollback.
No step may send real mail.

Prepare original fictional exports before public delivery; do not require participants to
upload real inboxes. A personal pilot targets 120/40 development source families transformed
into synthetic train/validation cases and 40 synthetic test cases prepared from isolated
sealed source groups. It can start with less and report limited evidence. Enterprise qualification uses separately approved data
and stronger sample-size, authority, and operational gates. Neither dataset is supplied today.
Human labeling, account approval, and provider setup happen before the relevant live labs.

## Assessment

Portable source/contracts: 20%; replay/privacy correctness: 25%; evaluation/learning validity:
25%; operations/cost/release controls: 20%; reproducibility: 10%.
Unauthorized data use/sending, test leakage, lost edits, or fabricated evidence are non-passes.
A justified decision not to promote the candidate can earn full credit.

## Start here

To try the implemented phases on your own machine first, run the scripted demo:
[WALKTHROUGH.md](WALKTHROUGH.md) (`uv run replyops demo --keep` from
`workshops/090-prompt-evolution-lab`). It walks one person through import, a production draft of
the real import (and its refusal by the learning paths), conversion, gates, drafting, review
and replay, using a simulated second operator, the fictional fixtures and the fake LM. The demo
has no Phase 4 segment; run the Phase 4 commands below in a normal home.

1. Read the [proposal](PROPOSAL.md), especially import contracts, consent, replay, and data tiers.
2. Fill the [planning prompt](../../workshops/090-prompt-evolution-lab/prompts/planning-agent.md)
   with actual source schema, account scope, provider approvals, constraints, and budget.
3. Review the [Hermes-first phase gates](HERMES_INTEGRATION.md) before implementation:
   phases 0 baseline/registration, 1 Hermes-native ingress, 2 DSPy drafting/revision,
   3 synthesis and replay, 4 bounded GEPA and release, 5 Portal views and scheduling.
4. Confirm licenses, endpoint capabilities, privacy approval and complete orchestration/
   synthesis/evaluation/optimization budgets before separately authorizing implementation or live runs.

This workshop builds on the reviewed-draft and learning patterns in
[PersonaDesk](../040-personal-agent-multilora/README.md) and requires its Hermes integration
in the delivered workflow. It does not require the fictional personas or a mail server.
No existing PersonaDesk permissions are changed: ReplyOps registers only when a profile's
plugin settings opt in.

## What runs today (Phases 1-4)

Code lives in `workshops/090-prompt-evolution-lab` (package `replyops`, standard library only
except the lazily imported Phase 2 DSPy worker and Phase 3 Faker/Presidio, with its own
`pyproject.toml` and `uv.lock`). PersonaDesk gains only an opt-in hook: the plugin
setting `replyops: true` registers two read-only tools (`pd_ro_dataset_status`,
`pd_ro_job_status`, metadata-only receipts) in a separate `replyops` toolset, a guard that
restricts ReplyOps-bound profiles to those tools, and the operator-only `hermes replyops`
commands. Without the setting nothing changes. The PersonaDesk job store gained a versioned
migration so a job references either a legacy fixture or an approved ReplyOps snapshot. Phase 2
adds store methods for ReplyOps snapshot jobs only (atomic revisions and hash-bound reviews);
legacy fixture jobs keep their single-draft lifecycle.

- **Import** CSV, JSON (explicit `record_path`) or JSONL through an explicit field mapping
  into canonical records (stable IDs, thread linkage, UTC timestamps, content digests).
  Malformed input rejects the whole file with record/field/reason codes, never values.
- **Classify**: an omitted declaration means `real`; the data is held in a private,
  git-ignored quarantine and blocked from drafting. Only the authorized importing operator
  can declare `synthetic`, confirming the file's SHA-256 and supplying a provenance/license
  manifest. File names, mapping keys and record fields never change the class.
- **Validate and approve**: a declared-synthetic import must use reserved fictional domains
  and pass identifier/secret pattern checks (regex heuristics) plus, since Phase 3, a copying
  check against the account's quarantined real imports, so lightly edited real mail cannot be
  declared synthetic. A different authorized operator approves the exact records digest,
  which creates an immutable snapshot outside the private store.
- **Fake draft** (Phase 1 baseline, kept as the fallback): a deterministic offline drafter
  writes an unsent draft for one thread into the PersonaDesk job/draft/review ledger, from an
  approved synthetic snapshot or (production mode, below) a real import. Unapproved,
  withdrawn, sealed-test or modified data is refused with an explicit code. Nothing is sent.
- **Production mode (two modes, owner decision 2026-12-05)**: `draft` and `fake-draft` accept
  a real import of the account (default or explicitly real, held in the private store) and
  draft from its private records with the same point-in-time context, citation checks,
  revisions and hash-bound reviews. The job has `source_type: replyops_real_import` and its
  receipts and writer record say `input_class: real`, `mode: production` (synthetic jobs say
  `synthetic`/`synthetic`). Still refused: a declared-synthetic import awaiting its second
  operator and an unapproved conversion (`SYNTHETIC_DATA_NOT_READY`: learning-path artifacts;
  draft the real import itself instead), a withdrawn import (`SOURCE_WITHDRAWN`), a purged
  one (`UNKNOWN_HANDLE`), and sealed-test snapshots (`SEALED_TEST_RESTRICTED`). The account
  operator may approve a production draft alone (the two-operator rule applies to
  learning-material approvals: synthetic declarations, conversions, synthetic corrections,
  releases). A correction of a production draft is always real (`--declare synthetic` is
  refused with `REAL_DRAFT_CORRECTION`); even a generic correction converted from it stays
  out of `synthetic_feedback`, which takes only corrections of drafts of learning-eligible
  synthetic snapshots. Purging the real import blanks its production drafts
  (`SOURCE_REVOKED`). The drafting LM is a pluggable setting (`--lm`, registry
  `dspy_program.LM_FACTORIES` plus `litellm/<model>`); the offline fake LM is the default, and
  each draft records the LM ID and `network` honestly. The PersonaDesk job store gained migration 2 for the new
  source type; legacy fixture jobs are unchanged.

Phase 2 adds, still offline:

- **DSPy draft** (`draft`): two typed signatures, `PlanReply` -> `WriteReply` (DSPy 3.5.0,
  pinned in the separate `dspy` dependency group and imported lazily, so the package still
  loads in a Hermes environment without DSPy). The only LM is a deterministic in-process
  **fake LM** (`lm: "fake"`): it answers from the prompt it receives, makes no network call and
  loads no model, and its text is a placeholder. The output says nothing about draft quality.
  The context is the target incoming message plus earlier messages of the same thread in an
  approved synthetic snapshot; later messages (and same-timestamp siblings) are excluded, and
  so is every causal descendant of the target or of an excluded message (its `In-Reply-To`/
  `References` chain reaches one), whatever its timestamp. Validation flags a reply dated
  before its parent (`CAUSAL_ORDER`). Structured outputs (lists, the disposition) are plain
  text fields parsed by the wrapper with strict `json.loads` and exact values, because DSPy's
  adapter would repair or coerce typed fields; the wrapper rejects malformed output, a
  `do_not_reply` plan, and any citation outside the context, without retrying or repairing
  (the job is `failed`, no draft is saved). Each draft records the program ID and version,
  LM ID, input snapshot digest, context digest, cutoff, cited message IDs and `network`
  (`false` only for the in-process fake LM, otherwise the LM's declared value or
  `"unknown"`). A `draft` job left `running` by a crash is recovered on the next `draft`
  call: at once if this process started it, otherwise only after 15 minutes without progress
  (a saved draft moves it to review; otherwise it is failed and retried). PersonaDesk
  `reconcile` refuses ReplyOps jobs.
- **Revise, review, history** (both modes): every revision is retained. `revise` must name the latest
  revision's hash (optimistic concurrency); a stale or unknown hash is rejected, never merged.
  `review` approves or rejects exactly the presented hash; a later revision re-opens the job,
  so an earlier approval no longer applies (`approval_valid` in receipts). An approval also
  records a ReplyOps digest of the whole draft record (subject, plan, reason codes, input
  class, uncertainties, evidence, blocked actions), and `approval_valid` is true only while
  that digest still matches; PersonaDesk's `artifact_hash` and legacy fixture jobs are
  unchanged. Operator edits are
  treated as real text and are never learning material. `history` lists revisions, reviews
  and corrections as metadata only.
- **Corrections** (`correct`): correction text is real by default and is stored only in the
  private quarantine and never used as feedback itself (Phase 3 can derive a generic synthetic
  correction from it; see below). Only an explicit
  `synthetic` declaration by the authorized submitting operator, confirming the text's
  SHA-256 and passing the provenance/license and identifier/secret checks, is held as
  `pending_approval`; it enters the synthetic feedback ledger only after a *different*
  authorized operator runs `approve-correction <cor-id> --confirm-digest <text_digest>`
  (the same four-eyes rule as imports). A failed declaration is quarantined as real.
- **Purge** (`purge`): deletes a quarantined real import (registry rows and private records)
  or a quarantined correction after the operator confirms its digest. The audit entry keeps
  only the actor, handle and outcome.
- **Withdraw** (`withdraw <handle> --confirm-digest <file_digest|text_digest>`): any
  authorized operator of the account can take back a pending or approved synthetic import or
  correction. It is re-classified real and quarantined (`WITHDRAWN`), its snapshot, private
  records or feedback file are deleted, jobs drafted from it lose `approval_valid`
  (`SNAPSHOT_MISSING`), and its digests join the real-history index. The audit keeps no
  content.
- Model-callable tools are unchanged: `pd_ro_job_status` additionally reports the revision
  number, the review decision's hash binding and `approval_valid`, still metadata only.

Phase 3 adds, still offline (no LM in conversion; the fake LM in replay):

- **Real-input conversion lock**: until per-operator credentials exist, `split`, `convert`,
  `approve-conversion` and `convert-correction` refuse with `REAL_CONVERSION_LOCKED` unless the
  account is marked `"fictional_demo": true` in `config/accounts.json`, meaning its "real"
  inputs are original fictional repository fixtures (the `ro-demo-owner` account is). The flag
  is part of the pinned authorization config, so changing it needs `config-pin`; conversion
  reports, dataset receipts and snapshot manifests record `fictional_demo`. A registry pinned
  before this flag existed reports `CONFIG_CHANGED` once and needs one re-pin.
- **Split before generation** (`split <dataset>`): a quarantined real import's threads are
  grouped into source families (threads sharing a normalized 12-token span, near-identical
  bodies or a 3+ word subject are merged; very common spans count as boilerplate only while
  they are a small part of each message) and assigned by first-message time to train,
  validation and sealed test (default 60/20/20). A thread already split in another import of
  the account keeps that split (or is quarantined on conflict). A family still active when a
  later partition starts is `quarantined` and never converted. Families get opaque `fam-<hmac>` handles; the key and
  the family-to-thread lineage stay in the private store. The manifest (handles, splits,
  counts) is immutable, its digest is stored, and it freezes the generator recipe digest.
- **Convert** (`convert <dataset> --scope development|sealed_test`): reads only the scope's
  source families (development = train + validation; `sealed_test` = test families only, in a
  separate run that the development converter, of this or any import sharing a thread, may
  not perform). Each family is abstracted into
  a scenario spec made of allowlisted enum values only (intent, actions, tone, turns, length,
  missing-detail, follow-up, language); unsupported language or an unresolved intent excludes
  the family. A template + Faker generator (no LM) builds a fictional world (seeded Faker
  names, `person-NNN@w<tag>.example.test`, `SYN-` references, dates in a synthetic future
  epoch, fictional facts) and renders a thread, a hidden reference reply, an optional later
  follow-up and a rubric. Every attempt runs every gate, none can be skipped:
  structure/semantics (chronology, linkage, recipient scope, rubric obligations, prohibited
  claims); identifiers (reserved domains, the Phase 1 detectors, and local Presidio
  2.2.366 with spaCy `en_core_web_sm`: card, SSN, IBAN, IP, phone, crypto); protected source
  strings (addresses and their name parts, phones, IDs, URLs, sign-off names, proper nouns,
  Presidio names/places/organizations); copying (any shared normalized 12-token span, 5-token
  shingle Jaccard >= 0.30, exact duplicates); distinctiveness (any non-common, non-template
  source token); splits (inherited split in scope, no shared fictional world). Output starts as
  a `pending_approval` candidate (`class_source: converted`), never approved automatically.
- **Budget ledger**: at most two attempts per scenario and `ceil(N/0.8)` attempts in total for
  N in-scope families (`--attempt-cap` may lower it); every attempt is recorded with its
  outcome and `lm_calls: 0` (rejected attempts carry no per-attempt codes; codes are counted
  per gate). Families that fail or run out of budget make the dataset
  incomplete. A run left `running` by a crash is never approvable and is marked `ABANDONED`.
- **Gate report** (`conversion-status <conv>`, alias `gates`): counts and reason codes per gate,
  per-family outcomes by handle, the enum scenario specs for review, the budget ledger and the
  detector versions; never source or generated text. For a sealed-test conversion, operators
  who ran or approved a development conversion of a related import get counts only.
- **Approve** (`approve-conversion <conv> --confirm-digest <records_digest>`): a different
  authorized operator; every file digest, the split manifest, the frozen recipe and all gates
  are checked again against the source, then an immutable snapshot is written
  (`messages.jsonl`, `cases.jsonl`, and the hidden `references.jsonl`, all digest-bound by the
  manifest). An incomplete dataset needs `--accept-incomplete`. `approve` and `declare` refuse
  converted datasets. The development converter may not approve the sealed-test conversion.
  Phase 2 `draft` works on an approved development snapshot unchanged; a sealed-test snapshot
  is refused (`SEALED_TEST_RESTRICTED`).
- **Replay** (`replay <dataset> [--split ...] [--sealed-evaluation]`): for each case the
  context is the target message and earlier messages of its own thread
  (`historical_fidelity`); the DSPy program runs with a fresh fake LM; only then is the
  hidden reference read, the prompts the LM received are checked for the reference and for
  every message at or after the cutoff (`HINDSIGHT_LEAK` otherwise), and the draft is scored
  (token F1, length ratio, prohibited claims). Cases must match their family's split and no
  family may appear in another conversion of the source (nor, through the lineage index, carry
  another split or scope in another import). Sealed test cases replay only with
  `--sealed-evaluation`, and the exposure is recorded before the first LM call. The report has
  handles, digests, counts and numbers only.
- **Corrections** (`convert-correction <cor>`): a quarantined real correction becomes a
  generic correction for its reason code (original templates), gated against the source text;
  it is `pending_approval` until a different operator runs `approve-correction`.
- **Revocation**: purging a real import also deletes its split manifest, conversions, budget
  ledger, converted datasets, snapshots and replay reports; purging a real correction deletes
  its converted corrections. This cascade is intended (owner decision): PersonaDesk jobs drafted
  from a deleted snapshot are cancelled (`SOURCE_REVOKED`) with their draft bodies, evidence
  and writer records blanked, and report `snapshot_integrity: SNAPSHOT_MISSING`. Withdrawing a
  converted dataset marks its conversion `withdrawn` and deletes its replay runs.

Phase 4 adds, still offline (fake program LM and fake reflection proposer; operator-only
commands, no new model-callable tool):

- **Learning consent**: `optimize`, `evaluate`, `release-candidate` and `promote` refuse
  with `LEARNING_CONSENT_REQUIRED` unless the account has `"learning_consent": true` in
  `config/accounts.json` (part of the pinned config, so setting it needs `config-pin`). The
  shipped config does not set it.
- **Bounded optimization job** (`optimize [--max-metric-calls N] [--max-reflection-calls N]
  [--max-seconds N] [--seed N]`): runs `dspy.GEPA` from the pinned DSPy 3.5.0 (`gepa` 0.1.4
  in `uv.lock`) on one learning component, the writer instructions: a component selector
  that always returns `write`, merge off, a proposer that refuses other components, and a
  post-check that the planner instructions are unchanged (`ONE_COMPONENT_VIOLATION`).
  Training and validation material come only from `conversion.learning_examples` (the same
  selection as `learning_cases`) and themes from `corrections.synthetic_feedback`. The
  program LM is the offline fake LM (an injected LM must declare `network = False`), and
  reflection is a deterministic proposer passed as `dspy.GEPA(instruction_proposer=...)`
  that appends one sentence from a fixed, seeded set (no reflection LM is constructed). The
  fake LM ignores instructions, so GEPA keeps the baseline: the run proves the machinery,
  nothing about quality. Budget defaults are the smoke tier (100 rollouts, 3 reflection
  calls, 900 s; at most 1,000 / 20 / 10,800 s): `max_metric_calls` is GEPA's budget and a
  hard gate in front of every rollout (program LM calls never exceed twice it); a GEPA stop
  callback ends the run before an iteration could cross a cap; a refused rollout or a passed
  deadline makes the job `incomplete`. The job row (seed, budget, learning-set digest, base
  program digest and release) and worst-case cost reservations are committed before the first
  LM call; the result records usage, GEPA statistics, the proposals and the candidate's
  instruction diff (instruction text only, no data). A crash leaves `running`, which becomes
  `aborted` once the deadline plus 60 s passes; only `completed` jobs can be evaluated or
  released. Native GEPA resume is not used (no `log_dir`); a rerun is a new job.
- **Metric** (`replyops.rubric/1`, frozen outside GEPA's write scope): hard failures score 0
  (a prohibited claim for the scenario, or no valid program output); otherwise
  `0.40*grounding + 0.30*task_completion + 0.20*style_fit + 0.10*clarity` from anchored 0-4
  keyword/length rules against the case rubric and the hidden synthetic reference, with GEPA
  feedback text of codes and anchors only. It is a deterministic stand-in, not a calibrated
  judge.
- **Independent evaluation** (`evaluate <job> --dataset <sealed-test dataset>`): a different
  operator than the job's (`EVALUATOR_NOT_INDEPENDENT`) runs the frozen candidate and the
  job's frozen baseline on an approved sealed-test conversion only (`NOT_SEALED_TEST`); the
  evaluator module never imports the optimizer. A `sealed_exposures` row (`purpose:
  evaluation`) is committed before any sealed case reaches an LM. Both programs run per case
  in seeded random order with fresh LMs; hidden references are read afterwards and prompts
  are checked for hindsight leaks. The report (handles, digests, codes, numbers) has
  denominators, wins/losses/ties, a 10,000-resample seeded paired bootstrap 95% interval and
  the PROPOSAL.md section 9 rule: **retain** only if the holdout is fresh (no earlier
  exposure of that snapshot), the scorer is the frozen rubric, no case newly fails a hard
  gate, the gain is > 0 and the interval's lower bound is > 0; otherwise **reject**. With
  the fake LM the decision is `reject` (no evidence).
- **Releases** (`release-candidate <job> --evaluation <evl>`, `promote <rel>`, `rollback`,
  `revoke-release <rel>`, `releases`): a completed job's frozen program becomes a PersonaDesk
  release with an explicit `dspy_program` component kind (artifact path and digest,
  program ID and version, learning component, synthetic lineage) and the evaluation report
  bound by digest. `created_by` is the job's recorded operator, not the caller; the creator
  cannot promote (`CREATOR_CANNOT_APPROVE`); promotion needs a `retain` evaluation whose
  stored report still matches its digest (`EVALUATION_NOT_PASSED`,
  `EVALUATION_REPORT_CHANGED`), and PersonaDesk re-checks the component checksum and that the
  report is an independent ReplyOps evaluation of that exact program. Rollback uses the
  PersonaDesk history stack (never re-activates a rolled-back release); revocation is
  write-once and skipped by rollback and promotion; revoking the active release falls back to
  the previous non-revoked one or to the shipped baseline. Every action is audited (registry
  audit table and the release registry's `AUDIT.jsonl`). Releases live under
  `<REPLYOPS_HOME>/artifacts/releases/<account>/`, program artifacts under `programs/`,
  evaluation reports under `evaluations/`.
- **Drafter**: `draft` runs the active released program (or the shipped baseline) and records
  `program_release` and `program_digest` in the writer record and the job's `release_id`. An
  active release that fails its integrity check (`RELEASE_INTEGRITY_FAILED`), does not match
  the drafting program (`RELEASE_INCOMPATIBLE`), or was learned from a snapshot since purged
  or withdrawn (`RELEASE_SUSPENDED`) stops drafting until an operator rolls back or revokes
  it; it never silently falls back.
- **Cost ledger**: reservations before dispatch and usage after, per role (student,
  reflection, evaluator); with the fakes every row has zero tokens and USD but counted calls.

Hands-on: [WALKTHROUGH.md](WALKTHROUGH.md) runs Phases 1-3 as `replyops demo`, a
scripted single-user walkthrough in a fresh, git-ignored demo home (`artifacts/demo/`) with a
simulated second operator. The demo registry is flagged: outside the demo it is read-only, and
its simulated approvals are never trusted.

Setup and checks (start at the repository root):

```powershell
Set-Location workshops/090-prompt-evolution-lab
uv sync
uv run pytest -q             # gate tests; outbound sockets are blocked in every test
uv run ruff check .
Copy-Item config/operators.example.json config/operators.json   # then set the OS user names
uv run replyops --profile ro-demo import fixtures/demo-export.csv --mapping fixtures/demo-mapping.json
uv run replyops --profile ro-demo list
```

The demo export (`fixtures/demo-export.csv`, with its mapping and provenance manifest) is
original fictional MIT material on reserved `.test` and `example.com`/`.org`/`.net` names
(13 messages in 6 threads; `replyops demo` pins its SHA-256). Imported without
a declaration it is still classified real and quarantined. To exercise the synthetic path:
`digest <file>`, then `import <file> --mapping ... --declare synthetic --confirm-digest
<sha256> --provenance fixtures/demo-provenance.json`; a second operator runs
`approve <dataset> --confirm-digest <records_digest>`; then `fake-draft <dataset> --thread
<thread-id>` (Phase 1) or `draft <dataset> --thread <thread-id> [--message <message-id>]`
(Phase 2, fake LM), then `show <job>`, `revise <job> --expected-hash <hash> --body-file <file>`,
`review <job> --draft-hash <hash> --decision approve|reject`, `history <job>`,
`correct <job> --draft-hash <hash> --text-file <file> --reason-code <code>`,
`withdraw <handle> --confirm-digest <digest>` and
`purge <handle> --confirm-digest <digest>`. Inside Hermes the same commands run as
`hermes -p <profile> replyops ...`. Runtime state stays in the git-ignored
`workshops/090-prompt-evolution-lab/artifacts/` folder.

Phase 3 from the same folder (`alice` imports and converts; `bob` approves):

```powershell
uv run replyops --profile ro-demo import <export.csv> --mapping <mapping.json>   # real, quarantined
uv run replyops --profile ro-demo split <dataset>
uv run replyops --profile ro-demo convert <dataset> --scope development
uv run replyops --profile ro-demo gates <conversion>
uv run replyops --profile ro-demo approve-conversion <conversion> --confirm-digest <records_digest>   # second operator
uv run replyops --profile ro-demo replay <converted-dataset>
```

Phase 4 from the same folder, after `learning_consent: true` and `config-pin` (`alice`
optimizes; `bob`, a different operator, converts the sealed test scope after `alice`'s
development conversion and evaluates; `dave` approves the sealed conversion):

```powershell
uv run replyops --profile ro-demo convert <dataset> --scope sealed_test                         # bob
uv run replyops --profile ro-demo approve-conversion <conversion> --confirm-digest <digest>     # dave
uv run replyops --profile ro-demo optimize                                                      # alice
uv run replyops --profile ro-demo opt-status <job>
uv run replyops --profile ro-demo evaluate <job> --dataset <sealed-dataset>                     # bob
uv run replyops --profile ro-demo release-candidate <job> --evaluation <evaluation>
uv run replyops --profile ro-demo promote <release>       # refused with the fake LM: reject
uv run replyops --profile ro-demo releases
```

`draft` and `replay` need DSPy, and `convert` needs Faker and Presidio with the spaCy model, so
they run from this workshop's environment; inside a Hermes environment without them they fail
with `DSPY_UNAVAILABLE`, `FAKER_UNAVAILABLE` or `PRESIDIO_UNAVAILABLE`. `uv sync` installs the
pinned `en_core_web_sm` 3.8.0 wheel (about 13 MB, from the spaCy models release) once; nothing
is downloaded at run time (Presidio's auto-download is never reached, and its e-mail/URL
recognizers, which can fetch a public-suffix list, are not registered).

### Production drafting with a LiteLLM model

`draft --lm litellm/<model>` drafts with a real model behind an OpenAI-compatible
[LiteLLM proxy](https://docs.litellm.ai/docs/simple_proxy) (for example `claude-sonnet-5.5`,
`claude-haiku-5.5` or `claude-opus-5.5`, whatever names the proxy serves). It is for
production drafting only. From `workshops/090-prompt-evolution-lab`:

```powershell
$env:LITELLM_MASTER_KEY = "<proxy key>"                 # required; read only from here
$env:REPLYOPS_LITELLM_BASE = "http://127.0.0.1:4000"    # optional; this is the default
uv run replyops --profile ro-demo draft <dataset> --thread <thread-id> --lm litellm/claude-sonnet-5.5
uv run python scripts/smoke_litellm.py --lm litellm/claude-haiku-5.5   # manual smoke, fictional fixture
```

- **What is sent where.** Each draft makes two chat-completion calls (plan, then write) to
  `<REPLYOPS_LITELLM_BASE>/chat/completions`. The plan call carries the point-in-time thread
  context (the target message and earlier messages of the same thread, never later ones),
  the default profile and the policy; the write call carries the plan and only the cited
  context entries. The proxy forwards them to whichever provider it maps the model to, under
  the proxy's own logging and retention settings. Plain `http` is accepted only for a
  loopback host; anything else must be `https`, and a base with user info, a query or a
  fragment is refused.
- **Key handling.** The key comes only from `LITELLM_MASTER_KEY` (no flag, no file, no
  `OPENAI_API_KEY` fallback); without it `draft` fails with `LM_NOT_CONFIGURED`, naming the
  variable. The key is never printed, logged, audited, or written to receipts or drafts.
- **No caching or transcript.** DSPy's response cache (memory and disk) is off for this LM,
  and its call history keeps a call count only, no prompt or completion text. The client is
  DSPy's native HTTP engine (`engine="lm15"`); the LiteLLM client library is not used, so
  there is no client-side LiteLLM logging or callbacks. Prompt and draft text lands only in
  the existing PersonaDesk draft store.
- **Same checks as the fake LM.** The same `PlanReply` -> `WriteReply` program, ChatAdapter,
  strict JSON parsing and citation checks run; there is no shortcut. Malformed output fails
  with `INVALID_PROGRAM_OUTPUT` and citations outside the context with
  `EVIDENCE_OUT_OF_CONTEXT`, and no draft is saved. A transport error, HTTP error or timeout
  (120 s timeout, no retries) fails with `LM_CALL_FAILED`, with only the error class name.
- **Receipts** record `lm: "litellm/<model>"`, `network: true` and `lm_endpoint` (host and
  port only).
- **Drafts are never sent.** They stay unsent for operator review, as with the fake LM.
- **Learning paths refuse it.** The optimizer, evaluator and replay refuse any networked LM
  (`NETWORK_LM_REFUSED`); only `draft` accepts `--lm`. `fake-draft` (Phase 1) and the demo stay
  offline.

### Security boundaries and known limitations

- **Operator identity.** The operator is the OS account of the process (Windows: the process
  token user via `os.getlogin()`; POSIX: the effective UID's name). `LOGNAME`, `USER`,
  `LNAME` and `USERNAME` are ignored, so an environment variable cannot impersonate another
  operator. This is still *not* real four-eyes approval: one OS user listed for an account
  is one operator, and a person who can run commands as two listed OS users (or edit
  `operators.json` and re-pin it) can act as both. Genuine separation of importer and
  approver needs a separate per-operator credential, planned before any real-data phase.
  Phase 3 conversion approvals and the development/sealed-test operator separation rest on
  the same OS-account identity, so they share this limitation; for that reason converting real
  input is locked (`REAL_CONVERSION_LOCKED`) except for accounts marked `fictional_demo`.
- **Pinned authorization config.** The commands always read `config/accounts.json` and
  `config/operators.json` from this workshop (there is no environment override). Each file
  is read once per open; the digest, the account view and the operator allowlist all come
  from those same bytes. The registry records the digest on first use and refuses a
  different configuration with `CONFIG_CHANGED` (also when pointed at another folder). After
  a deliberate edit, `config-pin --confirm-digest <config_digest>` re-pins it, audited, under
  three rules checked against the *pinned* allowlist: the principal must be a pinned
  operator; for every account whose entry or operator list changes, the principal must be a
  pinned operator of that account; and the principal may not grant themselves any account
  (`SELF_GRANT`; another pinned operator of that account must make the change). A brand-new
  account has no pinned operators, so it cannot be added to an existing registry by re-pin:
  start a new `REPLYOPS_HOME` (a separate, empty registry). Setting or clearing an account's
  `fictional_demo` flag (which unlocks real-input conversion) needs two distinct pinned
  operators of that account: the first `config-pin` records a proposal for that exact digest
  (`pinned: false`), a different one confirms it (`SECOND_OPERATOR_REQUIRED` otherwise).
  Approving a converted correction checks the same conversion lock. One person able to act as
  two pinned OS users can still combine their rights (see Operator identity).
- **Disabled and removed accounts.** A profile named anywhere in `accounts.json` (enabled or
  not), or in any configuration ever pinned to the registry, stays ReplyOps-bound: the guard
  blocks every tool not granted to an *enabled* account, so a disabled or deleted account's
  profile is denied everything rather than released. Such a profile may not be a PersonaDesk
  persona profile.
- **No retry after rejection.** A synthetic import, declaration or approval is refused with
  `OVERLAPS_REAL_INPUT` when any record matches real input of the account (default/explicit
  real, a rejected synthetic declaration, a purged or a withdrawn import), either by exact
  content digest or by a normalized overlap digest: sender, recipients, UTC send time, subject
  and body after NFKC, case folding and whitespace/line-ending collapsing, ignoring
  Message-IDs and thread IDs. IDs assigned to records without a Message-ID derive from the
  record's own content, never the file digest. Only one-way digests remain after a purge.
  Registries created earlier are backfilled from records still present; imports purged before
  this index existed keep only their exact digests. Any change to the keyed fields beyond
  those normalizations (a reworded sentence, a shifted timestamp) still evades it: it is not
  near-duplicate detection.
- **Correction history.** Every real, default, rejected-synthetic, purged or withdrawn
  correction leaves keyed one-way fingerprints (HMAC of the folded text and of its word
  3-grams; no text). A synthetic correction is refused with `OVERLAPS_REAL_INPUT`, at
  submission and at approval, when its folded text matches one or at least half of its
  3-grams occur in a single indexed correction, so a rejected text cannot come back with the
  flagged token removed. Heavier rewording evades this; corrections purged before this index
  existed left nothing to compare.
- **Heuristic detectors.** The identifier/secret checks are bounded, linear-time regular
  expressions over NFKC-normalized text (fullwidth `＠`, letters and dots fold; Unicode/IDN
  addresses are checked): international, NANP and UK/DE national-format phones (Ofcom drama
  ranges allowed), labelled 9-digit SSNs, labelled dates of birth, UK NINO, Canadian SIN
  (spaced with Luhn, or labelled), labelled Aadhaar and passport numbers, cards (space, dash
  or dot separators, Luhn), IBANs (any case, spaces or dashes), BTC/ETH addresses, cloud and
  API keys (including `ya29.`, `github_pat_`, `sk_live_`/`rk_live_`), JWTs (also unsigned and
  `eyA`/`ewo` headers), `Authorization`/`Bearer` tokens, AWS secret-key lines, Azure
  `AccountKey=`, password assignments and "password is ..." phrasing, public IPv4/IPv6,
  obfuscated `name (at) host (dot) tld` addresses, bare `host.tld/path`, URL userinfo, port
  and `\` tricks. A field over 200,000 characters (before or after normalization) is refused
  unscanned (`FIELD_TOO_LARGE`). Personal names and street addresses are not
  pattern-detectable and are not attempted; Phase 3 Presidio recognizers will be best effort
  only. They are heuristics, not anonymization; receipts carry a `validation_note` saying so.
- **Opaque job references.** Job `source_ref`/`source_key` values (visible in tool receipts)
  use HMAC handles for thread and message IDs under a per-registry secret generated once and
  kept owner-only at `<REPLYOPS_HOME>/private/handle.key` (never in receipts), so knowing a
  receipt's `source_digest` does not confirm a guessed thread ID. Jobs created before this
  change keep their old handles; drafting the same thread again creates a new job.
- **Upgrade notes.** Approvals recorded before the approval digest existed have no binding,
  so their `approval_valid` is now false; revise and review again to re-approve. The program
  version is now 2.1.0 (strict structured outputs), so a new `draft` creates a new job.
- **Integrity.** Snapshot `messages.jsonl` and `manifest.json` (identity, grants,
  `approved_by`) are checked against digests recorded at approval on every load; dataset and
  job receipts report `integrity`/`snapshot_integrity`, and a draft cannot be approved while
  its snapshot fails the check. Registry rows themselves are not signed: an HMAC key would
  have to be readable by the same OS user who can edit the registry, so it would not stop
  that user. Registry tampering by the owning OS user is a known limitation; the boundary is
  the OS account and the git-ignored, owner-only runtime home.
- **File permissions.** On POSIX the runtime home, private folders and registry are created
  owner-only (0700/0600). On Windows `os.chmod` cannot set ACLs, so privacy relies on the
  user profile's default ACLs; keep `REPLYOPS_HOME` inside your profile.
- **Phase 3 gates are heuristics.** String overlap, regular expressions and a small spaCy
  model cannot see every paraphrase, quasi-identifier combination or unusual event; a passing
  report is not proof of anonymity, and the approver is the human review. Short source words
  that are common English or appear in the original templates are deliberately not protected.
  Source and output are compared after NFKC, removal of zero-width and other
  default-ignorable characters, accent folding and a small Cyrillic/Greek homoglyph map;
  homoglyphs outside that map (and other scripts' look-alikes) still evade the string gates.
  The approval re-gate indexes every in-scope family of the manifest, not only the accepted
  ones. Converted records are also checked against the normalized overlap index of real
  input. The abstraction is keyword-based: it is coarse and may misclassify intent. Presidio
  is required for conversion (no regex-only fallback).
- **Families and splits across imports.** Within an import, threads sharing a 12-token span,
  identical or near-identical bodies (12+ tokens, 5-shingle Jaccard >= 0.8) or the same
  subject of 3+ words (after `Re:`/`Fwd:`) form one family; a span in more than a fifth of
  the threads counts as boilerplate only while such spans cover at most 30% of every message
  containing it. Across imports, an account-level lineage index (keyed HMACs of normalized
  thread IDs, Message-IDs and record overlap digests; no content) remembers each thread's
  split: a later import inherits it, or quarantines the family when inherited splits
  disagree or break time order, and newer families are never placed before an older
  inherited test family. The development/sealed operator separation, replay's contamination
  check and `learning_cases` apply across every import sharing a thread. A thread whose IDs
  and every record were rewritten (new IDs, reworded bodies) is not recognized as the same
  thread; registries split before this index are indexed on the next split/convert/approval
  (replay refuses with `LINEAGE_INDEX_REQUIRED` until then). Merging by subject can make
  large families of recurring subjects, which are then often quarantined (less data, not a
  leak).
- **Sealed test data.** A sealed-test snapshot is never drafted, shown, revised, reviewed or
  corrected (`SEALED_TEST_RESTRICTED`, also for jobs created before this rule); only
  `replay --sealed-evaluation` and the Phase 4 `evaluate` read it, and it writes a `sealed_exposures` row (and audit
  entry) *before* the first sealed case reaches the LM, finalized as `completed`,
  `hindsight_leak` or `aborted`. Operators who ran or approved a development conversion of
  an import sharing a thread see only counts for the sealed conversion, and the development
  converter cannot approve it. Learning material has one read path each:
  `conversion.learning_cases` (train/validation cases of approved, non-withdrawn development
  conversions) and `corrections.synthetic_feedback` (approved synthetic corrections whose
  job was drafted from an approved declared dataset or development conversion). Corrections
  stored before this rule have no recorded snapshot and are excluded. All of this rests on
  the OS-account identity (see Operator identity).
- **Revocation.** Purging a source or withdrawing a dataset revokes every snapshot it
  deletes: PersonaDesk drafts made from it are blanked (body, evidence, writer record,
  review reasons) and their jobs cancelled with `SOURCE_REVOKED`, immediately when the
  command has the job ledger (the CLI does), otherwise on the next operator job command for
  that account. Only that ledger is scrubbed; copies elsewhere (another `--state-db`,
  backups) are not, and revision hashes remain. Withdrawing a converted dataset marks its
  conversion `withdrawn` (the scope can be converted again, with a new seed generation) and
  deletes its replay runs and reports; a withdrawn converted dataset is never a conversion
  source (`NOT_REAL_QUARANTINED`).
- **Synthetic-only evidence.** Replay and every score on converted data describe fictional
  threads generated from coarse specs, scored against a fake LM's placeholder drafts. They
  are pipeline checks, not draft quality and not evidence about real mail. Synthetic siblings
  do not add independent samples: one canonical case per source family is generated.
- **Lineage, seeds and determinism.** Family handles are HMACs keyed per import from a
  random per-account secret created once in the private store (`private/<account>/keys`,
  published with an atomic link so concurrent first use keeps one key); the key and lineage
  stay private. Generator seeds derive from the handle, the attempt and a private key derived
  from that secret, so the same import, recipe and registry always give the same candidates
  (no regenerate-until-pass), while a handle seen in a report cannot regenerate a candidate
  outside the registry. Reports and the budget ledger keep per-code counts only: rejected
  attempts carry no per-attempt codes, and source-index sizes are bucketed. Split assignment
  also depends on earlier splits of the same account (lineage index). A new registry has a
  new secret and therefore different fictional worlds.

- **Phase 4 is machinery, not evidence.** The fake program LM ignores instructions and the
  fake reflection proposer only appends fixed sentences, so a candidate cannot improve and
  the evaluator rejects. The rubric is keyword/length heuristics, not a calibrated judge
  (PROPOSAL.md section 5 requires calibration before a model judge controls optimization).
  The fixtures give a handful of cases (`below_smoke_size: true`); one sealed case makes the
  bootstrap interval degenerate. The evaluator's independence and "creator cannot approve"
  rest on the OS-account identity (see Operator identity). Release manifests and pointers
  live in files the owning OS user can edit; PersonaDesk checks their hashes, not a
  signature. Corrections of production drafts never become learning material, even after
  `convert-correction` (stricter than strictly needed; tying them to a synthetic case is not
  implemented).
- **Production mode reads the private store.** Drafting a real import reads its private
  records (digest-checked) and stores the draft body and evidence in the PersonaDesk ledger,
  like any draft; a purge blanks them there (`SOURCE_REVOKED`), but copies elsewhere (another
  `--state-db`, backups) are not touched. The model-callable tools still return metadata
  only.

Not yet implemented: any real or hosted model call (including the Phase 2 approved-model
smoke and a real reflection LM), the optional DSPy/local-model scenario generator, multiple
variants per family, current-policy replay mode, evaluator calibration, Portal views, and any
mailbox access or sending.

## Helpdesk tickets dataset

The public Hugging Face support-ticket set (CC-BY-NC-4.0, non-commercial; origin unconfirmed,
so imported as **real**) is the second input domain. `scripts/prepare_hf_tickets.py` turns an
English sample into a ReplyOps import plus an enum-only labels file and a provenance record;
`split --domain helpdesk --generator-lm <name>` (the LM is frozen with the split) and `convert --labels ...` convert it with
an LM that writes each fictional ticket and hidden reference reply **from the enum spec only**
(queue, type, priority, allowlisted tags, tone, length, missing detail, expected actions); no
source text reaches the prompt, and every gate, the budget, second-operator approval and
`REAL_CONVERSION_LOCKED` apply unchanged. Production drafting on the raw tickets after a
release needs nothing new. Provenance, the rubric, the legitimate unlock route and the exact
commands: [HELPDESK_TICKETS.md](HELPDESK_TICKETS.md). Offline only so far (fake generator LM);
a real generator LM uses the `litellm/<model>` factory. The shipped `ro-helpdesk-owner` account starts locked (`fictional_demo: false`).
A baseline one-call program, `draft|replay --program triage_reply`
(`prompts/replyops-triage-reply/SKILL.md`, strict JSON `priority`/`tags`/`subject`/`body`), and
`scripts/triage_tickets.py` (predicted vs dataset queue and priority on the raw tickets)
are described in [HELPDESK_TICKETS.md](HELPDESK_TICKETS.md#baseline-triage-prompt---program-triage_reply);
offline only so far.

## Registration check

From the repository root using an existing Python environment:

```powershell
python ux-workspace\hub\hub_sidecar.py --check
```

This validates Hub registration only. Real Hermes discovery and registration were checked
separately in an isolated Hermes home; see the [Phase 0/1 evidence](evidence/phase-0.md).

## Privacy and publication

Follow the [publication policy](../../README.md#personal-learning-publication-policy).
Keep user email, credentials, profiles, derived indexes, raw feedback, and traces out of
the public repository. Import consent does not imply hosted inference or learning consent;
hosted inference consent covers approved synthetic content only.
Use approved local storage and separately approved endpoints; publish only original
fictional fixtures and reviewed aggregates. The proposal does not access any actual mailbox.
Synthetic generation does not remove source rights, consent, confidentiality, or deletion
obligations automatically. Phases 0-1, the fake-LM part of Phase 2 and Phase 3 are
implemented and tested on original fictional fixtures only: real imports and corrections stay
quarantined, converted datasets are separate restricted derived data, and no conversion or
privacy gate has been run on anyone's real mail.
