# Learner Playground: rehearse, change, and evaluate an agent demo

**Product requirements | Draft for review | 2026-12-05**  
Companion: [testable feature specification](../../specs/001-learner-playground/spec.md). Design input: [enterprise platform PRD](PRD-GENERIC-AI-DEV-PLATFORM.md). This document defines a new deliverable; it is not an installation guide or evidence that the combined stack runs.

## Product decision

Give one learner a browser workspace on their own computer in which they can answer three questions: *What does this demo do? What can I change? How do I know the change worked?* The unit of learning is a runnable, editable example with independent evidence, not a catalog card or a chat transcript.

Two scope decisions are settled: the first release serves **one local learner**, not a shared classroom; **CPU rehearsal and manual edits must work without cloud keys**. Real OpenCode coding assistance and real Hermes execution may require a configured external model. Neither a GPU nor an AI subscription buys access to the core exercise. A recording, canned completion, or deterministic worker must never masquerade as real inference.

**Self-sufficient** means that after preparation the learner can start, rehearse, edit, evaluate, stop, and resume with the network disconnected. Preparation may download approved images and dependencies. An unprepared, disconnected host is not supported; it must get a useful missing-assets message. No host Python, Node, package manager, model download, Git credentials, SaaS tenant, or personal Hermes home should be needed to run a prepared release.

## One lesson from beginning to end

1. A learner with Docker opens a release, starts it from its root using one documented Compose command, and opens a loopback URL. The home page identifies the mode, the expected result, and the next action. Catalog-only lessons are clearly different from runnable ones.
2. They choose **PersonaDesk: review a support draft**. The playground seeds the synthetic `priya-001` exercise. The existing job driver and deterministic worker produce a stored draft through the PersonaDesk path. The Workbench shows the queue entry, draft and evidence for the active persona. It does not send, approve, or run shell commands.
3. They choose **Make my copy**. In the browser editor they change a learner-owned demo component (for example the title and explanation in a starter review panel), preview it with the same fixture, and run a check. They see the observable difference, the check result and its scope. A UI check proves a UI change, not improved model quality. The original card still opens the unchanged example.
4. With a provider explicitly enabled, **Edit with OpenCode** opens that copy, not the platform checkout. The learner asks for the same change, inspects the diff and chooses whether to keep it. Separately, **Run with Hermes** submits a persona-scoped job on a synthetic fixture. The review view links the result to that job and distinguishes it from rehearsal. One agent does not inherit the other's credentials, filesystem privileges or authority.
5. On restart the copy and saved result remain. The learner can reset the rehearsal data without losing their code. No step delivers mail or publishes anything.

## What this repository contributes

Inventory as of this draft. **Present** means there is a relevant local artifact or pinned reference; it does not mean tested inside the proposed containers. Workshop manifest status describes workshop maturity, not playground readiness.

