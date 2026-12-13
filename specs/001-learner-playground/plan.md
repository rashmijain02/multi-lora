# Implementation Plan: Self-hosted learner playground

**Feature**: `001-learner-playground` | **Checkout branch**: `Playground`  
**Date**: 2026-12-05 | **Status**: Proposed design; owner review required  
**Spec**: [spec.md](spec.md) | **Product authority**: [learner PRD](../../docs/Playground/PRD-LEARNER-PLAYGROUND.md)

The planning script reports `001-learner-playground` as its feature-context identifier,
not the actual Git branch. No branch switch, implementation, image build, or commit is
part of this plan. Existing untracked PRDs, spec, and checklist remain authoritative.

## Summary

Deliver one learner's Docker Compose playground, prepared online once and usable offline
thereafter. Reuse the Hub for discovery and the Workbench for read-only review. Add a
separate, fixed-action runner invoking PersonaDesk's existing job driver with its
deterministic fake Hermes worker and template writer. Never manufacture a draft directly
in a seed script or pass a recorded completion off as inference.

The first vertical slice is **A: prepare, start disconnected, explicitly run `priya-001`,
and inspect its persisted draft and policy references in the Workbench**. Slice B adds
browser-only copies, manual edits, isolated preview, and independent checks. A alone is
not the complete offline release. Slice C adds opt-in OpenCode authoring and real Hermes
execution with independently graded stored output. Training and enterprise infrastructure
are out of scope.

Evidence and decisions: [research.md](research.md). State: [data-model.md](data-model.md).
Interfaces: [contracts/playground.md](contracts/playground.md).
[quickstart.md](quickstart.md) is a future acceptance guide, not a working installation claim.

## Technical Context

| Area | Decision |
|---|---|
| Language/runtime | Python 3.12 container baseline for PersonaDesk/control services; plain browser JavaScript for the lesson/editor; Node 22.14+ for Vally. Pin exact runtime images during preparation. |
| Dependencies | Workshop 4 `uv.lock` and Python package; stdlib Hub/Workbench; pinned Hermes WebUI fork; Vally 0.20.0 and its npm lock. Build-time lock/asset verification is required for WebUI and optional agents too. |
| Storage | Named volumes for WebUI state, PersonaDesk SQLite/WAL and locks, playground SQLite run ledger, learner files/revisions, and evaluation records. No PostgreSQL or host checkout/home mount. |
| Target | Windows Docker Desktop with Linux containers and Linux Docker Engine; Docker Compose v2 and browser. This checkout has uninitialized submodules and no platform Compose file. |
| Testing | Existing pytest contracts/job tests, WebUI/sidecar smoke tests, Vally Node tests; add runner tests and a packaged browser E2E harness. No root build/test command exists. |
| Performance | SC-001: first reviewable draft within 300 seconds of prepared start, including scripted login/consent/run, excluding downloads. SC-002: four of five learners complete slice B within 15 minutes. |
| Constraints | No keys, GPU, external requests, host language runtimes, runtime package installs, personal Hermes home, arbitrary shell launch, or mail delivery in default mode. |
| Scope | One local learner, fixed Priya exercise initially, serial PersonaDesk work, immutable starter plus named copies. No classroom tenancy, Coder, Forgejo, enterprise BFF or required LiteLLM. |

Host RAM/disk floors, release sizes, supported Docker version matrix, and live provider
compatibility are **measurements required before release**, not established facts. No
architecture depends on guessing their values.

## Constitution Check

**Governance error / review hold:** [.specify/memory/constitution.md](../../.specify/memory/constitution.md)
is an unfilled template, not a ratified constitution. Its example comments cannot supply
binding gates. Formal constitution compliance is **not evaluable**, before or after design.
Do not silently mark it passed, amend it in this task, or start implementation on that basis.
The owner must ratify it or explicitly accept proceeding under the existing repository
rules before task generation/implementation.

Actual inherited constraints are evaluated separately:

