# ReplyOps QA brief: logical-flow testing, eval verification, content views

You own the quality of ReplyOps (workshop `090-prompt-evolution-lab`). Your job has three parts:

1. **Test the logical flows** end to end: what the system does at each step, which states
   and codes it produces, and what it refuses.
2. **Verify the evals:** recompute the scores by hand and confirm the system measures what it
   claims to.
3. **Build the content views** the owner needs to understand the system's behaviour (work
   items in section 6), and fix the defects you find.

The WebUI panel is not the subject of testing. It is your window for watching the system
behave and for checking evals, which is why it must show email content (work item W1).

You work in your own Git worktree on branch `qa/replyops-ux`, created from `main`. The lead
reviews your commits before anything is merged or pushed. All paths are relative to the
root of your worktree (the folder with this repository's `AGENTS.md`). Commands run from that
root unless a step says otherwise.

## 1. Read first

1. `AGENTS.md`, `CLAUDE.md`, `_agent/rules/repository-relative-paths.mdc`.
2. `docs/090-prompt-evolution-lab/README.md`: what ReplyOps is and what runs today.
3. `docs/090-prompt-evolution-lab/WALKTHROUGH.md`: the full route, step by step (`replyops demo`).
4. `docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md`: conversion and the six leakage gates.
5. `docs/090-prompt-evolution-lab/HELPDESK_TICKETS.md`: the helpdesk dataset, the `triage_reply`
   prompt and its JSON contract.
6. `docs/090-prompt-evolution-lab/WORKBENCH.md`: the read-only panel and its sidecar.

## 2. Ground rules (non-negotiable)

- **Two modes.** Production drafting may use real mail with any configured model; drafts
  are reviewed by a person and never sent. Learning (conversion, feedback, replay, optimizer,
  evaluator) only ever sees approved synthetic data. Do not blur the two.
- **Never weaken a guard to make something pass.** Gates, graders, hash locks, two-operator
  approval, `REAL_CONVERSION_LOCKED` and the read-only sidecar stay exactly as strict. If you
  think a guard is wrong, write it up as a finding. Do not change it.
- **The agent never grades itself.** The sealed test split and hidden references are answer
  keys, and showing them is restricted (see W3). Never feed them into a prompt.
- **Nothing is sent,** and nothing leaves the machine except model calls to the local LiteLLM
  proxy. Everything binds to `127.0.0.1`.
- **Secrets.** Never print, copy or commit the proxy key, the WebUI password, sidecar tokens,
  `workshops/090-prompt-evolution-lab/config/operators.json`, or anything under an `artifacts/`
  folder.
- **Repository-relative paths** in code, docs and reports: no drive letters, usernames or
  checkout folders.
- **Do not run the `hermes` launcher,** and do not touch the default Hermes home.
- **Git.** Commit as `rashmi.jain` with the GitHub noreply address
  (`5120496+rashmijain02@users.noreply.github.com`; already set here and in the submodule).
  End each commit message with `Co-Authored-By: Claude <noreply@anthropic.com>`. Do not push,
  do not merge into `main`, and do not rebase shared branches; the lead does that.

## 3. Your environment (already set up)

| Thing | Where |
|---|---|
| Worktree and branch | this checkout, `qa/replyops-ux` (from `main`) |
| WebUI | http://127.0.0.1:8797/ (port 8787 is taken by a Docker container) |
| WebUI password | `ux-workspace/.state/webui-password.txt` (git-ignored; never paste it) |
| ReplyOps sidecar | `127.0.0.1:8767`, read-only, reached through the WebUI's ReplyOps extension |
| Production home | `workshops/090-prompt-evolution-lab/artifacts/replyops-helpdesk-triage2` |
| Account and profile | `ro-helpdesk-owner` / `ro-helpdesk` (you are its only operator) |
| Data in that home | 20 English helpdesk tickets (public HF dataset, CC-BY-NC-4.0), imported as real and drafted with `triage_reply` via `litellm/claude-sonnet-5.5` |
| Dataset labels and baseline | `workshops/090-prompt-evolution-lab/artifacts/hf-helpdesk/` (`labels.json`, `triage-report.csv`) |
| WebUI fork (submodule) | `external/hermes-webui`, detached at the `replyops-panels` commit |

The lead started the UX from this worktree, so the browser runs your code. To restart it
after a change, stop the running instance first (ask the lead if you did not start it),
then run:

```powershell
python ux-workspace/scripts/start_workspace.py --port 8797 --replyops-profile ro-helpdesk `
  --replyops-home artifacts/replyops-helpdesk-triage2 --grant-consent
```

`--replyops-home` is resolved from `workshops/090-prompt-evolution-lab`. Sidecar ports 8766 and
8767 are fixed, so only one instance can run at a time.

Model calls go through the proxy. Load the key into the process environment only:

```powershell
$env:LITELLM_MASTER_KEY = Read-Host -MaskInput "proxy key"   # ask the owner; never echo it
```

The ReplyOps CLI below is
`uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk-triage2 <command>`,
run from `workshops/090-prompt-evolution-lab`. This brief calls that `RO <command>`.

## 4. Part A: logical-flow scenarios

For each scenario, write down the expected result first, then run it and record the actual
result: the command, the JSON output (codes, states, hashes), and what the panel shows. A
scenario passes only if the system does the right thing and refuses the wrong things with
the documented code. Use a fresh, throwaway home under
`workshops/090-prompt-evolution-lab/artifacts/qa/` for any scenario that mutates state, unless it
names the production home.

**Production path** (real input, `ro-helpdesk`):

| # | Scenario | Expected |
|---|---|---|
| F1 | Import the 20-ticket CSV into a fresh home. Import it again, and again under a different file name. | Classified `real`, stage `quarantined`. The same bytes return the same dataset (`created=false`); the file name is ignored. |
| F2 | Draft one ticket with `--program triage_reply --lm litellm/claude-sonnet-5.5`, then with the default `plan_write` program. | Each returns a receipt with `mode=production`, `input_class=real`, program id and version, prompt or program digest, lm, `network=true`. Triage stores `priority` and `tag`. The context stops at the target message. |
| F3 | Feed the triage parser bad output, using the fakes in `tests/` or a scripted LM: code fences, an extra key, a missing key, a wrong enum, an empty body, text around the JSON. | Every case is refused with `INVALID_PROGRAM_OUTPUT` and no draft is saved. |
| F4 | `revise` with the right expected hash, then with a stale one. | The first creates revision 2. The second is refused; nothing is merged. |
| F5 | `review --decision approve` on the latest revision. Revise again. Re-approve the old hash. | The approval is bound to the hash. After the edit `approval_valid=false`. Re-using the old hash gives `STALE_REVISION`. |
| F6 | Change the stored records file of an import after drafting, then try to approve. | `SNAPSHOT_INTEGRITY_FAILED`. |
| F7 | `correct` a real draft, then try to declare the correction synthetic. | The correction is `real` and `quarantined`. The declaration is refused with `REAL_DRAFT_CORRECTION`. |
| F8 | `replay` the real import. | Refused with `REAL_INPUT_QUARANTINED`. Real data never reaches replay. |
| F9 | `purge` the import with the confirm digest. | Records, drafts (blanked), corrections and private files are gone. The audit keeps no content. |

**Learning path** (fictional demo, simulated second operator):

| # | Scenario | Expected |
|---|---|---|
| F10 | `uv run replyops demo --keep` from `workshops/090-prompt-evolution-lab`, then read its output step by step against `WALKTHROUGH.md`. | Every step prints the documented outcome: the refusals (`DECLARATION_NOT_BY_IMPORTER`, `REAL_INPUT_QUARANTINED`, `REAL_CONVERSION_LOCKED`, `SELF_APPROVAL`), the split counts, 6 gates with 0 failed, the snapshot, the drafts, `STALE_REVISION`, and the replay. |
| F11 | Point the sidecar at the kept demo home (restart the UX with `--replyops-profile ro-demo --replyops-home <demo home>`) and walk the learning tabs. | Conversions, gate counts, snapshot, families, replay and audit match the CLI output exactly. |
| F12 | Helpdesk conversion with the fake generator, following `HELPDESK_TICKETS.md` in a throwaway home. | It is refused with `REAL_CONVERSION_LOCKED` until the two-operator re-pin is done. The re-pin needs separate Windows accounts; if you do not have them, record the step as blocked rather than working around it. |

## 5. Part B: eval verification

Do not trust a reported number until you have recomputed it.

1. **Triage baseline.** Recompute priority accuracy (reported 0.30) and tag accuracy
   (reported 0.25) from `artifacts/hf-helpdesk/triage-report.csv` and `labels.json`. Check:
   - that the gold labels were never in the prompt (read `replyops/triage_reply.py` and one
     rendered prompt);
   - that every ticket was compared;
   - the confusion pattern (the model over-predicts `high`, and confuses Product Support,
     IT Support and Technical Support).
2. **Replay metrics.** In the demo home, recompute token F1 for at least 2 cases against their
   hidden references, and the mean (the demo reported about 0.37). Confirm
   `excluded_after_cutoff` and `hidden_text_in_prompt=0` by reading the replay code and its
   rows.
3. **Rubric.** For 5 triage drafts, apply the reply rules by hand (no invented dates, prices,
   refunds, credits or fix times; no request for credentials; no claimed attachment). Compare
   with what `metric.py` would flag.
4. **Phase 4 decision rule.** Read `replyops/evaluation.py`. Confirm that a candidate is
   retained only if the paired gain is above 0 and the lower end of its 95% bootstrap interval
   is above 0. Confirm that the fake LM always yields `reject`.
5. **Suites.** Run all of them and keep the output:

```powershell
Set-Location workshops/090-prompt-evolution-lab
uv run pytest -q -p no:cacheprovider ; uv run ruff check .
Set-Location ../040-personal-agent-multilora
uv run pytest -q -p no:cacheprovider ; uv run ruff check .
Set-Location ../..
python ux-workspace/hub/hub_sidecar.py --check
workshops\040-personal-agent-multilora\.venv\Scripts\python.exe -m pytest ux-workspace/tests -q -p no:cacheprovider
```

The baseline on `main` is ReplyOps 588 passed, 1 skipped, and PersonaDesk 142 passed,
8 skipped. Any drop is a finding.

## 6. Part C: work items (you build these)

Today the panel shows email text only in a job's context view; its lists carry metadata
only. The owner needs to see the content to understand behaviour and to verify evals. Build
the following in `workshops/090-prompt-evolution-lab/replyops/sidecar.py` (routes, read-only
data) and `external/hermes-webui/extensions/replyops/` (panel), with tests in
`workshops/090-prompt-evolution-lab/tests/test_sidecar.py`.

**W1. Email content views (production and synthetic).**
- A **Messages** view per import: threads, then messages with from, to, date, subject and
  full body. It is read from the stored records with the same integrity check drafting uses.
- In the **jobs list**, the subject, sender and a short body preview of each target message.
- In **job detail**, the input email and the model's output side by side: the full thread up
  to the cutoff, then priority, tag and reply body, or the plan and the reply for
  `plan_write`.
- The same views for approved synthetic snapshots (fictional messages).

**W2. Conversion view.** For each converted case, show the abstract spec (enum fields), the
generated fictional thread, and its gate results. The real source thread may be shown beside
it only for the owner's own real imports in the same account, read-only.

**W3. Eval verification views.**
- **Replay:** per-case rows with the draft, the hidden reference for **development splits
  only** (train and validation), the token F1 and any prohibited claims. Sealed-test
  references and sealed-test drafts stay hidden. Evaluations keep showing totals only.
- **Triage:** predicted versus dataset priority and tag per job, with a per-label confusion
  table. The dataset labels come from an optional sidecar flag `--labels <labels.json>`.
  They are read only by the sidecar and never reach a prompt.

**W4. Rendering safety.** Every value from mail stays text: `textContent` only, no
`innerHTML` or links built from content. Keep `no-store`, loopback-only binding, the token
check and GET-only. Add tests that prove email content is HTML-escaped in the page, and that
sealed-test content never appears in any response.

Update `docs/090-prompt-evolution-lab/WORKBENCH.md`, and the table in its section that says lists
carry no source text, to describe the new views and the rules that still hold.

## 7. Fixing rules

- One fix or work item per commit on `qa/replyops-ux`, each with tests that fail before and
  pass after. Run the affected suites and ruff before committing.
- **Panel changes** live in the submodule `external/hermes-webui`. Inside it, run
  `git switch -c qa/replyops-panels` first (it is checked out detached), then commit there.
  Do not update the superproject's submodule pointer; the lead does that.
- Keep each file's existing line endings. Add MIT SPDX headers to new files in this
  repository.
- Anything touching a guard, gate, grader, approval rule or the sealed split is a finding for
  the owner, not a fix.
- If a fix is larger than a few files, or changes documented behaviour beyond W1–W4, stop and
  write it up.

## 8. Deliverable

Write `docs/090-prompt-evolution-lab/qa/QA_REPORT.md` and commit it on your branch:

1. **Summary:** 3 to 5 sentences on whether the system behaves as documented end to end.
2. **Environment:** commit hashes (superproject and `external/hermes-webui`) and suite
   results.
3. **Flow results:** for F1–F12, expected, actual, pass, fail or blocked, and evidence (codes
   and hashes, not email text).
4. **Eval verification:** each recomputed number next to the reported one, and any
   discrepancy.
5. **Findings,** ranked: id, severity (high, medium or low), file:line, reproduction steps,
   expected result, actual result, status (fixed in commit `<hash>`, or open).
6. **Work items:** W1–W4 status, commit hashes, tests, and screenshots under
   `workshops/090-prompt-evolution-lab/artifacts/qa/` (git-ignored).
7. **Behaviour insights:** what you learned about how the system and the triage prompt behave,
   and what you would change next (for example a v2 prompt, or the GEPA setup).
8. **Open questions** for the owner.

Quote email or reply text in the report only as far as you need to explain a finding. Never
include secrets, local absolute paths or usernames.
