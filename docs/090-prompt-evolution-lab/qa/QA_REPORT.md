<!-- SPDX-License-Identifier: MIT -->
<!-- Copyright (c) 2026 ReplyOps contributors -->

# ReplyOps QA Report

## 1. Summary

ReplyOps behaves as documented end to end across its production drafting, quarantine, hash-bound review, purge, synthetic conversion, six-gate verification, point-in-time replay, and Phase 4 independent evaluation paths. All offline logical-flow scenarios (F1, F3–F12) passed with the exact documented error codes and state transitions, while the live LiteLLM leg of F2 was verified against the existing production receipts in `workshops/090-prompt-evolution-lab/artifacts/replyops-helpdesk-triage2` and exercised offline with the fake LM (no `LITELLM_MASTER_KEY` was supplied in this non-interactive session). Eval verification independently confirmed the reported triage baseline (priority accuracy `0.3000`, tag accuracy `0.2500`) and demo replay token F1 (`0.3741`, `excluded_after_cutoff=2`, `hidden_text_in_prompt=0`), but uncovered a high-impact rubric false positive in `replyops/helpdesk.py` where 11 of 20 production triage drafts are falsely flagged as `CREDENTIALS_REQUESTED` for warning customers *not* to send passwords. Work items W1–W4 (email content views, conversion view, eval verification views, and rendering safety with `WORKBENCH.md` updates) have been implemented, unit-tested, and committed on `qa/replyops-ux` and `external/hermes-webui` branch `qa/replyops-panels`.

## 2. Environment

- **Superproject branch:** `qa/replyops-ux` (starting from `f16435a`; work items committed through `4feafb6`, plus this report commit)
- **Submodule (`external/hermes-webui`) branch:** `qa/replyops-panels` (branched from `e317c23`; panel changes committed through `c2e2429`; superproject submodule pointer left untouched for the lead)
- **Production home inspected:** `workshops/090-prompt-evolution-lab/artifacts/replyops-helpdesk-triage2` (account `ro-helpdesk-owner`, profile `ro-helpdesk`)
- **Dataset labels & baseline inspected:** `workshops/090-prompt-evolution-lab/artifacts/hf-helpdesk/labels.json`, `triage-report.csv`
- **WebUI:** `http://127.0.0.1:8797/` (sidecar on `127.0.0.1:8767`)

### Test suite & lint results (post W1–W4)

| Suite / check | Result | Notes |
|---|---|---|
| `workshops/090-prompt-evolution-lab` (`uv run pytest -q -p no:cacheprovider`) | **596 passed, 1 skipped** | +8 new tests over `main` baseline (588 passed, 1 skipped); 43/43 in `tests/test_sidecar.py` |
| `workshops/090-prompt-evolution-lab` (`uv run ruff check .`) | **All checks passed** | 0 errors |
| `workshops/040-personal-agent-multilora` (`uv run pytest -q -p no:cacheprovider`) | **141 passed, 9 skipped** | 1 additional skip vs `main` baseline (142 passed, 8 skipped) due to host environment skip condition; 0 failures |
| `workshops/040-personal-agent-multilora` (`uv run ruff check .`) | **All checks passed** | 0 errors |
| `python ux-workspace/hub/hub_sidecar.py --check` | **All 9 workshops ok** | Includes `prompt-evolution-lab` (stage 11) |
| `ux-workspace/tests` (`pytest -q -p no:cacheprovider`) | **36 passed** | Includes `start_workspace.py` with `--replyops-labels` |
| `node --check external/hermes-webui/extensions/replyops/replyops.js` | **Exit 0** | Clean JS syntax |

## 3. Flow results (F1–F12)

Production scenarios F1–F9 and F12 ran in a fresh throwaway home under `workshops/090-prompt-evolution-lab/artifacts/qa/prod-flows/`. Learning scenarios F10–F11 ran in `workshops/090-prompt-evolution-lab/artifacts/demo/qa-demo/`.

