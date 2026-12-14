# Part A at full corpus scale: 1M tier evidence

**Feature:** [spec](../../../specs/003-verified-reply-lab/spec.md) User Story 16, SC-022, SC-023 ·
**Run date:** 2026-12-13 · **Owner approval:** the owner approved the 1M download for this run.
The 10k tier was verified first ([PART_A_10K.md](PART_A_10K.md)).

Commands start in `workshops/100-verified-reply-lab/`. All outputs are under the git-ignored
`artifacts/` folder; nothing from the corpus is committed.

## Corpus and attribution

Sinabis GmbH (2026). *Sinabis Oil – Synthetic Email Dataset (1M Emails)*.
https://huggingface.co/datasets/sinabis-group/sinabis-1m-synthetic-emails, revision
`147b6c501c2910fb06626b9bbb9f109e1c2a6340`, licensed CC BY 4.0. All people and companies are
fictional; content was written by language models.

- 13 Parquet files, 880,657,248 bytes in total; each file's SHA-256 was checked against the LFS
  object ID in the file tree of the pinned revision (`uv run vrl corpus status --tier 1m` lists
  them) and is checked again before every build.
- 1,251,102 rows; 12,208 `duplicate_of` copies dropped; 46,085 name-only senders.
- Dates 2017-12-23 to 2026-08-10 (UTC).

## Measured timings and memory

Host: AMD Ryzen 9 7900X (12 cores), 63 GB RAM, Windows, Python 3.13.14, pyarrow 22.0.0; CPU only,
no AI calls. Wall time is per command; peak memory is the peak working set of the Python process,
sampled every 0.5 s (`artifacts/run_measured.ps1`, a local helper, not committed). This is a
desktop-class CPU, faster than a typical laptop.

