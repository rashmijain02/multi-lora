# Quickstart and validation: Verified Reply Lab, Part A (intake gate)

**Feature:** [spec.md](spec.md) · **CLI:** [contracts/cli.md](contracts/cli.md) ·
**Reports:** [contracts/reports.md](contracts/reports.md)

Status: implemented. These are the validation scenarios the implementation must pass; commands
are specified in the CLI contract. Commands start at the repository root:

```powershell
Set-Location workshops/100-verified-reply-lab
uv sync                          # offline track
uv sync --extra corpus           # scale track (adds the Parquet reader)
```

## Track 1: Offline mini-mailbox (default, no network)

| # | Scenario | Command | Expected outcome |
|---|---|---|---|
| 1 | Baseline routing | `uv run vrl intake route` | Every message gets one route; counts per route printed; no AI call |
| 2 | Expected routes | `uv run vrl intake evaluate` | 100% of mini and overlay messages match their expected route; protected leaks 0; reply-plan eligibility on automated mail 0; impersonation admitted 0 (SC-011 to SC-014) |
| 3 | Explain one decision | `uv run vrl intake explain --message mini:priya:0021-lookalike-suffix` (after scenario 1) | Route `human` or `quarantine`, the deciding rule, and a plain reason naming the lookalike domain |
| 4 | Plain-language rule | `uv run vrl intake propose --owner priya --text "Let the AI draft replies to Acme billing questions" --out artifacts/intake/qs/priya-acme.json` | Scripted translator returns a proposed rule labelled `scripted` |
| 5 | Check the rule | `uv run vrl intake check --owner priya --rules artifacts/intake/qs/priya-acme.json` | Restatement, preview counts, at least one counterexample (for example a subdomain or lookalike address), no protected leak, decision `accept` |
| 6 | Over-broad rule rejected | check a rule that trusts "anything containing acme" | Counterexample `…@acme.example.evil.example`; rejected if an owner example says it must not match |
| 7 | Protection cannot be weakened | check a rule admitting all mail from the identity provider | Rejected as `targets_protected_mail` (3 of its 4 matches are protected), naming password-reset with mailbox examples (FR-038) |
| 8 | Approve and roll back | `vrl intake approve`, then `vrl intake rollback --to 1` | Routing follows the active version immediately; versions listed |
| 9 | Export | `uv run vrl intake export --owner priya --target sieve` (and `gmail`, `outlook`) | File written; exact/approximated/omitted lists; `extra_ai_eligible: 0` |
| 10 | Flood and budget | `uv run vrl intake route` on the flood fixture with a low budget | Excess held, none dropped, none admitted; holds listed by limit (SC-019) |
| 11 | What the AI saw | `uv run vrl intake log --owner marcus --from 2026-01-01 --to 2026-12-31` | Only admitted messages, each with rule and version, no bodies |
| 12 | Part B still works | `uv run vrl demo` | 13 of 13 steps pass |

## Track 2: Scale corpus (opt-in, needs owner approval to download)

| # | Scenario | Command | Expected outcome |
|---|---|---|---|
| 13 | Fetch the 10k tier | `uv run vrl corpus fetch --tier 10k --approve-download` | Size shown first; files verified against pinned hashes; manifest with attribution |
| 14 | Build mailboxes | `uv run vrl mailbox build --tier 10k --with-overlay` | Owners listed with roles; story roles mapped or reported as unmapped; duplicates removed |
| 15 | Export one mailbox | `uv run vrl mailbox export --tier 10k --owner <lucas-mapped> --format eml` | `Inbox/` and `Sent/` folders of `.eml` files that open in a mail client |
| 16 | Savings | `uv run vrl intake savings --tier 10k` | Send-everything vs gate-first table; totals reconcile; estimation method and prices stated; completes in under 5 minutes (SC-023) |
| 17 | Labelled evaluation | `uv run vrl intake evaluate --tier 10k` | Per-language accuracy on the labelled sample; protected leaks 0 in every language; missed mail reported (SC-021, SC-024) |
| 18 | Full scale | `uv run vrl corpus fetch --tier 1m --approve-download`, then `uv run vrl intake savings --tier 1m` | Completes in under 2 hours on a CPU-only laptop with no AI calls (SC-023) |

## Track 3: Live model measurement (opt-in, needs a model server and owner approval)

Set `VRL_VLLM_API_KEY` in the current process only (for example read it over SSH from the model
host into a variable), never in a file in the repository. Method:
[LIVE_MEASURE_METHOD.md](../../docs/100-verified-reply-lab/evidence/LIVE_MEASURE_METHOD.md).

| # | Scenario | Command | Expected outcome |
|---|---|---|---|
| 19 | Gate vs pure-LLM, mini | `uv run vrl intake measure --tier mini --base-url <server>/v1 --approve-live` | Disclosure printed first; report `complete`; gate and pure-LLM graded by one deterministic grader; key absent from all output (FR-067 to FR-070, SC-025) |
| 20 | Measured savings, corpus | `uv run vrl intake measure --tier 10k` (then `--tier 1m`) with the same options | Measured tokens per stratum; calibrated projection with 95% CI; GPU hours versus gate CPU time (SC-026) |

## Checks before review

```powershell
uv run pytest -q
uv run ruff check .
```

Both must pass, and the Part B Docker demo (`uv run python scripts/docker_demo.py`) must still pass.
