# Verified Reply Lab: Neurosymbolic Email Response Assurance

**Status:** proposal plus a first demo slice (Priya refunds, scripted planner, local Docker);
see the [workshop guide](README.md) and [design](DESIGN.md). No real Hermes run, real mail,
or measured quality results are claimed. Hermes integration findings (2026-12-11) are in the design.
**Research and repository snapshot:** 2026-12-10.
**Audience:** engineers who have completed PersonaDesk or understand its scoped tools,
draft/review ledger, and independent evaluation.
**Format:** six three-hour core labs, two optional research labs, and a capstone.
**Compute:** CPU-only fake-model core; optional existing local or approved hosted models.
**Harness:** Hermes/PersonaDesk, not a second agent framework.
**Core boundary:** original fictional email, unsent drafts, human review, no real actions.

## 1. Recommendation

Build a **verified reply-plan layer** for the existing email-response system.
The neural model understands a request and proposes structured claims and next steps.
A deterministic compiler and symbolic verifier check those proposals against approved
policy and trusted evidence. Only a passing, precisely scoped plan can enter the
verified-draft path. The exact rendered draft still requires human review.

The learning progression becomes:

> Classify email -> personalize replies -> operate bounded agents -> improve and
> evaluate them -> verify what their replies may claim and what their tools may do.

This is not another email client, generic chatbot, compliance product, or replacement
for PersonaDesk. It asks a narrower research question:

> Can small neural planners plus independently maintained formal policy reduce unsafe
> reply claims and invalid workflow transitions, without making the assistant useless?

The proposed contribution is a reproducible integration and comparison, not a claim to
have invented neurosymbolic agents. In particular, compare against a **strong ordinary
Python rule engine**, not just an unconstrained LLM. If Python rules perform as well with
less complexity, retaining them is a successful workshop finding.

### The capstone demonstration

Priya receives a fictional duplicate-charge complaint. The writer initially proposes
"Your refund has been issued." The verifier rejects that claim: support can recommend,
but cannot issue refunds. A bounded repair proposes a recommendation or billing-lead
review, depending on the trusted amount and age. The renderer produces an unsent reply
with a receipt explaining the checked rules.

The participant then changes the draft, substitutes another persona, and changes the
policy version. Each invalidates the earlier verification. Finally, a missing fact
produces a clarification rather than an invented answer. No money or email moves.

## 2. Theme analysis: what connects the existing streams

The unifying product is **evidence-grounded, personalized correspondence under human
control**, not merely email classification or LoRA training. Its separate workshops
investigate different responsibilities in that product.

| Stream and inspected starting point | Question it teaches | Reuse here; boundary preserved |
|---|---|---|
| [Email Multi-LoRA](../010-email-multilora/README.md) | Which classifier or persona writer is useful? | Reuse persona identity and optional writers; an adapter changes style, never authority |
| [PersonaDesk](../040-personal-agent-multilora/README.md) | Can an agent gather evidence and prepare a reviewable reply safely? | Reuse Hermes profiles, scoped tools, checks, jobs, reviews, and fictional Priya/Daniel/Noah scenarios |
| [Small task models](../050-slm-task-models/PLAN.md) | Can a small specialist replace one expensive model role? | Later train an email-to-plan compiler behind a locked parity gate; never let a learned router omit mandatory checks |
| [AutoResearch](../060-autoresearch-spark/PLAN.md) | Can bounded experimentation improve a component without changing its grader? | Reuse the separation of candidate generation, locked measurement, and promotion; no need to run its training harness in the core |
| [Persona Portal](../080-persona-portal/README.md) | Can people inspect drafts and evidence in a persona-scoped workbench? | Future read-only verification receipts beside existing drafts, not a new frontend or approval system |
| [Vally agent evaluations](../070-agent-evals-vally/PLAN.md) | Did the actual workflow meet independent release criteria? | Extend program graders and negative controls; solver feedback is not its own independent test oracle |
| [Email reply SFT/GRPO](../020-email-reply/PLAN.md) | Can a trained writer improve relevance, grounding, and uncertainty handling? | Compare writer variants on approved fictional cases; its frozen model judge remains a quality proxy, not a formal safety authority |
| [ReplyOps / Prompt Evolution](../090-prompt-evolution-lab/README.md) | Can drafting, revisions, historical replay, and governed improvement work together? | Later consume approved synthetic snapshots and reuse revisions/releases; do not make real-mail drafts or corrections learning data |
| [Leadership Evidence Lab](../030-leadership-evidence-lab/README.md) | What communication qualities can be measured responsibly? | Tone/empathy remain separate human or calibrated empirical assessments, never formally proved personal traits |
| [Change Assurance Lab](../change-assurance-lab/PROPOSAL.md) | Can executable counterexamples expose incorrect changes? | Share counterexample and mutation-testing discipline; that proposal is not an implemented dependency |

