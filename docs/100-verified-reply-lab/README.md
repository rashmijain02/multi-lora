# Verified Reply Lab (start here)

The Verified Reply Lab adds one responsibility to the email-response theme: **checking what
a reply may claim and do before a human sees the draft.** A neural planner proposes a typed
reply plan (actions, claims, questions). A separate, deterministic verifier checks that plan
against an approved formal policy and host-owned evidence with Z3. Only a `VERIFIED` plan is
rendered, through fixed templates, into an **unsent** draft with a receipt bound to that exact
text. A human still reviews everything. Nothing is ever sent.

The design and research basis are in [PROPOSAL.md](PROPOSAL.md); the architecture is in
[DESIGN.md](DESIGN.md); the clause-by-clause policy mapping is in
[POLICY_COVERAGE.md](POLICY_COVERAGE.md).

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

First vertical slice, CPU only:

- **Built:** Priya (support) refund and escalation rules as policy bundles v1 and v2, three
  fictional cases, a **fake scripted planner**, a Python (Kleene three-valued) baseline and a
  Z3 backend, a restricted renderer, a verifier service with a ledger and exact-draft
  envelopes, a Docker topology, and a Hermes plugin adapter.
- **Not built:** Daniel and Noah scenarios, a real model planner run, Workbench receipts,
  Vally integration, and any mailbox projection. The Hermes plugin has unit tests with a fake
  client only; it has not been run inside a real Hermes install.
- **Never:** sending, refunds, or escalation-system writes.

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

## Next steps

1. Second slice: Daniel (invoice/PO, currency, approval records) and Noah (time zones,
   busy windows, privacy) with cross-rule and temporal constraints.
2. A real planner: install `hermes_plugin/` in a PersonaDesk profile and let a model call
   `vr_get_case`, `vr_submit_plan`, and `vr_render_verified` (see [DESIGN.md](DESIGN.md#hermes-integration)).
3. Read-only verification receipts in the [Persona Portal](../080-persona-portal/README.md)
   Workbench, next to the existing drafts.