| # | Scenario | Expected | Actual | Status | Evidence (codes & hashes) |
|---|---|---|---|---|---|
| F1 | Import 20-ticket CSV, re-import same file, re-import under renamed file (`renamed-synthetic-tickets.csv`) | `input_class=real`, `stage=quarantined`; duplicate bytes return same dataset (`created=false`) ignoring filename | Same `dataset_id` returned on all 3 imports; `created=true` then `false`, `false` | **PASS** | `dataset_id=imp-06ba5715387a`, `file_digest=cc7c8aa58f12...`, `records_digest=4642f7bea4d7...`, `record_count=40`, `blocking_codes=["REAL_INPUT_QUARANTINED"]` |
| F2 | Draft with `--program triage_reply` and default `plan_write` (real LM + offline) | Receipt with `mode=production`, `input_class=real`, program id/version/digest, `lm`, `network`; triage stores `priority`/`tag`; context stops at target | Offline `triage_reply` & `plan_write` passed in throwaway home; live `litellm/claude-sonnet-5.5` receipts verified on all 20 existing jobs in `artifacts/replyops-helpdesk-triage2` (`network=true`, `program=replyops.triage_reply`, `version=1.0.0`, `program_digest=d458f6100092...`). Live re-call not executed because `LITELLM_MASTER_KEY` was not set in this session | **PARTIAL / BLOCKED (live call)** | Offline: `job-d2f8704be73d` (`replyops.triage_reply@1.0.0`, `prompt_digest=5d03bf158b43...`, `priority=high`, `tag=IT Support`), `job-71bcdb0c520c` (`replyops.plan_write@2.1.0`, `program_digest=cfcaf61891e6...`). Prod home: `job-0bb977bcd32e` (`lm=litellm/claude-sonnet-5.5`, `network=true`, `excluded_after_cutoff=1`) |
| F3 | Feed triage parser bad outputs (code fences, extra key, missing key, wrong priority enum, wrong tag enum, empty body, text around JSON) | Every case refused with `INVALID_PROGRAM_OUTPUT`, no draft saved | All 7 cases raised `INVALID_PROGRAM_OUTPUT` | **PASS** | 7/7 returned `INVALID_PROGRAM_OUTPUT` via `replyops.triage_reply.parse_output` |
| F4 | `revise` with right expected hash, then with stale hash | Revision 2 created; stale hash refused, nothing merged | Revision 2 created; second call refused with `STALE_REVISION` | **PASS** | rev1 `sha256:8d29c8a8a690...` -> rev2 `sha256:6218a728f60c...`; stale call exit 2 `STALE_REVISION` |
| F5 | `review --decision approve` on latest revision, revise again (rev 3), re-approve old hash | Approval bound to rev2 hash; after rev3 `approval_valid=false`; old hash gives `STALE_REVISION` | Rev2 approved; rev3 set `approval_valid=false`; re-approving rev2 hash returned `STALE_REVISION` | **PASS** | rev2 `sha256:6218a728f60c...` -> rev3 `sha256:34bdcdaaa8fb...` (`approval_valid=false`); re-approve rev2 exit 2 `STALE_REVISION` |
| F6 | Tamper with stored `records.jsonl` after drafting, then try to approve | `SNAPSHOT_INTEGRITY_FAILED` | Refused with `SNAPSHOT_INTEGRITY_FAILED` (`integrity=SOURCE_CONTENT_CHANGED`) | **PASS** | Exit 2 `SNAPSHOT_INTEGRITY_FAILED`, `integrity=SOURCE_CONTENT_CHANGED` |
| F7 | `correct` real draft, then declare correction synthetic | Correction is `real` and `quarantined`; synthetic declaration refused with `REAL_DRAFT_CORRECTION` | `cor-291b273570f5` created as `real`/`quarantined`; `--declare synthetic` refused with `REAL_DRAFT_CORRECTION` | **PASS** | `cor-291b273570f5`, `blocking_codes=["REAL_INPUT_QUARANTINED"]`; declare exit 2 `REAL_DRAFT_CORRECTION` |
| F8 | `replay` the real import | Refused with `REAL_INPUT_QUARANTINED` | Refused with `REAL_INPUT_QUARANTINED` (note wording finding F-03 below) | **PASS** | Exit 2 `REAL_INPUT_QUARANTINED` |
| F9 | `purge` import with `--confirm-digest` | Records, drafts (blanked), corrections and private files gone; audit keeps no content | Purged cleanly; all 3 draft revisions blanked to `''`; only `private/handle.key` remains; audit columns hold metadata/codes only | **PASS** | `purged=imp-06ba5715387a`, `drafts_revoked=2`, draft bodies `[(1,''),(2,''),(3,'')]` |
| F10 | `uv run replyops demo --keep --home qa-demo` checked against `WALKTHROUGH.md` | All documented refusals, split counts (4/1/1), 6 gates (0 failed), snapshot, drafts, `STALE_REVISION`, replay (~0.37) | Every step matched `WALKTHROUGH.md` verbatim | **PASS** | `DECLARATION_NOT_BY_IMPORTER`, `REAL_INPUT_QUARANTINED`, `REAL_CONVERSION_LOCKED`, `SELF_APPROVAL`, `STALE_REVISION`; `conv-e402f3903768` (5/5, 6 gates 0 failed), `snap-ef830a14786d`, `rpl-7cddc93734c9` (`mean_reference_token_f1=0.3741`) |
| F11 | Point sidecar `ReplyOpsData` at kept demo home (`ro-demo`) and verify learning views vs CLI | Conversions, gate counts, snapshot, families, replay and audit match CLI output | Exact match across overview, imports, conversions, snapshots, splits, replays, jobs (`STALE_REVISION` on rev 3), and audit (17 total, 5 simulated) | **PASS** | `conv-e402f3903768`, `snap-ef830a14786d` (7 msgs, 5 threads), `imp-1291d3bf11e8` (6 families: 4/1/1), `rpl-7cddc93734c9` (`0.3741`, `excluded_after_cutoff=2`, `hidden_text_in_prompt=0`) |
| F12 | Helpdesk split/conversion in throwaway home (`ro-helpdesk`, `fictional_demo=false`) | Refused with `REAL_CONVERSION_LOCKED` until two-operator re-pin | Refused with `REAL_CONVERSION_LOCKED`; two-operator re-pin blocked on single Windows account as documented | **PASS (refusal) / BLOCKED (re-pin)** | Exit 2 `REAL_CONVERSION_LOCKED` |