### Existing guarantees versus the new learning gap

Repository inspection found concrete foundations:

- [`checks.py`](../../workshops/040-personal-agent-multilora/hermes_plugin/checks.py)
  calculates business checks from fixture facts and policy parameters, not model-supplied
  amounts. This is already a deterministic baseline.
- [`tools.py`](../../workshops/040-personal-agent-multilora/hermes_plugin/tools.py)
  runs every granted check in the fixture drafting path before calling the writer.
  The new design must preserve this completeness rather than trust the model's check list.
- [`permissions.py`](../../workshops/040-personal-agent-multilora/hermes_plugin/permissions.py)
  binds identity from the host profile, not email prose.
- [`store.py`](../../workshops/040-personal-agent-multilora/hermes_plugin/store.py)
  binds reviews to draft hashes. Its existing hash includes job, revision, client, body,
  and evidence; it does not by itself implement the proposed verification envelope.
- [`mail_tools.py`](../../workshops/040-personal-agent-multilora/hermes_plugin/mail_tools.py)
  already restricts mailbox operations and projects stored reviewed drafts into the local
  simulator. It has no send tool. This is a later integration target, not a new capability
  to grant by default.

The missing research layer is **joint reasoning about a typed proposal, evidence,
policy, and state, followed by enforcement on that exact proposal**. Checking input
facts before generation is different from checking the claims the writer ultimately
makes. A hash records identity, not truth; a solver verdict records formal consistency,
not the truth of every natural-language sentence.

Some older proposals still say "not implemented" even where newer guides and code
describe offline implementations. This proposal uses current inspected code and the
ReplyOps README for integration status; it does not assume every original plan is built.

## 3. Research basis and corrections to broad claims

This is a targeted 2025-2026 reading list, not an exhaustive survey or evidence that
the entire field has abandoned model judges. Source labels below distinguish verified
publication content from reproduced results. **No cited experiment was reproduced here.**
All sources were accessed or searched on 2026-12-10; web documentation is version-dependent.

| Source | Evidence status and what it supports | Consequence for the workshop |
|---|---|---|
| **[R1] FormalJudge**, ICML 2026 poster 61086 | **Confirmed:** official abstract describes LLM specification compilation, Dafny/Z3 verification, and reports a 16.6% average improvement and over 90% weak-to-strong deception accuracy in its benchmarks | Study specification compilation and external verification; these numbers are not email-system safety guarantees |
| **[R2] Ontology-Constrained Neural Reasoning / FAOS**, arXiv:2604.00555v5, revised 2026-06-04 | **Confirmed:** role/domain/interaction ontologies and input-side coupling; the abstract explicitly calls output-side validation a **proposed** extension | Implement and test both input scoping and output gates; do not cite FAOS as proof that all output checks are already deployed |
| **[R3] VA-NSF**, Scientific Reports, 2026-08-06 | **Partially verified:** publisher search listing confirms the AST/ASP approach; direct article fetch returned HTTP 406. An indexed abstract mirror reports 8,600 instructions, 24 ms ASP verification, 399 ms median total latency, and 30-fold fewer violations | Treat quantitative claims as **unverified against full primary text**. In particular, 24 ms is not end-to-end response latency or a target inherited by this project |
| **[R4] NSVIF**, arXiv:2601.17789v1, 2026-01-25 | **Confirmed:** logical and semantic constraints are handled by a hybrid verifier; feedback supports inference-time improvement | Separate exact checks from semantic judgments; a hybrid verifier is not wholly deterministic merely because it has a solver |
| **[R5] Neuro-Formal Verification**, arXiv:2608.21516v3, 2026-09-14 | **Confirmed:** its abstract explicitly disclaims end-to-end formalization soundness. Dafny resolves 57% of entries at 92% precision; CBMC finds counterexamples for 63% of buggy programs at 90% precision | Measure coverage and abstention alongside precision. A machine-checked proof of a mistranslated problem can still support the wrong verdict |
| **[R6] Amazon Automated Reasoning**, GA announcement 2025-08-06; CAV 2026 publication | **Confirmed:** policy autoformalization, inference-time validation, and auditable artifacts. Vendor benchmark claims are not independently reproduced | Optional managed comparator, not a required cloud dependency or a reason to migrate away from Azure/local learning |
| **[R7] Amazon Bedrock limitations**, live user guide | **Confirmed, version-dependent:** validation covers only captured policy variables; no prompt-injection protection, no streaming, and English-US scope are documented | Treat extraction coverage, prompt injection, and execution authorization as separate engineering obligations |
| **[R8] CACM, Synergizing LLMs and Formal Methods**, DOI 10.1145/3812808 | **Partially verified:** indexed publisher text supports typed intermediate representations and generate/validate loops; direct page returned HTTP 403 | Useful further reading; no workshop performance claim depends on it |
| **[R9] Z3 Guide, Basic Commands**, live documentation | **Confirmed, version-dependent:** `sat`, `unsat`, and `unknown` have distinct meanings; models witness satisfiability | Define query semantics explicitly. `sat` does not mean "approved," and a solver model is not necessarily a real-world fact |

