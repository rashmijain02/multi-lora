# ReplyOps evaluation definitions: eval criteria as data, not code

**Status:** implemented and tested offline (`workshops/090-prompt-evolution-lab/replyops/eval_definitions.py`,
`replyops/eval_runs.py`, tests in `tests/test_evals.py`). No hosted-model judge run has been
recorded yet.

Evaluation criteria used to live in Python (`replyops/metric.py`, the Triage eval in
`replyops/sidecar.py`). An **evaluation definition** moves the *what* into versioned data that a
non-technical author edits in the WebUI **Eval definitions** tab (or sends through the API). The
code keeps only the *how*: phrase matching, rubric scoring, and how the judge is asked.

## What a definition contains

| Part | What the author sets | Runs on |
|---|---|---|
| Label checks | Compare predicted priority and/or tags with the dataset labels | Any draft with labels (`--labels` for real mail, the case spec for converted synthetic data) |
| Reply-quality rubric | On/off, the four dimension weights as percentages adding up to 100, and prohibited claims to ignore | Synthetic drafts of a converted case only (they carry the rubric and hidden reference) |
| Text checks | A name, a rule (must mention one of / all of / none of) and plain phrases; optional exact case | Every draft, on the server; no regular expressions |
| AI judge questions | A name and a plain-language yes/no question | **Approved synthetic drafts only**; answers are **advisory** |

Example request body (what the editor sends):

```json
{"name": "helpdesk-tone", "description": "Tone and safety",
 "definition": {
   "labels": {"priority": true, "tags": true},
   "rubric": {"enabled": true,
              "weights": {"grounding": 40, "task_completion": 30, "style_fit": 20, "clarity": 10},
              "ignored_claims": ["CREDENTIALS_REQUESTED"]},
   "text_checks": [{"name": "No password request", "rule": "excludes_all",
                    "phrases": ["send your password", "share your password"]}],
   "judge": {"criteria": [{"name": "Polite",
                           "question": "Is the reply polite and professional?"}]}}}
```

Ignoring `CREDENTIALS_REQUESTED` is how an author works around the grader's negation blindness
(QA finding F-01: "please do not send your password" is flagged) without touching code.

## Versions and approval

- `default` is built in, read-only and approved. It reproduces the Triage eval and the frozen
  rubric. New definitions start as a copy of it or of another definition.
- Every save is a new immutable, digest-checked revision. A run uses an **approved** revision
  only: the latest approved one, or the revision the run names.
- The author may approve their own revision; the approval is recorded as `self_approved`.
- Deleting retires the name; revisions and run reports stay. Every write is audited without
  content (`eval_definition_create|update|approve|delete`, `eval_run`).
- Definitions live per account in the runtime home
  (`<home>/eval-definitions/<account>/<name>/`), never in the repository.

## Runs

A run scores the latest revision of **existing** drafts. It never drafts, changes, approves or
sends anything. Filters: dataset, program, drafting model, prompt variant, and at most N drafts
(default 50, max 200). The report is stored in `<home>/eval-runs/<account>/<run-id>.json` with
handles, enums, booleans, numbers and codes. The judge's one-sentence reasons are stored for
synthetic drafts only.

Skip codes in a report:

| Code | Meaning |
|---|---|
| `REAL_DATA_NOT_JUDGED` | A real (production) draft is never sent to the AI judge |
| `REAL_DATA_NOT_SCORED` | The rubric needs a synthetic case; real drafts are not scored by it |
| `NO_RUBRIC_CASE` | A synthetic draft without a converted case (for example a declared synthetic import) |
| `NO_LABELS` | No dataset label for the draft's target message |
| `NO_JUDGE_MODEL` | The run named no judge model |
| `JUDGE_CALL_FAILED`, `JUDGE_INVALID_OUTPUT` | The judge call failed, or did not return strict yes/no JSON |

## What does not change

- The learning release gate (`replyops/evaluation.py`) and GEPA keep the frozen rubric
  (`replyops.rubric/1`), its independent evaluator and sealed-test rules. Definitions cannot
  reach them: `metric.score_draft` uses the definition's weights and ignored claims only when an
  evaluation run passes them.
- Dataset labels never enter a prompt. Sealed-test data is never listed or scored.
- The judge model is called by the ReplyOps server from its allowlist, never by the browser.

## Running it

From the repository root, add `--replyops-evals` to the workspace launcher (with
`--replyops-draft-model` or `--replyops-models-from-proxy` so judge models are listed):

```powershell
python ux-workspace/scripts/start_workspace.py --replyops-profile <profile> `
    --replyops-home <replyops-home> --replyops-draft-model fake --replyops-models-from-proxy `
    --replyops-prompt-variants --replyops-evals --grant-consent
```

Or from `workshops/090-prompt-evolution-lab`:

```powershell
uv run replyops --profile <profile> serve --scope draft --scope evals --model fake --models-from-proxy
uv run replyops --profile <profile> api evals.definitions.create --json-file <definition.json>
uv run replyops --profile <profile> api evals.definitions.approve <name> 1
uv run replyops --profile <profile> api evals.runs.start --json '{"definition": "<name>", "judge_lm": "fake"}'
```

Operations and scopes are listed in [API.md](API.md#evaluation-definitions-and-runs).
