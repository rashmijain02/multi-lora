# ReplyOps QA brief: browser testing, code verification, fixes

You own quality for ReplyOps (workshop `prompt-evolution-lab`). You test the product by
driving the browser by hand, verify that the code does what the docs promise, and fix what
you find. Your work happens in your own Git worktree on branch `qa/replyops-ux`, created
from `main`. The lead reviews your commits before anything is merged or pushed.

All paths below are relative to the root of your worktree (the folder containing this
repository's `AGENTS.md`). Commands run from that root unless a step says otherwise.

## 1. Read first

1. `AGENTS.md`, `CLAUDE.md`, `_agent/rules/repository-relative-paths.mdc`.
2. `docs/prompt-evolution-lab/README.md`: what ReplyOps is and what runs today.
3. `docs/prompt-evolution-lab/WORKBENCH.md`: the read-only ReplyOps panel (Phase 5).
4. `docs/prompt-evolution-lab/HELPDESK_TICKETS.md`: the helpdesk dataset, the
   `triage_reply` prompt and the runbook.
5. `workshops/prompt-evolution-lab/prompts/triage_reply_v1.md`: the prompt under test.

## 2. Ground rules (non-negotiable)

- **Two modes.** Production drafting may use real mail with any configured model; drafts
  are reviewed by a person and never sent. Learning (conversion, feedback, replay,
  optimizer, evaluator) only ever sees approved synthetic data. Do not blur the two.
- **Never weaken a guard to make something pass.** Gates, graders, hidden references,
  hash-locked files, two-operator approval, `REAL_CONVERSION_LOCKED`, the sealed test split
  and the read-only sidecar stay exactly as strict. If you believe a guard is wrong, write it
  up as a finding; do not change it.
- **Nothing is sent, and nothing leaves the machine** except model calls to the local
  LiteLLM proxy. Everything binds to `127.0.0.1`; keep it that way.
- **Secrets.** Never print, copy or commit the proxy key, the WebUI password, sidecar tokens,
  `workshops/prompt-evolution-lab/config/operators.json`, or anything under an `artifacts/`
folder. Load the key only into a process
  environment (see section 5).
- **Repository-relative paths** in code, docs and reports: no drive letters, usernames or
  checkout folders.
- **Do not run the `hermes` launcher**, and do not touch the default Hermes home.
- **Git.** Commit as `rashmi.jain` with the GitHub noreply address
  (`5120496+rashmijain02@users.noreply.github.com`), which is already set for this
  repository. End each commit message with `Co-Authored-By: Claude <noreply@anthropic.com>`.
  Do not push, merge into `main` or rebase shared branches; the lead does that.

## 3. Your environment (already set up)

| Thing | Where |
|---|---|
| Worktree / branch | this checkout, `qa/replyops-ux` (from `main`) |
| WebUI (browser) | http://127.0.0.1:8797/ (port 8787 is taken by a Docker container) |
| WebUI password | `ux-workspace/.state/webui-password.txt` (git-ignored; do not paste it anywhere) |
| ReplyOps sidecar | `127.0.0.1:8767`, read-only, reached through the WebUI's ReplyOps extension |
| Workshop Hub sidecar | `127.0.0.1:8766` |
| ReplyOps home under test | `workshops/prompt-evolution-lab/artifacts/replyops-helpdesk-triage2` |
| Account / profile | `ro-helpdesk-owner` / `ro-helpdesk` |
| Data in that home | 20 English helpdesk tickets (public HF dataset, CC-BY-NC-4.0), imported as real and drafted with `triage_reply` via `litellm/claude-sonnet-5.5` |
| Ticket sample and labels | `workshops/prompt-evolution-lab/artifacts/hf-helpdesk/` |
| WebUI fork (submodule) | `external/hermes-webui`, detached at the `replyops-panels` commit |

The lead started the UX from this worktree, so the browser runs your code. To restart it
after a change (stop the running one first, or ask the lead):

```powershell
python ux-workspace/scripts/start_workspace.py --port 8797 --replyops-profile ro-helpdesk `
  --replyops-home artifacts/replyops-helpdesk-triage2 --grant-consent
```

`--replyops-home` is resolved from `workshops/prompt-evolution-lab` (the sidecar runs
there). Sidecar ports 8766 and 8767 are fixed, so only one UX instance can run at a time.

## 4. Part A: manual browser testing

Open the WebUI, log in, and open the **ReplyOps** extension. For every task, record what you
expected, what you saw, and anything confusing. Take screenshots of failures; store them
only under `workshops/prompt-evolution-lab/artifacts/qa/` (git-ignored).

1. **Overview.** Can you tell the account, the mode (production versus learning), and that
   nothing is ever sent?
2. **Imports.** Find the imported dataset. Is it shown as `real` and `quarantined`, and is it
   clear what that means?
3. **Jobs list.** Are there 20 jobs? Lists must not show email or reply text, only metadata.
4. **Job detail.** Open at least 5 jobs and check, for each:
   - the predicted `priority` and `tag`, the reply body, and the receipt: lm
     `litellm/claude-sonnet-5.5`, network true, program `replyops.triage_reply` 1.0.0, prompt
     digest;
   - the review state: awaiting review, not approved, not sent;
   - the context view: the thread shown only up to the message being answered;
   - the reply rules: no invented dates, prices, refunds, credits or fix times; no request
     for passwords; no claimed attachments;
   - your own priority and queue for the ticket, compared with the model's and with the
     dataset label in `artifacts/hf-helpdesk/triage-report.csv`.
5. **Revision timeline.** Is it understandable for a job with one revision?
6. **Learning tabs** (conversions, snapshots, splits, replay, optimizations, evaluations,
   releases). They are mostly empty for this account. Does the UI say why, or does it look
   broken?
7. **Audit.** Are only this account's events shown, with no email content?
8. **Robustness.** Reload, switch tabs quickly, open a job id that does not exist, and
   resize to phone width (about 400px). Note errors, blank panels and layout breaks.
9. **Safety.** There must be no send, edit, approve or delete control anywhere in the panel.

Optional flow exercise (CLI plus browser). From `workshops/prompt-evolution-lab`:

```powershell
$env:LITELLM_MASTER_KEY = Read-Host -MaskInput "proxy key"   # ask the owner; never echo it
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk-triage2 history <job-id>
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk-triage2 revise <job-id> --expected-hash <hash> --body-file <file>
uv run replyops --profile ro-helpdesk --home artifacts/replyops-helpdesk-triage2 review <job-id> --draft-hash <hash> --decision approve
```

After each command, refresh the panel and check that it shows the new revision, the
approval bound to its hash, and that an edit after approval makes the approval stale
(`STALE_REVISION`).

## 5. Part B: code verification

Run every suite and keep the outputs for your report:

```powershell
Set-Location workshops/prompt-evolution-lab
uv run pytest -q -p no:cacheprovider ; uv run ruff check .
Set-Location ../personal-agent-multilora
uv run pytest -q -p no:cacheprovider ; uv run ruff check .
Set-Location ../..
python ux-workspace/hub/hub_sidecar.py --check
workshops\personal-agent-multilora\.venv\Scripts\python.exe -m pytest ux-workspace/tests -q -p no:cacheprovider
```

The baseline on `main` is ReplyOps 588 passed, 1 skipped, and PersonaDesk 142 passed,
8 skipped. Any drop is a finding.

Then read the code against what the docs promise. Look for concrete, reproducible defects,
not style. Focus areas:

| Area | Files (under `workshops/prompt-evolution-lab/`) | Promise to verify |
|---|---|---|
| Read-only panel | `replyops/sidecar.py`, `external/hermes-webui/extensions/replyops/replyops.js` | GET only, loopback only, token required, `mode=ro`, no source text in lists, no sealed or hidden content, all values rendered as text (no HTML injection) |
| Triage prompt | `replyops/triage_reply.py`, `prompts/triage_reply_v1.md` | strict JSON with exactly `priority`, `tag`, `body`; any violation saves nothing; labels never in the prompt; prompt edits change the digest |
| LiteLLM drafting | `replyops/dspy_program.py` | key only from the environment and never logged or stored; cache off; system text folded into the user turn; network models refused on learning paths |
| Learning isolation | `replyops/conversion.py`, `corrections.py`, `replay.py`, `optimizer.py`, `evaluation.py` | real imports, drafts and corrections never reach `learning_cases`, feedback, the optimizer, the evaluator or replay |
| Review integrity | `replyops/drafting.py`, `replyops/drafter.py` | approval bound to the exact revision hash; edit after approval voids it; changed source blocks approval |
| Purge | `replyops/corrections.py` | purging a real import removes its drafts, corrections and derived files |
| Helpdesk generator | `replyops/helpdesk.py` | the generator LM sees only the enum spec and a nonce; gates run on every attempt; generator LM frozen at split |

Write a throwaway repro script for anything you suspect, under
`workshops/prompt-evolution-lab/artifacts/qa/` (git-ignored),
before you call it a bug. Offline tests block the network, so stub the LM with the fakes in
`tests/`.

Real-model checks are allowed only through the local proxy and only on fictional fixtures
or the public helpdesk sample. Load the key into the process environment only:

```powershell
$env:LITELLM_MASTER_KEY = Read-Host -MaskInput "proxy key"
uv run python scripts/smoke_litellm.py --lm litellm/claude-sonnet-5.5
```

## 6. Part C: fixing

- One fix per commit on `qa/replyops-ux`, each with a test that fails before the fix and
  passes after it. Run the affected suite and ruff before committing.
- **UI fixes in the WebUI fork** live in the submodule `external/hermes-webui`. Inside it,
  run `git switch -c qa/replyops-panels` first (it is checked out detached), then commit there.
  Do not update the superproject's submodule pointer; the lead does that.
- Keep each file's existing line endings, and add MIT SPDX headers to new files in this
  repository.
- Anything that touches a guard, gate, grader, approval rule or the sealed split is a
  finding for the owner, not a fix you make.
- If a fix is larger than a couple of files, or changes behaviour that the docs describe,
  stop and write it up instead.

## 7. Deliverable

Write `docs/prompt-evolution-lab/qa/QA_REPORT.md` and commit it on your branch:

1. **Summary:** 3 to 5 sentences on whether the flow makes sense end to end.
2. **Environment:** commit hashes (superproject and `external/hermes-webui`), suite results.
3. **Browser test table:** task number, pass, fail or unclear, observation, screenshot name.
4. **Triage disagreements:** job id, the model's priority and tag, your priority and tag,
   the dataset label, and a one-line reason.
5. **Findings,** ranked: id, severity (high, medium or low), file:line, reproduction steps,
   expected result, actual result, status (fixed in commit `<hash>`, or open).
6. **Fixes made:** commit hash, one line each, and the test that covers it.
7. **Top 5 UX improvements,** most important first.
8. **Open questions** for the owner.

Quote email or reply text only as far as you need to explain a bug, and never include
secrets, local absolute paths or usernames.