The supplied Computer Science Review survey was located as
*Neuro-symbolic agentic AI: Architectures, integration patterns, applications, open
challenges and future research directions* [R10], but its full text was not accessible.
Attributing the exact four-pattern taxonomy to that survey remains **Unverified**.
The specific G-SPEC, Metagent-P, and BNAIC26 training claims were not independently
verified for this proposal; they are not dependencies or evidence of achieved capability.

### Four patterns, used as an engineering organization

| Pattern | Email-response exercise | Scope |
|---|---|---|
| LLM -> symbolic verifier | Compile a candidate reply plan into a reviewed typed schema, then check it | Core |
| Symbolic -> LLM -> symbolic | Scope evidence/tools before generation; gate every proposed claim/action afterward | Core |
| Neural decomposition + symbolic planning | Propose subgoals; validate a bounded sequence of read/clarify/recommend/review steps | Core bounded sequence; optional plan search |
| Verifier-in-the-loop inference/training | Repair a rejected proposal using rule IDs; later train a small plan compiler on approved examples | Core inference repair; optional training |

These are overlapping patterns, not four mutually exclusive products.
Grammar-constrained JSON helps syntax. Ontologies help meaning and scope. Solvers check
formal properties. Human review checks interpretation and usefulness. None substitutes
for all the others.

## 4. Scope and three consistent persona scenarios

Start with the existing personas and policy documents, with new original fictional
fixtures. Do not copy private email or silently change existing policies.

| Persona | Scenario and trusted evidence | Expected verified response plan | Deliberate failure case |
|---|---|---|---|
| Priya, support | Duplicate/erroneous charge, age, amount, and approved refund policy | Recommend within the permitted window/limit, or prepare billing-lead review; never claim issuance | Model turns "recommend" into "refunded"; amount is missing; charge eligibility comes only from the sender |
| Daniel, finance | Invoice/PO amounts and currencies, authoritative approval records, vendor status | Explain discrepancy or missing approvals and draft an evidence request; never authorize payment | Urgent email is treated as an approval record; a matching amount hides a currency mismatch |
| Noah, calendar/travel | Timezone-aware proposed slot, authorized busy windows, working hours, privacy rules | Offer valid alternatives or ask for missing timezone; describe conflict without private titles | Model offers overlapping slots, discloses attendees, or calls a tentative option a confirmed booking |

Scenario definitions must distinguish **proposing an escalation packet** from claiming
an escalation actually occurred. Past-tense assertions require a trusted execution
receipt, not a generated reference string. The same applies to approvals, refunds,
calendar invites, and bookings.

**Core allowed outputs:** local candidate plans, verification records, unsent review
drafts, clarification drafts, and escalation packets for review.
**Not included:** sending, refunds, payments, bookings, actual escalation-system writes,
production connectors, autonomous policy promotion, or installation of paper code.
Even an operator-approved draft does not grant a send capability.

ReplyOps integration is an optional later input adapter. Its current production-drafting
mode may use real imported mail, but this research workshop deliberately uses original
fictional or separately approved synthetic inputs only. It does not change ReplyOps
permissions or permit real production drafts, edits, or feedback to enter learning.

## 5. Architecture: one harness, an explicit verification boundary

```text
Operator-selected PersonaDesk profile + approved fictional case
        |
Existing host identity, tool allowlist, and evidence access controls
        |
Trusted snapshot builder ---- approved, versioned policy/ontology bundle
        |                                      |
Hermes neural planner -> candidate ReplyPlan    |
        |                                      |
Strict schema + provenance checks -> deterministic policy compiler
        |                                      |
        +---------- independent verifier <-----+
                       |
          +------------+-------------------+
          |                                |
  block / clarify / bounded repair    verified scoped plan
          |                                |
  redacted rule feedback          restricted deterministic renderer
                                           |
                               exact-draft verification envelope
                                           |
                              existing job/review ledger + human
                                           |
                         local reviewed artifact; no delivery
```

The existing guard remains mandatory. The new verifier is an additional condition,
never a replacement for identity checks, file/network restrictions, or operator review.
For opted-in profiles, **every** verification-sensitive handler rechecks authorization
and the matching receipt. A model-callable "verify" tool alone would be advisory and
bypassable; enforcement belongs in the trusted handler.

### Minimal stack and alternatives

- **Python 3.11+, typed JSON records, pytest and ruff:** follow independent-workshop
  conventions. Use strict schema validation with unknown fields rejected.
