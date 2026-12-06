# AetherWorks Studio — design and interaction contract

**Design authority:** [interactive HTML](ux-product-layout-spec.html). **Behavior:** [feature 002](../../specs/002-aetherworks-studio/spec.md). **Runtime dependency:** [feature 001 plan](../../specs/001-learner-playground/plan.md). This document explains how to implement the approved layout with real state; the HTML remains the visual reference. It is not a deployment or test report.

## The four views are the workflow

Do not add a competing Spec/Build/Run/Verify/Deliver navigation bar. The brief and criteria enter through Catalog → Extend; Build happens in Agent Focus or Agent + Code; Run, Verify and the delivery decision appear in the rehearsal frame. Keep the current project, revision and mode visible at each handoff.

| View and baseline anchor | Entry and screen anatomy | Action and exit contract |
|---|---|---|
| **Agent Focus** ([core views](ux-product-layout-spec.html#core-views)) | Default landing. Context rail, project/session and active copy, conversation/tool events, approved model selector, composer. A starter-prompt banner names the copy and provides Copy/Dismiss. | Extend resolves a curated exercise, creates or selects the copy and opens its session. Copying is not sending. Display model/data consent before live use. Offline: retain brief/criteria, disable live composer with reason, offer Open in VS Code and Browse demos. Recovery never posts old prompt. |
| **Agent + Code** ([split](ux-product-layout-spec.html#core-views)) | Agent left, lazily mounted VS Code browser IDE right; both show the same project identity. File list, changed-file diff and saved revision distinguish proposed from retained changes. | Manual save creates a revision. Agent proposals are isolated until retained; reject restores original working state without undoing unrelated manual edits. If base changed, show conflict and require fresh comparison. IDE unavailable: preserve copy, offer retry; do not claim authoring ready. |
| **Demo Catalog** ([catalog](ux-product-layout-spec.html#core-views)) | Search, All/Live Demos/Starter/Planned filters, three KPI cards, grid. Card: category/status, serif title, summary, capabilities/tags, repo/owner, action footer. Derive catalog counts from full authorized inventory; show filtered result count separately. | Launch enters rehearsal, Extend opens scoped copy, Open in VS Code opens same copy, Internal Repo only if configured. Preserve query/filter on return. First packaged support card maps to Priya; retail, insights, starter and internal repository counts in the design are illustrative until separately packaged. “Live Demo” means launchable, **not** live inference. |
| **Live Demo Rehearsal Frame** ([frame](ux-product-layout-spec.html#core-views)) | Scenario selector, persistent amber rehearsal banner, reset, Extend, ordered execution events and 310–340px approval drawer. Trace names steps, tools, sources and sanitized outcomes, not private reasoning or raw prompts. | Run starts only on explicit action. Select exact job to inspect read-only Workbench. Show verification subject and verdict beside run. Approve & Resume / Reject acts on a version-bound **scenario gate**; rehearsal approval is simulated. Real connector approval is separately named and never lives on the Workbench. |

Within the support frame the expected visible sequence is `Fixture selected → Job running → Awaiting review`. Display `priya-001`, `pd-priya`, job/draft IDs and artifact hash, stored body referencing KI-2211 and ESC-PRIYA-001, and the version/hash of `policy:support-escalation`. Clicking a timeline item reads its associated artifact, not the latest job. The “sent” state does not exist for synthetic mail.

## Chrome, theme and accessibility

Use the baseline's [brand system](ux-product-layout-spec.html#brand-system), [chrome/grid](ux-product-layout-spec.html#chrome-grid) and [quality gates](ux-product-layout-spec.html#a11y-heading). Keep its serif wordmark/headings, system font stacks, semantic colors, spacing/radius scale and dual palettes; no external fonts. Teal means ready, amber limited/simulated/pending, rose error/blocked. Always pair color with text.

| Viewport | Shell | Main surface |
|---|---|---|
| ≥1280px | Fixed 40px top bar; expanded 248px rail; environment, workspace, utilities and theme visible | 3-column catalog; split 45/55 or 50/50, 5px handle clamped to 20–80% |
| 1024–1279px | Rail initially collapsed, utilities condensed | 2-column catalog; split panes at least 240px |
| 900–1023px | Use compact layout for the interval not assigned by the baseline table | Collapse secondary utilities before crowding; switch to tabs if pane minima cannot fit |
| <900px | Rail becomes a dismissible drawer | Stack KPIs/cards; Agent/Code tabs retain both contexts. Approval drawer becomes a reachable overlay rather than obscuring the only action. |

Agent/Split panes scroll internally; catalog/rehearsal scroll vertically. Top-bar switcher has three pressed-state buttons; the fourth view opens from a card. Uninstalled Git, Workspaces or quota integrations have a reason, not a dead destination or fabricated budget. Session theme defaults dark, changes before paint and propagates only to known frames at verified origins. Persist only non-sensitive theme preference in session storage; work belongs in protected persistent storage.

Provide skip link, named landmarks/frames, 2px offset focus rings and reduced-motion support. `[` toggles rail and `\` toggles split outside editing controls only. Separator supports arrows and reports its value; tabs and dialogs restore focus to the invoker. Announce search counts, save conflicts, run completion and stale approvals without reading an entire stream aloud. Test 390, 900, 1024 and 1440px, both themes, keyboard-only and 200% zoom. Re-measure contrast in the built shell; baseline measurements are not implementation evidence.

## Runtime and trust boundaries

| Owner | Contract / data | Forbidden shortcut |
|---|---|---|
| Local shell and control service | One loopback entry; session, origin and CSRF checks; map exercise/copy IDs to fixed actions. Join read-only Hub metadata with installed capabilities. | Executing manifest command text or accepting arbitrary filesystem paths/remote destinations from the browser. |
| OpenCode container | Author a proposed change to the selected learner copy only. Return session, base revision, changed files and diff. Opt-in approved model route. | Editing starter/platform, writing grades or inheriting Hermes credentials. |
| VS Code container | Prepared browser IDE on the same logical copy; manual editing must run offline. Only scoped learner files and approved offline tools. | Requiring Coder/Forgejo/cloud sign-in or exposing host home/Docker socket. This integration is the requested product target, not 001's minimal text-editor substitute. |
| PersonaDesk / Hermes container | Fixed persona grant, fixture and `draft_reply`; fake worker/template for CPU; real Hermes only with independent authorization. Persist result through the native job store. | Seeding a canned draft as successful execution, raw browser-supplied tasks, mail delivery. |
| Hermes WebUI / Workbench | Existing authenticated consent + token-v1 sidecar; one persona, GET only, SQLite read-only. Existing Hub is also GET only. | Moving approval/launch writes into either sidecar or exposing sidecar ports to host. |
| Vally evaluator | Read frozen selected artifact and protected grader inputs; return grader version, subject hash, expected/actual result and scope. | Grading a fresh rerun as the selected job; accepting preview-supplied verdicts. Existing executor needs a selected-run adapter. |
| Connector service | Only in authorized live mode: allowlisted destination/operation, scoped server-held credential, metadata-only payload and durable receipt. | Generic URL relay; sending mail, draft bodies, source files or secrets; assuming a simulated receipt is a live one. |

Volumes separate immutable starter, learner copies, native job state, session/consent, evaluation records and connector secrets. Preview learner content in an isolated origin/sandbox without control-plane authority. Restore retains copy/revision/run links; resetting a rehearsal advances only its generation. For exact existing SQLite/job/lock behavior and crash recovery see [001 data model](../../specs/001-learner-playground/data-model.md).

## Revision and delivery contract

1. Resolve exercise → copy → saved revision. Freeze brief, criteria, source digest and fixture reference when starting work. Use opaque IDs rather than display names.
2. Explicit Run → accepted run ID → native job ID → terminal status + canonical stored draft ID/hash. Replay of the same request returns the same run; a deliberate second run gets a distinct ID. Never infer success from the existence of a partial draft.
3. Verify the selected hash independently. Display `not checked`, `pass`, `fail` or `infrastructure error`, plus scope (`presentation`, `behavior`, `safety`). Preserve historical results after edits; mandatory failures block handoff. A negative control is never deliverable even when its expected failure was observed.
4. **Preview handoff** shows destination account/environment, operation, revision, evidence references and exact outbound values. Initial allowlist: exercise ID, opaque copy/revision/run references, verified artifact digest and scoped check outcomes. No body, hidden key, credential or email. Rehearsal preview is fully offline, labels each effect simulated and generates no network traffic.
5. **Confirm live handoff** is available only with separately authorized connector and verified revision. Bind approval to destination, operation, payload digest, revision and subject hash. Changing any value invalidates approval. Reject/revoke stops before submission. Model consent never authorizes delivery.
6. Persist intent and idempotency key before calling the external API. Distinguish pending, rejected, accepted (with receipt), failed and outcome unknown. If the remote API cannot deduplicate or reconcile an ambiguous submission, disable automatic retry and require operator reconciliation. Display “delivered” only on documented confirmation, not merely a transport acknowledgment.

## Failure and recovery

| Event | Visible state | Recovery invariant |
|---|---|---|
| Session expires or frame fails to load | Sign-in/retry overlay or pane-local error | Restore context; no automatic replay of side effects |
| Stream disconnects during job | Last known job ID, reconnecting/unknown | Read status of same job; do not start another |
| No search results / invalid manifest | Reset-filter hint / diagnostic for affected card | Other valid entries stay discoverable |
| Quota unavailable / rate limited | Not configured, degraded or exhausted; no invented spend | Disable only affected live action; local work persists |
| Stale revision or approval | Name reviewed vs current revision, disable confirm | Re-run, re-check or re-preview as applicable |
| Missing image, DB or offline asset | Capability unavailable with specific repair | No implicit install/download; no false readiness |
| Access denied or credential revoked | Explain boundary without data/secret details | Other personas, credentials and grader keys never shown |

## Delivery slices and acceptance ownership

| Slice | Demonstration and release evidence | Trace |
|---|---|---|
| A — prepared shell to stored draft | Start disconnected with empty state on both supported host families. Default Focus → Catalog → support → real PersonaDesk deterministic worker → exact Workbench draft/evidence in ≤5 min. Repeat; verify distinct jobs, identical substantive output, consent denial, no send or external traffic. | US1, FR-201/202/205/206/211/212 |
| B — offline brief to verified change | Two named copies, save brief and title edit in browser IDE, compare to starter, fail/fix presentation check; independently verify stored draft and expected failing control. Stop/start/reset, prove other copy and prior evidence survive. | US2/3, FR-203/204/207/210 |
| C — opt-in live agents | Witness OpenCode proposal accepted/discarded and real Hermes job on synthetic fixture, independently graded; revoke provider mid-run. Record versions, model/worker identity and redacted outcome. | US2/3, FR-204/205/207/208 |
| D — real external platform | Select approved sandbox API with idempotency/lookup support; inspect outbound fields and confirm one effect. Verify denial, replay, timeout reconciliation and revocation. No real email. | US4, FR-208/209 |

The lead must record measured evidence separately for mock UI, prepared runtime and live integration. Screenshots can establish visual fidelity, not offline closure, guarded execution or remote success.