| Asset and evidence | Role in the playground | Integration work or limit |
|---|---|---|
| [Study kit](../../curriculum/README.md) and [learning path](../../README.md) | Explain routing, adapters and evidence before asking the learner to train anything. | Link lessons; do not make curriculum completion a startup dependency. |
| [Workshop Hub](../../ux-workspace/README.md), [hub sidecar](../../ux-workspace/hub/hub_sidecar.py), `workshops/*/workshop.json` | Authoritative workshop IDs, prerequisite relationships, declared docs, commands and starter prompts. | Nine workshop manifests in this checkout. Keep Hub read-only; its commands are for copying. A separate, curated launch mapping decides which exercises actually run. |
| [PersonaDesk](../040-personal-agent-multilora/USER_GUIDE.md), [fixture and job examples](../../workshops/040-personal-agent-multilora/workshop.json) | Golden exercise: persona profile, synthetic mail, deterministic policy checks, draft, human review. The fake worker enables CPU rehearsal. | Ship a demo-scoped operator identity, isolated state, fixtures and a repeatable seed. Local mail simulation is not an outbound mail integration. |
| [Persona Workbench](../080-persona-portal/README.md) | Display the active persona's queue, draft and evidence using the existing GET-only sidecar. | Preserve WebUI login, consent, proxy token and one-persona scope. Keep review decisions on the existing controlled review path. |
| [Vally evals](../070-agent-evals-vally/README.md) | Independent grading of stored drafts, with positive safety cases and a deliberately failing negative control. | Package the pinned executor and Workshop 4 runtime; serialize jobs. Run through the telemetry-disabled workshop entrypoints. Don't report a negative control's expected failure as a failing learner environment. |
| [Email Multi-LoRA](../010-email-multilora/README.md), [small router](../050-slm-task-models/README.md) | Later labs: swap the writer or router and compare results against a baseline. | Discoverable on day one; training, model weights and GPU serving are not required. Do not label an adapter compatible until the chosen runtime is verified. |
| [AutoResearch](../060-autoresearch-spark/README.md), [email reply training](../020-email-reply/README.md) | Advanced experiments: guarded training and held-out comparisons. | Keep hash-locked metrics outside learner-agent write access. Don't package real email, generated datasets, checkpoints or private outputs. |
| [Leadership Evidence Lab](../030-leadership-evidence-lab/README.md), [Prompt Evolution Lab](../090-prompt-evolution-lab/README.md), [Change Assurance proposal](../change-assurance-lab/PROPOSAL.md) | Optional reading and future exercise candidates. | Preserve partial/planned labels. A proposal without a workshop manifest is not an automatically discovered runnable demo. |
| [Submodule pins](../../.gitmodules), [existing launcher](../../ux-workspace/scripts/start_workspace.py) | Source for the Hermes forks and reference for working WebUI/sidecar wiring. CLM is an optional classification path. | Resolve pinned revisions at **build** time; do not depend on initialized host submodules, host virtual environments, or a learner's Hermes credentials at runtime. |

The generic PRD reports a delivered enterprise Docker lab. **That is reference evidence, not a release of this playground.** There is a workshop-specific [Dockerfile](../../workshops/010-email-multilora/Dockerfile); it is not a platform Compose stack. The reference BFF, OpenCode integration, Demo Studio, Coder templates, Forgejo and LiteLLM deployment must be sourced with permission or implemented and tested here before being credited as delivered. Its retail, support and analytics examples are illustrative, not bundled assets.

## Proposed assembly and boundaries

| Component | Owns | Contract with the next component |
|---|---|---|
| Local entrypoint and catalog | One protected local browser entry, mode and readiness, links to workshop documentation and curated actions | Read manifest metadata; map a known demo ID to a fixed action. Never translate manifest text, arbitrary paths or pasted prompts into host commands. Keep existing Hub navigation available. |
| Demo workspace and browser editor | An immutable starter, editable learner copy, and preview | Clone/copy only allowlisted source into a named learner volume. Serve learner previews isolated from privileged UI cookies, tokens and APIs. Do not mount the checkout, home or Docker socket. |
| Exercise runner | Validate requested action, persona, fixture and copy; issue run ID, serialize work, report state | Start only packaged actions; bind the trusted persona profile server-side. Record fixture, mode, copy revision and result ID. Explicit learner action starts each run. |
| Hermes and PersonaDesk | Execute persona work; store job, draft and policy evidence | CPU uses the deterministic worker. Live mode uses real Hermes with the same job/review boundary. The Workbench reads a scoped projection, never the full writable state. |
| OpenCode | Help author the learner's demo, not act as the persona | Workspace-scoped session and inspectable changes. No access to grading keys, authoritative templates, other state, host credentials or the evaluation process. Manual editing is the fallback. |
| Independent evaluator | Run protected checks against the stored output or preview associated with the selected revision | Return pass, fail or not run with a reason; distinguish UI, behavior and safety checks. Runner/editor must not be able to alter the effective grader or pre-supply a passing verdict. |
| Model access (live profile only) | Operator-selected endpoint and model, credentials, explicit enable/disable, bounded requests | Both agents use the approved route; no implicit public fallback. Show what synthetic content or learner code leaves the machine before opt-in. Disable raw prompt logging locally; do not promise an external provider's retention policy. |

