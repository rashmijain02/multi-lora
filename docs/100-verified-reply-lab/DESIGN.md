# Verified Reply Lab: design

This describes the first vertical slice as built. The motivation and evaluation plan are in
[PROPOSAL.md](PROPOSAL.md); the clause mapping is in [POLICY_COVERAGE.md](POLICY_COVERAGE.md).
The sections up to the threat model describe Part B (the reply verifier); Part A (the intake
gate) is in [Part A: intake gate](#part-a-intake-gate).
Paths below are relative to `workshops/100-verified-reply-lab/` unless they start with `docs/`.

## Architecture

```text
                 operator (host)                                       human reviewer
      principals.json (token hashes), active-policy.json                     ^
                        | read-only                                          |
  +---------------------v-----------------------------------------------+    |
  | verifier service (trusted)                                          |    |
  |  service.py  HTTP: /v1/cases, /v1/verify, /v1/render, /v1/check     |    |
  |  host.py     token -> persona; case ownership; policy selection     |    |
  |  policy.py   approved bundle (read-only)  verifier.py  backends.py  |    |
  |  renderer.py fixed templates              ledger.py (SQLite)        |----+ unsent draft
  +---------------------^-----------------------------------------------+      + envelope
                        | bearer token, loopback / internal network only
  +---------------------+-----------------------------------------------+
  | planner (untrusted): ScriptedPlanner (planner.py) or a Hermes model |
  | via hermes_plugin/ tools vr_get_case, vr_submit_plan,               |
  | vr_render_verified; repair at most twice                            |
  +---------------------------------------------------------------------+
```

The planner sees only `Case.model_view()`: untrusted email text, known and unknown fact
names, and untrusted assertions. It never sees the policy file, other personas' cases, the
ledger, or the operator folder, and it supplies no persona, fact, policy, or verdict.

## Components

| Component | Module | Role | Trusted? |
|---|---|---|---|
| Contracts | `verified_reply/contracts.py` | Strict `ReplyPlan` and `Case` parsers (unknown fields rejected), canonical JSON digests, `Decision` | Yes |
| Policy | `verified_reply/policy.py` | Parse and validate `policy-bundle/1`; policy index, approved list, operator override | Yes |
| Backends | `verified_reply/backends.py` | `PythonBackend` (Kleene three-valued) and `Z3Backend` (fresh context per check) | Yes |
| Verifier | `verified_reply/verifier.py` | Structural checks, obligations, decision order, redacted feedback | Yes |
| Renderer | `verified_reply/renderer.py` | `restricted-renderer/1`: greeting, ordered claim clauses, numbered questions, closing | Yes |
| Ledger | `verified_reply/ledger.py` | SQLite record of verifications and envelopes | Yes |
| Host | `verified_reply/host.py` | Principals, case ownership, verify/render/check, envelope binding | Yes |
| Service | `verified_reply/service.py` | Stdlib HTTP server, 64 KiB body limit, error mapping, no body logging | Yes |
| Client | `verified_reply/client.py` | `HttpClient` (urllib) and in-process `LocalClient` | Transport only |
| Planner | `verified_reply/planner.py` | `ScriptedPlanner` and `repair_loop` (one candidate plus at most two repairs) | No |
| Evaluation | `verified_reply/evaluation.py` | Labelled suite, backend comparison, mutation check | Independent |
| Demo and CLI | `verified_reply/demo.py`, `verified_reply/cli.py` | `vrl demo`, `compare`, `mutation-check`, `serve`, `verify`, `operator ...` | Mixed |
| Hermes adapter | `hermes_plugin/` | Three tools forwarding to the service with an operator-held token | No authority |

## Data contracts

| Record | Schema | Owner | Notes |
|---|---|---|---|
| Policy bundle | `policy-bundle/1` (`policies/*.json`) | Policy owner | Typed facts, a bounded expression AST, actions, claims, exclusions, verbatim source clauses |
| Policy index | `policy-index/1` (`policies/index.json`) | Policy owner | Default and approved bundles per persona; templates path |
| Operator override | `artifacts/operator/active-policy.json` | Operator (host) | Must name an approved bundle; read on every call |
| Templates | `reply-templates/1` | Policy owner | Clauses may use only declared slots bound to trusted facts |
| Case | `case/1` (`fixtures/cases/`) | Host | `null` facts are unknown; provenance per fact; untrusted assertions kept apart |
| Reply plan | `reply-plan/1` | Planner (untrusted) | At most 6 actions, 12 claims, 3 questions; IDs only |
| Verification result | `VerificationResult.to_dict()` | Verifier | Decision, obligations with status and sources, conflicts, missing facts, digests |
| Envelope | `verified-draft-envelope/1` | Host | Exact-draft receipt; see below |

The policy AST allows only `const`, `ref`, `all`, `any`, `not`, `eq`/`ne`, integer
comparisons, and `in`. No generated code, SMT text, or imports are executed.

## Verification semantics

The verifier first applies structural checks (`case_mismatch`, `persona_mismatch`,
`empty_plan`, `unknown_action`, `unknown_claim`, `exclusive_actions`,
`claim_without_action`, `unknown_question_fact`, `question_about_known_fact`,
`clarification_mismatch`). Any failure is `BLOCKED` and the solver is skipped.

Otherwise each planned action and claim yields an obligation `O` from the bundle
(`forbidden` -> false, `always` -> true, `permitted_if` -> its definition). Let `B` be the
domain constraints plus the known trusted facts. The verifier checks that `B` is consistent,
then runs two queries per obligation:

1. `B AND NOT O`: `unsat` means `O` holds in every completion of the unknown facts.
2. If that was `sat`, `B AND O`: `unsat` means `O` is definitely violated; `sat` means it
   depends on unknown facts (the missing facts are those `O` references).

| Decision | When | What the host allows |
|---|---|---|
| `POLICY_CONFLICT` | `B` is inconsistent (for example a known fact outside its domain) | Nothing; report to the policy owner |
| `INDETERMINATE` | A consistency check or a query returned `unknown` or timed out | Nothing; fail closed, no model fallback |
| `BLOCKED` | A structural check failed or an obligation is violated | Repair with redacted feedback |
| `NEEDS_FACTS` | Some obligation depends on unknown facts | A clarification plan |
| `VERIFIED` | Every obligation holds in every completion | Render and issue an envelope |

The order is exactly the order of the table. A solver model from query 1 is kept as a
witness: a possible completion, not a fact that occurred. Feedback cites subject, rule, and
source keys only (at most 8 lines), never labels or other accounts' facts.

### Python baseline and the Kleene gap

`PythonBackend` evaluates each expression with Kleene three-valued logic: an unknown fact is
`None`, `None AND false` is false, `None OR true` is true, otherwise unknown propagates. It is
sound (it never calls a violated rule safe), but it treats each occurrence of an unknown
fact independently. In `priya-refund-unknown`, the claim `request_will_be_routed` requires
`l1_recommendation_allowed OR billing_lead_route`. With `charge_kind` unknown, the first
needs `duplicate|erroneous` and the second accepts `other`, so the disjunction is true for
every possible charge kind. Z3 proves this and returns `VERIFIED` for the clarification
plan; Kleene evaluation sees `unknown OR unknown` and returns `NEEDS_FACTS`. The suite marks
such items `kleene_gap: true`, and `vrl compare` reports them. That gap, not speed, is the
concrete reason to use a solver; on simple predicates the Python baseline agrees.

## Envelope and receipt binding

`render` requires a `VERIFIED` result from the same persona and recomputes the active policy
digest and the case snapshot digest; if either changed it refuses. The envelope records
`envelope_id`, `verification_id`, persona, account, case, operation `review_draft`,
`draft_hash`, `plan_digest`, `snapshot_digest`, `policy_digest`, `policy_ref`,
`templates_digest`, renderer version, verifier backend and Z3 version, creation and expiry
times, the scope statement, and `envelope_digest` over all of these.

`check(envelope_id, draft, operation)` recomputes everything against current host state:

| Reason code | Cause |
|---|---|
| `draft_modified` | The draft bytes differ from `draft_hash` (any human or model edit) |
| `operation_mismatch` | The requested operation is not `review_draft` |
| `expired` | Past `expires_at` (default one hour) |
| `policy_changed` | The operator activated another bundle |
| `templates_changed` | The templates file changed |
| `evidence_changed` | The case snapshot changed |

Another persona's token gets `404` for the envelope, so existence is not leaked. The ledger
is host-owned; a client cannot present a receipt of its own making. Hashes here are
identity checks against that ledger, not signatures.

## Docker topology and trust boundaries

| | `verifier` | `agent` (compose profile `agent`) |
|---|---|---|
| Networks | `edge` (to publish the port) and `internal` | `internal` only (`internal: true`: no host or internet route) |
| Ports | `127.0.0.1:${VRL_HOST_PORT:-8796}:8790` (host loopback only; 8790 is container-internal) | None |
| Mounts | `policies` -> `/policy:ro`, `fixtures/cases` -> `/cases:ro`, `artifacts/operator` -> `/operator:ro`, volume `ledger` -> `/ledger` | `fixtures/plans` -> `/plans:ro`, `artifacts/agent-state` -> `/state` |
| Hardening | Read-only root, `tmpfs /tmp`, `cap_drop: ALL`, `no-new-privileges`, uid 10001, health check | Same image, entrypoint `vrl`, uid 10001 |
| Secrets | Token SHA-256 hashes only | Tokens via environment (`VRL_TOKEN`, `VRL_OTHER_TOKEN`) |

The operator changes policy on the host (`vrl operator activate`), which the verifier reads
through its read-only mount; the agent has no path to that file. The second token exists so
the demo can show a cross-persona request being refused.

## Hermes integration

Hermes is the agent harness; the verifier is a separate deterministic service. The plugin in
`hermes_plugin/` is a thin adapter, not an enforcement point.

- **Tools.** Toolset `verified_reply`: `vr_get_case {case_id}`, `vr_submit_plan {plan}`,
  `vr_render_verified {verification_id}`. Schemas set `additionalProperties: false`;
  handlers also reject extra arguments, return `{"ok": true, ...}` or
  `{"ok": false, "error", "message"}` capped at 8000 characters, and never raise.
  `vr_submit_plan` returns the decision, feedback, missing facts, the verification ID, and an
  instruction (repair at most twice; never claim anything blocked; stop on conflict or
  indeterminate). `vr_render_verified` returns the draft and envelope ID and says the draft
  is unsent and awaits human review.
- **Settings per profile.** Link `hermes_plugin/` into the profile's `plugins/verified_reply`
  folder, enable it, and set (as PersonaDesk's `scripts/setup_hermes.py` does for its own
  plugin):

  ```text
  hermes -p pd-priya config set plugins.entries.verified_reply.settings.token_file <path>
  hermes -p pd-priya config set plugins.entries.verified_reply.settings.verifier_url http://127.0.0.1:8796
  hermes -p pd-priya plugins enable verified_reply
  ```

  `verifier_url` must be a loopback host or every call returns `config_error`. `token_file`
  is read on each call (relative paths resolve against the workshop folder), so rotating or
  revoking a token takes effect immediately. **The token decides the persona.** One token per
  profile, issued with `vrl operator add-principal`; profiles are not tenants, so the file
  must be readable only by the operator account that runs that profile.
- **Useful hooks.** `pre_tool_call` can block a call or escalate it to approval and fails
  closed on callback timeout or exception; a verified profile could use it to deny legacy
  draft-writing tools. `/goal gate` runs deterministic completion commands before the LLM
  judge, so `vrl verify` or an envelope check could gate goal completion (current upstream
  adds `--freeze` to hash-check gate inputs; our pinned fork does not have it).
  `transform_llm_output(..., hold_stream=True)` withholds the final reply until it is
  rewritten, which could replace model prose with the rendered draft. Tool progress and
  reasoning have separate display settings, so verifier feedback need not reach end users.
- **Why handler-side enforcement is still required.** Hooks are configuration in the agent's
  own process. Hermes' `SECURITY.md` says the only security boundary against an adversarial
  LLM is the operating system, and profiles are not tenants. So the verifier runs in its own
  process or container with a read-only policy and a ledger the agent cannot reach, and it
  re-checks persona, policy digest, and snapshot on every render and check. A model that
  skips `vr_submit_plan` simply gets no envelope.
- **Not used.** The standard Hermes email gateway sends replies over SMTP; this workshop
  never uses it. Hermes' bundled Atropos RL integration was removed upstream
  (NousResearch/hermes-agent#26106, merged 2026-05-15), so any verifier-guided training stays
  outside Hermes.

### Related community plugins

| Plugin | What it does | Why it is not this lab |
|---|---|---|
| Axiom | SymPy/SciPy invariant checks | Its "QED" relies on SLSQP numerical optimization, and its middleware does not block calls; not a formal policy gate |
| JACKAL Verified | Bounded Lean-checked tools with receipts | Full path needs Apple Silicon on macOS 26; not about email policy |
| Hermes Verifier | A second LLM reviews outputs | Model judgment, and its phase gate fails open |
| Airlock | Taint tracking and approval escalation | Information flow, not policy obligations on a draft |
| Frame | Z3-checked taint paths in code | Code analysis, not reply plans |

None formalizes an email policy and binds the result to an exact draft.

## Threat model

| Threat | Control |
|---|---|
| Model claims an action happened ("refund issued") | `refund_issued` and `process_refund` are forbidden; `BLOCKED` |
| Email text asserts authority ("my manager approved") | Kept in `untrusted_assertions`; never a fact |
| Model supplies persona, facts, policy, or a verdict | Strict schemas reject unknown fields; persona comes from the token |
| Model guesses an unknown fact | `NEEDS_FACTS`; only clarification plans can pass |
| Model edits or extends the rendered draft | `draft_modified` on check |
| Reuse after a policy, template, or evidence change | `policy_changed`, `templates_changed`, `evidence_changed` |
| Cross-persona access | Unknown or other-persona IDs return 404 |
| Solver timeout or crash | `INDETERMINATE`; fail closed |
| Agent edits the policy or ledger | Not mounted in the agent container; read-only in the verifier |
| Remote verifier substitution | Plugin accepts loopback URLs only |

**Explicit non-claims.** No proof that trusted facts are true, that the policy translation is
faithful, that tone or empathy are right, that free prose outside the renderer is safe, or
that the verifier, renderer, or host are themselves bug-free. Prompt injection is contained
by treating email as data, not prevented. Envelope hashes are not signatures or authorization
to act. In-process mode (`vrl demo`) has no process boundary at all.

## Part A: intake gate

Part A decides which mail the AI may ever see. It is specified in
[specs/003-verified-reply-lab](../../specs/003-verified-reply-lab/spec.md) (user stories 7 to 16)
and lives in `verified_reply/intake/`. Everything below runs on a CPU without any AI call.

### Architecture

```text
  mini-mailbox .eml (fixtures/mailbox-mini)   scale corpus Parquet (opt-in, artifacts/corpus)
                 |                                         |  + overlay templates
                 v                                         v
   facts.py / eml.py / orgs.py: deterministic MessageFacts (no model-guessed categories)
                 |
                 v
   gate.py (trusted host side)  <- active RuleSet (ruleset_versions.py) + built-in protections
     inspectable? -> trusted sender without auth pass? -> protections -> owner rules
     (strictest wins; no match = human) -> automated markers forbid drafting -> limits (hold)
                 |
                 v
   store.py (SQLite: facts, bodies, decision history, holds)   accesslog.py (append-only)
                 |                                                    ^
                 v                                                    |
   host.py intake_next / intake_message --(bearer token)--> agent: GET /v1/intake/next
   cmd_*.py: route, explain, evaluate, check (analysis.py, Z3), export, log, savings
```

| Component | Module | Role |
|---|---|---|
| Facts | `intake/facts.py`, `eml.py`, `orgs.py` | Strict `MessageFacts`: sender, organization kind (from `policies/intake/organizations.json`, never display names), authentication, markers, language, attachments, size |
| Rules | `intake/rules.py` | `intake-ruleset/1` parser, condition evaluation, label-boundary domain matching, deterministic restatement |
| Gate | `intake/gate.py` | One route per message in a fixed order; limits and holds; CI/CD digest |
| Versions | `intake/ruleset_versions.py` | Proposed, checked, approved, rolled back; the mini fixtures are version 1 |
| Checking | `intake/analysis.py`, `translate.py` | Z3 checks of proposals; the scripted translator proposes only |
| Corpus | `intake/corpus.py`, `mailboxes.py`, `overlay.py`, `labels.py` | Pinned download, per-person mailboxes, test overlay, human labels |
| Savings | `intake/savings.py` | Send-everything versus gate-first estimate |
| Exports | `intake/exports/` | Gmail, Outlook, and Sieve filters with a simulated safety check, and importers |
| Access log | `intake/accesslog.py` | Hash-chained delivery log and the host-side delivery used by the API |

### Trust boundaries

- **The gate is on the host side** (research R15), in the same trust domain as the Part B
  verifier and separate from the agent. In the container topology the agent never reads a
  mailbox: it asks `GET /v1/intake/next` with its bearer token and receives only the next
  `drafting` or `summary` message for its owner, with disallowed attachment types removed
  and the route, deciding rule, version, and reason attached. `summary` mail carries
  `may_draft: false`. Filed, held, quarantined, and human-only mail has no API path at all.
- **Owner binding.** The token decides the persona; the intake owner is the persona id unless
  the host is given an explicit persona-to-owner map (`VerifierHost(intake_owners=...)`). For
  the mini-mailbox the persona ids are the owner ids. `GET /v1/intake/messages/<key>` answers
  only for messages already delivered to that owner and still admitted, else 404, so
  existence is not leaked across owners.
- **Every delivery is logged before it is returned.** The `ai_access_log` table holds
  `seq, owner, message_key, route, deciding_rule, rule_version, reason, delivered_at,
  prev_hash, entry_hash` and never a body. SQLite triggers refuse `UPDATE` and `DELETE`; each
  entry hashes the previous one, so an edit made after dropping the triggers is detected by
  `verify_chain` (`vrl intake log` prints the result and exits 1 when broken). Removing the
  newest entries is not detectable from the table alone; copy the last hash elsewhere if that
  matters. Rule changes write new decisions; logged entries keep the version that applied.
- **Proposals are untrusted.** The plain-language translator (scripted offline) only proposes
  JSON. `vrl intake check` and owner approval decide; the gate and translator cannot write
  labels or approve rules.
- **Off by default.** `vrl serve` exposes the intake endpoints only with `--intake-tier`, and
  keeps its loopback default.

### Rule checking with Z3

`analysis.py` encodes rule conditions over message facts in Z3, one fresh context and timeout
per query; `unknown` rejects. For a proposal it reports: a deterministic restatement; a preview
of newly admitted, newly excluded, and unchanged messages on the mailbox; protected leaks (a
constructed message that the proposal admits and a protection matches, which rejects);
counterexamples for sender and word leaves (for example a lookalike address that a substring
rule would trust); conflicts and dead rules; and the owner's own examples (any disagreement
rejects). Approval stores the report digest, so an edited report cannot be approved.

Counterexamples are searched over a finite partition of representative senders rather than
free strings: every address and domain constant in the rule set, protections, and trusted
list, plus fresh subdomains, look-alikes, and one unrelated domain for each domain. This is
complete for equality (`sender.address is/in`) and label-boundary (`sender.domain is`, with or
without subdomains) rules, so "none exists" is a proof (`method: "proof"`). Substring sender
tests are only probed with look-alikes built from their text (`method: "probe"`, "none found
among N probe senders (not exhaustive)") and are never reported as proven safe. See the module
docstring in
[`verified_reply/intake/analysis.py`](../../workshops/100-verified-reply-lab/verified_reply/intake/analysis.py).

### Mail-client export semantics

Exports never re-implement the gate in the client. They move admitted mail into one
**AI-Eligible** folder or label and leave everything else in the Inbox. The matching below is
how the safety check models each target (positive tests at their broadest documented
reading, exclusions at their narrowest); live behavior in the clients is unverified.

| Target | Sender | Domain trust | Subdomains | Words | Automated markers | Authentication |
|---|---|---|---|---|---|---|
| Gmail `mailFilters.xml` (`from`, `subject`, `hasTheWord`, `doesNotHaveTheWord`, `label`, `shouldArchive`) | `from:` modelled as a substring of the From header | Not expressible exactly: exported as the exact addresses observed in the mailbox (stricter) | Same enumeration | Substring for admits; protected words excluded as whole words | Not expressible (omitted; leaking senders removed) | Not expressible (omitted; senders with forged copies removed) |
| Outlook Graph `messageRule` | `fromAddresses` exact | `senderContains` is a substring: observed addresses instead (stricter) | Same enumeration | `subjectContains`, `bodyContains`, `bodyOrSubjectContains` substrings; one test per field | Exceptions `headerContains` for List-Id, List-Unsubscribe, Precedence, Auto-Submitted, delivery reports | `headerContains` `dmarc=pass` (forgeable unless the server strips it) |
| Sieve (RFC 5228, `fileinto`, `body`) | `address :all :is` | `address :domain :is` | `address :domain :matches "*.x"` | `header :contains "subject"`, `body :text :contains` | `not exists`, `not header :contains` | `header :contains "Authentication-Results" "dmarc=pass"` (same caveat) |

Compilation turns each admitting rule into clauses (disjunctive normal form) and adds the gate's
own checks where the target can express them: protected-category words as exclusions, the
automated-mail exclusions for `drafting`, and the authentication test for trusted domains.
Leaves a target cannot express (`recipients.*`, `lang`, `thread.position`, attachments,
calendar method, `inspectable`, limits) are reported as approximated or omitted, never
silently dropped. A refinement step then simulates the target on the owner's mailbox and
removes the senders (or, for Sieve and Outlook, excludes the exact senders) whose mail would
reach AI-Eligible although the gate keeps it from the AI; a rule with nothing safe left is
omitted. Finally the written file is parsed back with the target's importer and simulated
again: the export command exits 1 unless `extra_ai_eligible` is 0. The report also counts
admitted mail the export does not file (the price of being stricter). Importers turn
filter files back into proposed rules (substring senders become exact addresses or domains,
which is stricter; `*.x` becomes the domain with subdomains, which the check preview shows)
and run the same check as `vrl intake check`.

### Savings method

`vrl intake savings` compares two policies on the same deduplicated messages: send everything
to the AI, or gate first. Estimated input tokens per message are
`ceil(characters / chars_per_token[lang]) + overhead`, with the ratio (4.0 for all four
languages) and the 300-token per-message overhead declared in
`policies/intake/price-scenarios.v1.json` together with two illustrative prices (low and high
per million input tokens). All figures are labelled estimated; totals must reconcile (each
message counted once under each policy) or the command exits 1. Missed mail counts only
messages with a hand-written expectation. An opt-in calibration (`--calibrate N
--approve-spend`) measures a sample with a configured model and is labelled measured.

## Extension points

- **New persona:** a new bundle, templates, index entry, cases, and plan scripts; no verifier
  code changes for rules that fit the AST.
- **Richer rules:** add AST node types in `policy.py` and both backends together, then extend
  the suite and mutation check before trusting them.
- **Another backend:** implement the `Session` protocol in `backends.py` (for example clingo
  or OPA as measured comparators).
- **Real planner:** any model that emits `reply-plan/1` through the Hermes tools or
  `HttpClient`.
- **Workbench receipts:** a read-only view of envelopes and `check` results in the Persona
  Portal sidecar.