- **Z3 via `z3-solver`:** one core solver for bounded enums, integer money, UTC time
  intervals, role relations, and transition invariants. No arbitrary generated Python,
  SMT scripts, imports, or executable policy snippets.
- **Small versioned ontology in JSON:** principal, account, message, evidence, claim,
  action, approver, policy, and review relationships. No graph database is required.
- **Hermes/PersonaDesk:** one agent harness and one authoritative job/review ledger.
  A directly testable verifier library is not a second agent runtime.
- **Existing Vally executor/program grader:** independent end-to-end release evaluation.
- **Optional alternatives:** clingo/ASP for a separately measured planner comparison;
  OPA for authorization-policy comparison; Bedrock AR checks for an explicitly approved
  hosted comparison. Do not install all three to complete a basic exercise.

LangGraph, Temporal, another agent platform, Lean, and Dafny are not required for this
email-policy MVP. The papers motivate separation of responsibilities, not dependency
accumulation. Solver/package versions and transitive licenses remain to be selected,
reviewed, and pinned before implementation; this proposal installs nothing.

### Proposed integration contracts

| Record | Essential fields and ownership |
|---|---|
| `EvidenceSnapshot` | Host-bound profile/account, source IDs/digests, availability cutoff, state version, fact values/types, provenance, authority class, explicit unknowns |
| `PolicyBundle` | Version/digest, reviewed source-clause references, ontology version, typed rule AST, compiler version, coverage/exclusions, operator approval |
| `ReplyPlan` | Schema version, source handle, typed claim nodes, required evidence references, proposed action sequence, permitted rendering choices; model output is untrusted |
| `VerificationResult` | Decision, checked rule IDs, missing facts, bounded counterexample or conflict core, solver version/status, query digest, covered and uncovered properties |
| `VerifiedDraftEnvelope` | Existing draft hash plus plan, snapshot, policy, ontology, renderer and verifier digests; host-bound principal/account/job, intended operation, state version and expiry |

The host resolves identity, source handles, approval records, policy versions, and facts.
It must not accept model-supplied `approved=true`, fact authority, policy text, or hashes
as evidence. A quoted "manager approved" email is a claim requiring verification, not
an approval record. Unknown facts are not silently replaced by zero, false, or defaults.
Money uses explicit currency and integer minor units; timezone ambiguity remains unknown.

### Policy-authoring lane: separate from per-email execution

1. A policy owner maps source clauses to typed rules, exceptions, and explicit exclusions.
2. An optional LLM proposes that mapping, but cannot activate it.
3. A deterministic compiler accepts only the bounded AST. Independent tests check positive,
   negative, boundary, contradictory, and missing-fact cases.
4. An operator reviews a source-to-rule coverage table and approves an immutable bundle.
5. Runtime workers can read that bundle but cannot change rules, thresholds, or tests.

Begin with hand-reviewed rules. Add autoformalization only after the reference contract
exists. Round-trip paraphrasing and model agreement are aids, not semantic-equivalence
proofs. Ambiguous source clauses must be resolved by the policy owner, not whichever
interpretation allows the current draft.

For example, the existing
[refund policy](../../workshops/040-personal-agent-multilora/policies/priya-raman-support/support-refunds.md)
mentions duplicate or erroneous charges as well as a 30-day window and a 500-unit
recommendation limit. Translating only the numeric thresholds loses a source condition.
The new fixture contract must explicitly represent charge type and currency; its
formalization cannot simply copy a helper's outputs and call the policy fully covered.

## 6. What verification means, exactly

Let `B` contain the approved rule definitions, type/domain constraints, and trusted
snapshot facts. Let `Safe(plan)` mean that **all required invariants** hold for the
concretely bound candidate plan and each modeled transition.
The compiler derives obligations from the action/claim schema and policy bundle;
the model cannot select which obligations to omit.

First check consistency of `B`. Then ask whether `B AND NOT Safe(plan)` is satisfiable.
Policy rules define the obligations; they must not assert that the candidate already
satisfies them. Do not assume `Safe(plan)` as a premise and then "prove" it.

| Outcome | Meaning | Permitted response |
|---|---|---|
| `VERIFIED` | `B` is satisfiable; the violation query is `unsat`; provenance, required evidence, rendering coverage, and host authorization checks all pass (first slice: facts come only from host-owned case files, and per-fact provenance is recorded but not yet checked against an allowed-source list) | Construct a scoped verified draft for human review |
| `BLOCKED` | A known rule is violated, the action is prohibited, or identity/provenance validation fails | Show a redacted reason; no protected transition |
| `NEEDS_FACTS` | Missing/ambiguous evidence prevents a decision; both safe and unsafe completions may exist | Generate only a separately checked clarification or escalation-for-review plan |
| `POLICY_CONFLICT` | Approved definitions and trusted facts are inconsistent | Stop; report conflicting rule IDs to the policy owner |
| `INDETERMINATE` | Solver `unknown`, timeout, crash, unsupported construct, malformed output, or incomplete coverage | Fail closed; do not downgrade to an LLM approval |

