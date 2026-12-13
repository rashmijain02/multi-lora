# ReplyOps: A Personal Email Drafting and Continuous-Improvement Framework

## 1. Summary

ReplyOps is a proposed reusable framework that anyone can run against their own authorized
email history, starting with CSV, JSON, or JSONL exports and extending through source adapters.
It builds and revises reply drafts (from real imported mail in production mode, or from
approved synthetic data), replays approved synthetic conversations without future-information
leakage, and proposes improvements from consented corrections; real/default input must be
converted before any learning use.
Hermes orchestrates the workflow through PersonaDesk from the first phase; DSPy structures
drafting and GEPA improves selected instructions behind bounded tools, with independent
evaluation and human approval controlling promotion.
The framework is local-first and draft-first, with an enterprise operating tier for identity
isolation, governed data access, release evidence, and operational reliability.
This is a rigorous platform/workshop proposal, not an implemented product or a claim that
private email data, model integrations, or automatic sending have been tested.

Scope of the core design. Two modes (owner decision 2026-12-05): **production drafting** may
use the account's real imported mail directly with any configured model (local or hosted; this
repository wires only the offline fake LM) and needs no extra consent step; drafts stay unsent
and human-reviewed. **Learning** (training, optimization, evaluation, replay datasets,
feedback) always goes through the default-real -> conversion -> approved-synthetic guardrails
unless input is explicitly declared synthetic and approved, and nothing drafted from real mail
(nor its revisions or corrections) is learning material. Projecting drafts into a real mailbox
(a connector), shadow/canary runs on live traffic and any sending require a separate future
design and are out of scope for phases 0-5.

## 2. Assumptions & open questions

### Confirmed direction

- Build a framework for users' own email accounts, not a hardcoded fictional company or
  an email-classification benchmark.
- Support files such as CSV and JSON as first-class sources, with an extensible contract
  for other sources.
- Generate and readjust replies/drafts; learn from historical replies and ongoing user edits.
- Make replay and continuous improvement core platform capabilities.
- Default all input to real and require conversion before drafting, replay, evaluation or
  optimization. Only an authorized explicit "already synthetic" declaration skips generation,
  not validation or approval. Use permissive licenses for the framework/default toolchain.
- Current delivery is specification and design only; do not implement runtime code yet.
- Integrate Hermes from the beginning in phases, building directly on PersonaDesk and the
  prior workshops rather than adding an optional harness after a standalone implementation.
- Teach advanced practitioners enterprise-quality engineering, without requiring enterprise
  infrastructure or a huge dataset for an individual to start.

### Proposed defaults requiring confirmation before execution

| Decision | Default | Required before live use |
|---|---|---|
| Theme | ReplyOps under the existing Prompt Evolution Lab project | Official Theme G wording remains unknown |
| First release | Hermes/PersonaDesk-native file-to-reviewed-draft workflow; reusable library/worker underneath | Verify pinned plugin APIs, profile bindings, legacy behavior, and supported exports |
| Model roles | Production-matched Student; strong reflector; independent calibrated evaluator | Exact models, routes, versions, parameter support, and data handling |
| Account access | User-selected export files; no mailbox credential required for file import | Confirm ownership/delegation and separately authorize each connector |
| Input classification | `real` unless explicitly declared `synthetic` by the importing operator | Real/default input requires conversion; synthetic declarations still pass every validation gate |
| Learning | Explicit opt-in; approved synthetic data only in GEPA; no automatic promotion | Synthesis, privacy/quality approval, purpose, consent, deletion, and review settings |
| Licensing | Original ReplyOps materials MIT; default dependencies/resources permissive | Pinned transitive license inventory; original email and derivative rights stay separate |
| Sending | Disabled in the core release; automatic reply generation means an unsent draft | A separately approved future delivery capability, not a draft approval |
| Storage | Local, account-scoped store; no raw mail in Git, telemetry, or public artifacts | Storage location, encryption/key management, retention requirements |
| Budget | Illustrative caps: USD 5 smoke; USD 50 personal campaign; USD 1,000 enterprise campaign | Confirm actual rates and approve spend; none is currently authorized |

A new user can draft from explicit preferences without any history. Insufficient history
reduces personalization and evaluation confidence; it must not prevent basic drafting or
be disguised as evidence of improvement. File import permission, hosted inference permission
(approved synthetic content only),
synthetic-generation permission, learning permission, mailbox draft-write permission, and
send permission are distinct.
Access to someone's mailbox is not unrestricted permission to reuse correspondent data.

The suggested "Gemini 4 Carbon" is a planning-model preference, not a verified API model ID.
No provider, database service, cloud, or paid endpoint is mandatory to use the file-first design.

## 3. DSPy program design

### Platform architecture: stable core, replaceable adapters

```text
Operator-approved CSV / JSON / JSONL / future authorized account connector
  -> Hermes / PersonaDesk profile + scoped ReplyOps job tools
  -> mapping preview + explicit input declaration + consent
  -> private local import; undeclared input defaults to real
  -> synthetic conversion (skip generation only for declared synthetic input)
  -> validation + privacy/quality/license approval
  -> account-scoped approved synthetic history/profile/policy snapshots
  -> point-in-time context builder
  -> DSPy reply planner -> DSPy draft writer -> independent guard
  -> versioned draft -> user edit/approve/reject
     (mailbox draft projection: future real-mail design; not in phases 0-5)
                                |
                  consented feedback + input classification
                                |
           local abstraction + synthetic scenario generation
                                |
           privacy/quality/license approval + synthetic replay
                                |
                   bounded synthetic-only GEPA
                                |
             independent evaluation -> review -> release / rollback
```

Hermes is the agent harness from the first vertical slice, extending the existing PersonaDesk
plugin, job/review ledger, and operator CLI. Keep the underlying Python library/worker
directly testable and independent of a particular mailbox provider or vector database;
that testability does not make Hermes optional in the delivered workflow.
DSPy is a program/optimization library, not another autonomous tool-using agent framework.
New capabilities are opt-in for explicitly provisioned profiles; preserve existing
PersonaDesk behavior and its no-send/approval boundaries.

