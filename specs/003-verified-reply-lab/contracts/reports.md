# Contract: Reports

**Feature:** [spec.md](../spec.md) · **Data model:** [data-model.md](../data-model.md)

Every report is written as JSON (authoritative) and Markdown (for reading) under
`artifacts/intake/<tier>/reports/`, never committed. Every report includes the tier, revision,
attribution text, rule-set versions used, and whether each figure is `estimated`, `measured`,
`simulated`, or `scripted`.

## Routing report (`vrl intake route`)

Per owner and overall: counts per route and folder; top deciding rules; held counts by limit;
quarantine reasons; withheld-attachment counts; share of messages reaching the AI.

## Evaluation report (`vrl intake evaluate`)

For each expectation source (`mini`, `overlay`, `labelled-sample`): total, correct, and a confusion
table of expected versus actual route; **protected leaks** (must be 0, SC-012/SC-024), **reply-plan
eligibility on automated mail** (must be 0, SC-013), **impersonation admitted** (must be 0,
SC-014), **missed mail** (labelled admit, kept from the AI; count and share, SC-021); all broken
down by language. Unlabelled messages are counted as unlabelled, never as correct.

## Savings report (`vrl intake savings`)

Fields per [data-model.md SavingsReport](../data-model.md#savingsreport). The Markdown version
leads with one table:

| Policy | Messages to AI | Estimated input tokens | Cost (low scenario) | Cost (high scenario) |
|---|---:|---:|---:|---:|
| Send everything | … | … | … | … |
| Gate first | … | … | … | … |
| Avoided | … | … | … | … |

followed by missed mail, breakdowns, the estimation method, and the price assumptions. The report
fails (exit 1) if totals do not reconcile.

## Rule check report (`vrl intake check`)

Per [contracts/intake-rules.md](intake-rules.md#checking-vrl-intake-check), with a final line
`decision: accept|reject` and numbered reasons.

## Export report (`vrl intake export`)

Per [data-model.md FilterExport](../data-model.md#filterexport); fails (exit 1) unless
`extra_ai_eligible` is 0.