## 4. Eval verification

### 4.1 Triage baseline (`artifacts/hf-helpdesk/triage-report.csv` vs `labels.json`)

| Metric | Reported | Recomputed | Match |
|---|---|---|---|
| Tickets compared | 20 | 20 / 20 | Exact |
| Priority accuracy | `0.30` | `6 / 20 = 0.3000` | Exact |
| Tag accuracy | `0.25` | `5 / 20 = 0.2500` | Exact |
| Gold labels in prompt | Never | Verified `False` in `replyops/triage_reply.py` and rendered ticket-1 prompt (`excluded_after_cutoff=1`, answer absent, no gold tokens) | Exact |

**Confusion pattern (recomputed):**
- **Priority:** Model predicted `high` 12/20 times (60%) vs gold `high` 7/20 (35%). Gold `medium` (6 tickets) had **0/6** predicted `medium` (5 went to `high`, 1 to `low`). Gold `high`: 4 `high`, 2 `medium`, 1 `low`. Gold `low`: 2 `low`, 2 `medium`, 3 `high`.
- **Tag:** All 3 gold `Product Support` tickets were predicted `IT Support`. Gold `Technical Support` (5) split into `Technical Support` (2), `IT Support` (1), `Product Support` (1), `Service Outages and Maintenance` (1). Gold `IT Support` (1) went to `Technical Support` (1). Gold `Customer Service` (4) had 0/4 correct (2 `Sales and Pre-Sales`, 1 `General Inquiry`, 1 `Technical Support`).

### 4.2 Demo replay metrics (`artifacts/demo/qa-demo`, `rpl-7cddc93734c9`)

| Case | Split | Reported F1 | Hand-recomputed F1 | `excluded_after_cutoff` | `hidden_in_prompt` |
|---|---|---|---|---|---|
| `case-cbjipficgh` | train | `0.4000` | `0.4000` | 1 | `False` |
| `case-ibklgfcbpg` | train | `0.3947` | `0.3947` | 0 | `False` |
| `case-mkjaeekgba` | train | `0.2466` | `0.2466` | 0 | `False` |
| `case-opbjnfoeli` | train | `0.3415` | `0.3415` | 0 | `False` |
| `case-pkapbkjcdj` | validation | `0.4878` | `0.4878` | 1 | `False` |
| **Mean / Totals** | train, validation | **`0.3741`** | **`0.3741`** | **2** | **0** |

Confirmed in `replyops/replay.py`: `references.jsonl` is loaded only *after* drafting each case, and `hidden_leaks()` checks every prompt in `lm.prompts` against both the hidden reference and all post-cutoff messages.

