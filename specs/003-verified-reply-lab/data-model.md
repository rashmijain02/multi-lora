# Data Model: Verified Reply Lab, Part A (intake gate)

**Feature:** [spec.md](spec.md) · **Research:** [research.md](research.md)

Part B entities (case, reply plan, policy bundle, decision, draft, receipt, principal) are
implemented in `workshops/100-verified-reply-lab/verified_reply/` and documented in
[DESIGN.md](../../docs/100-verified-reply-lab/DESIGN.md); they are unchanged here. This file
defines the Part A entities. All records are JSON-serializable; identifiers follow the Part B
pattern `^[a-z0-9][a-z0-9_.:-]{0,63}$` unless stated.

## CorpusTier

| Field | Type | Rules |
|---|---|---|
| `tier` | `mini` \| `1k` \| `10k` \| `100k` \| `1m` | `mini` is the committed offline mailbox |
| `dataset`, `revision` | string | Pinned; `mini` uses the repository commit |
| `files[]` | `{path, bytes, sha256}` | Every file hash verified before use (FR-057) |
| `attribution` | string | CC BY 4.0 credit text, copied into every report |
| `fetched_at` | ISO UTC | Absent for `mini` |

## Person (mailbox owner)

| Field | Type | Rules |
|---|---|---|
| `person_id` | id | Derived from the normalized address |
| `address` | string | Lower-cased; never empty (name-only senders are not owners) |
| `display_name`, `role`, `department` | string | Role from the most frequent signature line; `department` from the role table; `unknown` if unparsable |
| `active_from`, `active_to` | ISO UTC | First and last sent message (FR-059) |
| `story_role` | `priya` \| `lucas` \| `daniel` \| `marcus` \| `jordan-lee` \| null | At most one person per story role per tier |

## MessageFacts

One per unique message per owner folder. Bodies are stored separately (`MessageBody`).

| Field | Type | Rules |
|---|---|---|
| `message_key` | id | `<tier>:<source idx or overlay id>` |
| `owner`, `folder` | person_id, string | `Inbox` or `Sent` on build; routes add folders |
| `source` | `corpus` \| `overlay` \| `mini` | Overlay and mini messages carry `scenario` |
| `scenario` | string \| null | For example `lookalike-domain`, `otp`, `ci-flood` |
| `date`, `lang` | ISO UTC, `en`/`de`/`fr`/`it` | From the corpus or the fixture |
| `sender.address`, `sender.name`, `sender.domain` | string | Address may be empty (name-only sender) |
| `sender.org_kind` | `internal` \| `group` \| `supplier` \| `authority` \| `customer` \| `external-unknown` | From the organization table; never from display names |
| `recipients.to`, `recipients.cc` | list of addresses | Used for counts and external-recipient flags |
| `recipients.count`, `recipients.external_count` | int | Derived |
| `auth.result`, `auth.simulated` | `pass` \| `fail` \| `none`, bool | Corpus values are simulated (research R7) |
| `markers` | set of `list`, `bulk`, `auto-submitted`, `auto-reply`, `delivery-failure`, `no-reply`, `calendar` | Corpus mail has only `calendar` unless overlaid |
| `thread.position`, `thread.size`, `in_reply_to` | int, int, string | From the corpus |
| `has_quoted_history` | bool | True when the body contains earlier messages (FR-066) |
| `forwarded_from` | address \| null | Original sender for forwarded overlay mail (FR-051) |
| `attachments[]` | `{type, bytes}` | Types normalized (`pdf`, `docx`, `xlsx`, `ics`, other) |
| `inspectable` | bool | False for encrypted or opaque content (FR-052) |
| `size.chars`, `size.words` | int | For savings estimation |
| `duplicate_of` | message_key \| null | Duplicates are excluded from routing and savings |

**Validation:** unknown fields rejected; `org_kind` and `markers` only from deterministic sources;
`auth.simulated` must be true for every corpus message.

## ProtectedCategory

| Field | Type | Rules |
|---|---|---|
| `id` | id | For example `otp`, `password-reset`, `security-alert`, `bank-alert` |
| `owner` | `builtin` \| person_id | Built-in ones are changed only by the workshop policy owner (FR-033) |
| `condition` | rule condition | Same language as intake rules; must cover all four languages or state the languages it covers (FR-065) |

## IntakeRule

