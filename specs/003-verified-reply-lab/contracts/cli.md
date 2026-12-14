# Contract: `vrl` command-line interface for Part A

**Feature:** [spec.md](../spec.md) · Commands run from `workshops/100-verified-reply-lab/`.
Existing Part B commands (`vrl demo`, `vrl verify`, `vrl compare`, `vrl mutation-check`, `vrl serve`,
`vrl operator ...`) are unchanged.

All commands print a human summary and accept `--json` for machine output. Exit codes: `0` success,
`1` a check or expectation failed, `2` invalid input or missing prerequisite (with the repair
named, never a faked result).

## Corpus and mailboxes

| Command | Purpose | Network |
|---|---|---|
| `vrl corpus fetch --tier {1k,10k,100k,1m} --approve-download` | Download pinned Parquet files, verify SHA-256, write the corpus manifest | Yes, opt-in only |
| `vrl corpus status [--tier T]` | Show fetched tiers, revisions, hashes, attribution | No |
| `vrl mailbox build --tier T [--with-overlay]` | Normalize facts, build per-person mailboxes, map story roles, inject overlay | No |
| `vrl mailbox owners --tier T` | List owners with role, department, story role, message counts | No |
| `vrl mailbox export --tier T --owner ID [--format eml|mbox]` | Write `Inbox/`, `Sent/`, and routed folders as files | No |

`--tier mini` (default) uses the committed mini-mailbox and needs no fetch.

## Rules

| Command | Purpose |
|---|---|
| `vrl intake propose --owner ID --text "..." [--translator scripted|<adapter>]` | Plain language → proposed rule(s) or clarifying questions |
| `vrl intake check --owner ID --rules FILE` | Produce a RuleCheckReport ([intake-rules.md](intake-rules.md)) |
| `vrl intake approve --owner ID --report FILE --as NAME` | Activate a new rule-set version; refused if the report rejects |
| `vrl intake rollback --owner ID --to VERSION` | Re-activate an earlier approved version |
| `vrl intake export --owner ID --target {gmail,outlook,sieve}` | Write the filter file plus its exactness and safety report |
| `vrl intake import --owner ID --target T --file F` | Parse an existing filter file into proposed rules, then check |

## Routing, limits, audit, savings

| Command | Purpose |
|---|---|
| `vrl intake route --tier T [--owner ID]` | Route every message under the active rule sets; print counts per route |
| `vrl intake explain --tier T --message KEY` | Show the route, deciding rule, version, and reason for one message |
| `vrl intake holds --owner ID` / `vrl intake release --owner ID [--limit L]` | Inspect and release held mail |
| `vrl intake log --owner ID --from DATE --to DATE` | List what the AI saw (no bodies) |
| `vrl intake evaluate --tier T` | Compare routes with mini, overlay, and labelled-sample expectations; per-language results |
| `vrl intake label --tier 10k` | Human labelling tool for the stratified sample (never shows the gate's route) |
| `vrl intake savings --tier T [--price-scenario NAME] [--calibrate N --approve-spend]` | Savings report; calibration is opt-in and labelled measured |

## Host API additions (container topology)

Agent-facing, token-bound like Part B (persona from the token):

- `GET /v1/intake/next` → the next message admitted for this owner (`drafting` or `summary`), with
  withheld attachments removed and `route` included; appends to the AI access log.
- `GET /v1/intake/messages/<key>` → only if previously delivered to this owner; otherwise 404.

No endpoint returns filed, held, quarantined, or human-only mail to the agent.
