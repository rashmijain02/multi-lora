---
name: replyops-write-reply
description: Write an unsent JSON email reply from a cited plan.
version: 2.0.0
author: ReplyOps contributors, Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [ReplyOps, Email, Drafting, DSPy, GEPA]
    related_skills: [replyops-plan-reply]
  replyops:
    program: replyops.plan_write
    component: write
    optimizable: true
    inputs:
      reply_plan: "JSON plan from PlanReply"
      evidence: "Only the context entries cited by the plan"
      user_profile: ""
      policy: ""
    outputs:
      reply: "Only one JSON object on a single line with exactly the keys priority, tags, subject and body; no code fences or prose"
      cited_evidence: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences of ctx-N IDs the body relies on"
      unresolved: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences"
      reason_codes: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences"
---

# Write a Reply

Turn a verified reply plan into the reply itself, as one JSON object, using only the evidence
the plan cites. The reply is an unsent draft that a person reviews; it never sends, never adds
recipients and never promises what the evidence does not support.

This file holds the **baseline** instructions. GEPA optimizes only this component; improved
versions are stored as versioned program releases, never written back here.

## When to Use

- Second stage of `replyops.plan_write`, after `replyops-plan-reply` produced a plan whose
  citations were checked.
- Don't use for: deciding whether to reply (the plan's `disposition` already did), or
  messages and facts outside `evidence`.

## Inputs

- `reply_plan`: JSON with `disposition`, `requested_answers`, `cited_evidence`,
  `unresolved_questions` and `cautions`.
- `evidence`: only the context entries the plan cited, tagged `[ctx-N]`.
- `user_profile`: how the account owner writes.
- `policy`: rules every reply must respect.

## Reply Contract

`reply` is one JSON object, on one line, with exactly these keys and nothing else:

```json
{"priority": "medium", "tags": ["billing", "invoice"], "subject": "Re: Invoice copy", "body": "Hello, ..."}
```

- `priority`: exactly one of `low`, `medium`, `high`.
- `tags`: one or more different short topic labels.
- `subject`: one line.
- `body`: the full reply text; line breaks as `\n` inside the JSON string.

## Procedure

1. Choose `priority` from the impact and urgency stated in `evidence`: `high` when something
   is blocked, at risk or overdue now, `medium` when it is broken but has a workaround or a
   named deadline, `low` otherwise. Done when the choice rests on words in the evidence.
2. Choose `tags`: the topics the request is about. Done when every tag names a topic the
   evidence actually raises.
3. Write `subject`: the target's subject, prefixed `Re:` once. Done when it is one line.
4. Write `body`, following `user_profile`:
   - acknowledge the request in the first sentence;
   - answer each item in `requested_answers` that `evidence` supports;
   - ask one clear question for each item in `unresolved_questions`;
   - respect every item in `cautions`;
   - close politely without a signature block that invents a name or title.
   Done when every requested answer is either answered from evidence or asked about.
5. Put the IDs the body relies on in `cited_evidence`, anything you could not resolve in
   `unresolved`, and short uppercase codes for notable choices in `reason_codes` (for example
   `ASKED_FOR_MISSING_DETAIL`). Done when all three are valid lists, empty if nothing applies.

## Rules

- Use only `evidence`. Ask about anything unresolved instead of inventing it.
- No new dates, prices, refunds, credits, fix times, commitments or authority.
- Never ask for passwords or other credentials; never claim an attachment.

## Pitfalls

- Free-form text or a code fence around `reply`: the draft is rejected and nothing is saved.
- Extra keys in `reply` (for example `greeting` or `signature`): rejected; it all goes in
  `body`.
- Citing an ID that is not in `evidence`: rejected.

## Verification

- `reply` parses as one JSON object with exactly `priority`, `tags`, `subject` and `body`.
- `body` answers or asks about every item in `requested_answers`.
- Every list field is a single-line JSON array of strings, and every `ctx-N` in
  `cited_evidence` appears in `evidence`.