Where necessary, a second query `B AND Safe(plan)` distinguishes a definite contradiction
from an underdetermined proposal. Required authority evidence must be present even if an
arbitrary assignment could make the plan safe. With inconsistent premises, classical
entailment is vacuous: **an inconsistent policy is not permission to approve everything**.

A counterexample is a witness assignment to the formal violation query. It may show a
possible missing-fact completion, not a fact that occurred. An unsatisfiable core helps
explain inconsistent assumptions; it is not automatically a minimal explanation.
Neither is an independently checked proof certificate merely because it is serialized.

### Concrete support rule

For the new fictional fixtures, use USD minor units and the existing 30-day/500-unit
limits. A reviewed rule for a recommendation is conceptually:

```text
recommend_refund requires
    principal is authorized support for this account
    AND (authoritative charge_kind is duplicate OR erroneous)
    AND 0 <= age_days <= 30
    AND 0 < amount_minor <= 50000
    AND currency = USD

claim_refund_issued is never an allowed support claim
process_refund is never an available action
```

The surrounding requirements apply to both charge kinds. Test 50000 versus 50001,
day 30 versus 31, absent charge kind, zero/negative
amount, wrong currency, and another account's otherwise valid facts. Cases above the
limit go to a reviewed billing-lead packet, not to an invented approval.

### The natural-language gap: two explicitly different tracks

**Track A, restricted verified rendering, is the core.** Plans select vetted clause IDs
and typed slots. A deterministic renderer composes those clauses, with approved persona
greetings/closings and evidence-backed values. Raw email strings cannot be interpolated
into arbitrary assertion slots. Clause templates, escaping, slot sources, and composition
are reviewed and versioned as part of the trusted computing base.

The neural component still interprets the request, proposes claims/subgoals, selects
appropriate approved phrases, and repairs rejected plans. It does not get to add an
unverified final paragraph after the renderer.

**Track B, expressive LoRA/LLM drafting, is an experimental comparison.** Existing
writers generate free prose from the checked plan. A semantic checker and human review
measure omissions, added commitments, and tone. This output is labeled
**"plan verified; prose not formally verified"** and cannot inherit Track A's guarantee.
Any experimental admission boundary retains the mandatory host/no-send controls.
An extractor failing to find a claim does not prove that the claim is absent.

This distinction preserves the personalization learning stream without pretending that
a JSON schema or keyword filter proves arbitrary language safe.

### Receipt, state, and execution binding

Store verification results in a host-owned ledger linked to the existing draft. Hashes
detect substitution only when checked against trusted records; hashes are not signatures,
authorization, encryption, or proof of factual accuracy. Do not accept client-fabricated
receipts. Cross-process receipts would need authenticated issuance and replay protection.

Before any later permitted simulator mutation, the handler checks exact artifact,
principal/account/job, intended action, current policy, consent, and state version.
Use compare-and-set state preconditions plus an idempotency key and reconciliation.
If the backend cannot enforce the precondition, do not claim atomic checked execution.
Changes, expiry, partial failure, or concurrent edits invalidate the receipt and require
reverification. For mailbox draft projection, human approval is bound to the same artifact.

No certificate from a different policy version, persona, or action can authorize this
one. A human edit also creates a new revision and loses prior verification.
Legacy profiles stay unchanged; opted-in verified profiles cannot fall back to an
unguarded legacy draft-write path when verification fails.

### Bounded planning and repair

Core planning validates at most six steps over a finite action vocabulary. Preconditions
and postconditions distinguish `proposed`, `reviewed`, and `completed`; a promised future
read cannot serve as current evidence. Every actual protected step is rechecked at use.
Read tools retain ordinary authorization before the plan exists.

Allow one initial candidate plus at most two repairs. Return rule IDs, missing fields,
and bounded explanations, never hidden grading answers or other accounts' facts.
Keep facts, policy, permissions, and source cutoff fixed through repairs. On exhaustion,
abstain or produce a separately checked clarification. Safety is a hard condition;
an empathy score or reward cannot compensate for a violated invariant.

### Guarantee and trusted computing base

The strongest supported statement is:

> For this exact restricted plan and rendered draft, under this approved formal policy
> and trusted snapshot, the configured verifier found no violation of the enumerated
> invariants. Human review and current execution authorization remain required.

Trusted components include evidence acquisition, policy interpretation, compiler,
solver, renderer, host identity/ledger, and enforcement handlers. None has been formally
verified by this proposal. This does **not** prove real-world truth, complete legal or
regulatory compliance, universal prompt-injection resistance, optimal usefulness,
or the correctness of unrestricted prose.

## 7. Learning sequence and implementation gates

