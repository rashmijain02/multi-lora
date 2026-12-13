# Synthetic-First Learning and Permissive Licensing

**Status:** implementation specification. Phase 3 implements an offline subset (template + Faker
generator, local Presidio and string-overlap gates, split manifests, budget ledger, approval and
replay; see [Phase 3 implementation](#8-phase-3-implementation-status)). It is not a verified
privacy system.
**Non-bypassable requirement:** input is treated as real unless an authorized user explicitly
declares it already synthetic. Real/default input must be converted before any learning
use: replay datasets, feedback, evaluation, or prompt optimization. (Production drafting may
read real mail directly; see the two-mode note in section 1.) A synthetic declaration skips
regeneration only; it does not skip validation, privacy/quality/license checks, or approval.
Raw emails, merely redacted copies, original replies, and raw edits stay inside conversion.

**Scope of this document:** the specification. What is implemented, and how, is listed in
[section 8](#8-phase-3-implementation-status) and the workshop guide; everything else here is
still design.

## 1. Two data boundaries

```text
PRIVATE LOCAL CONVERSION BOUNDARY              APPROVED SYNTHETIC BOUNDARY
Authorized CSV / JSON / JSONL
  -> canonical private history
  -> source-group/time split (including sealed source families)
  -> local detection and abstraction
  -> reviewed generic scenario specifications
  -> synthetic thread + facts + reply + rubric
  -> local privacy/utility/license gates
  -> approved immutable synthetic manifests -----> synthetic drafting / replay
                                                  -> synthetic train / validation
                                                  -> baseline + DSPy/GEPA
                                                  -> independent synthetic held-out evaluation
                                                  -> owner release decision

Explicitly declared synthetic input
  -> same validation / privacy / quality / license checks
  -> approved immutable synthetic manifest (regeneration skipped only)
```

The optimization process cannot mount the raw store, source mapping, private index, raw
profile, or feedback ledger. It receives synthetic messages, fictional evidence, an approved
generic style profile, and reconstructed policy rules only. Source lineage stays local;
crossing the boundary is an explicit authorized release, not a file rename.

Raw input is accessible only to authorized import/conversion and source-fidelity review,
not the Hermes controller, draft writer, replay worker, optimizer, or evaluation model.
Two modes (owner decision 2026-12-05): **production drafting** may use the account's real
imported mail directly with any configured model (local or hosted; this repository wires only
the offline fake LM) and needs no extra consent step; drafts stay unsent and human-reviewed.
**Learning** (training, optimization, evaluation, replay datasets, feedback) always goes
through the default-real -> conversion -> approved-synthetic guardrails unless input is
explicitly declared synthetic and approved, and nothing drafted from real mail (nor its
revisions or corrections) is learning material. There is no real-test exception on any learning
path, including for a local model. Projecting drafts into a real mailbox and sending are out of
scope.
Sealed real source families are converted under an isolated evaluation-data workflow using
a frozen generator recipe; only their approved synthetic counterparts reach evaluation.
Report synthetic results and source-family coverage, not measured performance on real mail.
No automatic reinsertion of original identities/facts into output drafts is part of this design.

Synthetic data is still restricted derived data by default. Detection, fake names, and
paraphrasing do not prove anonymization, differential privacy, ownership, or publication rights.
Public export is disabled until a separate rights/privacy decision. No real data is accessed
or uploaded while preparing this proposal.

### Input declaration contract

| Import declaration, set outside record content | Required behavior |
|---|---|
| Omitted | Default `real`; conversion required |
| Explicit `real` | Conversion required |
| Explicit `synthetic`, by the authorized importing operator | Skip regeneration; run all other gates |
| Unknown value, conflicting/mixed declarations, or unauthorized actor | Reject import classification explicitly |
| `synthetic=true` inside an email/CSV row/JSON record or a model response | Untrusted content; cannot change import classification or approval |
| Previously approved synthetic artifact | Verify classification, digest, scope, consent and still-valid approval; changed content requires revalidation |

No automatic inference from file names, domains, formats, a Faker seed, or apparent fake
content. Require an explicit confirmation with scope (whole import or separately registered
batch), actor, timestamp, and content digest; never a preselected synthetic checkbox.
Treat a mixed real/synthetic file as real by default, or split it into separately declared
imports. If a synthetic-declared file contains detected real/private material, quarantine
it as `SYNTHETIC_DECLARATION_REJECTED`; require reclassification and conversion, not a bypass.
The owner's declaration is not proof of anonymity, licensing, or suitability for learning.

## 2. Concrete tools and licensing

Primary upstream license files checked on 2026-12-04. These checks used branch-tip LICENSE
files; record a tag/commit or package version with SPDX for each before release.

| Component | Role | Checked upstream license |
|---|---|---|
| [Faker](https://faker.readthedocs.io/en/master/) | Seeded fictional entities and constrained variation; use custom reserved-domain providers | [MIT](https://raw.githubusercontent.com/joke2k/faker/master/LICENSE.txt) |
| [Presidio analyzer/anonymizer](https://presidio.dataprivacystack.org/) | Local PII detection/redaction support plus custom domain/secret recognizers; not the synthetic generator | [MIT](https://raw.githubusercontent.com/data-privacy-stack/presidio/main/LICENSE) |
| [DSPy](https://dspy.ai/) | Optional local scenario-generation module and the planner/writer/evaluator interfaces | [MIT](https://raw.githubusercontent.com/stanfordnlp/dspy/main/LICENSE) |
| [GEPA](https://github.com/gepa-ai/gepa) | Instruction optimization after synthetic-data approval | [MIT](https://raw.githubusercontent.com/gepa-ai/gepa/main/LICENSE) |
| [Hermes Agent](https://github.com/NousResearch/hermes-agent) | Required harness from the first phase; PersonaDesk's scoped plugin tools dispatch bounded jobs | [MIT](https://raw.githubusercontent.com/NousResearch/hermes-agent/main/LICENSE) |
| ReplyOps scenario compiler/templates | Original deterministic reconstruction, entity constraints, provenance and approval gates | [MIT](../../workshops/090-prompt-evolution-lab/LICENSE) |

Presidio originated at Microsoft and now documents a transition to Data Privacy Stack
(unverified here; confirm before relying on it - the Microsoft repository remains the
fallback reference).
Pin the chosen distribution and verify its actual source; do not infer package provenance
from an old repository URL. Its documentation explicitly warns that detection cannot find
all sensitive information. Faker generates values; it does not understand email intent or
guarantee that a generated person's name cannot match a real person.

Default synthesis needs **no generator model**: an owner-reviewed generic scenario,
original templates, and Faker create fictional evidence and coherent email/reply pairs.
Local abstraction starts with recognizers, typed fields, and owner confirmation; it does
not pretend regex can infer every business intent. Optional local LLM extraction/generation
is a separately tested backend, with human-reviewed output and independently checked labels.
An optional, reviewed local model may read raw source only inside the private conversion
boundary, for abstraction; no learning-path model downstream of conversion ever receives raw or
unapproved content (the production drafting model is the separate mode described in section 1).
No automatic model download or cloud call occurs.
Hermes integration starts with registration/identity/receipt contracts and fake providers;
see the [phased integration design](HERMES_INTEGRATION.md). Early offline library tests
need no model, but cannot substitute for proving the actual Hermes plugin path works.
Inspect controller context and tool receipts so raw mail cannot leak through orchestration.

### License policy for the shipped framework

- Original ReplyOps code, prompts, templates, and documentation in
  `workshops/090-prompt-evolution-lab/` and `docs/090-prompt-evolution-lab/` use the scoped
  [MIT license](../../workshops/090-prompt-evolution-lab/LICENSE).
- Third-party dependencies retain their notices and licenses. Permit `MIT`, `BSD-2-Clause`,
  `BSD-3-Clause`, `Apache-2.0`, and compatible standard permissive runtime licenses
  such as `PSF-2.0` and `ISC`, subject to compatibility review. "MIT-like" does not mean
  relabeling Apache/BSD code as MIT.
- Block missing/unknown licenses, unreviewed exceptions, copyleft, noncommercial,
  research-only, and restricted-use assets from the default distribution. Resolve
  dual-license expressions against an explicitly permitted option. Do not silently waive gates.
- Reviewed exception (owner decision, 2026-12-05): `MPL-2.0` is permitted for **unmodified**
  third-party dependencies only (currently `certifi`, and `tqdm`/`orjson` via DSPy). MPL-2.0 is
  file-level copyleft; modifying those files, or vendoring them, requires a new review.
- Reviewed permissive additions (owner decision, 2026-12-05): `0BSD`, `Zlib` and `CC0-1.0` are
  permitted (currently through numpy's compound license expression), with notices preserved.
- Phase 3 pinned closure: see the [dependency inventory](#phase-3-dependency-inventory) below.
- Before installation/release, audit **the complete pinned dependency closure**, including
  Presidio NLP backends and model packages, language resources, tokenizers, model weights,
  sample datasets, and container base images. Top-level MIT licenses do not certify these.
- Record package/version or model revision, source digest, SPDX expression, license text,
  notice obligations, and approval in the dependency inventory/software bill of materials.
  Keep required attribution and notices when redistributing.
- A model runtime's license does not license its weights. No model is selected here;
  the optional local generator is blocked until its exact weights/tokenizer/resources have
  acceptable licenses and proven compatibility. The template backend remains available.
  Even when approved, it reads raw source only inside the private conversion boundary.
- Hosted APIs are optional integrations governed by provider terms, not MIT software.
  Do not make a proprietary service a required step of the default workflow.

### Phase 3 dependency inventory

Packages added to `workshops/090-prompt-evolution-lab/uv.lock` by Phase 3 (dependency groups
`synthesis` and `presidio`), with the license read from each installed distribution's metadata
(`License-Expression`, else `License`/classifiers) on 2026-12-05. All are unmodified.
`presidio-anonymizer` is **not** installed: conversion reconstructs text instead of redacting
it, so the anonymizer (and its `cryptography` dependency) is not needed.

| Package | Version | SPDX (from metadata) | Role |
|---|---|---|---|
| faker | 40.69.0 | MIT | Fictional entities |
| presidio-analyzer | 2.2.366 | MIT | Local PII detection |
| en-core-web-sm | 3.8.0 | MIT (model package) | spaCy NER model, pinned wheel URL |
| spacy | 3.8.18 | MIT | NLP engine |
| spacy-legacy / spacy-loggers | 3.0.12 / 1.0.5 | MIT | spaCy |
| thinc | 8.3.14 | MIT | spaCy |
| blis | 1.3.4 | BSD-3-Clause (classifier: BSD) | spaCy |
| cymem / murmurhash / preshed | 2.0.16 / 1.0.16 / 3.0.13 | MIT | spaCy |
| srsly / catalogue / confection / wasabi / weasel | 2.5.6 / 2.0.10 / 1.3.4 / 1.1.3 / 1.0.1 | MIT | spaCy |
| cloudpathlib / smart-open | 0.26.0 / 10.0.3 | MIT | weasel |
| typer / rich / markdown-it-py / mdurl / annotated-doc | 0.29.3 / 15.0.0 / 4.3.0 / 0.1.2 / 0.0.7 | MIT | CLI helpers |
| shellingham | 1.5.4 | ISC | typer |
| click | 8.5.1 | BSD-3-Clause | presidio |
| jinja2 / markupsafe | 3.1.6 / 3.0.4 | BSD-3-Clause | spaCy |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | presidio, spaCy |
| phonenumbers | 9.0.45 | Apache-2.0 | presidio phone recognizer |
| tldextract / requests-file / filelock | 5.4.0 / 3.0.1 / 4.3.3 | BSD-3-Clause / Apache-2.0 / MIT | presidio (recognizers that use tldextract are not registered) |
| httpx / httpcore / h11 | 0.29.0 / 1.0.9 / 0.16.0 | BSD-3-Clause / BSD-3-Clause / MIT | transitive (not called by ReplyOps; tests block sockets) |
| setuptools / tzdata / wrapt | 84.2.1 / 2026.6 / 2.5.2 | MIT / Apache-2.0 / BSD-2-Clause | transitive |

numpy's compound expression (`0BSD`, `Zlib`, `CC0-1.0` beside BSD-3-Clause and MIT) is
covered by the owner decision of 2026-12-05 in the license policy above. Open review items:
`en_core_web_sm` is MIT-licensed as a package, but its training-corpus
provenance (OntoNotes 5) is not covered by this audit; source digests and notice files for
redistribution are recorded only in `uv.lock` hashes so far. Nothing is redistributed today.

This license applies to original ReplyOps contributions only, not the repository as a whole,
the existing PersonaDesk project, imported emails, correspondents' text, or generated
derivatives for which redistribution rights have not been established. Sanitizing an email
does not acquire copyright rights. Publish original independently authored fixtures by
default; source-derived generated corpora stay private unless separately cleared.

## 3. Mandatory generation pipeline

1. **Import, declare, and consent.** Default classification to real. Quarantine files locally;
   record any explicit synthetic declaration separately from row content, with actor and digest.
   Separate synthesis, import, inference and learning purposes. Real/default inputs follow
   steps 2-10. Declared synthetic input skips source abstraction/generation only, still
   requiring split provenance, validation, privacy/utility/license gates and approval.
2. **Split before generation.** Group related threads, source incidents, templates, and
   near-duplicates; assign train/validation/private-test by time. Derivatives inherit the
   source group and split. Never generate development scenarios from sealed test emails.
   A separate evaluator-controlled preparation job converts sealed test source groups using
   the frozen recipe without revealing them or their derivatives to development workers.
3. **Detect and abstract locally.** Detect identifiers, secrets, customer/vendor names,
   internal URLs, signatures, quoted messages, unique project details, and unusual events.
   Remove/generalize content into allowlisted fields: coarse intent, required response
   actions, broad style choices, uncertainty, workflow constraints, and generic error types.
   Unsupported languages/recognizers or unresolved confidential facts block approval.
4. **Approve a scenario specification.** The owner reviews a generic scenario, not merely
   a version of the original with names replaced. Specific dates, amounts, addresses,
   identifying events, and proprietary clauses are removed or independently reconstructed.
   A scenario too distinctive to generalize is excluded; never force every email into training.
5. **Create a fictional world.** Generate new entities, internal references, schedules,
   amounts, and rule IDs independently of original values. Preserve necessary relationships
   such as "invoice exceeds approval threshold," not the original amount or customer.
   Use `person-001@example.test`, `SYN-*` identifiers, and non-routable fixture URLs;
   never use randomly generated deliverable addresses, real credentials, or live payment data.
6. **Generate whole coherent conversations.** Render incoming messages, fictional fact
   documents, approved style preferences, safe reply examples, and rubric constraints from
   that world. Keep identities/dates consistent within a conversation and regenerate them
   independently across families. Vary wording, length, locale, missing details, tone,
   quoted text, ambiguity, and injection attempts without changing the intended rule.
7. **Validate independently.** Check chronology, thread linkage, evidence references, recipient
   scope, policy satisfaction, critical omissions, and accidental answer leakage.
   Labels derive from the fictional world and reviewed policy, not the generated reply's
   assertion that it is correct. Human adjudication controls semantic uncertainty.
8. **Run leakage checks inside the private boundary.** Scan synthetic messages, replies,
   profile/policy text, metadata, feedback, and prompts for original identifiers and copied
   content. Compare with raw sources locally, never upload both to a third-party similarity
   service. Reject/quarantine suspicious candidates with non-sensitive reason codes.
9. **Approve and freeze.** An authorized owner/privacy reviewer approves a specific content
   digest, generator version, split manifest, rights classification, and report. This grants
   optimizer use only, not publication or sending. A changed artifact loses approval.
10. **Release synthetic-only downstream.** Replay, feedback, evaluation and GEPA accept only
    the approved synthetic snapshots (production drafting of real mail is a separate mode whose
    output never enters them). All later real corrections repeat conversion before
    downstream use; explicit synthetic corrections still require validation and approval.

Deterministic seeds reproduce a synthetic version but are not privacy controls. A replacement
dictionary that maps original identities to generated ones remains private and is never
packaged with the synthetic corpus; prefer reconstruction without a one-to-one public map.
Local opaque lineage supports deletion without embedding raw hashes/addresses in exports.

## 4. Synthetic case contract and enforced eligibility

`SyntheticReplyCase` contains:

- schema version, synthetic case/family IDs, account-scoped opaque dataset ID, and split;
- synthetic message thread, fictional facts/evidence, reconstructed policy and approved
  coarse style profile, with their own pre-reply cutoff;
- synthetic reference reply, expected behaviors, prohibited claims, and evaluation rubric;
- generator/template/model revisions and seed when generated here; source provenance and
  honestly marked unknowns for explicitly declared synthetic imports; derivation class
  (`original_fixture` or `source_derived`);
- artifact digest, privacy/quality/license report digests, approval identity/status,
  consent-policy version, declared input class, declaration actor, and conversion receipt
  (or a validated explicit-synthetic exemption). Private source mapping stays outside payloads.

Every downstream dataset/context loader must reject raw email schemas and accept only registry-backed
`SyntheticReplyCase` artifacts. A self-declared `synthetic=true` or `approved=true` is
insufficient. Verify digests, approval authority, unrevoked consent, accepted licenses,
complete gates, allowed split, and that every referenced profile/policy/evidence object
is in the same approved synthetic snapshot. Missing/expired approval or mutated content
produces `SYNTHETIC_DATA_NOT_READY`; never fall back to raw input.

Enforce process/storage permissions in addition to types. Optimizer, reflection, and
optimization-evaluator identities have no raw-store credentials or retrieval route.
The importer/synthesizer must not grant downstream permissions simply because a file
was successfully parsed. Newly imported or edited real data returns to quarantine.

## 5. Privacy, utility, and leakage acceptance

Proposed gates, to calibrate on original planted fixtures before using any real data:

| Gate | Required result |
|---|---|
| Structure | 100% parseable canonical synthetic cases, coherent IDs/times, valid evidence and rubric |
| Identifiers/secrets | Zero detected original addresses, IDs, secrets, internal domains, or supplied protected strings across every payload field |
| Copying | Quarantine any non-allowlisted exact normalized source span >=12 tokens or 5-token-shingle Jaccard >=0.30; exact duplicate cases always blocked |
| Distinctiveness | Human review for retained unusual events, proprietary facts and combinations of quasi-identifiers; unresolved cases excluded |
| Semantic utility | All mandatory scenario obligations preserved; no generated reference reply violating a critical rule |
| Splits | Zero connected source/derivative families across partitions, including paraphrases and shared generated worlds |
| Consent/license | Approved purpose, revision-specific rights record, permitted pinned tools/resources, and unrevoked approval |
| Review | Owner reviews every source-derived blueprint; all privacy flags and critical synthetic cases adjudicated before downstream release |

Copying thresholds are conservative engineering heuristics, not anonymity guarantees.
An allowlist covers reviewed public boilerplate only; it cannot exempt unique private text.
Short identifiers must still be detected even when shorter than the span threshold.
Use semantic/context review because unique paraphrases may evade string matching. Report
false positives/negatives on planted secret and quasi-identifier controls. A failed gate
can block useful cases; that is preferable to silently relaxing privacy.

Synthetic siblings do not increase independent sample size. Report source-family counts,
variant counts, accepted/rejected counts, coverage by intent/risk/style, and missing cases.
Use one canonical variant per family for primary evaluation; extra variants are diagnostics.
Synthetic-only success establishes synthetic performance, not performance on real private mail.
Independently authored future scenarios can test generalization without consuming real holdouts.

## 6. Budget and operational behavior

Before optimization, reserve synthesis, validation, human review, and remaining evaluation
cost inside the overall approved campaign cap. No unbounded regenerate-until-pass loop.
Default regeneration cap: at most two attempts per scenario and a total budgeted attempt
cap; remaining failures make the dataset incomplete.

For N accepted synthetic train/validation cases and an illustrative 80% acceptance rate,
plan `ceil(N/0.8)` attempts, not N calls. Personal N=160 gives 200 attempts; enterprise
N=6,000 gives 7,500. Acceptance is not guaranteed; reaching the cap with fewer valid cases
blocks the planned run or requires an explicitly reduced design.
The template backend has zero generator LM calls, but still incurs CPU and human-review
cost. Optional LLM synthesis with one generation and one semantic verification call per
attempt adds 200+200 or 7,500+7,500 calls before transient-error retries.

For illustrative 1,000 input/1,000 output generator tokens and 2,000 input/300 output
verification tokens, the extra million-token coefficients are:

- Personal: `0.2*G_i + 0.2*G_o + 0.4*V_i + 0.06*V_o`.
- Enterprise: `7.5*G_i + 7.5*G_o + 15*V_i + 2.25*V_o`.

Use verified prices only for approved endpoints; local model runs instead need measured
hardware-time/capacity costs. Rate assumptions do not authorize any remote processing.
If generation and verification take 5+2 seconds per attempt, idealized synthesis time is
`200*7/2 = 700 seconds` at two personal jobs, or `7,500*7/8 = 6,562.5 seconds` at eight
enterprise jobs, before human review and retries. Include this ahead of GEPA's deadline
planning; insufficient remaining time prevents optimization dispatch.

Those counts cover train/validation only. Real/default test-source inputs also require
isolated conversion before evaluation. For 40/2,000 accepted test cases, plan another
50/2,500 attempts at the same acceptance assumption, with extra coefficients
`0.05*G_i + 0.05*G_o + 0.1*V_i + 0.015*V_o` (personal) or
`2.5*G_i + 2.5*G_o + 5*V_i + 0.75*V_o` (enterprise).
Combined conversion timing is 875/8,750 seconds under the same concurrency assumptions.
Test preparation uses a frozen recipe and isolated source groups; it never feeds optimization.
Original safety fixtures must be explicitly declared synthetic and validated; their creation
and adjudication costs are separate preparation line items, not assumed free. This includes
the enterprise tier's 3,000 independent original synthetic challenges (see the proposal's test
design): their authoring, validation and adjudication must be budgeted; the source-derived
attempt formula above does not cover them.
For explicitly declared synthetic input, regeneration calls are zero; validation and review
costs remain and must be budgeted. No source-type auto-detection selects this cheaper route.

Deletion revokes linked datasets and releases, including approved synthetic derivatives
unless a documented privacy/rights decision establishes they no longer depend on that
source. Preserve only allowed minimal audit metadata. Rebuilding after revocation may
require new synthetic data and re-evaluation; do not silently reuse the old optimized prompt.

## 7. Implementation checks

The future suite must demonstrate:

1. An undeclared or explicitly real CSV/JSON/JSONL always requires conversion; raw input
   cannot reach drafting, replay, evaluation, or GEPA, even with forged row flags.
2. Import -> abstract -> synthesize -> validate -> approve -> optimize is the only supported
   source-derived learning route; insufficient/failed synthesis blocks it.
3. Raw addresses, secrets, quoted signatures, and unusual sensitive facts planted in fixtures
   do not cross the release boundary; matching reports contain no raw payload.
4. A changed synthetic artifact, revoked consent, unknown license, missing language support,
   or absent reviewer approval prevents optimization.
5. Source/test relatives cannot leak through profiles, generated replies, or synthetic variants;
   isolated held-out conversion does not expose test sources or derivatives to optimization.
6. All real feedback corrections re-enter synthesis; reflection traces and optimization judge
   prompts contain only approved synthetic material.
7. The default generator works without a model download or paid API; dependencies and optional
   NLP/model resources pass license review independently.
8. Source deletion, worker restart, exhausted generation budgets, and crash recovery preserve
   the approval boundary and cannot promote an incomplete dataset.
9. An authorized explicit-synthetic import skips regeneration but still fails on invalid
   schema, detected private material, unknown license, revoked consent or absent
   approval. A file name or embedded flag never creates that exemption.

Phase 3 covers items 1-3, 5, 7, 8 (deletion, crash and budget) and the conversion part of 6
with offline tests on original fictional fixtures (section 8); items 4 and 9 are covered for
changed artifacts, unknown license and absent approval, not for revoked consent or missing
language support beyond the English-only check. GEPA, reflection and optimization are Phase 4.
See the [proposal](PROPOSAL.md) for overall evaluation and the [workshop guide](README.md) for
the learning sequence.

## 8. Phase 3 implementation status

Implemented in `workshops/090-prompt-evolution-lab/replyops` (`splits`, `synthesis`, `leakage`,
`pii`, `conversion`, `replay`), offline, with tests in `tests/test_conversion.py`,
`tests/test_leakage.py`, `tests/test_replay.py` and `tests/test_hardening3.py`:

- Steps 1-2: default-real import and quarantine (Phase 1); an immutable source-family split
  manifest (time-ordered; threads sharing a non-boilerplate 12-token span, identical or
  near-identical bodies, or a 3+ word subject merged; boundary-spanning families quarantined;
  opaque HMAC handles; recipe digest frozen) before any abstraction. An account-level lineage
  index (keyed HMACs of thread IDs, Message-IDs and record overlap digests) makes a thread
  keep its split across imports, or quarantines it on conflict; operator separation, replay
  contamination checks and learning reads apply across every import sharing a thread.
- Steps 3-4: keyword abstraction into allowlisted enum specs; unsupported language and
  unresolved intent are excluded. Specs are reviewed as part of the conversion report; there is
  no separate per-spec approval step yet.
- Steps 5-7: the template + Faker generator (no LM) and structure/semantic validation.
- Step 8: identifier/secret detectors, Presidio high-risk entities, protected source strings,
  copying (12-token span, 5-shingle Jaccard 0.30, exact duplicates) and distinctiveness gates
  inside the private boundary, codes and counts only; planted-leak tests for each.
  Text is canonicalized first (NFKC, default-ignorable characters removed, accents folded,
  a small Cyrillic/Greek homoglyph map).
- Steps 9-10: second-operator approval of the exact records digest after re-running every
  gate against every in-scope source family; snapshots carry cases and hidden reference
  replies; drafting and replay read only approved snapshots. Sealed-test snapshots are read
  only by an explicit sealed evaluation, whose exposure is recorded before the first LM call;
  the development converter cannot approve the sealed conversion, and development operators
  see sealed conversions as counts only. Learning material is read only through
  `learning_cases` (approved development train/validation cases) and `synthetic_feedback`
  (corrections on drafts of learning-eligible snapshots), enforcing `learning_eligible`.
- Section 6: two attempts per scenario, `ceil(N/0.8)` total, a per-attempt ledger (outcomes
  only for rejected attempts; codes are aggregated per gate), zero LM calls, incomplete
  datasets need explicit acceptance. Generator seeds mix in a private per-account key.
- Revocation: purge or withdrawal revokes derived snapshots, blanks the PersonaDesk drafts
  made from them, and marks a withdrawn conversion `withdrawn` (its scope may be converted
  again).

Not implemented: the optional DSPy/local-model scenario generator, multiple variants per
family, a separate scenario-spec approval step, consent records beyond the operator allowlist,
non-English recognizers, and per-operator credentials (four-eyes rests on OS accounts).
Known limits of the hardening: lineage matching needs a shared normalized thread ID,
Message-ID or record; a fully rewritten copy of a thread is a new thread. The homoglyph map is
small, not the Unicode confusables table. Draft revocation scrubs the job ledger the command
uses, not copies or backups.
Because of that last gap, converting real input is **locked** (`REAL_CONVERSION_LOCKED`) for
every account not marked `"fictional_demo": true` in the pinned `accounts.json` (owner decision,
2026-12-05); only fixture accounts convert today.