| Gate | Before research | After design |
|---|---|---|
| [AGENTS.md](../../AGENTS.md) and [path rules](../../_agent/rules/repository-relative-paths.mdc): portable references and runtime discovery | Pass | Pass by design; Compose paths resolve from its release root |
| Workshop docs under `docs/<id>/`; runtime inputs with consuming code | Pass | Pass; Spec Kit artifacts remain in the feature folder; product/operator docs in `docs/Playground/` |
| Single learner, offline/keyless baseline, explicit live opt-in | Required | Pass by design; slice A cannot be advertised as A+B |
| Hub/Workbench GET-only; persona isolation and no send | Required | Pass by design; mutation uses a different authenticated boundary |
| Independent graders and protected expected results | Required | Pass by design; selected-run grading must be added and artifact-bound |
| Evidence, not reference-architecture attribution | Required | Pass; combined-stack milestones remain proposed |

No repository-rule exception is needed. The formal governance hold remains open.

## Project Structure

Existing reusable source:

```text
ux-workspace/hub/hub_sidecar.py
ux-workspace/scripts/start_workspace.py
workshops/040-personal-agent-multilora/{hermes_plugin,scripts,fixtures,policies,config}
workshops/080-persona-portal/{sidecar,ux,tests}
workshops/070-agent-evals-vally/{evals,graders,hidden,scripts,vally-hermes-executor}
external/hermes-webui                 pinned, not initialized in this checkout
external/hermes-agent                 pinned, not initialized in this checkout
```

Proposed additions; none exist as working components yet:

```text
ux-workspace/playground/
  compose.yaml                       prepared distribution; paths relative to release root
  images/                            explicit-context Dockerfiles and supervision
  control/                           curated registry, run ledger, lifecycle, runner adapter
  starter/review-panel/               immutable, redistributable lesson source
  tests/                             runner contracts and container/browser acceptance harness
external/hermes-webui/extensions/learner-playground/
                                     lesson actions and minimal manual editor UI
external/hermes-webui/api/            narrow authenticated control bridge
docs/Playground/                      operator guide, release inventory, measured evidence
specs/001-learner-playground/
  plan.md
  research.md
  data-model.md
  quickstart.md
  contracts/playground.md
```

Prefer WebUI extensions for UI, following existing fork conventions. A fixed authenticated
mutating control bridge is a documented core gap, **not** an extension-owned route or a POST
on either sidecar. Inspect pinned fork source first; core changes require separate review,
gap documentation and a submodule pointer update. Never substitute another checkout's fork.

## Reuse versus build

| Component | Actual reusable boundary | Must build/verify |
|---|---|---|
| Hub | Manifest discovery, declared-doc allowlist, prerequisites, maturity, GET-only token contract | Package all declared docs/manifests. Separate capabilities/readiness from manifest `commands[].run`. |
| PersonaDesk | Authorization, fixture/policy hashes, bounded worker, global lock, canonical drafts and review transitions | Demo OS operator grant, explicit roots/state, runner adapter, fresh-run source keys, recovery and packaging. |
| Fake Hermes | Real plugin handlers, deterministic checks, stored template draft, terminal JSON event | Force rehearsal/template mode; label controller and writer separately; sanitize captured events. |
| Workbench | Priya layout, scoped queue/draft/evidence, read-only SQLite, token-v1 | Package pinned frontend, shared loopback namespace, login/consent, selected-run navigation and mode/hash display. |
| WebUI launcher | Matching manifest/state/token setup, password and process startup conventions | Container supervision/readiness; no host venv setup or inherited personal credentials. |
| Vally | Fresh-job executor, program graders, hidden key staging, safety control, telemetry-disabled wrapper | Stored-run executor/export, hash verification, independent volume/process and persisted verdicts. Fresh-run eval is not grading the clicked draft. |
| Editor/OpenCode | No working playground editor or OpenCode bridge found | Minimal manual editor/copy/preview for B; approved pinned OpenCode plus scoped sessions/egress for C. |
| Docker | Email-workshop Dockerfile only; source pins/locks | Whole release Compose/images, inventory/notices, disconnected evidence on both host families. |

