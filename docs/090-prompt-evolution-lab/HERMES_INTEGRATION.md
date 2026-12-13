# Hermes-First Integration: Build on PersonaDesk in Phases

**Status:** implementation plan grounded in the existing repository. Phases 0 and 1 are
implemented and were checked against real Hermes v0.22.5 in an isolated home
([evidence](evidence/phase-0.md)). Phase 2 drafting runs offline with a fake LM, and in production with a real model through LiteLLM. Phase 3
conversion, its gates and synthetic replay run offline as operator-only `replyops` commands
(no new model-callable tool; the existing status tool reports conversion counts); their exit
evidence (planted leaks and forged declarations blocked, isolated sealed-test conversion, no
raw-store read while drafting or replaying) is offline tests; the real-Hermes run is below. Phase 4 (bounded `dspy.GEPA` job on the writer
instructions, independent sealed-test evaluator, explicit `dspy_program` release component,
revocation and audited rollback) runs offline as operator-only `replyops` commands with a fake
program LM and a fake reflection proposer: its exit evidence is offline tests of the gates
(consent, budget, crash, one component, evaluator separation, exposure before LM calls, the
decision rule both ways, creator cannot approve, evaluation digest bound to promotion, rollback
and revocation, legacy releases unchanged); it proves the machinery only, no quality claim (real-Hermes
run below). Phase 5's read-only Workbench (a
loopback, token-v1, GET-only ReplyOps sidecar over a read-only registry and ledger, and a
ReplyOps extension in the WebUI fork) is implemented offline ([WORKBENCH.md](WORKBENCH.md));
Phase 5 scheduling and revocation/restart/rollback drills remain design.
**Real Hermes (2026-12-06):** Phases 2-5 were then run through `hermes replyops ...` in a
self-hosted Hermes in Docker ([guide](HERMES_DOCKER.md),
[evidence](evidence/phase-2-5-real-hermes.md)): production triage and plan_write drafts with a
real model through LiteLLM, revise/review/correct/purge, the two-operator config re-pin, gated
conversion with second- and third-operator approval, replay, fake-LM GEPA, evaluation and
releases, the WebUI panel, and a real agent turn calling both tools with the guard blocking
`terminal`. `DSPY_UNAVAILABLE` is closed by a locked worker environment (`replyops_python`).
Real-LM conversion of the helpdesk sample still ends in `CONVERSION_EMPTY` (gates unchanged),
and Phase 4 there used the fake LM only.
**Decision:** Hermes is the agent harness from the first vertical slice. Extend PersonaDesk,
not a standalone ReplyOps orchestrator that acquires a Hermes adapter at the end.
DSPy is the typed model program and GEPA is a bounded optimizer behind trusted tools;
neither is a second autonomous agent framework.

Users still bring their own CSV/JSON/JSONL files and account mappings. They do not have to
be one of the workshop's fictional personas or run a mail server. The library layer remains
directly testable without an agent; that does not make Hermes optional in the delivered workflow.
All inputs default to real and must be converted before any learning use. Only an authorized
explicit "already synthetic" declaration skips regeneration, never the validation/approval gates.
Phases 1-4 are implemented offline (see the status above); Phase 5's read-only panels are
implemented offline and the rest of Phase 5 is design.

Scope of the core design. Two modes (owner decision 2026-12-05): **production drafting** may
use the account's real imported mail directly with any configured model (local or hosted; this
repository wires only the offline fake LM) and needs no extra consent step; drafts stay unsent
and human-reviewed. **Learning** (training, optimization, evaluation, replay datasets,
feedback) always goes through the default-real -> conversion -> approved-synthetic guardrails
unless input is explicitly declared synthetic and approved, and nothing drafted from real mail
(nor its revisions or corrections) is learning material. Projecting drafts into a real mailbox
(a connector), shadow/canary runs on live traffic and any sending require a separate future
design and are out of scope for phases 0-5.

## 1. What we reuse, and what is not already solved

The following source was inspected for this design. Existing capabilities are not claims
that a new ReplyOps integration has passed tests.