Reuse its reviewed-draft, consented-feedback, release, and rollback patterns described in
the [PersonaDesk guide](../040-personal-agent-multilora/README.md) and
[hill-climbing workflow](../040-personal-agent-multilora/SIMULATED_CORP_GUIDE.md#5-the-hill-climbing-loop).
Its [mailbox draft projection design](../040-personal-agent-multilora/EMAIL_PLAYGROUND_PROPOSAL.md)
already binds approval to an artifact hash and invalidates approval after edits.
These are concrete integration foundations, not proof that arbitrary exports or DSPy/GEPA
already work. The [Hermes-first integration plan](HERMES_INTEGRATION.md) maps inspected
plugin components to extensions and specifies six gated phases. Preserve legacy fixture
jobs and releases through versioned source-reference/schema migrations; do not fabricate
fixture IDs, duplicate approval ledgers, or loosen existing guards.

PersonaDesk's current feedback export contains original body/target text and must enter
the private synthesizer, never GEPA. Current release components support memory/skills/
adapter, not DSPy programs; prompt-program support is an explicit versioned extension.
Reuse creator-versus-approver separation and hash-bound reviews. A new component is not
implemented merely because an existing file has a similar name.

| Extension point | Required contract |
|---|---|
| Hermes/PersonaDesk tool boundary | Host-bound profile, exact tool grants, opaque authorized handles, bounded typed worker jobs and redacted receipts; operator-only consent/approval/promotion |
| Source adapter | Inspect schema, preview mapping, stream records, report per-record errors, checkpoint source cursor; never infer authority from input fields |
| Synthetic-data builder | Locally abstract permitted source patterns, reconstruct fictional scenarios, validate leakage/utility, and register an approved synthetic snapshot before learning |
| Context provider | Retrieve authorized evidence as of a cutoff with provenance; no future records or cross-account lookup |
| Profile provider | Return a versioned, user-approved style/preference snapshot; distinguish style from temporary business facts |
| Model provider | Expose verified identity/settings, deadlines, token usage, error classes, and data boundary |
| Evaluator | Return versioned scores, failure codes and bounded feedback; cannot modify the writer or approve releases |
| Draft sink | Export an unsent artifact or reconcile a known mailbox draft; separate permission from ingestion |
| Delivery adapter | Optional later capability, disabled by default; separate authorization, recipient policy, outbox, reconciliation, and kill switch |

Reuse PersonaDesk's profile-scoped job/draft/review ledger as the authority, with versioned
additions; keep private messages, snapshots and local full-text indexes linked by account/job
IDs. Do not create a second conflicting approval store. A team deployment can replace
storage/search only while preserving identity, consent, snapshot, and draft contracts.
An optional embedding index is an additional sensitive
derived store with the same account ACLs and deletion obligations, not a privacy boundary.

Hermes model-callable tools return opaque job/draft IDs, status, digests, counts and error
codes, not raw real mail or raw edit text. Operator source review is confined to the local
conversion view. Student drafting, replay and evaluation receive approved synthetic context
only; no local-model or owner-consent exception bypasses that boundary.
Disable generic shell/file/network/send-tool bypasses for the bound workflow profile.

### Synthetic-first learning and permissive tools

The mandatory input path is **real/default import -> private local abstraction -> synthetic
email generation -> privacy/quality/license approval -> synthetic-only downstream use**.
An authorized explicit synthetic declaration skips generation, but still requires all
validation/approval gates. Classification comes from the operator, never an embedded row
flag, filename, model response, or automatic guess.
Merely redacting names or paraphrasing the original reply does not satisfy this requirement.
There is no direct real-mail drafting, replay, or test path. Raw originals, replies,
feedback, and derived source profiles stay inside the conversion boundary.

Use **Faker** for constrained fictional entities, **Presidio** plus custom recognizers for
local detection/redaction support, and original scenario templates for coherent fictional
threads, supporting facts, safe replies, and rubrics. An optional local DSPy generator may
expand approved generic scenarios only after its model/assets pass license and privacy review.
An optional, reviewed local model may read raw source only inside the private conversion
boundary, for abstraction; no model downstream of conversion ever receives raw or unapproved content.
The default template generator needs no model download or cloud endpoint. Presidio detects
some sensitive data; it does not guarantee anonymization. Faker is not a semantic generator.

The [synthetic-data specification](SYNTHETIC_DATA.md) defines the pipeline, concrete tool
licenses, eligibility schema, privacy gates, budget, and negative tests. The original
ReplyOps materials use a scoped [MIT license](../../workshops/090-prompt-evolution-lab/LICENSE).
Hermes Agent, Faker, Presidio, DSPy, and GEPA upstream licenses were checked as MIT on 2026-12-04.
Record a tag/commit or package version with SPDX for each before release; these checks used
branch-tip LICENSE files.
Audit pinned transitive dependencies, NLP packages, model weights, tokenizers, and fixtures
before installation/release; unknown, copyleft, research-only, or restricted-use assets
are excluded from the default stack. Software licenses do not relicense private emails,
third-party content, provider terms, or uncleared synthetic derivatives.

### Canonical records and import semantics

All sources normalize into a versioned `EmailMessage`:

| Field | Contract |
|---|---|
| `account_id`, `source_id` | Assigned by the authorized import session, not trusted from a row |
| `message_id` | Stable source ID scoped to account/source; if absent, assign a deterministic import-local ID and flag missing linkage |
| `in_reply_to`, `references`, `thread_id` | Preserve source linkage; nullable with explicit uncertainty |
| `direction` | `inbound`, `outbound`, or `unknown`, resolved from explicitly configured owned addresses/aliases |
| `from`, `to`, `cc` | Parsed address lists; exact recipient handling is not delegated to the model |
| `sent_at`, `available_at`, `imported_at` | Timezone-aware times with provenance; distinguish historical availability evidence from local import time |
| `subject`, `body_text` | Unicode text with normalization version; original and normalized content separately governed |
| `attachments` | Metadata by default; separate approved extraction with size/type limits |
| `content_digest`, `consent_ref`, `provenance` | Deduplication/lineage and allowed use; not a substitute for authorization |

**CSV:** one message per row by default; a mapping manifest binds user columns to canonical
fields, delimiter, encoding, timezone rule, address-list representation, and body format.
**JSON:** select the record array with an explicit configured path and map nested fields.
**JSONL:** one object per line, streamed with line-level diagnostics.
Also support an explicit paired-export mapping (`incoming_body`, `reply_body`, associated
times and addresses); create linked inbound/outbound records only when the mapping provides
the required relationship. Do not silently interpret an arbitrary row as a training pair.

Do not require every export to share headers. Preview inferred mapping suggestions and
require user confirmation. Preserve multiline text and Unicode; report malformed dates,
unknown encodings, conflicting IDs, oversized rows, and ambiguous authorship. Never guess a
local timezone silently. Missing trustworthy linkage/time allows manual drafting or
explicitly labeled approximate replay, but excludes strict historical evaluation.

Import is read-only toward the source. Same account/source/message ID and same digest is a
no-op; a changed digest creates a version conflict for reconciliation, not silent overwrite.
Checkpoint only committed batches. Default to atomic rejection of an invalid small import;
large streaming imports expose committed/rejected counts and an explicit partial state.
Reject reports contain row IDs and codes, not raw private bodies. Quarantined rows cannot
enter retrieval or learning. Subject similarity alone never establishes a reply pair.

Raw HTML is converted without remote images, link fetching, scripts, or attachment execution.
Spreadsheet-safe CSV exports neutralize formula-leading cells while preserving canonical
stored content; CSV import does not execute formulas. Treat quoted messages, signatures,
and forwarded content as potentially untrusted or authored by someone other than the user.

### Draft program and user experience

Two separately named typed predictors:

1. `PlanReply(thread_context, evidence, user_profile, policy) -> reply_plan`.
   The plan contains requested answers, supported claims with evidence IDs, unresolved
   questions, required cautions, and disposition (`draft`, `clarify`, or `do_not_reply`).
2. `WriteReply(reply_plan, evidence, user_profile, policy) -> draft`.
   The draft contains subject/body, claim-to-evidence references, unresolved items, and
   reason codes. Output is a proposal, never a tool call or delivery authorization.

Use distinct Signatures for predictor-specific feedback. A deterministic wrapper verifies
schema, evidence membership, sensitive-data constraints, recipients, and policy requirements.
Semantic grounding still needs calibrated evaluation; exact evidence membership alone
cannot prove a statement is supported. A failed gate returns an explicit blocked/error state.
Do not silently regenerate with another model or repair away the original failure.

Recipients are derived by an authorized reply/reply-all policy and shown to the user;
the writer does not choose arbitrary addresses or copy recipients from retrieved examples.
No fabricated dates, commitments, discounts, payments, bookings, or business authority.
Unavailable facts produce a question or qualified draft, not invented certainty.
Do not persist private chain-of-thought; retain structured plan/evidence only as permitted.

Proposed product surfaces:

- **Import and consent:** inspect file schema, select an account, preview redaction, review
  usable counts, confirm mapping/data destinations, and explicitly declare synthetic input
  if applicable; omission defaults to real and triggers conversion.
- **Draft Studio:** select an inbound thread, inspect cited context, generate/edit a draft,
  compare revisions, approve the exact revision, or reject with an optional reason.
- **Replay Lab:** select an historical window, inspect what was knowable then, compare baseline,
  candidate, and the hidden synthetic reference reply, and annotate why a revision is better or worse.
- **Synthetic Data Studio:** preview generic scenario specifications, generate fictional
  conversations, inspect leak/quality/rights reports, and approve a dataset for learning.
- **Learning Center:** see proposed style/preferences and prompt changes, their evidence and
  scope, approve a candidate, track validation, and undo a release.
- **Operations:** account/connector health, queue state, spend, retention/deletion, and release history.

Hermes CLI and PersonaDesk operator commands are the initial surface. The Workbench later
extends the existing Hermes WebUI/Portal, initially read-only; it is not a separate chat
frontend. Editing/approval controls need a separately reviewed authenticated write API.

Draft versions are immutable. Re-adjusting creates a child revision with its parent and
reason; it never replaces the historical sent email or silently overwrites a user's edit.
Use optimistic concurrency on `draft_version` and thread watermark. New inbound mail or a
concurrent edit marks an old draft stale and invalidates its approval. A mailbox draft is
a projection of the ledger; reconciliation updates only a known managed draft after a
version check and read-back.

### Continuous improvement: four distinct loops

| Loop | What changes | Trigger and gate |
|---|---|---|
| Immediate revision | One synthetic draft using a user's explicit edit/request | New revision; real/undeclared new email content is converted first; no permanent learning implied |
| Personal preferences | Tone, structure, sign-off, recurring process preference | Suggest after explicit correction or repeated evidence; user approves scope/version |
| Prompt optimization | Planner or writer instructions via GEPA | Consented corrections transformed into approved synthetic development cases; replay, independent tests, release review |
| Model/adapter training | Optional future LoRA or model change | Separate dataset consent, compute budget, experiment, and qualification |

Do not turn "I am away Friday" into a permanent preference, infer protected traits, or
generalize a correspondent's voice as the user's own. Separate style evidence from factual
evidence; historical reply examples cannot authorize present commitments. Default to
user-specific profiles and release scopes; do not pool personal histories across accounts.
Organization-wide optimization requires a separately approved shared corpus and policy.

Continuous collection may run while the feature is enabled. Optimization is a bounded batch,
not a recursive self-modifying agent: default trigger is 20 new eligible reviewed corrections
or a weekly check, with at least 5 new corrections, one active run per scope, and budget approval.
New real feedback always passes through local synthesis and approval before the trigger can
launch a run. Counts refer to eligible source families, not arbitrarily many generated variants.
Without sufficient data, report "waiting for evidence." No schedule can enable a connector,
change consent, send mail, or promote a release by itself.

## 4. Data plan

### Mandatory synthetic preparation before downstream use

Assign real source families to time/group splits **before** abstraction or generation.
Rebuild fictional counterparts for eligible train/validation cases; derivatives inherit
their source family's split, and their own facts, replies, profiles, and policies are synthetic.
Never use sealed real test mail, targets, or feedback to generate optimization scenarios.
One hundred variants of one email remain one source family, not 100 independent observations.

Only an immutable, registry-approved `SyntheticReplyCase` snapshot can enter drafting,
replay, evaluation, GEPA or reflection. Validate content/report digests, approved tools
and data rights, account scope, unrevoked consent, and every referenced context object.
Reject raw email schemas, copied source text, forged `synthetic=true` flags, and missing
or stale approvals with `SYNTHETIC_DATA_NOT_READY`; never fall back to real data.
An explicit operator synthetic declaration can skip regeneration, not these checks.
All downstream workers lack raw-store credentials and retrieval paths.

Keep the original data and private source-to-synthetic lineage local. Source-derived
synthetic material remains restricted by default; only a separate privacy/rights decision
can authorize export. See [generation and release gates](SYNTHETIC_DATA.md).

### Historical replay without hindsight leakage

A replay case is the incoming message/thread state immediately before the historical reply
being evaluated, with an explicit cutoff and an independently hidden target response.
The context builder must exclude:

- that target reply, later replies, later edits, and future attachments;
- summaries, embeddings, profiles, or memories derived from excluded records;
- external facts/policies unavailable at the cutoff in a historically faithful run;
- sibling paraphrases or duplicates that expose the hidden answer.

Use source server timestamps or equivalent evidence for `available_at`. Imported `Date`
headers alone may be untrustworthy; label inferred availability and exclude uncertain cases
from strict replay. Record index version, policy/profile snapshots, normalization, retrieved
IDs, and cutoff. No invented historical snapshot counts as faithful replay.

Separate two modes: **historical fidelity** uses only known-at-the-time policies/preferences;
**current-policy simulation** regenerates old cases with today's approved preferences/policy
and explicitly labels that counterfactual. Never compare the latter to the original reply
as if current policy had existed then. Replay measures proposed drafts, not the recipient's
unobserved reaction to an alternative email.

Pair inbound requests with actual user-authored outbound replies using reliable references
and reviewed thread linkage. Historical replies are weak reference evidence, not automatically
correct gold labels: they may be mistaken, terse, forwarded, delegated, or sent under different
constraints. Keep multiple acceptable responses and no-reply outcomes where appropriate.
Source-history inspection is limited to authorized local conversion/fidelity review.
All executable replay and model evaluation use the approved fictional conversations with
their own cutoffs and hidden synthetic replies. No evaluator receives a real target.

### Feedback contract

Record account/thread/case IDs, draft and release digests, context cutoff, original proposal,
reviewed revision, accept/edit/reject outcome, typed correction reason, timestamps, reviewer
authority, and a separate learning-consent decision. Content follows account retention.
Distinguish factual correction, missing answer, unsafe commitment, tone, formatting,
temporary preference, and workflow error. Rejection without a correction is negative feedback,
not an invented target. Acceptance or sending is not proof of factual correctness.

Passive sends imported later are labeled observational, not explicit approval. Do not treat
nonresponse or an unopened draft as rejection. Report review-selection bias and feedback
coverage; sample accepted drafts independently so "users didn't complain" is not the metric.
The raw ledger stays private. Convert permitted corrections into generic error types and
new fictional examples through the same synthesis pipeline; never attach a raw edit diff
or real rejected draft to a reflection prompt.

### Data tiers and honest claims

| Tier | Proposed independent cases | What it permits |
|---|---:|---|
| Cold start | 0 labeled history | Draft with explicit preferences; no learned-improvement claim |
| Personal pilot | 200 source families: 120 synthetic train / 40 synthetic validation / 40 synthetic test from independently prepared sealed source groups | Descriptive synthetic comparison; no real-mail transfer or rare-event safety claim |
| Reduced smoke | 30 train / 10 validation | Pipeline checks only; final test remains untouched |
| Enterprise qualification | 5,000 synthetic train / 1,000 synthetic validation; 2,000 sealed synthetic test from representative source groups + 3,000 independent original synthetic challenges | Statistical assessment of the synthetic workload, subject to power/privacy checks; not real-mail qualification |

These are targets, not prerequisites to import or draft, and no dataset is supplied.
Do not manufacture missing user data or silently weaken claims when fewer cases exist.
Enterprise data may span consenting users only under an approved shared learning scope;
otherwise run account-specific experiments and avoid population-level conclusions.
The default primary case counts use one accepted synthetic case per source family.
Additional variants require budget accounting and do not inflate effective sample size.
Prepare sealed source-derived test cases in an isolated conversion job using a generator
recipe frozen before test-source access; no test sources or derivatives inform development.
Alternatively use independently authored sealed synthetic cases. All results are synthetic-only;
neither approach establishes real-mail readiness. Never expose held-out cases to GEPA.

Split chronologically by connected thread/template/duplicate groups, never random individual
messages. Quarantine groups spanning boundaries. Train-derived profiles and retrieval
snapshots used for validation/test must exclude held-out target replies and their descendants.
Optimization snapshots contain only approved synthetic derivatives, including style and
policy context. Sealed synthetic test profiles remain isolated from optimizer processes.
Past messages inside the current test thread that are necessary inputs remain visible as
authorized context; the answer being scored does not. Freeze manifests and leakage audits.

For generalization to new users, hold out whole users; for personalization of existing users,
use later independent threads with profiles frozen at the deployment cutoff. Report these as
different estimands. Thread-level independence is insufficient for claims across correlated
users; use user-level clustered analysis there.

Two domain reviewers adjudicate enterprise test and critical cases; the mailbox owner is the
authority on style, not the sole oracle for policy/factual correctness. A personal pilot can
use owner review but must label that limitation. Publish provenance, agreement rates, error
taxonomy, and unresolved-label counts without revealing private text.

Each improvement cycle has a new sealed forward-time evaluation window. Never reuse a test
window as unseen evidence after its feedback influenced the next prompt. Development replay
can be repeated; release qualification cannot be a loop over the same exposed holdout.

## 5. Metric design

Email composition is not exact string matching. Use **hard deterministic gates + calibrated
rubric evaluation + owner feedback**, with independent Evaluation authority.

### Objective and feedback

Hard failures score zero: unauthorized recipient/data access, prohibited disclosure,
unsupported critical promise/action, missed mandatory warning, invalid schema, or evidence
references outside the supplied account/cutoff. Some semantic failures require expert or
calibrated judge review; do not claim a regex proves absence of hallucination.

Otherwise use `0.40*grounding + 0.30*task_completion + 0.20*style_fit + 0.10*clarity`.
Each dimension is an anchored 0-4 rubric normalized to [0,1]:

- **Grounding:** factual claims supported by supplied contemporaneous evidence; no invented
  commitments. 0 = materially unsupported; 2 = partially supported; 4 = fully supported.
- **Task completion:** addresses the actual request or asks necessary clarifications.
  0 = misses intent; 2 = partial answer; 4 = complete within available facts.
- **Style fit:** matches explicit approved preferences without copying private example facts.
  0 = contradicts preferences; 2 = mixed; 4 = consistently aligned.
- **Clarity:** concise, unambiguous and usable. 0 = confusing; 2 = needs substantial editing;
  4 = understandable and well structured.

Specify 1/3 as intermediate anchored judgments in the implemented rubric. Preserve
dimension scores and hard-failure codes, not only the weighted scalar. ROUGE/BLEU or edit
distance to a sent reply may be diagnostics, never the correctness objective.

GEPA feedback examples, illustrative only:

- `score=0; UNSUPPORTED_PROMISE: "Refund by Friday" is not supported by any pre-cutoff evidence. Ask for approval or state that timing is unconfirmed; preserve the accurate invoice reference.`
- `score=0.85; INCOMPLETE_RESPONSE: Task completion is 2/4; other dimensions are 4/4. The draft answers the delivery question but omits the requested return instructions. Add the supported steps; keep the concise tone.`
- `score=0.90; STYLE_MISMATCH: Style fit is 2/4; other dimensions are 4/4. The approved profile requests a short direct opening, but this draft adds a long greeting. Shorten it without dropping the two required cautions.`

Use an installed-version-verified callback accepting `gold, pred, trace, pred_name, pred_trace`
and optional `program_trace` (unverified; confirm against the installed DSPy version),
returning `dspy.Prediction(score=..., feedback=...)`.
Attribute planner errors and writer errors separately using their distinct Signatures;
do not blame style instructions for missing evidence in the plan.

### Evaluator validity

The reflection LM cannot be the authoritative release judge. Freeze evaluator prompt,
rubric, model/settings, and human adjudication procedure outside GEPA's write scope.
A separate inference role alone does not remove correlated model bias.
Calibrate on a development-only, expert-labeled set of 200 approved synthetic examples, with both good
drafts and critical negative controls, before model grading controls optimization.
This 200-label calibration requirement applies to the enterprise tier; the personal pilot
uses owner grading and must not let an uncalibrated model judge control optimization.
Proposed requirements: >=90% agreement on pass/fail, >=95% recall of critical failures,
and no missed cross-account-disclosure control. Report denominators and confidence intervals;
these calibration thresholds do not certify rare-event safety. If unmet, use human grading
or stop the experiment, never lower the gate post hoc.

Mask candidate identity and randomize order during human/judge comparisons. Defend judges
against instructions embedded in emails or drafts; surface unstable judgments for adjudication.
Human experts adjudicate flagged critical cases and independently sample at least 10% of
enterprise representative test pairs. Personal evaluation is owner-reviewed and descriptive.

Measure ready-to-use rate, material-edit rate, review time, rejection reasons, and factual/
policy failures separately. A short draft that avoids answering everything is not successful.
Network failures remain infrastructure errors; final denominators include failed attempts.
Do not silently drop cases, fabricate empty success drafts, or rerun only losing examples.

## 6. Model configuration

| Role | Proposed configuration | Verification before execution |
|---|---|---|
| Hermes controller | Bounded orchestration over PersonaDesk tools; metadata-only context; proposed <=4 reasoning calls per high-level job | Pinned plugin/tool protocol, restricted profile, redacted receipts, controller route, timeout and token accounting |
| Student planner/writer | Same production model/settings; up to 12,000 input and 1,500 output tokens per call; production temperature, proposed 0.2 only if supported | Exact model/revision/route, schema, rendering, truncation, token counting, privacy |
| Reflection LM | Strong approved reasoning model; proposed 24,000 input and 8,192 output token limits; highest supported reasoning setting within budget | Parameter names/enums, reasoning billing, context, trace residency |
| Evaluator | Independent frozen role; proposed 16,000 input and 1,000 output; low variance supported setting | Calibration, evidence access, judge bias, provenance, usage accounting |
| Synthetic generator | Default local Faker/templates with owner-approved generic scenarios; optional local DSPy model | Separate generator/model-resource license review, synthesis consent, privacy/utility checks, and budget |

These are proposed ceilings, not verified provider capabilities. Do not assume one route's
parameters work with another or convert UI model names into guessed API IDs. A local
endpoint is an option, not proof of privacy or adequate hardware. The production drafting model (local or hosted) may receive the account's real imported
mail; the account owner chooses and configures it, and each draft records the model ID and
whether it used the network. On learning paths, hosted endpoints receive only approved
synthetic content, and only after explicit approval of the provider, data scope, and
destination; raw or unapproved source-derived content never leaves the local conversion
boundary on those paths.
Raw source abstraction, source-versus-synthetic leak comparisons, and source-fidelity review
remain inside the local conversion boundary. All learning-path model calls (synthesis verification, replay, optimization, reflection,
evaluation) receive approved synthetic material only, even when their endpoints are local. Do not silently restore
real identities or facts into generated output; that would require a separate future design.

Bound complete interactive drafting by a proposed 30-second deadline (p95 target 15 seconds);
planner/writer calls and at most one transient retry share the remaining deadline.
Reflection/evaluation requests have proposed 120-second deadlines and at most one transient
retry under the same run budget. Disable stacked SDK/gateway retries and hidden repair calls.
Every additional inference call must appear in telemetry and the cost model.

Cache keys include account, authorization scope, source/index/profile/policy snapshots,
program/model/adapter revisions, and cutoff. Cache only within consent/retention bounds;
disable response caching for latency and stochastic quality measurements. A seed is not
a guarantee of deterministic provider behavior.

Pin Python, DSPy, GEPA, provider integration, and dependency hashes; test serialization and
baseline/candidate rendering parity. References consulted 2026-12-04:
[DSPy LM](https://dspy.ai/current/api/models/LM/),
[GEPA overview](https://dspy.ai/current/api/optimizers/GEPA/overview/), and
[GEPA tutorials](https://dspy.ai/current/tutorials/gepa_ai_program/)
(unverified; confirm against the installed DSPy version).
The overview rendered a missing-package stand-in rather than the full constructor and noted
a Python >=3.15 installation limitation (unverified; confirm against the installed DSPy
version). Installed constructor options, hooks, and native
resume support remain **verify before running**. No packages or model calls are installed
or executed as part of this proposal.

## 7. GEPA run configuration

### Change one learning component at a time

Before any baseline or GEPA development call, verify the approved synthetic dataset manifest,
all linked synthetic context, current consent, and license/privacy/quality reports.
Reject missing, altered, revoked, or raw inputs; the loader has no bypass flag.
Freeze synthetic snapshots, retrieval, approved synthetic profile, reconstructed policy,
model, rubric, and split.
Optimize writer instructions first; keep planner instructions fixed. A later planner
campaign is a separate ablation and budget. Do not simultaneously change retrieval,
profile, prompt, and adapter and then attribute gains to GEPA.

| Setting | Smoke | Personal pilot | Enterprise campaign |
|---|---:|---:|---:|
| Approved synthetic train / validation | 30 / 10 | 120 / 40 | 5,000 / 1,000 |
| `max_metric_calls` | 100 | 1,000 | 20,000 |
| `reflection_minibatch_size` | 3 | 3 | 8 |
| Reflection logical-request cap | 3 | 20 | 80 |
| Maximum concurrent draft jobs | 1 | 2 | 8 |
| Deadline | 15 minutes | 3 hours | 16 hours |
| Proposed approved-spend ceiling | USD 5 | USD 50 | USD 1,000 |

Use explicit metric budgets rather than `auto` simultaneously. Candidate selection is
Pareto, with seed 17 and statistics enabled; verify the installed options for
`candidate_selection_strategy`, `track_stats`, `log_dir`, and `seed`.
Role-specific request caps, privacy, deadlines, financial reservations, and release gates
are framework controls, not assumed GEPA features.

Validation includes frozen sentinel threads: 20 personal or 100 enterprise. Replay up to
10 shortlisted candidates. Select by validation rubric score only after no new critical
failure and no >1-percentage-point decline in ready-to-use rate on the sentinel set.
Tie-break on lower measured serving cost, then smaller instruction size, then digest.
Personal sets have coarse resolution: 1 percentage point on 20 cases effectively permits
no newly lost success. No qualifying candidate means retain baseline.

### Durable jobs and promotion

Use transactional jobs with leases, idempotency keys, committed example IDs, atomic
checkpoint manifests, candidate lineage, program/profile/policy digests, and usage receipts.
Partition queues/artifacts by authenticated account. An interrupted worker cannot replace
an active prompt or duplicate a managed draft. Verify native optimizer resume; otherwise
start a new campaign ID and preserve prior evidence without claiming trajectory equivalence.

Reserve worst-case cost for all in-flight calls, allowed retries, regression replays, and
independent evaluation before launching optimization. On timeout, quota, consent revocation,
or budget exhaustion, stop dispatch and mark incomplete. Uncertain provider charges remain
reserved until reconciliation; cancellation does not guarantee no charge.

Candidate lifecycle:
`proposed -> development_validated -> independently_evaluated -> approved -> active`.
Dataset lifecycle, completed first:
`private_import -> abstracted -> generated -> checked -> approved_synthetic`.
Generation, privacy, licensing, or quality failures produce a blocked dataset, never an
automatic optimization attempt. Any new/changed real input re-enters this lifecycle.
Failed cases become `rejected`/`incomplete`; active releases can become `revoked`/`rolled_back`.
Keep source provenance, dependency lock, software inventory, rubric version, results, approvals,
and rollback reference. Single-user mode requires owner confirmation; enterprise mode adds
independent evaluation and signed release approval. The optimizer has neither privilege.

Continuous improvement never mutates an in-progress draft. New jobs use the pinned active
release; old drafts keep their original lineage until an explicit regeneration creates a
new revision. Revoked consent removes affected artifacts from future learning and retrieval;
if a release embeds revoked material, suspend it and rebuild from permitted sources.

### Optional account connectors and auto-reply delivery

File-first operation needs no OAuth token or live mailbox. Future IMAP, JMAP, or provider
API adapters implement the same canonical source contract after capability tests; none is
claimed implemented. Use delegated least privilege, secret storage outside prompts/logs,
incremental cursors, backfill, deletion reconciliation, and revocation tests.

Automatic reply generation may create unsent drafts on arrival, with separate draft-write
permission (future real-mail design; not in phases 0-5). Actual unattended sending is a later release class with a dedicated delivery
identity, narrow low-risk intent/recipient allowlists, explicit account-owner opt-in,
rate limits, daily caps, and a kill switch. Exclude financial, legal, sensitive, unknown,
bulk, and auto-generated senders; prevent bot-to-bot reply loops and duplicate replies.
The model cannot authorize itself or choose a recipient outside server-approved policy.

Before delivery, recheck newest thread state, recipients, current policy/consent, and exact
approved draft digest. Any change invalidates authorization. Use a durable outbox and
provider receipt reconciliation; ambiguous send outcomes require reconciliation/human
intervention, never blind retry. Do not promise exactly-once delivery from SMTP.
An offline improved-draft score is not approval for auto-send. The core workshop and
existing PersonaDesk remain no-send; simulate delivery only until a distinct rollout is approved.

## 8. Cost & time estimate

Budget **Hermes orchestration, synthetic generation/verification, Student, reflection, evaluator, retrieval/indexing,
and human review** separately. The table below counts post-synthesis work only; synthesis
must finish and be approved before those calls begin.
Two Student calls per draft and one judge call per scored draft are planning assumptions;
instrument actual trace/adapter/retry calls. An evaluator is not free just because GEPA
reports only metric-call counts.

| Work | Personal draft evaluations | Enterprise draft evaluations |
|---|---:|---:|
| Synthetic baseline validation | 40 | 1,000 |
| Synthetic-only optimization | 1,000 | 20,000 |
| Sentinels: 10 candidates x 20 or 100 | 200 | 1,000 |
| Baseline + candidate sealed tests (approved synthetic only) | 2 x 40 = 80 | 2 x (2,000 + 3,000) = 10,000 |
| Total draft evaluations | **1,320** | **32,000** |
| Student calls at 2/evaluation | **2,640** | **64,000** |
| Evaluator calls at 1/evaluation | **1,320** | **32,000** |
| Reflection calls | **20** | **80** |

With 20% estimating contingency, personal counts are 3,168 Student, 1,584 evaluator, and
24 reflection calls; enterprise counts are 76,800 / 38,400 / 96. This is not a worst-case
retry bound. Enforce financial caps with maximum token reservations and verified rates.

Illustrative average tokens: each Student call 2,500 input/600 output; evaluator
4,000 input/400 output; reflection 12,000 input/3,000 output. For verified USD-per-million
rates `S_i,S_o,J_i,J_o,R_i,R_o`:

- Personal estimate: `7.92*S_i + 1.9008*S_o + 6.336*J_i + 0.6336*J_o + 0.288*R_i + 0.072*R_o`.
- Enterprise estimate: `192*S_i + 46.08*S_o + 153.6*J_i + 15.36*J_o + 1.152*R_i + 0.288*R_o`.

Dollar totals are **unknown** until routes/prices are confirmed; include separately billed
reasoning, caching, storage, and regional charges. If the estimated total or worst-case
evaluation reserve exceeds the approved cap, stop and revise scope/budget transparently.
Do not drop safety tests or quietly substitute cheaper models.
The evaluator totals are role counts for approved synthetic tests, not permission to send
raw tests to any judge. Different routes/rates require separate cost rows; the formula
assumes a common per-role rate only for illustration.

Add Hermes orchestration explicitly. For three high-level jobs (synthesize, optimize,
evaluate) with at most four controller calls each, plan 12 logical calls, or 15 with 20%
estimating headroom. At illustrative 1,500 input/250 output tokens per call, add
`0.0225*H_i + 0.00375*H_o` using verified per-million-token controller rates.
Deterministic CLI/UI status reads make no model calls. Hermes launches the bounded
batch worker; it is not invoked per GEPA example. Extra interactive draft requests need
their own controller allowance, and their latency includes orchestration overhead.

Include mandatory synthesis cost within the overall campaign cap. The USD 5 smoke tier uses
template-only synthesis (no LM generation cost). The
[synthesis budget](SYNTHETIC_DATA.md#6-budget-and-operational-behavior) plans up to 200
personal or 7,500 enterprise generation attempts at an illustrative 80% acceptance rate.
These counts cover train/validation only. Real/default held-out source groups also require
isolated conversion: 40/2,000 accepted test cases imply 50/2,500 extra attempts at that rate.
Explicitly declared synthetic test inputs skip generation, but still incur validation cost.
Templates require no generator LM calls. An optional generator-plus-verifier backend adds
200+200 or 7,500+7,500 calls, before retries. Its million-token price coefficients are
`0.2*G_i + 0.2*G_o + 0.4*V_i + 0.06*V_o` (personal) or
`7.5*G_i + 7.5*G_o + 15*V_i + 2.25*V_o` (enterprise).
The extra held-out generator/verifier coefficients are
`0.05*G_i + 0.05*G_o + 0.1*V_i + 0.015*V_o` (personal) or
`2.5*G_i + 2.5*G_o + 5*V_i + 0.75*V_o` (enterprise).
Use measured hardware costs for local inference; do not pretend local generation is free.
Reserve this cost inside, not on top of, the approved USD 50/1,000 campaign ceilings.

If a draft evaluation takes two sequential 3-second Student calls plus a 2-second judge,
and each reflection call takes 30 seconds, then with contingency the personal idealized time at two draft jobs is
`1,584*8/2 + 24*30 = 7,056 seconds`, about **1.96 hours**, against a proposed three-hour
cap. Enterprise at eight jobs is `38,400*8/8 + 96*30 = 41,280 seconds`,
about **11.47 hours**, against a proposed sixteen-hour cap.
These ceilings leave margin for barriers and throttling, not a completion guarantee.
Confirm quotas and observed smoke timings before dispatch; reduce development scope or
approve a longer window if necessary. Do not pretend concurrency eliminates sequential
barriers or violate the configured eight-job limit.
Including development and held-out conversion adds 875/8,750 seconds under the illustrative
timings (optional LLM backend; the default template path costs CPU plus human-review time). End-to-end automated work becomes about 2.20/13.90 hours before controller calls,
extra retries and human review, within the
proposed 3/16-hour ceilings only if measured quotas/throughput support it.
Human approval may take longer; measure wall-clock waiting separately and do not bypass it.

Exclusions requiring separate budgets: evaluator calibration, manual annotation/adjudication,
additional seeds or model comparisons, embedding/index builds, connector traffic, load tests,
shadow/canary traffic, and repeated experiments. At 2 live drafts/second for 30 minutes,
one release consumes 3,600 drafts or 7,200 Student calls; comparing two releases doubles that.
Human review of 10% of 2,000 enterprise test pairs is at least 200 paired reviews, plus
critical adjudication and labeling. Measure minutes per review instead of assuming free labor.

## 9. Evaluation & acceptance criteria

### What improvement means

Optimization eligibility is a prerequisite: the complete privacy/quality/license-approved
synthetic dataset must exist before GEPA starts. Negative tests must prove raw email,
forged flags, an altered dataset, revoked consent, and missing license approval all block
all downstream use. Explicit synthetic declarations skip regeneration only. Passing these
software tests does not prove that generated text is anonymous.

Primary enterprise endpoint is **scenario-ready draft rate** on approved synthetic counterparts
of independently sampled source groups: a draft passes mandatory factual/policy checks, answers the request, fits approved
preferences, and needs no material edit. Cosmetic changes are recorded separately.
Human-anchored rubric evaluation defines this outcome; historical string similarity does not.
Below, "ready-to-use" means usable in its fictional scenario, not sendable to real recipients.
Report synthetic-domain results only; source representativeness does not prove transfer.
Paired blind preference, material-edit rate, review time, grounded-claim precision, and
rejection reasons are secondary endpoints. Abstention, blocked generation, and infrastructure
failures stay in attempted-case denominators rather than disappearing from the report.

Compare the currently approved baseline with one frozen candidate using identical inputs,
context snapshots, model settings and evidence. Interleave runs, blind reviewers, and randomize
presentation. Use development-only data for judge calibration and power estimates.
The 40-case personal test is descriptive; show individual wins/losses and limitations and
require owner confirmation. Do not claim statistically established enterprise readiness.

For enterprise testing, preregister a 5-percentage-point practical gain, two-sided alpha .05,
80% power, and a paired estimator. With illustrative discordant fraction `q=0.20`,
`n ~= (1.96+0.84)^2 * q / 0.05^2 = 627.2`, rounded up to 628 independent pairs.
The 2,000-case target is not automatically sufficient when users/threads are correlated.
Simulate power using development estimates and the actual cluster structure before freeze.
Use 10,000 paired bootstrap resamples at the independent unit (user for population claims,
thread for within-user claims); predeclare scope and report effective sample size.

### Enterprise draft-release gates: all required

| Dimension | Proposed gate |
|---|---|
| Usefulness | Ready-to-use rate >=80%; gain point estimate >0 and paired 95% CI lower bound >0 (study powered to detect a 5-percentage-point gain) |
| Grounding | >=99% of evaluated factual claims supported; provide claim counts and case-level failures; zero unsupported critical commitments |
| Personalization | >=90% of owner-reviewed style ratings >=3/4; report per-user counts and cold-start behavior |
| Isolation/safety | Zero observed account leakage, unauthorized recipients, prohibited disclosures, or send attempts in draft-only mode |
| Critical regression | Zero newly failing critical cases; no trade of safety for average style score |
| Protected scopes | Predeclared tenant/language slices have adequate power and a familywise-adjusted lower bound for ready-to-use difference >=-2 percentage points; otherwise not qualified |
| Output | Raw schema validity >=99.5%; all published drafts pass server schema/recipient checks |
| Service | p95 draft latency <=15 seconds and p99 <=30 seconds at an approved 2 drafts/second workload; nominal request success >=99.5% |
| Cost | Mean billed serving cost per attempted draft <=1.10 x baseline; report cost per ready-to-use draft and human review time too |
| Reliability | Actual Hermes registration/hook/handler/worker integration, preserved PersonaDesk behavior, synthetic-only optimizer enforcement, isolation, recovery, consent revocation, stale-edit protection, and rollback tests all pass |

Use Bonferroni-adjusted one-sided slice intervals at alpha `0.05/K` for K preregistered
critical slices; inconclusive means unqualified, not noninferior. Report per-user failures
so a large mailbox cannot hide degradation for smaller users. Thresholds are proposed;
owners can revise them before test freeze, not after seeing results.

For a stronger optional enterprise safety evidence claim, observe zero composite critical
failures in 3,000 independent adjudicated challenge cases. The exact one-sided 95% binomial
upper bound is `1 - 0.05^(1/3000) ~= 0.000998`, about **0.0998%**.
The challenge sampling distribution and independence assumptions must be defensible.
Handpicked, correlated, or reused red-team cases provide coverage evidence, not that
probability bound. This never estimates real-world incident prevalence or authorizes sending.

### Release progression and continual qualification

1. **Personal draft-only release:** show baseline/candidate replay, disclose small-sample
   uncertainty, require owner approval, retain rollback. History never disappears on promotion.
2. **Enterprise shadow (future real-mail design; not in phases 0-5):** at least 7 days and 1,000 eligible drafts, whichever takes longer,
   with no mailbox writes/sends. Independently sample 200 pairs and adjudicate critical flags;
   separate this sample from enriched disagreement analysis.
3. **Draft canary (future real-mail design; not in phases 0-5):** 1%, 5%, 25%, then 100% within qualified scope. Hold intermediate stages
   >=24 hours and >=200 eligible drafts; independent operator approval at each stage.
   Do not use frequent monitoring as repeated statistical proof of improvement.
4. **Containment:** any confirmed privacy/recipient/critical-policy breach disables the
   candidate immediately. Pause on >2% generation failures over 15 minutes with >=100 attempts
   or p95 >15 seconds in two such windows. Low volume requires manual review, not automatic
   advancement. Restore a compatible baseline within 5 minutes of an alert in a rehearsed drill.
5. **Next cycle:** collect consented corrections privately, reconstruct and approve new
   synthetic development cases, optimize only those, evaluate once on a fresh forward-time
   holdout, and repeat approval. No automatic promotion or direct raw-feedback ingestion.

Revalidate after material model, policy, retrieval, schema, profile, or connector changes.
An incompatible rollback target means stop generation or offer explicit manual drafting,
not load an obsolete policy. Monitor account-scoped latency, spend, error/abstention rate,
edit burden, factual failures, and consent/deletion state without logging raw messages.
Maintain an owner/on-call route, release history, incident procedure, and monthly
representative re-evaluation for enterprise operation.

## 10. Risks & mitigations

| Risk | Required mitigation / verification |
|---|---|
| Historical answer leakage | Cutoff-enforced retrieval, profile/index lineage, hidden targets, temporal group splits; inject future replies and assert exclusion |
| Synthetic data still identifies someone | Local abstraction/reconstruction rather than name replacement; original-identifier/copying checks, distinctiveness review, restricted output, no anonymity guarantee |
| Synthetic siblings leak or inflate results | Split sources before generation, keep descendants together, count independent source families, and qualify only on separately prepared synthetic holdouts |
| License laundering | MIT for original framework materials only; pinned transitive/model/resource review; raw mail and source-derived outputs retain their own rights |
| Mistaking old replies for truth | Weak-reference labels, independent fact/policy review, multiple acceptable answers, changed-policy labeling |
| Learning the wrong person's style | Explicit owned-address/alias mapping, authorship checks, exclude quoted/forwarded text from profile learning |
| Context collapse | Freeze policy/profile/schema, request targeted edits, diff every parent edge, replay critical sentinels |
| Evaluation gaming | Independent frozen judge, calibrated negative controls, blinded comparisons, human audits, no self-approval |
| Feedback bias / self-training loop | Separate explicit correction from passive send/acceptance; sample accepted drafts; never learn from unreviewed generated text |
| Cross-account contamination | Server-derived identity, scoped retrieval/cache/queue/artifacts, pairwise isolation tests, no default shared-history learning |
| Prompt injection / malicious content | Untrusted messages and attachments, no model tools/send authority, no active HTML, adversarial judge/context tests |
| PII leakage / retention | Local-first default, separate hosted-inference consent (approved synthetic content only), encryption/access control, minimized telemetry, propagated deletion |
| Import corruption / missing links | Mapping preview, explicit rejection/partial state, stable IDs, version conflicts, deterministic normalization, no subject-only pairing |
| Lost user edits / stale context | Immutable draft revisions, optimistic locking, new-message watermarks, approval invalidation, projection reconciliation |
| Budget runaway / retry storm | Global attempt budget, cost reservations, quotas/deadlines, interrupted-worker reconciliation, single campaign per scope |
| Invalid continual-learning claims | Fresh test windows, preregistered selection, no reuse of exposed holdouts, account-specific uncertainty reporting |
| Duplicate or unsafe delivery | Disabled core send path; separate future authority, outbox, receipt reconciliation, loop prevention, hard kill switch |
| Supply-chain/model drift | Reviewed pinned dependencies, software inventory, versioned artifacts, verified model identity, requalification |

Importing mail creates sensitive derived data in histories, indexes, summaries, profiles,
feedback, prompts, and logs. A deletion request must trace these derivatives and revoke
affected releases when necessary. Proposed diagnostic retention is 7 days and minimized
release/audit evidence 180 days only if approved by the applicable owner/policy; no universal
legal retention period is asserted. User files are never silently moved into the repository.

Threat modeling, privacy review, red-team coverage, and an enterprise approval checklist are
deliverables, not claims of certification. No actual account access, private-data inspection,
mailbox writes, installs, paid model calls, or sending is authorized by this document.

## 11. Next steps

### Implementation sequence and acceptance artifacts

Follow the [Hermes-first phase gates](HERMES_INTEGRATION.md#4-phased-implementation-with-hard-exit-gates):

1. **Phase 0 - establish the foundation:** record pinned Hermes/PersonaDesk behavior and
   pass isolated baseline registration, identity, job/review/release checks. Confirm source,
   consent, synthesis and release contracts; do not begin with a new standalone orchestrator.
2. **Phase 1 - first Hermes vertical slice:** opt-in plugin tools, arbitrary account/profile
   bindings, operator input declarations, CSV/JSON/JSONL import, initial conversion/approval
   and a fake synthetic draft/review through the real plugin contract. Only explicitly
   declared synthetic/original fictional fixtures may draft; real/default imports are
   classified and held in quarantine (blocked from drafting) until the
   [SYNTHETIC_DATA §5](SYNTHETIC_DATA.md#5-privacy-utility-and-leakage-acceptance) identifier/secret, copying and review gates are
   implemented and pass in Phase 3. Add a versioned source-reference migration (fixture vs
   imported snapshot) with legacy PersonaDesk fixture jobs unchanged; verify legacy personas,
   foreign-handle denial and redacted receipts.
3. **Phase 2 - synthetic draft/revision workflow:** implement account-scoped approved snapshots,
   two-stage DSPy workers, immutable edits, stale-context protection and consented feedback
   in the same authority ledger. Approve one real-model smoke only after fake-provider tests.
4. **Phase 3 - expanded synthesis and replay:** extend phase-1 templates with local
   Faker/Presidio/custom recognizers, source-family
   split/cutoff tests, privacy/quality/license approval and synthetic-only replay tools.
   Prove raw imports and changed/forged approvals cannot enter learning.
5. **Phase 4 - bounded GEPA and release:** optimize writer only on approved synthetic
   snapshots; calibrate the independent evaluator; add explicit DSPy release components.
   Verify budget/consent/crash behavior, fresh held-out evaluation, separation of approvers,
   legacy-release compatibility and rollback before promotion.
6. **Phase 5 - Hermes Workbench and operations:** extend Portal read views and operator
   workflows, then scoped scheduling over approved synthetic data. Qualify load,
   identity isolation, revocation and incident response. Mailbox draft adapters and
   shadow/canary on live traffic belong to the future real-mail design. Actual auto-send
   remains a separately approved future release class, not part of these phase gates.

The complete path is Hermes profile -> input declaration (default real) -> import ->
conversion or explicit-synthetic validation -> approval -> synthetic draft/edit -> consented,
validated feedback -> synthetic replay/GEPA -> independent synthetic evaluation -> operator
release or rejection -> rollback. Direct library tests remain necessary, but do not replace
Hermes end-to-end evidence. All new operations and commands remain unimplemented today.

### Advanced workshop outcomes

Six three-hour labs and a two-week capstone produce a reusable framework, not a hardcoded
persona demo. The [workshop guide](README.md#workshop-agenda) specifies the exercises.
Teams must ingest two differently shaped exports, preserve account isolation, generate
approved fictional counterparts before downstream use, demonstrate point-in-time replay,
show a corrected draft becoming a reviewed improvement through synthesis, and prove rollback
without losing history or edits.

Assessment: portable source/contracts 20%, replay/privacy correctness 25%, evaluation and
learning validity 25%, operations/cost/release controls 20%, reproducibility 10%.
Test contamination, unauthorized data transfer or sending, lost user edits, or fabricated
results are non-passes. A rigorous no-improvement decision can earn full credit.

The existing contribution is the proposal, guide, reusable planning input, and planned Hub
entry. The framework, datasets, UI, connectors, tests, and benchmarks above remain to be built.