## Component and deployment boundaries

```text
Browser -> ingress (only host mapping: 127.0.0.1:8787)
             -> review: Hermes WebUI + Hub + Priya Workbench sidecar
                | existing authenticated GET proxies -> loopback :8766 / :8765
                | dedicated authenticated control bridge -> runner
             -> isolated lesson preview (B; no platform authority)

runner -> PersonaDesk job driver -> fake Hermes -> canonical PersonaDesk SQLite
                                  real Hermes only in explicit live configuration
Workbench -> same SQLite volume, read-only, Priya-scoped
evaluator -> immutable selected-run export -> Vally -> evaluation ledger
editor/OpenCode -> selected learner copy only; no PersonaDesk/grade/credential volumes
```

- **Ingress:** fixed proxy destinations/routes, not user-supplied upstreams. Publish only
  loopback; no runner/evaluator/sidecar host ports. Disable permissive CORS.
- **Review:** supervise WebUI and both sidecars in one container/network namespace. WebUI
  may bind its container interface for ingress; sidecars remain `127.0.0.1` only. Mount
  source/extensions and PersonaDesk state read-only; separate writable WebUI state for
  login/consent/token files. No runner secret in browser state.
- **Control/runner:** internal authenticated endpoint with a service token distinct from
  sidecar tokens, no direct browser access. Map `priya-review` to fixed `pd-priya`,
  `priya-001`, `draft_reply`. Own ledger; run argument arrays at an explicit Workshop 4 cwd.
  Browser cannot choose command, executable, root, task or persona.
- **Default network:** application services internal-only; no model-egress service. Ingress
  is not a forward proxy. Browser assets are local; CSP forbids external loads. Observe
  actual outbound attempts, not just absence of keys.
- **Preview/editor (B):** minimal browser file editor; no code-server/terminal dependency.
  Approved HTML/CSS/JS starter requires no runtime package installation. Render preview
  in an opaque-origin sandbox without `allow-same-origin`, popups or top navigation; deny
  network. Transfer only an explicit synthetic display projection, never authenticated
  Workbench URLs/tokens. A preview's `postMessage` is not an authoritative verdict.
- **Evaluator (B/C):** read-only checks/hidden keys, immutable evaluation input, private output
  volume. Learner code and agents cannot mount/rewrite them. Deterministic graders need no key.
- **Live (C):** approved pinned agents use an explicitly approved model route only. Separate
  OpenCode and Hermes authorization/workspaces/credentials. A server-side broker permits
  bounded endpoint/model access after data-scope opt-in. Neither agent gets grading keys,
  Docker socket, platform checkout write access or the other's state. Verify enforcement.

The packaged Workshop 4 root contains immutable fixtures, policies, permissions and a
demo `operators.json` for a fixed non-root container operator. Set `PERSONADESK_ROOT`
explicitly and mount only `artifacts` writable. Runner owns `PERSONADESK_STATE_DB`; locks
and active-job binding share that artifacts location. No host operators file or Hermes home.

## First vertical slice A: detailed sequence

### A1. Prepare a redistributable release

1. Resolve parent gitlinks, not moving branches. WebUI:
   `22d984026c305dfbadd09f29482be6cefe0f028b`; Hermes:
   `710fa8a073f9a8136e10749b083a16779341faef` (optional for A).
2. Inspect pinned WebUI boot/auth/CSRF/extension/proxy behavior. Prove Hub/Workbench boot
   without a model or real Hermes gateway. Disable chat execution, gallery installation,
   arbitrary terminal/agent/settings routes in rehearsal, not merely their buttons. If
   boot requires Agent Python, bundle the approved pinned runtime it actually needs; no
   boot-time fetch or implicit model use.
3. Build explicit-context images containing curated tracked inputs, Python locks, pinned
   frontend assets, all nine manifests and declared docs. Exclude `.env`, ignored artifacts,
   `.venv`, real mail, saved notebook outputs and developer homes.
