<!--
Sync Impact Report (amendment)
- Version: 1.0.0 -> 1.1.0 (MINOR: expanded guidance; nothing removed). Approved by the owner on
  2026-12-06 for feature 002 slices B-D.
- Changed: Delivery Constraints admit an internal Forgejo server (offline, loopback-only) to the
  baseline. Principle VI: the single ingress service publishes ports, each bound to 127.0.0.1;
  an in-IDE terminal is permitted only in the learner-workspace container.
- Templates: no change required.

Sync Impact Report (adoption)
- Version: template (unversioned) -> 1.0.0 (initial adoption; MAJOR baseline)
- Status: RATIFIED by the owner on 2026-12-05 (approved as written). Drafted by the
  implementation lead from existing repository rules.
- Principles added: I-VIII (all new). Sections added: Delivery Constraints, Development Workflow
  and Quality Gates, Governance.
- Templates: .specify/templates/plan-template.md reads this file at runtime via "Constitution
  Check"; no template edits required. spec/tasks templates: no change required.
- Deferred: none.
-->

# multi-lora Constitution

Every principle below restates a rule that already exists in this repository; the source is
cited so the rule can be checked rather than taken on trust. Where a source and this document
disagree, raise it with the owner instead of choosing silently.

## Core Principles

### I. Portable, repository-relative paths

Code, configuration, notebooks and documentation MUST use repository-relative paths and
MUST NOT embed a drive letter, user home, checkout location or WSL mount. Paths needed at
runtime are resolved from the source file. Container-internal paths, URLs and API routes are
not checkout paths and keep their required syntax. Saved notebook outputs are cleared before
publishing.
*Source:* `AGENTS.md`, `_agent/rules/repository-relative-paths.mdc`.

### II. Offline-first, keyless baseline

The default learner experience MUST run on a prepared CPU-only host with the network
disconnected, with no API keys, GPU, model download or runtime package installation. Live
models, live agents and external connectors are separate, explicit opt-ins with a visible
data-scope disclosure. An unavailable dependency disables only the affected action and names
the repair; it MUST NOT fake readiness.
*Source:* `docs/Playground/PRD-LEARNER-PLAYGROUND.md`; specs 001 and 002.

### III. Truthful execution and provenance (NON-NEGOTIABLE)

A deterministic worker, template writer, recording or seeded artifact MUST NOT be presented as
real inference or as a successful run. Every run records its actual mode, controller and writer.
Success requires a terminal worker result and a canonical stored artifact; a partial artifact is
never success. Provider failure never becomes a simulated pass. Evidence states what was
measured, on which host and version; anything not measured is labeled unverified.
*Source:* learner PRD; 001 plan §A3; 002 spec US3, SC-204; `CLAUDE.md` evidence discipline.

### IV. The agent never grades itself (NON-NEGOTIABLE)

Graders, gates, answer keys and hidden expectations are hash-locked or hidden, and agents,
learner code and runners cannot write them. A check names the exact frozen subject it judged
(run, draft, revision, hash). Gates or graders MUST NOT be weakened or edited to make a run
pass. A negative control's expected failure is reported as expected.
*Source:* `CLAUDE.md` ("Agent never grades itself"); 001 contracts §5; 002 FR-207.

### V. Never send; explicit authority for every side effect

Nothing in this repository sends email. Runs, resets, deletions and external handoffs start
only from an explicit, authenticated user action; browsing, previewing or copying a prompt has
no side effects. Read-only review surfaces (Hub, Workbench sidecars) stay GET-only and
persona-scoped. Any external effect requires an approval bound to the exact destination,
operation, payload and revision, plus a durable receipt.
*Source:* `CLAUDE.md`; 001 contracts §2–3; 002 FR-205/206/209.

### VI. Least authority and loopback by default

Services bind to loopback; only the single documented ingress service publishes ports, each
bound to `127.0.0.1`. An in-IDE terminal is permitted only inside the learner-workspace
container, which has no egress, no secrets and no platform volumes. The browser
cannot choose a command, executable, path, persona, profile or upstream; fixed actions map
from curated IDs. Learner code, authoring agents, persona execution and the evaluator each
get only their own volume and credentials. Secrets never reach the browser, project files,
logs or evidence.
*Source:* `CLAUDE.md` (loopback rule); 001 plan component boundaries; 002 trust boundaries.

### VII. Test-first acceptance on the user path

Each slice starts with a failing test of the user-visible path, then the implementation. Unit
tests do not replace that acceptance test. Every workshop keeps its own toolchain and passes
its own tests and lint (`ruff`, `pytest`, `npm test`) before review.
*Source:* `specs/002-aetherworks-studio/implementation-handoff.md` step 5; `CLAUDE.md` commands.

### VIII. Upstream respect and minimal change

Submodules under `external/` and other forks are upstream code: keep changes minimal, follow
their own rules, commit inside the submodule and update the pointer here. Reuse existing
workshop components rather than building competing prototypes. Preserve untracked work.
*Source:* `CLAUDE.md` (external/); implementation handoff step 1.

## Delivery Constraints

- One trusted local learner. No classroom tenancy, hosted identity, enterprise control plane,
  Coder or required LiteLLM in the baseline. An internal Forgejo server, offline and reachable
  only on loopback, is part of the baseline (owner amendment 2026-12-06). Live models remain
  opt-in through a single brokered route.
- Distribution is Docker Compose with Linux containers. Supported host families are Windows
  Docker Desktop and Linux Docker Engine; each acceptance gate records the actual host.
- Workshop documentation lives in `docs/<workshop-id>/`; runtime persona and policy inputs live
  with the code that consumes them; Spec Kit artifacts live in `specs/<feature>/`.
- Local-only data (`artifacts/`, `runs/`, `.env*`, `.venv/`) is never committed or packaged.

## Development Workflow and Quality Gates

- Spec Kit order: spec → plan → tasks → analyze → implement. Implementation starts only after
  the owner approves scope, owned paths, permissions and stop conditions.
- Work proceeds in gated slices. Each slice ends with a report of changed paths, tests run with
  their actual output, failures, blockers and measured evidence, and then stops for owner review.
- No commit, push, deploy, network-dependent preparation or contact with a live platform
  without the owner's explicit permission for that action.
- Delegated worker output is reviewed by the lead before it is reported or relied on.

## Governance

This constitution supersedes conflicting workflow habits but not the cited source rules; a
conflict is resolved by the owner and recorded as an amendment. Amendments require the owner's
approval, a version bump (MAJOR: removed or redefined principle; MINOR: added or expanded
principle; PATCH: wording) and an updated Sync Impact Report. Every plan's Constitution Check
evaluates each principle explicitly; an exception must be justified in that plan's
Complexity Tracking and approved by the owner.

**Version**: 1.1.0 | **Ratified**: 2026-12-05 | **Last Amended**: 2026-12-06