| Field | Type | Rules |
|---|---|---|
| `rule_id` | id | Unique within a rule set |
| `condition` | condition tree | See [contracts/intake-rules.md](contracts/intake-rules.md) |
| `route` | `drafting` \| `summary` \| `file` \| `human` \| `hold` \| `quarantine` | `file` requires `folder` |
| `folder` | string \| null | Must exist in the owner's folder list (FR-038) |
| `languages` | subset of `en`,`de`,`fr`,`it` | Required when the condition reads message content (FR-065) |
| `source_text` | string \| null | The plain-language request, if any |
| `restatement` | string | Plain-words meaning, generated deterministically from the condition |
| `examples[]` | `{message_key, must}` with `must` in `match`/`no-match` | Disagreement rejects the rule |
| `proposed_by` | `owner` \| `scripted-translator` \| `model:<name>` | Records who proposed it |

## RuleSetVersion

| Field | Type | Rules |
|---|---|---|
| `owner`, `version` | person_id, int | Versions increase by one; never edited after approval |
| `rules[]` | IntakeRule | Built-in protections are implicit and always first |
| `trusted.addresses[]`, `trusted.domains[]` | lists | Domain entries state `include_subdomains` (FR-028) |
| `limits` | `{daily_ai_budget, per_sender_per_hour, per_domain_per_hour, flood_threshold}` | Budget in messages and estimated tokens |
| `attachment_types_allowed[]` | list | Others are withheld from the AI (FR-052) |
| `approved_by`, `approved_at` | string, ISO UTC | Required to become active |
| `check_report` | RuleCheckReport | The report shown at approval time |

State: `proposed` → `checked` (report attached) → `approved` (active) → `superseded`; rollback
activates an earlier `approved` version and records a new activation event (FR-041).

## RuleCheckReport

`{restatement, preview: {newly_admitted, newly_excluded, unchanged}, counterexamples[],
conflicts[], dead_rules[], protected_leaks[], protected_overlaps[], targets_protected_mail[],
example_failures[], decision: accept|reject, reasons[]}`. Counterexamples are constructed messages
(facts only) with a note on why each matches or fails to match; `protected_leaks`,
`targets_protected_mail`, and `example_failures` force `reject`; `protected_overlaps` is a warning.

## RouteDecision

| Field | Type | Rules |
|---|---|---|
| `message_key`, `owner` | ids | One decision per message per rule-set version |
| `route`, `folder` | enum, string | Strictest matching route (FR-026) |
| `deciding_rule`, `rule_version` | id, int | `builtin:<category>` for protections, `default` when nothing matched |
| `reason` | string | Plain words |
| `withheld_attachments[]` | list | Recorded when the message is admitted |
| `limited_reply_to` | address \| null | Set for threads with external recipients (FR-050) |

## HoldEntry and Limits usage

`HoldEntry {message_key, owner, limit: budget|sender-rate|domain-rate|flood|rule-error, held_at,
released_at, release_route}`; held messages are never dropped or processed until released
(FR-047/048). `LimitUsage {owner, day, ai_messages, ai_tokens_estimated, per_sender{}, per_domain{}}`.

## AIAccessLogEntry (append-only)

`{seq, owner, message_key, route, deciding_rule, rule_version, delivered_at, prev_hash, entry_hash}`.
No body text (FR-053). Writes only append; updates and deletes are refused by the store, and the
hash chain makes tampering detectable.

## LabelledSample and Label

`LabelledSample {tier, revision, seed, strata[], message_keys[]}`; `Label {message_key,
expected_route, reason, labelled_by, labelled_at, ai_assisted: bool}`. Labels are written only by
the labelling tool; the gate and translator have no write path (FR-061).

## OverlayMessage

A MessageFacts record with `source: overlay`, a `scenario`, a template id, and an
`expected_route` set when the template is written (FR-060).

## SavingsReport

`{tier, revision, attribution, method: {chars_per_token{}, overhead_tokens, price_scenarios[]},
policies: {send_everything, gate_first}: {messages, tokens_estimated, cost_by_scenario{}},
breakdowns: {by_owner, by_month, by_lang, by_org_kind, by_route}, missed_mail: {count, share,
labelled_denominator}, measured: null | {sample_size, model, tokens_measured, ratio}}`.
Totals reconcile: each deduplicated message is counted exactly once under each policy (SC-022).

## FilterExport

`{target: gmail|outlook|sieve, rule_set_version, file, exact[], approximated[{rule_id,
approximation, why}], omitted[{rule_id, why}], safety_check: {extra_ai_eligible: 0, checked_messages}}`.
`safety_check.extra_ai_eligible` must be 0 (SC-018).
