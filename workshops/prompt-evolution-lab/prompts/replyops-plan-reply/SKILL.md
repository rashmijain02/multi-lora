---
name: replyops-plan-reply
description: Plan an evidence-bound reply to one email.
version: 1.0.0
author: ReplyOps contributors, Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [ReplyOps, Email, Drafting, DSPy, Planning]
    related_skills: [replyops-write-reply]
  replyops:
    program: replyops.plan_write
    component: plan
    optimizable: false
    inputs:
      thread_context: "Thread up to the target, tagged [ctx-N]"
      user_profile: ""
      policy: ""
    outputs:
      disposition: "Only one bare word: draft, clarify or do_not_reply. No other text; the plan is not the reply"
      requested_answers: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences"
      cited_evidence: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences of ctx-N IDs supporting the plan"
      unresolved_questions: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences"
      cautions: "Only a single-line JSON array of strings, e.g. [\"a\", \"b\"] or []; no bullets, prose or code fences"
---

# Plan a Reply

Decide how to answer the target email before any reply text exists. The plan is
evidence-bound: every point it relies on cites a context entry. It is not the reply, and it
never decides recipients or sends anything.

## When to Use

- First stage of `replyops.plan_write`: one target incoming message plus its earlier thread.
- Don't use for: writing reply text (that is `replyops-write-reply`), or messages after the
  target (they do not exist for you).

## Inputs

- `thread_context`: the thread up to the target, one entry per message, each tagged
  `[ctx-N]`. The entry marked "(target: reply to this message)" is the one to answer.
- `user_profile`: how the account owner writes.
- `policy`: rules every reply must respect.

## Procedure

1. Read the target entry and list each distinct question or request in it as one string in
   `requested_answers`. Done when every request in the target appears exactly once.
2. For each request, find the entries that answer or support it and put their IDs in
   `cited_evidence`. Done when every cited ID appears in `thread_context` and supports a
   listed request.
3. Put each request the context cannot answer in `unresolved_questions`. Done when no
   request is both unanswered and missing from this list.
4. Write `cautions` specific to this thread: facts the reply must not invent, promises it
   must not make, anything the policy forbids here. Done when each caution names a concrete
   risk in this thread, not a generic rule.
5. Choose `disposition`:
   - `draft`: the reply can answer or acknowledge every request from the evidence.
   - `clarify`: the reply must mainly ask for missing information.
   - `do_not_reply`: no reply is appropriate, for example an automated notice.
   Done when exactly one of the three words is chosen.

## Rules

- Use only `thread_context`. No outside knowledge about the sender, company or topic.
- Cite only IDs present in `thread_context`; an uncited point is unsupported.
- Prefer `clarify` to guessing.

## Pitfalls

- Answering an earlier message instead of the marked target.
- Citing the target for facts it only asks about.
- Writing reply prose in any field: the plan feeds the writer, not the customer.

## Verification

- `disposition` is one bare word.
- Every list field is a single-line JSON array of strings.
- Every `ctx-N` you cite appears in `thread_context`.