4. Include fixture/policy bytes, provenance and licenses. No SMTP/IMAP/JMAP service is
   needed: use `load_fixture` directly. Prepare an approved acceptance image containing
   its browser, so disconnected validation downloads nothing.
5. Record image digests, source revisions, lock hashes, OS/architecture support, notices,
   sizes and measured RAM/disk floor.
6. Preflight lists missing local assets, Docker mode/version, space and occupied port.
   Proposed bootstrap/check entrypoint never implicitly pulls. Cold disconnected failure
   is actionable in terminal/daemon output, not a false ready page. Optional images disable
   only optional actions.

### A2. Start and initialize, without running a lesson

1. Proposed release command, from repository/release root:
   `docker compose -f ux-workspace\playground\compose.yaml up -d --pull never --no-build`.
   This Compose file does not exist yet.
2. Initialize schema and fixture-generation metadata idempotently. Generate protected
   local login/service credentials once, not API keys. Provide a local scoped login
   retrieval command; credentials never enter diagnostics.
3. Start runner/schema before review, maintaining SQLite/WAL readability. WebUI mints
   existing sidecar tokens only after learner proxy consent.
4. Report required and optional readiness separately. `/health` is liveness, not usable
   authenticated draft access.
5. Learner signs in, grants Hub/Workbench consent, sees "Rehearsal: deterministic worker /
   template writer". Browsing and prompt-prefill create zero jobs.

### A3. Explicit run, durable identity, and review

1. Click Run on Priya lesson. Bridge validates login, origin, CSRF, schema, exercise/revision
   and readiness. Persist run ID before execution. Immutable starter revision is A's subject.
2. Reserve one runner slot; concurrent new request receives busy/409 with no orphan job.
   Repeated transport request with same idempotency key returns existing run. A deliberate
   second run has a new run ID and source key.
3. Persist PersonaDesk job binding before execution using existing no-execute creation,
   then `run_job` on the queued job. Source key derives from run ID/generation/task, not
   the default CLI fixture key for every run. This permits fresh rehearsals and safe retry.
4. Invoke `scripts/fake_hermes.py`, template writer and sanitized environment. Real
   handlers execute fixture/check/draft storage. Driver requires successful process exit,
   terminal result and persisted draft before `awaiting_review`. Record controller
   `fake-hermes` and writer `template`; never label it live.
5. Seal job ID, draft ID/revision/hash, fixture/policy hashes and release revision in ledger.
   Failure or partial draft stays failed/interrupted, without a success-shaped result card.
6. Open existing Workbench drawer and select/highlight exact job via a small extension
   enhancement. Fetch queue/draft/evidence through existing protected proxy. Add scoped,
   read-only mode/correlation projection; newest draft is not a substitute for selected run.
7. Show awaiting review and no send/approve/shell controls. Baseline contains KI-2211,
   ESC-PRIYA-001, no fix promise, next update `2026-10-20T19:00:00+00:00`, fixture/policy
   hashes and blocked `send_email`. SLA is breached (six hours versus Business four-hour
   limit); refund check is not applicable.

### A4. Persistence and interruption

- Stop/start retains exact run/job/draft/hash and WebUI consent. Current Workbench queries
  show latest awaiting-review drafts, not all historical approvals. Historical sealed
  evidence belongs to the new run ledger/export view.
- Fixture reset increments a scoped generation; never truncate DB or erase saved
  drafts/results. Fresh runs use that generation.
- Restart first proves no old worker remains and recovers/acquires lock. Nonterminal runs
  become interrupted and require explicit retry. Existing `reconcile` can promote a
  persisted partial draft without terminal evidence; that is not playground success.
- Test actual Linux read-only SQLite/WAL/shm mounts. Writer maintains necessary WAL/shared
  memory files; reviewer uses `mode=ro`, never `immutable=1` against changing data.
  Checkpoint/close on graceful shutdown. Reader errors block readiness explicitly.

