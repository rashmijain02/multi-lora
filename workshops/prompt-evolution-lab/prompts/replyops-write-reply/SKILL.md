---
name: replyops-write-reply
description: Write an unsent email reply from a cited plan.
version: 1.0.0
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
      subject: ""
      body: ""
      cited_evidence: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences of ctx-N IDs the body relies on"
      unresolved: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences"
      reason_codes: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences"
---

# Write a Reply

Turn a verified reply plan into the email reply itself, using only the evidence the plan
cites. The reply is an unsent draft that a person reviews; it never sends, never adds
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

## Procedure

1. Write `subject`: the target's subject, prefixed `Re:` once. Done when it is one line.
2. Write `body`, following `user_profile`:
   - acknowledge the request in the first sentence;
   - answer each item in `requested_answers` that `evidence` supports;
   - ask one clear question for each item in `unresolved_questions`;
   - respect every item in `cautions`;
   - close politely without a signature block that invents a name or title.
   Done when every requested answer is either answered from evidence or asked about.
3. Put the IDs the body actually relies on in `cited_evidence`. Done when each is in
   `evidence`.
4. Put anything you could not resolve in `unresolved`, and short uppercase codes for notable
   choices in `reason_codes` (for example `ASKED_FOR_MISSING_DETAIL`). Done when both are
   valid lists, empty if nothing applies.

## Rules

- Use only `evidence`. Ask about anything unresolved instead of inventing it.
- No new dates, prices, refunds, credits, fix times, commitments or authority.
- Never ask for passwords or other credentials; never claim an attachment.

## Pitfalls

- Restating the plan instead of writing to the customer.
- Answering from general knowledge when the evidence is silent.
- Citing an ID that is not in `evidence`: the draft is rejected and nothing is saved.

## Verification

- `body` answers or asks about every item in `requested_answers`.
- Every list field is a single-line JSON array of strings.
- Every `ctx-N` in `cited_evidence` appears in `evidence`.