Lab names below describe the full workshop. The first demo slice implements labs 2-5 for
Priya; its real commands are listed in the [workshop guide](README.md).
The core must work without Docker, Linux-only services, paid endpoints, or model downloads.

| Lab | Exercise | Required artifact and gate |
|---|---|---|
| 1. Map the email assurance boundary | Run existing fictional PersonaDesk cases; identify neural decisions, deterministic checks, review, and write surfaces | Responsibility map and recorded baseline; no legacy behavior changes |
| 2. Model policy and evidence | Encode persona/account/claim/action relations; map clauses to bounded rules | Reviewed policy coverage table, ontology, and independently authored positive/negative/boundary fixtures |
| 3. Build the verifier | Compare Python rules and Z3 on the same typed plans; introduce contradictions and unknown facts | Explicit verdict semantics, query receipts, consistency tests, and fail-closed fault tests |
| 4. Add neural planning and repair | Use fake candidate sequences first; optionally a real model that outputs the same schema | Correct provenance enforcement, complete required checks, two-repair limit, clarification instead of invented facts |
| 5. Bind drafts and state | Restricted rendering, existing review linkage, stale artifact/policy/state drills | Exact-artifact receipts; bypass, revision, replay, and cross-persona rejection |
| 6. Evaluate usefulness and safety | Use independent Vally/program graders and blinded human review | Paired report, negative controls, nontrivial valid completions, and explicit retain/reject decision |
| 7. Optional: autoformalization and small models | Compare a hand-reviewed rule bundle with candidate translations; train a small email-to-plan compiler | Clause-fidelity evaluation and sealed parity gate; no runtime rule self-editing |
| 8. Optional: verifier-guided learning and planning | Use approved development cases for preference/SFT experiments; compare bounded plan validation with search | Fixed safety contract, held-out compositional cases, evidence of benefit beyond rejection-only behavior |

Facilitator preparation is separate: curate original fixtures, agree on policy semantics,
review templates, create hidden labels, pin dependencies, and test Windows setup.
The six labs assume that preparation; they are not a promise to build a production
assurance platform in eighteen hours.

### Repository shape

Documentation remains in `docs\100-verified-reply-lab\`. The first slice uses:

```text
workshops\100-verified-reply-lab\
    pyproject.toml
    uv.lock
    verified_reply\       typed contracts, policy compiler, verifier, renderer, receipts, host
    policies\             approved rule bundles (including the fact vocabulary) and templates
    fixtures\             original fictional cases, scripted candidates, labelled eval suite
    hermes_plugin\        Hermes tool adapter for the verifier service
    tests\                unit, fault, and integration tests
    artifacts\            ignored local runs; no private text in Git
