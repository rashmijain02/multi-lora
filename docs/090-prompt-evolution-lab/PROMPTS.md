# ReplyOps prompts: Hermes-style skill files, read through config

Every prompt a ReplyOps drafting program sends lives in a file under
`workshops/090-prompt-evolution-lab/prompts/`, never in code. `prompts/programs.json` maps each
program to its files; `replyops/prompts.py` is the only code that reads them.

```text
prompts/
  programs.json                       which files each program uses
  replyops-plan-reply/SKILL.md        plan_write, stage 1 (frozen)
  replyops-write-reply/SKILL.md       plan_write, stage 2 (the component GEPA optimizes)
  replyops-triage-reply/SKILL.md      triage_reply, the one-message template (version 2.0.0)
  references/reply-policy.md          plan_write input "policy"
  references/default-user-profile.md  plan_write input "user_profile"
  archive/triage_reply_v1.md          the first triage prompt (not loaded; kept for provenance)
```

## Skill format

Each `SKILL.md` follows the Hermes skill conventions (`hermes-agent-skill-authoring`):

- YAML frontmatter at byte 0: `name` (equals the folder name), `description` (one sentence,
  at most 60 characters, ending with a period), semver `version`, `author`, `license`,
  `platforms`, and `metadata.hermes.{tags, related_skills}`.
- `metadata.replyops`: the `program` and `component` it serves, whether it is `optimizable`,
  and for DSPy predictors the description of every `inputs` and `outputs` field (field
  wording is prompt text too). A template lists its `placeholders`.
- A Markdown body with **When to Use**, **Inputs**, **Procedure** (numbered steps, each ending
  with a "Done when" check), **Rules**, **Pitfalls** and **Verification**. The body is exactly
  what the model receives: a DSPy predictor's instructions, or the triage user message.

## Reply contract

Both programs return the same strict JSON reply object
(`replyops/reply_contract.py`):

```json
{"priority": "high", "tags": ["IT Support"], "subject": "Re: ...", "body": "Hello, ..."}
```

`priority` is exactly one of low, medium, high; `tags` holds one or more different tags
(helpdesk queues for `triage_reply`, short topic labels for `plan_write`); `subject` is one
line; `body` is the reply. Nothing else. The triage template returns it directly; the `plan_write` writer returns it in its
`reply` field. Anything else (prose, code fences, extra keys) is rejected and no draft is saved.
The skills document the contract; the parser enforces it.

## What code still owns

Only the contract: field names and types, the triage placeholders, strict output parsing and
every safety check. The loader refuses a skill whose fields differ from the code's
(`PROMPT_CONFIG_INVALID`), a missing file (`PROGRAM_PROMPT_MISSING`) and any path that leaves
`prompts/`. The frontmatter parser is standard-library only, so the package still loads inside
Hermes.

## Versions and digests

- Files are read on every draft (not cached), so an edit applies to the next run, including in
  a long-running `replyops serve`.
- Each program's **prompt digest** covers the exact text of all its files (line endings
  normalized). Drafts record it (`prompt_digest`; triage also `prompt_file` and
  `prompt_version`), and it is part of the draft job key: after an edit, drafting the same
  thread creates a new job instead of reusing the old draft.
- GEPA starts from the body of `replyops-write-reply/SKILL.md` and stores improved
  instructions as versioned **program releases** in the runtime home; it never rewrites the
  skill file. Bump a skill's `version` when you change it deliberately.

## Editing a prompt

1. Edit the skill body (or a reference). Keep the frontmatter field lists in step with the
   code; change `version`.
2. From `workshops/090-prompt-evolution-lab`: `uv run pytest tests/test_prompts.py -q`.
3. Draft again (CLI or **Start a new run**). Compare old and new jobs per model in the
   **Triage eval** tab.

## Prompt variants (experiments without editing the shipped files)

To try a prompt change without touching the repository, create a **variant**
(`replyops/prompt_variants.py`; operations in [API.md](API.md#programs-and-prompt-variants)).
A variant is a named copy of a program's files, stored per account in the runtime home, with
an immutable revision for every save.

1. In the WebUI ReplyOps panel, open **Programs & prompts**, create a variant (a copy of the
   baseline or of another variant), and edit its files. Saving validates the files exactly as
   above and stores the next revision. Alternatively, use
   `replyops api variants.create|variants.update ... --prompt-file PATH=FILE`.
2. Choose the variant under **Prompt variant** in **Start a new run** (or pass
   `replyops draft --variant <name>`). The form states which files will run.
3. Compare in **Triage eval → Accuracy by model and prompt variant**: each model and variant
   pair has its own jobs, so rows compare like for like.
4. When a variant wins, copy its text into the shipped skill file, bump `version`, and commit;
   variants themselves never change the repository.
