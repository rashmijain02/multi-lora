# ReplyOps: Bring Your Own Email, Build Better Drafts

**Status:** Phases 0 and 1 implemented offline; Phase 2 drafting/revision runs offline with a
deterministic fake LM only (no model calls, no sending; its approved-model smoke is still
open); phases 3-5 remain design. See [What runs today](#what-runs-today-phases-1-2) and the
[Phase 0/1 evidence](evidence/phase-0.md).
**Theme:** personal email drafting, replay, and governed continuous improvement with DSPy/GEPA.
"Theme G" remains a provisional label until its official wording is supplied.

ReplyOps is an account-agnostic framework: users provide their own authorized email exports
as CSV, JSON, JSONL, or later an account connector. It creates personalized unsent replies
for approved synthetic counterparts of imported mail (drafting replies to real incoming mail is
a future real-mail design; not in phases 0-5),
captures explicit user corrections, replays historical threads, and proposes versioned
improvements. **Input defaults to real and must be converted before downstream use.**
Only an authorized explicit "already synthetic" declaration skips regeneration; validation
and approval still apply. **Hermes/PersonaDesk is the harness from the first phase.**
It is not limited to fictional personas, one mail provider, or enterprise scale.

## The product loop

1. **Bind identity:** use an explicitly provisioned Hermes/PersonaDesk profile and authorized
   operator. Arbitrary owned accounts are supported in the design, not just fictional personas.
2. **Import and declare:** select a CSV/JSON/JSONL file, mapping and consent. Omitted
   classification means real; filenames and embedded flags cannot change it.
3. **Convert or validate:** real/default input undergoes local abstraction and synthetic
   generation. Explicitly synthetic input skips regeneration only. Both require privacy,
   quality, license, split-provenance and approval checks.
4. **Draft and revise:** use approved synthetic context, inspect evidence, edit or reject,
   and retain every version. Real/default content in new corrections returns to conversion.
5. **Replay and improve:** replay approved synthetic threads without future leakage, run
   bounded GEPA, evaluate on sealed synthetic cases, and require operator release approval.
6. **Operate and roll back:** preserve PersonaDesk's scoped jobs/reviews and release controls.
   No raw mail reaches downstream models, even local ones; no automatic sending. An optional,
   reviewed local model may read raw source only inside the private conversion boundary, for
   abstraction; no model downstream of conversion ever receives raw or unapproved content.

Scope of the core design: drafts are produced only for approved synthetic counterparts of
imported mail. Drafting replies to real incoming mail, projecting drafts into a real mailbox,
and shadow/canary runs on live traffic require a separate future real-mail drafting design
and are out of scope for phases 0-5.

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
The [planning-agent input](../../workshops/prompt-evolution-lab/prompts/planning-agent.md)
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
| 4 | Bounded GEPA, independent evaluation and explicit DSPy release components | Passing evidence, separate approver, budget/consent checks and compatible rollback |
| 5 | Existing Portal read views and scoped scheduling over approved synthetic data; mailbox draft projection is future real-mail design, not in phases 0-5 | No UI/cron permission escalation; operational and revocation tests |

Phases 0 and 1 are implemented, and Phase 2 runs with a fake LM only (see
[What runs today](#what-runs-today-phases-1-2)); phases 3-5 remain a plan. No real model calls,
GEPA, conversion of real input, or services exist yet.

## Synthetic-data tools and licensing

The [synthetic-data specification](SYNTHETIC_DATA.md) defines a mandatory, non-bypassable
input-conversion stage using **Faker** (fictional entities), **Presidio** (local detection/
redaction support), and original scenario templates. An optional local DSPy generator is
allowed only after model/resource review. Hermes Agent, Faker, Presidio, DSPy, and GEPA upstream licenses
were checked as MIT (branch-tip LICENSE files); pinned dependencies and model assets still need their own audit.
The default template generator requires no downloaded model or hosted API.

Original ReplyOps materials use the scoped [MIT license](../../workshops/prompt-evolution-lab/LICENSE).
The default dependency/resource policy permits MIT/BSD/Apache-style permissive licenses,
with notices preserved; unknown, copyleft, research-only, and restricted-use assets are blocked.
This does not relicense private emails, third-party data, the whole repository, or model weights.

Replacing names alone is insufficient. Real email stays in a private local boundary,
generation reconstructs fictional facts and replies, and optimizer identities cannot read
the raw store. Source-derived synthetic data remains private by default: it is not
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

1. Read the [proposal](PROPOSAL.md), especially import contracts, consent, replay, and data tiers.
2. Fill the [planning prompt](../../workshops/prompt-evolution-lab/prompts/planning-agent.md)
   with actual source schema, account scope, provider approvals, constraints, and budget.
3. Review the [Hermes-first phase gates](HERMES_INTEGRATION.md) before implementation:
   phases 0 baseline/registration, 1 Hermes-native ingress, 2 DSPy drafting/revision,
   3 synthesis and replay, 4 bounded GEPA and release, 5 Portal views and scheduling.
4. Confirm licenses, endpoint capabilities, privacy approval and complete orchestration/
   synthesis/evaluation/optimization budgets before separately authorizing implementation or live runs.

This workshop builds on the reviewed-draft and learning patterns in
[PersonaDesk](../personal-agent-multilora/README.md) and requires its Hermes integration
in the delivered workflow. It does not require the fictional personas or a mail server.
No existing PersonaDesk permissions are changed: ReplyOps registers only when a profile's
plugin settings opt in.

## What runs today (Phases 1-2)

Code lives in `workshops/prompt-evolution-lab` (package `replyops`, standard library only
except the lazily imported Phase 2 DSPy worker, with its own `pyproject.toml` and `uv.lock`). PersonaDesk gains only an opt-in hook: the plugin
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
  and pass identifier/secret pattern checks (regex heuristics; Presidio and copying gates
  arrive in Phase 3). A different authorized operator approves the exact records digest,
  which creates an immutable snapshot outside the private store.
- **Fake draft** (Phase 1 baseline, kept as the fallback): a deterministic offline drafter
  writes an unsent draft for one approved synthetic thread into the PersonaDesk
  job/draft/review ledger. Real, quarantined, unapproved or modified data is refused with an
  explicit code. Nothing is sent.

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
- **Revise, review, history**: every revision is retained. `revise` must name the latest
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
  private quarantine, not used as feedback until Phase 3 conversion exists. Only an explicit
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

Setup and checks (start at the repository root):

```powershell
Set-Location workshops/prompt-evolution-lab
uv sync
uv run pytest -q             # gate tests; outbound sockets are blocked in every test
uv run ruff check .
Copy-Item config/operators.example.json config/operators.json   # then set the OS user names
uv run replyops --profile ro-demo import fixtures/demo-export.csv --mapping fixtures/demo-mapping.json
uv run replyops --profile ro-demo list
```

The demo export (`fixtures/demo-export.csv`, with its mapping and provenance manifest) is
original fictional MIT material on reserved `.test` and `example.com` names. Imported without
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
`workshops/prompt-evolution-lab/artifacts/` folder.

`draft` needs DSPy, so it runs from this workshop's environment; inside a Hermes environment
without DSPy it fails with `DSPY_UNAVAILABLE`.

### Security boundaries and known limitations

- **Operator identity.** The operator is the OS account of the process (Windows: the process
  token user via `os.getlogin()`; POSIX: the effective UID's name). `LOGNAME`, `USER`,
  `LNAME` and `USERNAME` are ignored, so an environment variable cannot impersonate another
  operator. This is still *not* real four-eyes approval: one OS user listed for an account
  is one operator, and a person who can run commands as two listed OS users (or edit
  `operators.json` and re-pin it) can act as both. Genuine separation of importer and
  approver needs a separate per-operator credential, planned before any real-data phase.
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
  start a new `REPLYOPS_HOME` (a separate, empty registry). One person able to act as two
  pinned OS users can still combine their rights (see Operator identity).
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

Not yet implemented: any real or hosted model call (including the Phase 2 approved-model
smoke), conversion of real input or corrections, Presidio/copying/review gates, replay, GEPA,
Portal views, and any mailbox access.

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
obligations automatically. Only phases 0-1 and the fake-LM part of Phase 2 are implemented:
real imports and corrections stay quarantined, and no conversion or privacy gate has run on
real data.