**Deployment decision:** Docker Compose is the distribution unit, not an enterprise control plane. Prefer a fixed single-learner workspace and browser editor over dynamically provisioning containers. One local ingress is published on loopback; storage, mail, runner, evaluator and sidecars have no published host ports. Retain the current loopback sidecar contract (for example by sharing the WebUI network namespace); do not broaden a sidecar listener merely to cross a container boundary. Build a minimal review demo that reuses the Workbench rather than requiring the enterprise Demo Studio service. Internal Git hosting, centralized spend accounting, multi-user authentication, private Kubernetes and cloud provisioning are later deployment choices, not hidden prerequisites.

## Delivery profiles and lifecycle

| Profile | Included | Failure behavior |
|---|---|---|
| **Rehearsal + build** (default, release gate) | Prepared CPU images, synthetic fixtures, Hub, Workbench, read-only seed, browser editing/preview and fixed checks | Starts with no API keys or GPU. Missing required assets stop only affected actions and identify the repair. No model is silently downloaded. |
| **Live agents** (opt-in, separate release gate) | Real OpenCode on the learner copy and real Hermes on synthetic jobs; a documented supported provider configuration | Missing credentials, unavailable endpoint, or exhausted limit disables live work with an explanation. Preserve edits and prior results; offer explicitly labeled rehearsal. |
| **Advanced labs** (post-MVP) | Selected local inference, LoRA writers, router parity, guarded training, optional workshop-specific datasets | Show prerequisites and measured compatibility per exercise. A missing GPU or gated model never prevents entry into the core playground. |

**Preparation:** publish a release inventory with image versions/digests, pinned submodules, workshop locks, fixture provenance, licenses/notices and host requirements. Only redistributable assets are bundled. Resolve dependency and submodule availability before declaring a release runnable; a prepared restart must not install packages. Measure and publish download size, disk use, memory peak and supported Docker versions before release.

**State:** keep immutable examples, learner projects, job/evidence records, and provider credentials separate. Stop preserves projects and results; fixture reset acts on the selected rehearsal only; deleting a learner project or all state needs explicit confirmation of scope. An upgrade must offer backup or a reversible migration before modifying saved work. Diagnostics may contain versions, mode, run ID and sanitized failures, not credentials, raw mail, prompts or hidden grading inputs. No bind-mount of ignored workshop data, notebooks with saved outputs, or real mail imports.

## Release slices and decision gates

| Slice | Demo at review | Pass condition |
|---|---|---|
| A. Prepare and rehearse | Start disconnected with prepared images; run `priya-001`; inspect draft/evidence in the Workbench. | Repeat on Windows Docker Desktop with Linux containers and Linux Docker Engine. No host tools beyond Docker/browser, external calls, real mail or API keys. |
| B. Build and verify | Fork the review-panel starter, manually edit, preview, break a check, fix it, restart. | Change visible only in the learner copy; independent result follows the actual revision; reset does not delete the copy. A + B deliver useful learning without a model. |
| C. Real agent handoff | OpenCode proposes a scoped edit; learner reviews it. Real Hermes executes the fixture. Vally scores stored output with a separate safety control. | Record agent/provider versions, mode, redacted outcome, pass and expected negative control. Refuse an unavailable endpoint without silently simulating success. Required before advertising live-agent support. |
| D. More lessons | A second author onboards a starter using the same metadata and launch contract. | No change to protected grading policy or Hub execution permissions. Add advanced profiles only after hardware, licensing, and independent results are documented. |

Primary risks are packaging WebUI's agent and consent assumptions, dependency footprint, confusing simulated output with model quality, and executing editable learner code with platform privileges. Slices A-C deliberately test those risks before expanding the catalog. The [feature spec](../../specs/001-learner-playground/spec.md) defines measurable targets. Until evidence exists, every combined-platform milestone above is **proposed**.