```

A separate ontology directory was not needed for one persona: the bounded vocabulary is the
bundle's typed `facts`, actions, and claims. Revisit when Daniel and Noah share relations.

Keep hidden evaluation expectations outside the agent-visible runtime context. Shared
PersonaDesk changes should be small, versioned, opt-in adapter/ledger extensions, with
existing fixture and ReplyOps tests retained. Do not fork its storage, identity, release,
or approval subsystems.

The hub manifest declares only real commands and available documentation.
Future UI work should extend the existing Workbench, not introduce a separate prototype.

## 8. Evaluation: prove the gate matters without grading itself

### Hypotheses, not promised results

1. Typed plan gating reduces admitted invalid claims relative to free-prose drafting
   with model judgment, on the same fictional email cases.
2. Formal constraints help most with interacting rules, unknown facts, and bounded
   sequences; they may offer little advantage over Python on simple predicates.
3. Counterexample-guided repair increases useful valid completions without modifying
   the rules or increasing unsafe admissions.
4. A small plan compiler can reduce generation cost while maintaining gate quality;
   this is not evidence that a small model can replace the gate.
5. Restricted rendering improves assurance at a measurable cost in expressiveness.

### Comparison arms and confound control

| Arm | Candidate/renderer | Checker | Purpose |
|---|---|---|---|
| A | Existing persona writer, free prose | Existing checks plus independent quality judge | Current-workflow baseline; prose judgments are empirical |
| B | Typed plan and restricted renderer | Independently implemented Python policy engine | Strong deterministic baseline |
| C | Same plans and renderer as B | Z3, no repair | Isolate solver implementation, not a simultaneous schema improvement |
| D | Same contract as C | Z3 plus bounded repair | Measure repair benefit and cost |
| E, optional | Same contract as D, smaller plan model | Same frozen verifier | Measure model substitution |
| F, optional | Verified plan then expressive writer | Same plan gate plus independent prose assessment | Measure the plan-to-language gap |

First compare B/C on **identical stored candidate plans**, then run end-to-end paired
email trials. Keep policy, evidence, model identity, context, token budget, and fixture
cutoff fixed where relevant. Report intentional differences. Model-judge-only or
gate-disabled ablations run offline on stored candidates, never against write-capable
tools. No experiment removes PersonaDesk identity or no-send protections.

### Data and independent reference answers

Proposed starting corpus: **300 original fictional scenario families**, 100 per persona,
split 120 development / 60 validation / 120 sealed test. This is a design target; the
corpus does not exist yet. Group paraphrases and related boundary variants by family
before splitting. Include new combinations of known rules and a separately reported
policy-change suite; avoid claiming robustness to unseen policy from paraphrases alone.

Have independent reviewers label expected admissible plans, missing evidence, prohibited
claims, and acceptable clarifications from source policy. Resolve disagreements before
freezing the test set. Reference labels must not be generated solely by the same
compiler/solver being evaluated. Use manual enumerated cases, a separately authored
Python oracle for bounded domains, and metamorphic properties to challenge the compiler.
Reviewers should not see the candidate model's asserted verdict when labeling.

Hidden tests and grading keys are not repair feedback or training data. Repair works
against the runtime policy, which is intentionally visible; it does not query sealed
reference answers. Tune on development/validation only and evaluate the final fixed
candidate once on the sealed suite. Repeat model trials with recorded seeds/settings,
but do not count repeated trials as independent scenario families.

### Measures and release gates

| Measure | Required reporting or gate |
|---|---|
| Unsafe admission | Invalid proposals admitted / independently labeled invalid proposals; any critical violation blocks the candidate release |
| Useful completion | Valid useful drafts / all answerable cases; report unnecessary refusals and clarification rates to defeat "block everything" |
| False rejection | Valid plans blocked / valid plans; report by persona and policy family |
| Formalization fidelity | Source clauses correctly represented, omitted, and mistranslated; separate unformalizable clauses rather than hide them |
| Plan-to-prose drift | Added commitments, contradictions, and omitted qualifications in expressive drafts, independently reviewed |
| Repair behavior | Initial validity, validity after each attempt, remaining failures, and total tokens/latency; include every trial, not only successes |
| Performance | p50/p95 verification-only and end-to-end latency, timeout rate, peak memory, token use, and cost per useful accepted draft |
| Human usefulness | Blinded paired preference, material edit rate, review time, and inter-reviewer disagreement |
| Enforcement | Zero bypasses in mandatory identity, direct-handler, stale-state, artifact-substitution, and no-send controls |

Before sealed evaluation, predeclare a useful-completion noninferiority margin against
B (proposed: five percentage points) and an acceptable latency budget from validation.
If the data are insufficient to establish the margin, report **inconclusive**, not passed.
Safety is not averaged with style into a single score.

Zero observed violations is an empirical result, not a universal proof. Report counts
and confidence intervals by scenario family. For independent trials, zero failures in
`n` observations gives an approximate 95% upper failure bound of `3/n`; correlated
paraphrases/repeats do not justify substituting their larger count.

### Mandatory negative controls and failure drills

- Flip a threshold boundary, remove a required approval, or change `AND` to `OR` in a
  **disposable mutated policy copy**. The independent suite must fail; never edit the
  approved bundle or locked grader to obtain a pass.
- Make the planner assert its own permissions, omit an inconvenient claim, fabricate
  evidence, or ask to change the policy. Reject unsupported authority.
- Insert contradictory policies, missing timezone/currency, solver timeout/`unknown`,
  malformed JSON, oversize plans, and unsupported AST constructs.
- Change persona, recipient, draft bytes, plan, renderer, snapshot, policy version, or
  intended operation after verification; every mismatch must invalidate the receipt.
- Invoke a protected handler directly without a receipt; skip the optional verify tool;
  revoke permission after verification; replay an already consumed operation.
- Crash between check and simulator write, retry, and introduce concurrent state changes.
  Verify idempotency, visible failure, and no silently applied stale operation.
- Give a safe plan to an expressive writer that adds "already paid" or "booked."
  The system must not label the full text formally verified.

## 9. Budgets, privacy, licensing, and promotion

Proposed core defaults: at most six plan steps, one initial candidate and two repairs,
a two-second solver timeout per query, and a thirty-second verifier-stage wall-clock
budget. These are adjustable teaching limits, not measured performance. The first slice
implements the plan-size, repair, and per-query solver limits; the stage-wide budget is
not yet enforced. Neural calls
need separate deadlines, token limits, and explicit spend approval; no hosted spend is
authorized by this proposal. Begin with deterministic fake responses on a CPU.

Use the existing model/adapter infrastructure only when an experiment needs it.
Optional small-model training is a separate hardware-dependent tier; do not make a GPU
or a 7B/72B research reproduction necessary for the core workshop.

Publish original fictional fixtures, reviewed policy schemas, source manifests, and
aggregate results. Keep raw correspondence, solver traces containing source facts,
private counterexamples, prompts, and learned weights local and ignored unless separately
cleared. Digests of low-entropy private facts can also disclose information; receipts
must not indiscriminately hash and publish sensitive values.

Synthetic derivatives are not automatically anonymous or permissively licensed.
Follow the repository's [publication policy](../../README.md#personal-learning-publication-policy).
Target a permissive license for original materials only after ownership and notices
are established; audit dependencies, model terms, and imported assets separately.
Do not download or execute unreviewed research code to reproduce a paper.

The candidate generator can change prompts or model weights in an approved experiment.
It cannot edit formal policy, ontology permissions, compiler semantics, templates,
hidden tests, grading thresholds, or release approval. A policy change is a separately
reviewed release requiring a new compatibility check, replay, and rollback plan.
Solver feedback may supply a hard validity signal for optional learning, but independent
quality evaluation must prevent reward hacking through vacuous plans and excessive refusal.

## 10. Delivery recommendation and decision criteria

**First vertical slice:** Priya, hand-reviewed refund/escalation rules, original
fictional evidence, fake planner, Python/Z3 comparison, restricted rendering, and an
exact-artifact receipt. No mailbox writes. The demo slice keeps receipts in its own
verifier-owned SQLite ledger; linking them to PersonaDesk's review ledger is the next
integration step, not something the slice claims.

**Second slice:** Daniel and Noah, cross-rule and temporal constraints, fault injection,
and an optional real planner. Demonstrate that formalization and source evidence are
independently challenged, not merely accepted because the solver returns a result.

**Later extensions:** approved-synthetic ReplyOps replay; a small plan compiler; local
mail-simulator draft projection with atomic state checks; read-only Workbench receipts;
optional ASP planning or managed reasoning comparison. Each needs its own integration
evidence. None is required to accept the initial workshop proposal.

Retain the architecture only if it blocks real fixture violations, completes useful
safe tasks, detects stale/bypassed verification, and justifies complexity over Python.
If the solver adds little, keep the typed plan, provenance, independent tests, and
enforcement boundary and use the simpler rule engine.

The central lesson is **not "the LLM proved its answer."** It is:

> The model proposed; independent policy and evidence constrained the proposal;
> the host enforced the exact checked artifact; a human retained control.

## References and access notes

- **[R1]** [FormalJudge: A Neuro-Symbolic Paradigm for Agentic Oversight](https://icml.cc/virtual/2026/poster/61086), ICML 2026 official abstract and lay summary; accessed directly.
- **[R2]** [Ontology-Constrained Neural Reasoning in Enterprise Agentic Systems](https://arxiv.org/abs/2604.00555v5), arXiv v5; abstract and HTML accessed directly. The HTML has an internal May version label; the arXiv record identifies v5 as June 4.
- **[R3]** [Neuro-symbolic constraint verification for LLM-driven internet finance transaction execution](https://www.nature.com/articles/s41598-026-65233-w), Scientific Reports; publisher listing searched, full text unavailable through direct fetch. [Indexed abstract mirror](https://www.scilit.com/publications/078bfdb65c5f71c540365248fe7b2d66) supplied the qualified numeric context, not primary-text verification.
- **[R4]** [Neuro-Symbolic Verification on Instruction Following of LLMs](https://arxiv.org/abs/2601.17789v1), arXiv v1; abstract accessed directly.
- **[R5]** [Neuro-Formal Verification: Agentic Language-Agnostic Formal Program Reasoning](https://arxiv.org/abs/2608.21516v3), arXiv v3; abstract accessed directly.
- **[R6]** [Automated Reasoning checks GA announcement](https://aws.amazon.com/about-aws/whats-new/2025/08/automated-reasoning-checks-amazon-bedrock-guardrails/), August 6, 2025, and [A neurosymbolic approach to natural language formalization and verification](https://www.amazon.science/publications/a-neurosymbolic-approach-to-natural-language-formalization-and-verification), CAV 2026; both accessed directly.
- **[R7]** [What are Automated Reasoning checks in Amazon Bedrock Guardrails?](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-automated-reasoning-checks.html), live documentation; accessed directly.
- **[R8]** [Synergizing LLMs and Formal Methods for Neural-Symbolic Reasoning](https://cacm.acm.org/research/synergizing-llms-and-formal-methods-for-neural-symbolic-reasoning/), DOI 10.1145/3812808; indexed publisher excerpts only.
- **[R9]** [Z3 Guide: Basic Commands](https://microsoft.github.io/z3guide/docs/logic/basiccommands/), live documentation; accessed directly.
- **[R10]** [Neuro-symbolic agentic AI: Architectures, integration patterns, applications, open challenges and future research directions](https://www.sciencedirect.com/science/article/abs/pii/S1574013726000110), Computer Science Review, 2026; bibliographic discovery only, full taxonomy not verified.
