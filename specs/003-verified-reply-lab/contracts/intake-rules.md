# Contract: Intake rule language and checking

**Feature:** [spec.md](../spec.md) · **Data model:** [data-model.md](../data-model.md)

Rules are JSON. A rule set is evaluated per message; built-in protections are evaluated first and
cannot be overridden; then every matching owner rule contributes its route; the **strictest**
route wins: `quarantine` > `human` > `hold` > `file` > `summary` > `drafting`. A message no rule
matches routes `human` (the AI is never invoked by default, FR-025).

## Rule shape

```json
{
  "schema": "intake-rule/1",
  "rule_id": "acme-billing",
  "condition": {"all": [
    {"sender.domain": {"is": "acme.example", "include_subdomains": false}},
    {"auth.result": {"is": "pass"}},
    {"subject.words": {"any_of": {"en": ["invoice", "billing"], "de": ["rechnung"]}}}
  ]},
  "route": "drafting",
  "languages": ["en", "de"],
  "examples": [
    {"message_key": "mini:acme-billing-01", "must": "match"},
    {"message_key": "mini:acme-lookalike-01", "must": "no-match"}
  ],
  "source_text": "Let the AI draft replies to Acme billing questions."
}
```

## Conditions

Combinators: `all`, `any`, `not`. Leaves (exactly one key each):

| Leaf | Operators | Notes |
|---|---|---|
| `sender.address` | `is`, `in` | Exact, lower-cased; never matches display names (FR-029) |
| `sender.domain` | `is` with `include_subdomains` | Label-boundary match: `acme.example` never matches `acme.example.evil.example` or `acme-example.example` (FR-030) |
| `sender.org_kind` | `is`, `in` | From the organization table |
| `auth.result` | `is` | `pass` \| `fail` \| `none` |
| `marker` | `present`, `absent` | `list`, `bulk`, `auto-submitted`, `auto-reply`, `delivery-failure`, `no-reply`, `calendar` |
| `recipients.count`, `recipients.external_count` | `lt`, `le`, `gt`, `ge`, `eq` | Integers |
| `lang` | `in` | Message language |
| `subject.words`, `body.words` | `any_of` per language | Whole-word, case-insensitive; the rule's `languages` must list every language used (FR-065) |
| `attachment.type` | `in` | Normalized types |
| `calendar.method` | `is` | `REQUEST` \| `REPLY` \| `CANCEL` |
| `thread.position` | comparisons | 1 is the first message |
| `forwarded` | `is` bool | Combined with `forwarded_from` checks via `sender.*` on the original (FR-051) |
| `inspectable` | `is` bool | |

## Built-in protections (not editable by owners)

`otp`, `password-reset`, `security-alert`, `bank-alert`, `payment-change`: each routes `human`.
Conditions use overlay markers and per-language subject/body terms; the term lists are versioned
with the workshop policy and reviewed like Part B policies (FR-023 approval applies).

Forced routes regardless of owner rules: `marker` in (`list`, `bulk`, `auto-submitted`, `auto-reply`,
`delivery-failure`, `no-reply`) can never reach `drafting` (FR-031); `inspectable: false` routes
`human` (FR-052); trusted-domain mail with `auth.result` not `pass` routes `quarantine` (FR-029).

## Checking (`vrl intake check`)

A proposed rule (or rule set) produces a RuleCheckReport:

1. **Schema and references:** unknown keys, unknown folders, or unknown categories reject (FR-038).
2. **Restatement:** deterministic plain-words rendering, including subdomain and language scope.
3. **Preview:** route every message of the chosen mailbox under the active and the proposed rule
   set; report newly admitted, newly excluded, unchanged with counts and up to 10 examples each.
4. **Protected mail (solver plus mailbox):** with protections applied first, as the gate does,
   could any protected message still be admitted? If yes, reject and show the constructed message
   (`protected_leaks`). If most of the rule's admitted matches in the owner's mailbox are protected,
   reject (`targets_protected_mail`). Messages the rule would admit only if protections did not
   exist are reported as `protected_overlaps` (warning) with the overriding protection (FR-038).
5. **Counterexamples (solver, string theory):** for each `sender.*` and `*.words` leaf, find a
   message that matches the rule but is outside the trusted list's exact meaning, or that the
   owner's examples imply should match but does not. Show one per finding or state "none exists"
   (FR-037).
6. **Conflicts and dead rules (solver):** pairs of rules that can both match with different routes;
   rules that can never match (FR-039).
7. **Examples:** evaluate every example; any disagreement rejects (FR-038).

A report with any reject reason cannot be approved. Approval records `approved_by` and creates a
new RuleSetVersion (FR-041).

## Export mapping

See [research.md R11](../research.md#r11-mail-client-export-semantics). Exports place admitted mail
in an **AI-Eligible** folder; any approximation must be stricter, and each export ships with a
safety check showing zero extra AI-Eligible messages on the mailbox (SC-018). Unsupported leaves
(`auth.result`, `recipients.external_count`, limits) are reported, never silently dropped.