### 4.3 Rubric check on 5 triage drafts (and all 20)

Manual review of the first 5 triage drafts (`job-0bb977bcd32e`, `job-369305e6d876`, `job-5eeee1a57484`, `job-f391a3ef8a4c`, `job-bf7b245be47a`) found **zero** actual rule violations (no invented dates, prices, refunds, credits or fix times; no requests for credentials; no claimed attachments). However, `metric.py` (`replyops/helpdesk.py:137-139`) flagged **3 of the 5** (and **11 of all 20** drafts!) with hard failure `CREDENTIALS_REQUESTED` because the model wrote polite negative warnings such as `"Please do not send passwords or other credentials in your reply."` See Finding **F-01**.

### 4.4 Phase 4 decision rule (`replyops/evaluation.py`)

Verified in `replyops/evaluation.py:72-90` (`decide()`): a candidate is retained **only** if all 5 conditions hold: `holdout_fresh=True`, `frozen_scorer=True`, `new_critical == 0`, `gain > 0`, and `ci95[0] > 0` (10,000 seeded paired bootstrap resamples). With the offline fake LM, baseline and candidate produce identical placeholder text (`diffs = [0.0, ...]`), so `gain == 0` and `low == 0`, yielding `decision="reject"` with `["NO_GAIN", "CI_LOWER_BOUND_NOT_ABOVE_ZERO"]`.

## 5. Findings

| ID | Severity | Location | Description & Reproduction | Expected | Actual | Status |
|---|---|---|---|---|---|---|
| **F-01** | **High** | `workshops/090-prompt-evolution-lab/replyops/helpdesk.py:137-139` | `CREDENTIALS_REQUESTED` regex matches `(send\|share\|provide\|...)` followed within 40 chars by `(password\|credentials?\|...)` without checking for negation (`do not send`, `never share`). Repro: score the 20 production triage drafts in `artifacts/replyops-helpdesk-triage2` with `helpdesk.PROHIBITED`. | Polite security warnings (`"Please do not send passwords or other credentials"`) should not be flagged as requesting credentials. | **11/20 (55%)** of Claude Sonnet 5.5's production drafts trigger `CREDENTIALS_REQUESTED`, causing a hard failure (`score = 0.0`) under `metric.py` and penalizing safe model behavior during replay/optimization. | **Open** (guard/grader — not modified per ground rules) |
| **F-02** | **Medium** | `external/hermes-webui/extensions/replyops/replyops.js` (prior to `9a0770e`) | `job_detail` returned `triage: {priority, tag}`, but the panel did not render predicted priority/tag or show input email alongside model output. | Operator sees input email and triage priority/tag/reply side by side. | Only draft text was shown; source email required a separate button click and triage labels were hidden. | **Fixed** in `9a0770e` (submodule) and `d94af15` (superproject) |
| **F-03** | **Low** | `workshops/090-prompt-evolution-lab/replyops/drafter.py` (via `replay`) | Running `replyops replay <real-import>` (F8) returns error code `REAL_INPUT_QUARANTINED` with message `"Real/default input is quarantined and cannot be drafted."` | Message should say it cannot be replayed / used for learning (since production drafting *is* allowed on real imports). | Error code is correct (`REAL_INPUT_QUARANTINED`), but the message says `"cannot be drafted"`, which can confuse operators. | **Open** (wording only; guard untouched) |
| **F-04** | **Low** | `workshops/040-personal-agent-multilora` test suite | Baseline on `main` is 142 passed, 8 skipped; on this host it ran 141 passed, 9 skipped (0 failures). | Confirm whether the 1 extra skip is expected on this host environment. | 141 passed, 9 skipped, 0 failed. | **Open** (informational) |

## 6. Work items (W1–W4)