## End-to-end acceptance for A

Use a prepared, isolated acceptance Compose project on **each** host family. Disconnect
external connectivity and observe DNS/connect attempts by application services and browser;
allow only documented internal traffic. No provider key/GPU; learner host needs Docker/browser.

1. Time from documented start through login, consent, run and reviewable canonical draft.
   Fail above **300 seconds**, excluding preparation downloads.
2. Assert DOM/protected APIs agree on exact run/persona/job/draft/hash. Verify A3's substantive
   baseline and policy evidence from storage, not canned page text.
3. Run twice: distinct run/job identities, same substantive body/policy hashes. Repeat same
   transport key: same run, no duplicate execution. Zero deliveries.
4. Deny content without login/consent; wrong-persona evidence is 404; direct sidecar without
   token is 401; sidecar writes fail; CSRF/unknown action/path/command attempts create no work.
5. Hub browsing/prompt-prefill does not change job count. Planned/unpackaged entries cannot run.
6. Stop/start and reopen exact run; hash/body unchanged. Reset Priya generation and rerun;
   saved results and unrelated project state remain unchanged.
7. Inject no-result/no-draft and interruption. Report failed/interrupted, never live success.
   Explicit retry cannot take another run's draft.
8. Check published ports from another host, credential-free diagnostics, no external
   assets/network attempts and no mail delivery endpoint.

Record versions/resources/redacted timings/verdicts under `docs/Playground/`, not draft
bodies, passwords, raw worker stdout or hidden keys. Existing portal smoke manually inserts
drafts: useful for proxy isolation, **not** proof of this actual driver-to-browser slice.

## Remaining slices and traceability

| Slice | Bounded work | Requirements and exit gate |
|---|---|---|
| A | Prepared CPU stack, curated run, canonical Workbench draft, persistence/denial | FR-001..004, FR-010..012; SC-001. Partial FR-006/009, not full feature completion. |
| B | Named copy/revisions; browser manual edit; opaque preview; break/fix UI checks; independent stored-run Vally and safety control; scoped reset/delete/backup | FR-005/006/009; SC-002/003/004. A+B before advertising offline self-sufficiency. |
| C | Approved OpenCode copy/diff handoff; real Hermes synthetic job; broker consent/revoke; independent stored-run grades | FR-007/008; SC-005 and live safety. Controller/writer provenance separate; no model-quality claim from UI checks. |
| D | Second starter author and optional advanced labs | After A-C gates; no hidden prerequisite. |

B freezes content-hashed revisions for preview/check, makes old results historical after
edits, tests two-copy restart/reset isolation, and requires confirmation plus backup or
reversible migration for destructive operations. Vally's unsafe-trajectory control must
fail as expected; unexpected pass blocks release. Real guard tests must attempt actual
blocked tools: canned control proves grader sensitivity, not live guard enforcement.

## Review and implementation gates

- **Now:** review boundaries, control core gap, slice A and governance hold. No `tasks.md`
  or implementation in this planning turn.
- **Before implementation:** resolve constitution hold; inspect pinned WebUI and approve
  narrow bridge/core gap; verify redistributable assets.
- **Before A evidence:** operational Linux containers on acceptance hosts; prepared
  images/harness; model-free WebUI boot, SQLite readonly and route isolation tests.
- **Before release:** measured resource/version matrix; A+B tests on both hosts; mandatory
  safety verdicts and four-of-five learner usability trial.
- **Before live advertising:** witnessed real OpenCode/Hermes, independently graded stored
  artifacts, provider-failure/revocation/boundary tests. No silent simulation.

## Complexity Tracking

No repository-rule exception. Writable runner, read-only review, untrusted learner workspace
and independent evaluator are authority boundaries, not an enterprise control plane.
One writable all-in-one container would give learner code/grading or persona execution
platform authority. Coder, internal Git, PostgreSQL and enterprise spend infrastructure
add no value to the requested first slice.