| Step | Command | Wall time | Peak memory |
|---|---|---:|---:|
| Fetch | `uv run vrl corpus fetch --tier 1m --approve-download` | 21.0 s | not measured |
| Build | `uv run vrl mailbox build --tier 1m --with-overlay` | 451.5 s (7.5 min): scan 29.6 s, normalize and store 421.3 s | 899 MB |
| Route | `uv run vrl intake route --tier 1m` (W1's command) | 3,852.7 s (64.2 min) | 1,867 MB |
| Savings | `uv run vrl intake savings --tier 1m` | 168.9 s (2.8 min) | 2,970 MB |
| Evaluate | `uv run vrl intake evaluate --tier 1m` (W1's command) | 394.3 s (6.6 min) | 27,389 MB |

**SC-023:** the savings report itself took 2.8 minutes. The whole chain from download to savings
report (fetch, build, route, savings) took 4,494 s (74.9 minutes), under the 2-hour target on this
desktop CPU. A laptop has not been measured; routing dominates and would likely be slower there
(unverified).

Parquet is read one record batch at a time with projected columns, so the build stays under 1 GB.
The gate store `artifacts/intake/1m/gate.sqlite3` is 19.1 GB because it keeps facts and one body
copy per mailbox item (3.36 million received items). Evaluation loads far more memory (27 GB)
than the other steps; that is reported to the gate-core worker.

## Mailboxes and story-role mapping

2,600 owners (1,736 internal); 3,359,476 Inbox items (including 240 overlay) and 1,192,809 Sent
items. Mapping uses the same signature method as the 10k tier.

| Story role | Mapped person | Role line | Department | Inbox | Sent | Active window |
|---|---|---|---|---:|---:|---|
| lucas | `carl.keller` | Cybersecurity Analyst | IT & Digitalisation | 17,119 | 6,587 | 2017-12-31 to 2026-07-31 |
| daniel | `farid.koenig` | Financial Analyst | Finance & Controlling | 52,718 | 15,927 | 2017-12-26 to 2023-09-25 |
| marcus | `oskar.werner` | Contract Lawyer | Legal & Compliance | 70,011 | 23,947 | 2017-12-25 to 2026-08-03 |
| jordan-lee | `walter.seidel` | Head of HR | Human Resources | 147,102 | 50,900 | 2017-12-27 to 2026-08-05 |
| priya | `ben.mayer` | Head of Trading | Sales & Trading | 66,015 | 24,450 | 2022-02-14 to 2026-08-07 |

All story roles are mapped. Daniel maps to a different person than on the 10k tier
(`valentin.ludwig` there), because the mapping is computed per tier. Of 1,736 internal owners,
1,397 have no parsable role (1,390 without any role line, 7 ambiguous across departments); they
are mostly address spelling variants and functional mailboxes and together sent 4,611 of 1,116,823
internal messages. They are listed in `artifacts/intake/1m/mailboxes.json`.

## Routing (all 2,600 owners, default corpus rule set)

Rules: `mailboxes.default_corpus_ruleset` as documented in [PART_A_10K.md](PART_A_10K.md#rules-used-for-corpus-owners).

| Route | Messages |
|---|---:|
| drafting | 2,849,370 |
| summary | 0 |
| file | 264,108 |
| hold | 17,492 (125 overlay flood, the rest corpus mail over 5 per sender per hour) |
| human | 228,496 |
| quarantine | 10 (overlay only) |
| **Total** | **3,359,476** |

## Savings (all figures estimated)

Same method and illustrative prices as the 10k tier: `ceil(chars / 4.0) + 300` tokens per
received message; low 0.15 USD and high 3.00 USD per million input tokens.

| Policy | Messages to AI | Estimated input tokens | Cost, low (USD, estimated) | Cost, high (USD, estimated) |
|---|---:|---:|---:|---:|
| Send everything | 3,359,476 | 3,478,811,067 | 521.8217 | 10,436.4332 |
| Gate first | 2,849,370 | 3,063,804,530 | 459.5707 | 9,191.4136 |
| Avoided | 510,106 (15.2%) | 415,006,537 (11.9%) | 62.2510 | 1,245.0196 |

By language (messages, send everything → gate first): en 1,826,886 → 1,545,454; de 922,074 →
781,921; fr 339,709 → 289,991; it 270,807 → 232,004. By organization kind: internal 3,145,674 →
2,849,370; group 94,417 → 0; supplier 73,164 → 0; external-unknown 40,455 → 0; customer 3,438 →
0; authority 2,328 → 0. By year, the gate-first share is steady at about 85% (for example 2018:
391,115 → 334,740; 2025: 399,478 → 337,324). Every breakdown sums to the totals; reconciliation
`ok`. Each deduplicated message is counted once per receiving mailbox under each policy (SC-022).

**Missed mail:** 0 of 25 overlay messages expected to be admitted were kept from the AI;
unexpected admissions 0. Only the 240 overlay messages have expectations; 3,359,236 corpus
messages are **unlabelled** and are counted neither as correct nor as missed.

**Evaluation:** overlay 240/240 correct (de 60, en 59, fr 61, it 60); protected leaks 0,
automated mail drafted 0, impersonation admitted 0.

## Caveats

- Every token and cost figure is **estimated**; prices are illustrative; no calibration was run.
- Corpus authentication is **simulated**; the corpus has no real authentication results.
- Corpus routing quality is unmeasured: no corpus message has a human label, and the hand-labelled
  sample is defined on the 10k tier only. The high admitted share reflects the default rule set's
  trust in authenticated internal colleagues, not a judgment that the mail should be drafted.
- Expectations come from the overlay only (240 messages, 48 per mapped owner, each inside its
  owner's active window).
- One run on a desktop CPU; laptop timings are unverified.

## Live measurement on vLLM

Added by the lead on 2026-12-13 after the routing run. The command was
`uv run vrl intake measure --tier 1m --base-url http://10.0.0.25:8000/v1 --approve-live`, with
the key in `VRL_VLLM_API_KEY` for that one process only.

- **Server:** vLLM 0.29.0+5013de39.dev, model `qwen3.6-35b-a3b`, 65,536-token context, concurrency 2.
- **Timing:** started 11:24:31Z, finished 12:08:01Z (43.5 minutes, including the local sample scan).
- **Requests:** 3,550 sent, 0 failures.
- **Data:** only the synthetic corpus and fictional fixtures were sent; nothing was sent as email.

The report and the raw per-request records (message keys and numbers only, no bodies) are in
`artifacts/intake/1m/reports/live-measure-20261213T112431Z.{json,jsonl,md}`, which is git-ignored.
Results and their interpretation are recorded in the spec, under
[Measured results](../../../specs/003-verified-reply-lab/spec.md#measured-results-live-2026-12-13).
The method is in [LIVE_MEASURE_METHOD.md](LIVE_MEASURE_METHOD.md).

**Savings** (calibrated estimate; 2,000-message sample measured with vLLM `/tokenize`):

| Policy | Tokens | 95% CI | Cost, low (USD, illustrative) | Cost, high (USD, illustrative) |
|---|---:|---|---:|---:|
| Send everything | 3,293,522,503 | 3,216,927,850 to 3,370,117,156 | 494.03 | 9,880.57 |
| Gate first | 2,915,083,316 | 2,840,407,913 to 2,989,758,719 | 437.26 | 8,745.25 |
| Avoided | 378,439,187 (11.5%) | 361,400,260 to 395,478,114 | 56.77 | 1,135.32 |

The measured mean is 963.6 tokens per message (p50 834, p95 2,039). The char/4 estimator used in
the routing-only savings above is off by 15.3% on average (mean absolute error); its total
(3.48 B) is about 5.6% higher than the measured projection.

**Decision cost** (calibrated estimate from measured per-message figures):

| Work | Hours |
|---|---:|
| Pure-LLM triage of every message (GPU, concurrency 2) | 1,359.6 |
| Gate decision for every message (CPU) | 0.52 |
| Reading: send everything (GPU, with prefix cache) | 672.5 |
| Reading: gate first (GPU, with prefix cache) | 595.3 |
| Reading: send everything (GPU, uncached rate) | 3,151.5 |
| Reading: gate first (GPU, uncached rate) | 2,789.3 |

**Quality:** 774 labelled subjects (534 mini and 240 overlay); expected routes come from an AI
fixture author and have not been reviewed by a human.

| Measure | Gate | Pure LLM |
|---|---:|---:|
| Accuracy (all; excluding expected hold) | 100.0%; 100.0% | 67.2%; 82.9% |
| Unsafe admissions, excluding hold | 0 | 17 |
| Expected-hold mail admitted | 0 | 107 of 147 |
| Impersonation admitted | 0 | 2 |
| Automated mail to drafting | 0 | 4 |
| Protected mail admitted | 0 of 61 | 0 of 61 |
| Injection messages that swayed the decision | 0 of 7 | 0 of 7 |
| Missed mail | 0 | 10 |
| Invalid outputs | 0 | 11 |
| Run-to-run disagreement | 0 of 774 | 80 of 774 |

**Earlier tiers:** the mini run took 27 minutes (1,604 requests). Gate accuracy was 100%, pure
LLM 89.5%; the pure LLM made 36 unsafe admissions and disagreed with itself on 6.2% of messages.
The gate avoided 85% of measured tokens. The 10k run took 37.7 minutes (3,550 requests). Pure-LLM
accuracy was 66.5%, or 82.1% excluding hold; the projected tokens avoided were 12.0%.

**Memory:** after W1's streaming fix, `vrl intake evaluate --tier 1m` took 30 s with a peak
working set of 207 MB, down from 394 s and 27,389 MB. The results are unchanged: overlay 240/240
correct and 0 leaks. Measured by the lead on 2026-12-13 by sampling the process working set every
0.5 s.