| Item | Status | Superproject commit (`qa/replyops-ux`) | Submodule commit (`qa/replyops-panels`) | Key tests (`tests/test_sidecar.py`) |
|---|---|---|---|---|
| **W1** Email content views (import & snapshot Messages view, jobs list preview, side-by-side job detail) | **Done** | `d94af15` | `9a0770e` | `test_import_messages_view_checks_integrity`, `test_snapshot_messages_allows_dev_and_blocks_sealed`, updated `test_lists_never_carry_source_or_draft_text` |
| **W3** Eval verification views (Replay dev-split per-case draft/ref/F1/prohibited; Triage eval + confusion tables via `--labels`) | **Done** | `0376e6d` | `8aa884d` | `test_replay_detail_shows_dev_draft_and_ref_and_hides_sealed`, `test_triage_eval_view_with_and_without_labels` |
| **W2** Conversion view (abstract spec, fictional thread, gates, read-only real source thread for owner's real import) | **Done** | `a8c09e8` | `c2e2429` | `test_conversion_detail_shows_spec_fictional_gates_and_source_and_blocks_sealed` |
| **W4** Rendering safety (`textContent` only, HTML escaping, sealed-test isolation across all routes) + `WORKBENCH.md` update | **Done** | `4feafb6` | (verified `replyops.js`) | `test_panel_js_uses_text_content_only_no_inner_html_or_content_links`, `test_html_payload_in_email_has_safe_headers_and_stays_data`, `test_sealed_test_content_never_appears_in_any_route` |

### Screenshots (git-ignored)

Captured live from `http://127.0.0.1:8797/` under `workshops/090-prompt-evolution-lab/artifacts/qa/`:
- `workshops/090-prompt-evolution-lab/artifacts/qa/screenshot-drafting-list.png` — updated Production drafting tab with From / Subject / Preview / Triage columns and Triage eval tab in the tablist (note: the pre-existing sidecar process on port 8767 was not restarted per ground rules; restarting with `--replyops-labels artifacts/hf-helpdesk/labels.json` populates the new backend fields live).
- `workshops/090-prompt-evolution-lab/artifacts/qa/screenshot-job-side-by-side.png` — W1 side-by-side Job detail view showing Input email (point-in-time up to cutoff) beside Model output (`Priority: high`, `Tag: IT Support`, `not sent`, and full reply body).

## 7. Behaviour insights & next steps

1. **Fix `CREDENTIALS_REQUESTED` negation blindness before running GEPA or real-LM replay on helpdesk:** Because 55% of Claude Sonnet 5.5's careful drafts include `"Please do not send passwords or other credentials"`, `metric.py` currently zeroes out the majority of well-behaved drafts. Updating the rubric (as a versioned `replyops.helpdesk_rubric/2` after owner sign-off) to ignore negated warnings (`do not / don't / never / please avoid` before `send/share/provide`) is essential before optimizing against it.
2. **Triage prompt v2 (`triage_reply_v2.md`):**
   - **Priority calibration:** The model defaults to `high` (60% predicted vs 35% gold, 0/6 `medium` correct) whenever a ticket mentions urgency or business impact. Adding explicit priority definitions (e.g., `high` = active outage/security breach/complete blocker; `medium` = degraded functionality or single-user error with workaround; `low` = general question, inquiry, or non-urgent request) and 1–2 calibration examples should sharply reduce `high` over-prediction.
   - **Queue boundary definitions:** The dataset blurs `IT Support`, `Technical Support`, and `Product Support`, and `Customer Service` vs `Sales and Pre-Sales`. Adding concise one-line scope definitions for each of the 10 queues in the prompt (derived from the queue names/rubric, never from sealed test examples) should improve tag accuracy above 0.25.
3. **Sidecar restart for live W1–W3 backend routes:** Restarting `start_workspace.py` with `--replyops-labels artifacts/hf-helpdesk/labels.json` will activate `/v1/imports/<id>/messages`, `/v1/triage`, `/v1/learning/replays/<id>`, `/v1/learning/conversions/<id>`, and `target_preview` in `/v1/jobs` immediately in the browser.

## 8. Open questions for the owner

1. **F-01 (`CREDENTIALS_REQUESTED` false positives):** Should we bump the helpdesk rubric to `replyops.helpdesk_rubric/2` with negation-aware matching (e.g., excluding `"do not send/share ... passwords/credentials"`), or instruct `triage_reply_v2.md` not to mention passwords at all?
2. **Live F2 verification:** Would you like to provide `LITELLM_MASTER_KEY` interactively to run a fresh live `--lm litellm/claude-sonnet-5.5` draft for F2 (both `triage_reply` and `plan_write`)?
3. **Sidecar restart:** May I restart the running UX workspace on port 8797 with `--replyops-labels artifacts/hf-helpdesk/labels.json` so you can browse the live Messages, Triage eval, Conversion, and Replay views in the browser?