| Existing component | Reuse | Required ReplyOps extension / limit |
|---|---|---|
| [Plugin registration](../../workshops/040-personal-agent-multilora/hermes_plugin/__init__.py) | Tool registration, `pre_tool_call` hook, operator CLI under `hermes personadesk` | Register ReplyOps tools behind an explicit setting and per-profile grants; no automatic enablement for existing profiles |
| [Permissions](../../workshops/040-personal-agent-multilora/hermes_plugin/permissions.py) | Identity from active host profile; operator allowlist; task/tool/policy checks | Provision arbitrary owned accounts with stable opaque IDs; never derive identity from messages/tool arguments |
| [Tool guards](../../workshops/040-personal-agent-multilora/hermes_plugin/tools.py) | Handler-side authorization and hook checks only | Not reused: truncation that returns `ok: true` plus a preview (`tools.py:61-66`), exception-text errors (`tools.py:87`), and body-returning tools (`pd_read_fixture`, `pd_draft_reply`, `mail_get*`); ReplyOps profiles must not be granted them. Exact ReplyOps grants and structured redacted receipts; `extra_allowed_tools` is plugin-wide (every bound profile), so never add ReplyOps tools to it; no generic shell bypass |
| [Store](../../workshops/040-personal-agent-multilora/hermes_plugin/store.py) | Profile-scoped `plugin_db("personadesk")`, durable jobs/drafts/reviews, native Hermes session references | Versioned source-reference and dataset/job migrations; preserve legacy fixture jobs and drafts |
| [Feedback](../../workshops/040-personal-agent-multilora/hermes_plugin/feedback.py) | Explicit learning consent, development-only selection, rejected-without-edit exclusion | Do not use the existing export output (raw body/target to `artifacts/feedback/`, `feedback.py:47-49`); raw corrections go only to the private conversion store, and split eligibility comes from the source-family split manifest, not the fixture `split` field |
| [Releases](../../workshops/040-personal-agent-multilora/hermes_plugin/releases.py) | Immutable component/report hashes, creator/approver check, active pointer, rollback; a filesystem registry (`artifacts/releases`) separate from the job/draft/review store | Current component kinds are memory/skills/adapter, not DSPy programs; add explicit versioned prompt-program support and synthetic lineage without disguising a prompt as a skill. The guard compares a caller-supplied `created_by` string with the OS user (`releases.py:136-137`) and no CLI creates candidates: bind `created_by` to the authenticated worker identity through a candidate-creation path the worker cannot spoof. Phase 4 (offline): an explicit `dspy_program` kind with an independent-evaluation check (`program_release_checks.py`), write-once revocation that rollback and promotion skip, an `AUDIT.jsonl` of promote/rollback/revoke, and ReplyOps binds `created_by` to the optimization job's recorded operator (OS-account identity, not a per-operator credential) |
| [PersonaDesk Portal](../080-persona-portal/README.md) | Single-profile read-only sidecar and Hermes WebUI Workbench extension | Extension code lives in the hermes-webui fork (branch `personadesk-portal`); pin and verify the branch/commit before Phase 5. Add synthetic/replay/learning read views first; existing UI does not approve or edit |
| [Simulated-corporation loop](../040-personal-agent-multilora/SIMULATED_CORP_GUIDE.md#5-the-hill-climbing-loop) | Baseline, one-variable change, replay, review, rollback | Replace direct learning from real corrections with mandatory synthetic-first preparation |

Preserve the existing rule that a candidate's creator cannot approve its release, and close
its gap: ReplyOps binds `created_by` to the authenticated worker identity, never a caller string.
The owner's operator identity is distinct from the bounded optimization worker identity;
enterprise deployments also require an independent reviewer. Do not weaken the existing
promotion guard for a convenient single-user shortcut.

The current pre-tool hook only guards bound PersonaDesk profiles; it is not a global sandbox.
New account profiles must be explicitly provisioned with the required restricted toolset.
Handlers must independently reject unknown profiles and cross-account handles. Verify that
generic file, shell, browser, network and send tools cannot be used to bypass ReplyOps boundaries.

## 2. Target runtime and data boundary

```text
Authorized operator: source registration, consent, dataset approval, review, promotion
                                      |
Hermes CLI / Hermes WebUI -> bound PersonaDesk profile
                                      |
                  opt-in ReplyOps tools + PersonaDesk authorization
                                      |
                durable job/approval ledger and fixed operation handlers
                     /                                  \
 private local conversion worker                   downstream synthetic worker
 import / classification / abstraction              draft / replay / evaluation / GEPA
 raw store; no downstream access                    approved synthetic snapshots only
                     \                                  /
                  bounded status, digests, counts, reason codes
                                      |
                    Hermes receives receipts, not raw private mail
```

Default Hermes controller context contains opaque handles and status only. Raw emails,
raw corrections, source mappings and conversion-review content are not returned by tools.
The trusted operator CLI/local conversion view can inspect source material under explicit
authority; it must not echo it through Hermes chat or model history.
Replay, feedback, optimization and evaluation use approved synthetic counterparts only;
local inference is not an exception, and consent alone cannot bypass conversion. Production
drafting (operator CLI) may read a real import of the account directly; its drafts and their
corrections never enter a learning path.

Keep the DSPy/GEPA dependency environment separate from the existing Hermes environment.
Handlers dispatch only fixed, typed operations to local workers, with validated handles,
deadlines, purpose-bound credentials, account scope, and budget grants. Model arguments
cannot choose shell commands, executable paths, endpoint URLs, storage roots, or credentials.
Do not install optimization packages into Hermes globally merely to make imports succeed.

Existing authorities are the job/draft/review store (`plugin_db`) and a separate filesystem
release registry (`artifacts/releases`, `hermes_plugin/releases.py`); unifying or
cross-referencing them is a planned extension. Extend the store schema through
versioned migrations: legacy fixture source references remain valid, while imported message
and snapshot references become explicit source types. Do not invent fake fixture IDs for
mailbox messages or maintain conflicting approval state in a second database. Worker artifacts
and the private message/index store may live separately, but refer back to the same job,
account, approval and release IDs.

Raw and synthetic jobs use distinct credentials/storage access. An import or synthesis job
cannot pass its raw handles into an optimizer job. Dataset approval verifies the immutable
synthetic manifest and all referenced contexts; the
[synthetic-only gate](SYNTHETIC_DATA.md#4-synthetic-case-contract-and-enforced-eligibility)
applies even when Hermes requests the operation.

## 3. Proposed tool and operator boundary

These are proposed names/contracts, not available commands:

| Model-callable operation | Allowed input | Returned result / constraint |
|---|---|---|
| `pd_ro_dataset_status` | Dataset handle in current profile | Stage, counts, report digests and blocking codes; no raw source preview |
| `pd_ro_draft` | Pre-authorized job/context handle | Draft artifact ID, version, status and guard codes; body stays in private review view |
| `pd_ro_synthesize` | Registered source snapshot handle | Job receipt; private worker applies source consent, local generation and approval workflow |
| `pd_ro_replay` | Approved synthetic snapshot and release IDs | Job receipt and redacted synthetic metrics; no private held-out access |
| `pd_ro_optimize` | Approved synthetic snapshot and pre-issued budget-grant IDs | Bounded job receipt; cannot change metric, limits, consent, dataset approval or release pointer |
| `pd_ro_job_status` / `pd_ro_cancel` | Current-profile job ID | Structured progress or scoped cancellation; no provider credentials or trace dump |

Import file selection, explicit real/synthetic classification, source registration, identity
provisioning, permission changes, draft editing, consent, privacy approval, isolated held-out
conversion, and release approval/promotion/rollback remain **operator-only** initially. Their commands
extend the existing PersonaDesk operator CLI with explicit authorization and confirmation.
GEPA cannot call them; a chat request is not an approval token.

Each tool handler revalidates account ownership, operation permission, stage, consent,
snapshot digest, and remaining budget. A mismatch emits a typed error and an audit event.
Large results become scoped artifact references, not truncated output that looks like success.
Default response fields exclude private message text and user-supplied error fragments.

## 4. Phased implementation with hard exit gates

| Phase | Deliverable, built on previous learning | Exit evidence required before the next phase |
|---|---|---|
| **0. Establish the PersonaDesk baseline** | Record pinned Hermes/PersonaDesk versions, enabled tools, operator rules and no-send behavior; isolate test profiles/state | Existing permission/job/review/release tests pass in isolated state; fake-Hermes lifecycle and real Hermes plugin discovery/registration are both checked (no existing test covers real discovery; `test_lifecycle.py` uses a fake context, so new evidence is required) |
| **1. Hermes-native import and conversion** | Add opt-in ReplyOps registration/account mapping; operator input declaration; versioned source-reference migration (fixture vs imported snapshot) with legacy fixture jobs passing `tests/test_jobs.py` and `tests/test_tools.py` unchanged (`jobs.fixture_id` is currently NOT NULL, `store.py:29`); fake draft via actual plugin contract. Drafting accepts only explicitly declared synthetic/original fictional fixtures | Real/default imports are classified and held in quarantine, blocked from drafting until [SYNTHETIC_DATA.md section 5](SYNTHETIC_DATA.md#5-privacy-utility-and-leakage-acceptance) identifier/secret, copying and review gates are implemented and pass in Phase 3; declaration skips regeneration only; foreign profile denied; legacy personas unchanged |
| **2. Drafting and corrections** | Add approved synthetic threads/context, DSPy planner/writer worker, immutable edits and consented feedback using existing ledger authority | Fake-provider tests plus one approved model smoke on synthetic context; real corrections re-enter conversion; stale edits/new mail invalidate approval |
| **3. Expanded synthesis and replay** | Extend phase-1 conversion with Presidio/custom recognizers, richer Faker scenarios, source-family/cutoff control and synthetic replay | Planted leaks and forged declarations blocked; isolated held-out conversion; no raw-store access from any downstream worker |
| **4. Governed GEPA and release** | Add bounded optimization job, independent evaluator, explicit DSPy program release component and compatible rollback | One-variable candidate comparison, consent/budget/crash tests, creator cannot self-approve, unchanged legacy release behavior, fresh held-out evaluation; repeated rollback never re-activates a rolled-back or revoked release (the existing pointer history stack already guarantees this for rollback; extend it to revocation and the DSPy component, `releases.py:151-161`); rollback authority is audited |
| **5. Hermes Workbench and operations** | Extend existing Portal/WebUI read views for import/synthesis/replay/learning evidence; add scheduled eligible jobs (mailbox draft projection belongs to the future real-mail drafting design) | Profile-scoped UI, authenticated proxy and no unapproved writes; timer cannot approve/promote; revocation, restart and rollback drills (shadow/canary on live traffic is future design) |

Phase 1 is already Hermes-integrated; it must not be accepted as a library-only prototype.
Fake providers keep model spending out of early tests but do not replace verification of
real plugin registration. If Hermes is unavailable, isolated contract tests can proceed;
the phase remains blocked, not renamed "integration complete."

Conversion of real/default input is compulsory before the first draft as well as the first
optimization; in phase 1 such input is quarantined, and phase 3 enables its conversion once
the gates pass rather than introducing the boundary late. Original fictional fixtures imported
into ReplyOps also require an explicit synthetic declaration; existing PersonaDesk persona
fixtures and jobs are unchanged.
Scheduling in phase 5 invokes the same bounded handlers and pre-authorized
grants; it never broadens profile permissions or launches unrestricted autonomous loops.

The initial Workbench is read-only, matching the existing Portal. Reviews remain operator
CLI actions until a separately reviewed write API implements authentication, CSRF defenses,
exact-artifact approval, optimistic concurrency and audit. Mailbox reading/draft projection
belong to the future real-mail drafting design, not prerequisites to file import. Actual sending remains a
separate later release class and is not authorized by any phase above.

## 5. Compatibility and verification strategy

Use the existing test locations as regression anchors:

- [Tool authorization](../../workshops/040-personal-agent-multilora/tests/test_tools.py)
- [Job behavior](../../workshops/040-personal-agent-multilora/tests/test_jobs.py)
- [Review, feedback and releases](../../workshops/040-personal-agent-multilora/tests/test_lifecycle.py)
  (fake plugin context; not evidence of real Hermes discovery)
- [Mailbox draft tools](../../workshops/040-personal-agent-multilora/tests/test_mail_tools.py)
- [Portal tests](../../workshops/080-persona-portal/tests)

Add focused coverage in the implementation phase for new profile bindings, optional tool
registration, source-reference migrations, approved synthetic snapshots, redacted receipts,
worker restart, reviewer authority and DSPy artifact release/rollback. Prove old fixture
jobs and memory/skill/adapter releases still load and behave unchanged.
Do not weaken guards or rewrite finalized behavior to make ReplyOps fit.

One workflow has two checks: direct library/worker contract tests and the same operation
through Hermes registration -> hook -> handler -> worker -> receipt. Direct Python success
alone is insufficient. Verify against pinned actual plugin APIs rather than assuming
current source interfaces are stable indefinitely.

## 6. Licensing, cost, and delivery status

Hermes Agent's upstream [MIT license](https://raw.githubusercontent.com/NousResearch/hermes-agent/main/LICENSE)
was checked on 2026-12-04 (branch-tip file). This does not relicense its dependencies, the WebUI fork, or
PersonaDesk; check those pinned assets and redistribution rights separately under the
[permissive-license policy](SYNTHETIC_DATA.md#license-policy-for-the-shipped-framework).
Original ReplyOps additions under `workshops/090-prompt-evolution-lab/` and
`docs/090-prompt-evolution-lab/` are covered by the scoped MIT license. ReplyOps additions placed
in other workshops' directories (for example PersonaDesk plugin code) are not; they need an
explicit per-file or per-directory license notice.

Add an explicit Hermes-controller budget to the synthesis/Student/reflection/evaluator
ledger. Batch optimization is launched once and performed by the trusted worker; Hermes
does not make a reasoning call per training example. Status polling from the CLI/UI should
read the ledger without model calls. Bound interactive tool-use turns and prevent retry
loops from restarting an already running job.

This document adds no plugin code, permissions, dependencies, running services, model calls,
or mailbox access. It changes the planned delivery order and integration requirements.
