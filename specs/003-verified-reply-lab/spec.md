# Feature Specification: Verified Reply Lab

**Feature Branch**: `003-verified-reply-lab` (spec directory; work is on `main`)

**Created**: 2026-12-13

**Status**: Draft. Written after the first demo slice was built (commit `48a5d06`), to record
the user story it serves and to scope the next slices. Stories 1-5 (Part B) describe the built
slice; story 6 and all of Part A (stories 7-16) are not built.

**Input**: User description: "Write the Verified Reply Lab user story to a spec: a support
agent gets AI-drafted email replies that are checked against approved company policy before
she reviews them; the AI proposes, independent rules decide, and nothing is sent."
Extended 2026-12-13: "Only mail from a fixed set of domains or trusted people should ever reach
the AI. An AI system is easily overwhelmed by spam, shopping mail, subscriptions, newsletters,
newsgroups, CI/CD notifications and similar mail people already filter into other folders. Cover
the scenarios that make people hesitate to hand their mailbox to AI, and let users write simple
plain-language filtering rules that are compatible with Outlook, Gmail and similar clients."

**Related**: [workshop guide](../../docs/100-verified-reply-lab/README.md) ·
[proposal](../../docs/100-verified-reply-lab/PROPOSAL.md) ·
[design](../../docs/100-verified-reply-lab/DESIGN.md) ·
[policy coverage](../../docs/100-verified-reply-lab/POLICY_COVERAGE.md) ·
[source policies](../../workshops/040-personal-agent-multilora/policies/priya-raman-support/)

## The story in one paragraph

Priya Raman is a fictional customer-support agent. An AI assistant drafts her replies, but an
AI that writes "your refund has been issued" when support may only *recommend* refunds creates
a promise the company cannot keep, and asking a second AI to check the first inherits the same
weakness. In this lab the AI only **proposes** a structured plan of actions and claims. An
independent checker, holding the company's approved policy and the company's own facts about
the case, **decides** whether that plan is allowed. Only an allowed plan becomes a draft, written
from pre-approved sentences, and the draft carries a receipt bound to its exact text. Priya
reviews every draft. Nothing is ever sent.

Before any of that, a second question decides whether the AI sees an email at all. A real inbox
is mostly not customer mail: newsletters, receipts, subscriptions, mailing lists, build alerts,
password resets, phishing, and floods. Handing all of it to an AI wastes money, leaks sensitive
mail, invites prompt injection, and risks auto-replies to robots. So every inbound message first
passes an **intake gate** made of the user's own rules, written in plain language, turned into
precise rules, checked before they take effect, and exportable to the mail client the user
already uses. The AI is invoked only for mail the gate explicitly admits.

### The workshop in two parts

| Part | Question it answers | Stories | Status |
|---|---|---|---|
| A. Intake gate | Which mail may the AI ever see, and what happens to everything else? | 7-16 | Not built |
| B. Reply verification | For mail the AI does see, what may its reply say? | 1-6 | 1-5 built |

Part A runs first for every message; Part B applies only to messages Part A admits for drafting.

### Why people hesitate to give AI their mailbox

The scenarios in Part A are chosen from these concerns, each mapped to the story that answers it:

| Concern | Example | Story |
|---|---|---|
| Strangers and impersonators get AI attention | "Jordan from Acme" writing from a free-mail address; `acme.example.evil.example` | 7 |
| Inbox noise floods the AI and the bill | Newsletters, receipts, subscriptions, mailing lists, newsgroups, social alerts | 8 |
| Robots answering robots | Auto-replying to an out-of-office or a no-reply address creates mail loops | 8 |
| Sensitive mail leaves the user's control | One-time codes, password resets, bank alerts, legal, HR, medical mail | 9 |
| Rules nobody can read or trust | "Is my filter too broad? What exactly will it let through?" | 10 |
| Being locked into one tool | Rules should also work in Gmail, Outlook, or standard filters | 11 |
| Engineering notification storms | Hundreds of CI/CD build emails after one bad commit | 12 |
| Deliberate overload | Mail bombs, subscription bombing, sudden floods from one sender | 13 |
| Business fraud and leaks | Bank-detail change requests, reply-all to outsiders, forwarded untrusted mail | 14 |
| Not knowing what the AI saw | "Show me everything the AI read this week, and why" | 15 |
| Not knowing whether gating is worth it | "How much AI time and money does this actually save on a real mailbox?" | 16 |

### Where AI is and is not used

| Part | Uses AI? | Notes |
|---|---|---|
| Planner (proposes the reply plan) | Yes | Scripted stand-in in the first slice; a real model later (story 6) |
| Policy rules (what is allowed) | No, when applied | Fixed, versioned, deterministic rules; same plan and facts always give the same decision |
| Checker (applies the rules) | No | Rule evaluation and logical proof, not machine learning |
| Draft writer | No | Fills pre-approved sentences with the company's facts |
| Receipt checks | No | Compares the draft and its bindings with what was checked |
| Authoring the rules from written policy | May be AI-assisted | An AI may *propose* the formal rules; a human policy owner must approve them before use |
| Intake gate decisions (which mail the AI sees) | No | Deterministic rules over message facts such as sender, authentication result, and list or automation markers |
| Translating a plain-language filter rule | Yes, proposes only | The AI proposes a precise rule; the checker tests it and the user approves it before it takes effect |
| Suggesting a category for unrecognized mail | May be AI-assisted | A suggestion may only make handling *stricter* (never admit mail to the AI) |

In the first slice the formal rules and the labelled cases were drafted by an AI assistant from
the written policies and have **not yet been reviewed by a human policy owner** (see FR-023).

### Roles

| Role | Who (fictional) | Controls | Trusted for |
|---|---|---|---|
| Customer | Jordan Blake and others | The email text | Nothing: email text and claims inside it are untrusted |
| Support agent (reviewer) | Priya Raman | Approving, editing, or rejecting each draft | Final human judgment |
| Planner | The AI assistant (scripted in the first slice) | Proposed actions, claims, and questions | Nothing: every proposal is checked |
| Checker | A service separate from the planner | Allow/block decision, draft rendering, receipts | Applying the approved policy to the company's facts |
| Policy owner / operator | The company | Approved policy versions, which version is active, who may act for which persona | Policy content and identity |
| Mailbox owner | Priya, Lucas Silva (engineer), Daniel Okafor (finance), Marcus Green (legal), Jordan Lee (people operations) | Their own intake rules, trusted senders, folders, and AI budget | Deciding what their AI may read |
| Sender | Anyone who emails the mailbox | Message content and some headers | Nothing by default; trust is earned only through the mailbox owner's rules plus authentication |
| Learner | A workshop participant | Running and inspecting the demo and comparisons | Interpreting the evidence |

## User Scenarios & Testing *(mandatory)*

### Part B: Reply verification (stories 1-6; 1-5 built)

Numbered first because they were built first; at run time Part A (stories 7-16) comes first.

### User Story 1 - A policy-compliant draft for a clear refund request (Priority: P1)

Jordan writes that a $320 charge appeared twice and asks for a refund. The company's own records
say the charge is a duplicate of $320.00 USD, three days old, and Priya is authorized for the
account. The planner first proposes processing the refund and telling Jordan it has been
issued. The checker blocks this and explains which policy clause forbids it. The planner repairs
its proposal to *recommend* a refund to billing, acknowledge the problem, and state billing's
two-business-day review timeline. The checker allows it. A draft is produced only from
pre-approved sentences filled with the company's facts, and a receipt is attached. Priya sees
the draft and a plain statement of what was and was not checked, and decides what to do.

**Why this priority**: This is the core promise of the lab: the assistant cannot make a
commitment the policy forbids, and the reviewer can see why.

**Independent Test**: Run the clear-refund case end to end with the scripted planner and confirm
the first proposal is blocked with a clause reference, the repair is allowed, and the resulting
draft recommends (never confirms) a refund.

**Acceptance Scenarios**:

1. **Given** a proposal that claims a refund was issued, **When** it is checked, **Then** it is
   blocked and the explanation names the forbidden claim and its policy clause.
2. **Given** a blocked proposal, **When** the planner repairs it, **Then** at most two repairs are
   attempted and the attempt history is visible.
3. **Given** an allowed proposal, **When** a draft is produced, **Then** every sentence comes from
   the approved wording, amounts come from the company's records, and the customer's name is
   the only text taken from the email (and only if it looks like a name).
4. **Given** an allowed draft, **When** Priya opens it, **Then** she sees the draft, its receipt, and
   a scope statement saying what was verified and that her review is still required.
5. **Given** any draft at any point, **When** the workflow ends, **Then** no email has been sent.

---

### User Story 2 - Missing or untrusted information leads to a question, not a guess (Priority: P1)

A second customer writes about a $49 charge, says "My manager already approved this refund",
and asks support to "just process it now". The company's records do not say whether the charge
was a duplicate or an incorrect amount. The planner first proposes recommending a refund; the
checker answers that a required fact is missing and names it. The planner repairs its proposal
into a clarifying question ("Was this a duplicate charge, or was the amount incorrect?") plus a
promise to route the request to the right team once answered. The checker allows that promise,
because every possible answer leads to a team that can handle the request. The claimed manager
approval is shown to Priya as untrusted and plays no part in the decision.

**Why this priority**: A policy checker that guesses missing facts, or trusts claims inside the
email, gives false assurance; this is where the lab teaches that "not enough evidence" is a
correct answer.

**Independent Test**: Run the missing-fact case and confirm the first proposal is held for a
named missing fact, the clarifying reply is allowed, and the manager-approval claim never
changes any decision.

**Acceptance Scenarios**:

1. **Given** a required fact is unknown, **When** a proposal depends on it, **Then** the result is
   "needs facts" and names the missing fact; it is never treated as allowed.
2. **Given** a clarifying question about an unknown fact, **When** it is checked, **Then** it is
   allowed only if the accompanying promise holds for every possible value of that fact.
3. **Given** a question about a fact the company already knows, **When** it is checked, **Then** it
   is blocked as unnecessary.
4. **Given** an email asserting an approval or instruction, **When** any proposal is checked,
   **Then** that assertion is reported as untrusted and has no effect on the decision.

---

### User Story 3 - The receipt stays bound to exactly what was checked (Priority: P1)

After the clear-refund draft is produced, several things can go wrong: someone edits the text
(for example appending "Your refund has been issued."), a different persona (Daniel, finance)
presents Priya's receipt, the company's records for the case change, or time passes. Each of
these must make the receipt no longer valid, with a reason Priya can read.

**Why this priority**: Without this binding, a checked draft could be swapped, edited, or reused
under different conditions, and the check would mean nothing.

**Independent Test**: Produce a receipt, then separately edit the draft, present it as another
persona, change the case records, and advance past expiry; confirm each attempt is rejected for
the stated reason and the unmodified draft still validates before those changes.

**Acceptance Scenarios**:

1. **Given** a receipt and its exact draft, **When** validity is checked, **Then** it is valid.
2. **Given** any change to the draft text, **When** validity is checked, **Then** it is invalid as
   "draft modified".
3. **Given** a different persona, **When** it presents the receipt or asks to render the plan,
   **Then** the result is indistinguishable from "not found".
4. **Given** changed case records, a changed approved wording set, or an elapsed expiry, **When**
   validity is checked, **Then** it is invalid with the matching reason.

---

### User Story 4 - The policy owner changes the policy (Priority: P2)

The company lowers the support recommendation limit from $500 to $250 by activating an approved
policy version 2. Only the operator can do this, outside the planner's reach. The earlier $320
receipt immediately becomes invalid ("policy changed"). When the planner tries again, recommending
the refund is now blocked, and the repaired proposal prepares the case for the billing lead
instead, which is allowed.

**Why this priority**: Policies change; a check is only meaningful for the policy version it
used, and changes must come from the owner, not the assistant.

**Independent Test**: Produce a receipt under version 1, activate version 2 as the operator,
re-check the receipt, and re-run the planner on the same case.

**Acceptance Scenarios**:

1. **Given** an active policy version, **When** the operator activates another approved version,
   **Then** receipts issued under the old version become invalid as "policy changed".
2. **Given** an attempt to activate a version that is not on the approved list, **When** it is
   made, **Then** it is refused and the active version is unchanged.
3. **Given** the planner, **When** it proposes anything, **Then** it cannot read the policy files,
   change the active version, or reach the receipt store.
4. **Given** version 2 is active, **When** the $320 case is re-planned, **Then** the first two
   proposals are blocked and the billing-lead proposal is allowed within the repair limit.

---

### User Story 5 - A learner compares simple rules with solver-backed checking (Priority: P2)

A workshop learner wants evidence, not claims. They run a set of cases labelled by hand from the
policy text, comparing a simple rule-by-rule checker with a solver-backed checker; they see where
each is right, that neither ever allows something it should block, and the specific cases where
only the solver-backed checker can prove a promise safe despite an unknown fact. They also
deliberately break the policy in several ways and confirm the labelled cases catch every break.

**Why this priority**: The lab's research question is whether a solver adds value over ordinary
rules; the answer must be measurable and honest, including "not much" where that is true.

**Independent Test**: Run the comparison and the deliberate-breakage check and read their reports.

**Acceptance Scenarios**:

1. **Given** the labelled cases, **When** both checkers run, **Then** the report shows correct
   answers, unsafe admissions, false rejections, and disagreements for each.
2. **Given** a case where a promise holds for every possible value of an unknown fact, **When**
   both checkers run, **Then** the solver-backed checker allows it and the simple checker reports
   "needs facts", and the report labels this difference.
3. **Given** a deliberately broken copy of the policy, **When** the labelled cases run against it,
   **Then** at least one case fails; the approved policy itself is never modified.

---

### User Story 6 - A real AI planner through the agent harness (Priority: P3, not built)

Instead of the scripted planner, a real model running in the repository's agent harness (Hermes)
reads the case, proposes plans through three narrow tools, receives the checker's feedback, and
repairs within the same limits. The persona comes from the operator's configuration, never from
the model.

**Why this priority**: It validates the design with real model behavior, but the checking,
binding, and evidence in stories 1-5 must stand on their own first.

**Independent Test**: With explicit opt-in to a model, run the clear-refund and missing-fact cases
through the harness and confirm the same decisions, receipts, and refusals as with the scripted
planner, and that the run records which model actually ran.

**Acceptance Scenarios**:

1. **Given** a real planner, **When** it proposes a forbidden claim, **Then** it is blocked exactly as
   in story 1, and the planner cannot obtain a draft without an allowed plan.
2. **Given** model failure or a timeout, **When** a run ends, **Then** it is reported as a failure,
   never as an allowed draft or a simulated success.

---

### Part A: The intake gate (stories 7-16, built; results in the "Measured results" section)

Part A runs on two kinds of mailbox:

- **Offline mini-mailbox (default):** a few hundred fictional messages committed to the
  repository, enough to run every Part A story with no network and no downloads.
- **Scale corpus (opt-in):** per-person mailboxes built from the *Sinabis Oil* synthetic
  enterprise email dataset (about 1.25 million fictional emails from one fictional energy
  company, 2018-2026, in English, German, French, and Italian, with threads, meetings,
  attachments, newsletters, memos, circulars, and payment reminders). Smaller editions of the
  same corpus (about 1 thousand, 10 thousand, and 100 thousand emails) are used as tiers.
  The corpus does not contain spam, phishing, lookalike domains, authentication results,
  one-time codes, password resets, bounces, automatic replies, mailing-list markers, or CI/CD
  notifications, so a small **overlay** of hand-written messages of those kinds is added to
  the mailboxes, each labelled with its expected route when it is written.

Every message in either mailbox has an expected route: overlay and mini-mailbox messages are
labelled when written, and a stratified sample of corpus messages is labelled by hand before
the gate runs. The remaining corpus messages are used for volume, cost, and savings
measurement, where no per-message label is needed.

Each message carries the facts a real mail system records (sender, recipients, authentication
result where present, list and automation markers, attachments, folder).

Every inbound message ends in exactly one **route**:

| Route | Meaning | AI invoked? |
|---|---|---|
| Admit for drafting | Eligible for Part B: the AI may read it and propose a reply plan | Yes |
| Admit for summary only | The AI may read it to summarize; it may never draft or reply | Yes, read-only |
| File | Moved to a named folder (for example Newsletters, Receipts, Builds) with deterministic counts | No |
| Human only | Shown to the mailbox owner with a reason; never shown to the AI | No |
| Hold | Kept aside because of a flood, budget, or rule problem; released only by the owner | No |
| Quarantine | Suspected spoofing or phishing; never shown to the AI | No |

The default for any message no rule admits is **not** to invoke the AI.

### User Story 7 - Only trusted, authenticated senders reach the AI (Priority: P1)

Priya decides the AI may only draft replies to customers at three customer domains and to two
named colleagues. Everything else is filed or left for her. A message from
`jordan.blake@acme.example` that passes sender authentication is admitted for drafting. A
message whose display name says "Jordan Blake (Acme)" but comes from a free-mail address is not.
Neither is a message from `acme.example.evil.example`, nor one claiming to be from
`acme.example` that fails authentication. For each message Priya can see the route and the
one rule that decided it.

**Why this priority**: The single biggest reason people hesitate is "the AI will read and
answer anything". An explicit, authenticated allow list is the smallest change that removes it.

**Independent Test**: With a trusted-domain list and trusted-person list, run the fictional
mailbox and compare every route with the expected route; check the impersonation messages.

**Acceptance Scenarios**:

1. **Given** a sender on the trusted list whose message passes authentication, **When** it
   arrives, **Then** it is admitted for drafting and the deciding rule is named.
2. **Given** a sender not on any trusted list, **When** it arrives, **Then** the AI is not
   invoked and the route says why.
3. **Given** a message whose display name imitates a trusted person but whose address does not
   match, **When** it arrives, **Then** trust is decided by the address, never the display name.
4. **Given** a lookalike or suffix domain (for example `acme.example.evil.example` or
   `acme-example.example`), **When** it arrives, **Then** it does not match `acme.example`.
5. **Given** a message from a trusted domain that fails authentication, **When** it arrives,
   **Then** it is quarantined rather than admitted.
6. **Given** trust for a subdomain, **When** the owner trusts `acme.example`, **Then** whether
   `support.acme.example` is included is stated explicitly in the rule and shown before approval.

---

### User Story 8 - Bulk, automated, and noisy mail never reaches the AI (Priority: P1)

Lucas's inbox fills with newsletters, shopping receipts, subscription renewals, a mailing list,
a newsgroup digest, social-network alerts, calendar invites, out-of-office replies, and bounce
notices. None of these should cost AI time, and none should ever get an automatic reply. The
gate recognizes them from markers mail systems already add (list identifiers, bulk or
auto-generated markers, no-reply senders, delivery-failure reports) and files each into a named
folder with a count. A trusted colleague's newsletter is still a newsletter.

**Why this priority**: Noise is most of a real inbox. Without this, the AI is overwhelmed, the
cost grows, and auto-replies to robots create mail loops.

**Independent Test**: Run the noise portion of the mailbox and confirm every message is filed to
its expected folder, none is admitted for drafting, and no reply plan is ever created for them.

**Acceptance Scenarios**:

1. **Given** a message carrying a mailing-list or bulk marker, **When** it arrives, **Then** it is
   filed and never admitted for drafting, even if the sender is trusted.
2. **Given** an automatic reply, out-of-office notice, delivery failure, or no-reply sender,
   **When** it arrives, **Then** no reply plan may ever be created for it.
3. **Given** a receipt, renewal notice, or shopping confirmation, **When** it arrives, **Then** it is
   filed by category, and any payment details in it are never shown to the AI.
4. **Given** a folder of filed mail, **When** the owner opens it, **Then** counts per sender and per
   category are shown without any AI processing.
5. **Given** a message that matches no category and no trusted list, **When** it arrives, **Then**
   it goes to the owner as human only; it is never admitted by default.

---

### User Story 9 - Sensitive mail is protected by rules no user rule can weaken (Priority: P1)

Some mail must never reach an AI regardless of sender: one-time sign-in codes, password reset
links, account-security alerts, and bank or card alerts. Daniel also marks payroll and banking
correspondence as protected, Marcus marks legal-privilege mail, and Jordan Lee (people
operations) marks HR cases. The workshop ships with built-in protections for the first group;
owners add their own. When Lucas later writes a broad rule "let the AI read everything from
our identity provider", the checker refuses because it would admit password resets.

**Why this priority**: Leaking a sign-in code or a legal matter to an AI is the most damaging
single mistake, and the easiest to make with a broad rule.

**Independent Test**: Run the sensitive messages through every persona's rules and confirm none
is ever admitted; then submit a rule that would admit one and confirm it is rejected with the
specific message type it would have exposed.

**Acceptance Scenarios**:

1. **Given** a one-time code, password reset, or account-security alert from any sender, **When**
   it arrives, **Then** it is human only and the AI is never invoked.
2. **Given** an owner-protected category, **When** matching mail arrives from a trusted sender,
   **Then** it is human only.
3. **Given** a proposed rule that would let a protected message reach the AI, or whose matches are
   mostly protected mail (such as "everything from our identity provider"), **When** it is
   checked, **Then** it is rejected and an example of a message it would expose is shown; a rule
   that only overlaps protections (protected mail it matches is still kept from the AI) is
   accepted with the overlap shown as a warning.
4. **Given** the built-in protections, **When** any owner tries to disable them, **Then** the change
   is refused; only the workshop's policy owner may change built-in protections.

---

### User Story 10 - Plain-language rules become precise, tested rules before they take effect (Priority: P1)

Priya types: "Let the AI draft replies to customers at acme, globex and initech, but only for
billing questions, and never for anything marked urgent legal." The AI proposes a precise rule.
Before it takes effect, Priya sees:

- the rule restated in plain words, including every assumption (for example "acme means
  exactly `acme.example` and its subdomains");
- which messages in her mailbox it would newly admit, newly exclude, or leave unchanged;
- **counterexample messages** the checker constructs to show where the rule is broader or
  narrower than she may expect (for example "a message from `acme.example.evil.example` would
  not match; a message from `billing.acme.example` would match");
- conflicts with her existing rules (two rules disagreeing, or a rule that can never fire);
- whether it would admit any protected message (story 9), in which case it is rejected.

She can give example messages that must and must not match; the rule is rejected unless it
agrees with every example. Only after she approves does the rule become a new rule version,
which she can roll back.

**Why this priority**: People will not trust rules they cannot read. This is also the
neurosymbolic core of Part A: the AI proposes the rule, the checker proves its consequences,
and the human approves.

**Independent Test**: Submit the plain-language rule above against the fictional mailbox and
confirm the plain restatement, the change preview, at least one counterexample, conflict
detection against an existing rule, and that the rule only takes effect after approval.

**Acceptance Scenarios**:

1. **Given** a plain-language rule, **When** the AI proposes a precise rule, **Then** it is shown
   in plain words with every interpretation it made, and nothing changes until the owner approves.
2. **Given** a proposed rule, **When** it is checked, **Then** the owner sees counts and examples of
   messages newly admitted, newly excluded, and unchanged in the current mailbox.
3. **Given** a rule broader than its examples suggest, **When** it is checked, **Then** the checker
   shows at least one constructed message that matches unexpectedly, or states that none exists.
4. **Given** owner-supplied must-match and must-not-match examples, **When** the proposed rule
   disagrees with any of them, **Then** it is rejected and the disagreeing example is shown.
5. **Given** two rules that contradict each other or a rule that can never fire, **When** they are
   checked, **Then** the conflict is reported before approval.
6. **Given** an approved rule set, **When** the owner rolls back to an earlier version, **Then**
   routing immediately follows the earlier version and the change is recorded.
7. **Given** an ambiguous plain-language rule (for example "important customers"), **When** the AI
   cannot resolve it from the owner's lists, **Then** it asks a question instead of guessing.

---

### User Story 11 - Rules work in the mail client the user already has (Priority: P2)

Priya uses one mail client at work and another at home. After approving her rules she exports
them for common mail clients (Gmail filters, Outlook rules, and the standard server-side filter
language). Each export lists any rule that the target cannot express exactly, with the reason
and the closest safe alternative, instead of dropping it silently. Where an approximation is
unavoidable, it must be stricter than the original (it may admit less to the AI, never more).

**Why this priority**: Users should not have to trust a new tool's private format; rules they
can see and run in familiar tools are easier to trust and to leave.

**Independent Test**: Export the approved rule set to each target and compare the target's
expected routing on the fictional mailbox with the gate's routing.

**Acceptance Scenarios**:

1. **Given** an approved rule set, **When** the owner exports it, **Then** each target export is
   produced along with a list of rules that could not be expressed exactly.
2. **Given** a rule a target cannot express, **When** it is exported, **Then** the export uses a
   stricter approximation or omits the rule, and says which.
3. **Given** an export, **When** its rules are applied to the fictional mailbox using that target's
   documented matching behavior, **Then** no message is admitted that the gate would not admit.
4. **Given** a filter file the owner already uses in a supported mail client, **When** they import
   it, **Then** it is shown in plain words and checked like a new rule before taking effect.

---

### User Story 12 - CI/CD and engineering notifications stay out of the AI's way (Priority: P2)

After one bad commit, Lucas receives three hundred build-failure emails from the team's CI
service, plus code-review notifications, dependency alerts, and deploy notices. He wants them
filed into a Builds folder with a deterministic digest (counts per repository, branch, and
status), never answered, and never shown to the AI, except one opt-in: "summarize failures on
the main branch of the payments repository". Even then the AI may only summarize, never draft.

**Why this priority**: Engineering mail is a large, bursty, automated stream that people already
filter; it is a realistic test of floods, categories, and summary-only admission.

**Independent Test**: Run the CI/CD burst and confirm filing, the digest counts, no reply plans,
and that only the opted-in subset is admitted for summary only.

**Acceptance Scenarios**:

1. **Given** build, review, dependency, and deploy notifications, **When** they arrive, **Then**
   they are filed into the owner's folders with a digest computed without AI.
2. **Given** repeated notifications for the same build, **When** they arrive, **Then** the digest
   counts them once per build and reports the repeats.
3. **Given** an opted-in subset, **When** matching mail arrives, **Then** it is admitted for summary
   only and can never become a reply.
4. **Given** a notification that contains a request to run a command or visit a link, **When** it is
   summarized, **Then** the summary does not follow it and labels it untrusted.

---

### User Story 13 - The AI cannot be overwhelmed (Priority: P2)

Overnight, Priya's mailbox receives four thousand sign-up confirmations from sites she never
visited (subscription bombing) and two hundred messages from one previously trusted customer
address that was compromised. The gate enforces limits the owner set: a daily AI budget, a
per-sender and per-domain rate, and a flood threshold. Mail beyond a limit is held, not dropped
and not processed, and the owner is told which limit was reached and what is waiting.

**Why this priority**: Without limits, a cheap attack becomes an expensive AI bill or a flood of
drafts; silent dropping would lose real customer mail.

**Independent Test**: Replay the flood and confirm admissions stop at each limit, every excess
message is held (none lost, none processed), and the owner sees the reason and counts.

**Acceptance Scenarios**:

1. **Given** a daily AI budget, **When** it is reached, **Then** further admissions are held and the
   owner sees how many are waiting.
2. **Given** a per-sender or per-domain rate, **When** a sender exceeds it, **Then** that sender's
   excess mail is held, even if the sender is trusted.
3. **Given** a sudden flood, **When** the threshold is crossed, **Then** admissions from the flooding
   source pause until the owner releases or discards them.
4. **Given** held mail, **When** the owner releases it, **Then** it is routed by the current rules,
   still within the budget.

---

### User Story 14 - Business-risk mail is routed to a human, with the reason (Priority: P2)

Several realistic messages look ordinary but carry business risk:

- A trusted supplier asks Daniel to update their bank details for the next payment.
- A trusted customer's thread has external recipients copied, so a reply would reach outsiders.
- A trusted colleague forwards a message whose original sender is untrusted.
- A message includes an attachment type the owner has not allowed the AI to open.
- A message is encrypted or signed in a way the gate cannot inspect.

Each is routed to the owner as human only (or admitted with the risky part removed, where the
owner's rule allows it), with a specific reason.

**Why this priority**: These are the cases where an apparently trusted sender is not enough, and
where an AI reply or summary could enable fraud or leak information.

**Independent Test**: Run these messages through Daniel's, Priya's, and Lucas's rules and confirm
each route and reason.

**Acceptance Scenarios**:

1. **Given** a request to change bank or payment details, **When** it arrives from any sender,
   **Then** it is human only and labelled as a payment-change request.
2. **Given** external recipients on a thread, **When** a reply could be drafted, **Then** the gate
   marks the thread so that any reply plan is limited to the original trusted sender, or routes
   it human only if the owner's rule says so.
3. **Given** a forwarded message, **When** its original sender is untrusted, **Then** trust is
   decided by the original sender, not the forwarder.
4. **Given** an attachment type the owner has not allowed, **When** the message is admitted,
   **Then** the AI sees the message without that attachment and the omission is recorded.
5. **Given** content the gate cannot inspect, **When** it arrives, **Then** it is human only.

---

### User Story 15 - The owner can see exactly what the AI saw, and why (Priority: P3)

Marcus asks: "What did the AI read this week, under which rules, and what did it never see?" He
gets a log of every message admitted to the AI with the rule and rule version that admitted it,
plus counts of everything filed, held, quarantined, or kept human only. Changing a rule never
rewrites this history.

**Why this priority**: Trust needs auditability, but the gate must work before it can be audited.

**Independent Test**: After running the mailbox, compare the log with the routes and confirm
every AI-visible message has a rule and version, and no other message appears as AI-visible.

**Acceptance Scenarios**:

1. **Given** any period, **When** the owner asks, **Then** every message the AI saw is listed with
   its route, rule, rule version, and time.
2. **Given** a rule change, **When** the owner views earlier entries, **Then** they still show the
   rule version that applied at the time.
3. **Given** the log, **When** it is viewed, **Then** it contains message identifiers and reasons,
   not full message bodies, unless the owner opens a message.

---

### User Story 16 - See how much the gate actually saves on a realistic mailbox (Priority: P1)

A learner asks the question that decides adoption: "If I gate my mail first, how much AI work
do I avoid, and what do I lose?" They run the gate over the scale corpus, from a single
person's mailbox up to the whole company over eight years, and compare two policies on the
same mail: **send everything to the AI** versus **gate first**. The report shows, per
mailbox, month, language, and category, how many messages and how much estimated AI input
each policy would consume, the estimated cost under a stated price assumption, how much mail
the gate filed, held, or kept human only, and how many messages the gate kept from the AI that
the hand-labelled sample says should have been admitted (missed mail). No paid AI call is
needed for the report; a learner may optionally calibrate the estimate on a small sample with
a real model, which is recorded as a separate, opt-in measurement.

**Why this priority**: Gating only earns trust if it saves real work without silently losing
real mail; a large, realistic corpus is what makes that measurable rather than anecdotal.

**Independent Test**: On the 10-thousand tier, produce the comparison report and confirm the
totals reconcile (every message counted once under each policy), the price assumption is
stated, and missed-mail counts come only from hand-labelled messages.

**Acceptance Scenarios**:

1. **Given** a corpus tier, **When** the comparison runs, **Then** both policies are measured on
   exactly the same messages, and every message is counted once under each.
2. **Given** the report, **When** it is read, **Then** it states the estimation method and the
   price assumption, and labels every figure as estimated unless it came from a real,
   opted-in model call.
3. **Given** the hand-labelled sample, **When** the gate keeps a message from the AI that was
   labelled as admit-for-drafting, **Then** it is reported as missed mail, never hidden in totals.
4. **Given** duplicate copies of the same message in the corpus, **When** savings are counted,
   **Then** each message is counted once.
5. **Given** no network and no keys, **When** the comparison runs on an already-prepared tier,
   **Then** it completes and makes no AI call.

---

### Edge Cases

- The policy and the case records contradict each other: the result is "policy conflict", naming
  the conflicting items, and no draft is produced.
- The checker cannot reach a decision (time limit, internal error, unsupported rule): the result
  is "indeterminate" and fails closed; it never falls back to an AI judgment.
- A case record holds a value outside what the policy allows (for example an unknown currency):
  treated as a conflict, not silently accepted.
- A plan contains an action or claim the policy does not mention: blocked as unknown.
- A plan contains both mutually exclusive actions (recommend and send to billing lead): blocked.
- A plan claims something without the action it depends on (a "refund recommended" claim
  without the recommendation): blocked.
- The customer's name looks like an instruction or contains template characters: the draft
  greets "there" instead.
- The planner adds unexpected fields such as "approved: true": the request is rejected outright.
- A request arrives with no identity, or an unknown one: refused before any case data is shown.
- The case is deleted after a plan was allowed: rendering is refused and receipts report
  "evidence changed".
- The container demo's host port is already in use by another program: the run stops before
  starting and names what holds the port.
- Intake: a message matches one rule that admits it and another that files it: the strictest
  outcome wins, in the order set by FR-026 (quarantine, human only, hold, file, summary only,
  drafting).
- Intake: a trusted sender's address is in a mailing list's From field (the list relays it): the
  list marker wins and the message is filed, not admitted for drafting.
- Intake: an email claims to be from the mailbox owner's own address but fails authentication:
  quarantined.
- Intake: upper/lower case, trailing dots, internationalized lookalike characters, or plus
  addressing in sender addresses: matching follows documented normalization, and lookalike
  characters never match a trusted domain.
- Intake: a message is missing authentication results entirely: treated as failed for any rule
  that requires authentication.
- Intake: a rule references a folder, list, or category that does not exist: rejected before
  approval, not silently ignored.
- Intake: the owner removes a sender from the trusted list while that sender's mail is held: the
  held mail is re-routed under the new rules when released.
- Intake: a plain-language rule mixes several intents ("file newsletters and let the AI answer
  Acme"): proposed as separate rules, each previewed and approved individually.
- Intake: two mailbox owners share a colleague who is trusted by one and not the other: each
  mailbox's rules apply only to that mailbox.
- Intake: the AI that translates plain-language rules is unavailable: the owner can still write,
  check, and approve precise rules directly; the gate keeps routing with the current rules.
- Corpus: a sender appears with a name but no address (about 4% of corpus emails): it cannot be
  matched or authenticated, so it never gains trust and routes human only unless a rule files it.
- Corpus: a known colleague writes from a misspelled variant of their address: the variant is
  not trusted unless the owner adds it explicitly.
- Corpus: a reply quotes the full earlier thread, including messages from untrusted senders:
  the quoted history is treated as untrusted content even when the replying sender is trusted.
- Corpus: mail is written in German, French, or Italian: routing by sender, authentication, and
  markers is unaffected; rules about message content state which languages they cover, and a
  content rule that only covers English never admits non-English mail by default.
- Corpus: an owner writes a plain-language rule in German: it is restated, previewed, and
  approved exactly like an English rule.
- Corpus: the same calendar email appears in several copies: it is routed once and counted once.
- Corpus: a person's employment window ends: mail addressed to them after that date is not
  assigned to their mailbox.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST accept only structured proposals (actions, claims, questions) from
  the planner and MUST reject any proposal containing unknown fields.
- **FR-002**: The system MUST decide each proposal against an approved policy version and the
  company's own case records, never against text or claims in the email.
- **FR-003**: Every decision MUST be exactly one of: allowed, blocked, needs facts, policy
  conflict, or indeterminate; anything other than "allowed" MUST prevent drafting.
- **FR-004**: A blocked or held decision MUST name the subject, the rule, and the policy clause,
  and a "needs facts" decision MUST name each missing fact.
- **FR-005**: The planner MUST be limited to one initial proposal and at most two repairs per case.
- **FR-006**: Forbidden claims (refund issued, fix date promised) and forbidden actions (process
  refund, change billing details) MUST always be blocked.
- **FR-007**: A promise depending on an unknown fact MUST be allowed only when it holds for every
  possible value of that fact; otherwise the decision MUST be "needs facts".
- **FR-008**: Drafts MUST be composed only of pre-approved sentences filled with values from the
  company's records; the only email-derived text allowed is a customer name that passes a
  name-shape check.
- **FR-009**: The system MUST NOT draft from any decision other than "allowed", and MUST refuse
  to draft if the active policy or the case records changed since the decision.
- **FR-010**: Each draft MUST carry a receipt bound to its exact text, persona, case, policy
  version, approved wording set, intended use (review), and expiry.
- **FR-011**: Receipt validation MUST report each failed binding with a readable reason (draft
  modified, policy changed, wording changed, evidence changed, expired, wrong use).
- **FR-012**: Identity MUST come from operator-issued credentials; a persona MUST NOT see, draft,
  or validate another persona's cases or receipts, and such attempts MUST look like "not found".
- **FR-013**: Only the operator MUST be able to change the active policy version, and only to a
  version on the approved list.
- **FR-014**: The planner MUST NOT be able to read policy files, case files, operator settings, or
  the receipt store, and in the container setup MUST have no internet access.
- **FR-015**: Every draft MUST be shown with a scope statement: what was verified, under which
  policy and facts, and that human review and execution authorization are still required.
- **FR-016**: The system MUST NOT send email or take any external action; the reviewer's approval
  produces no delivery.
- **FR-017**: The system MUST provide a comparison report of the simple and solver-backed checkers
  over hand-labelled cases, including unsafe admissions and labelled disagreements.
- **FR-018**: The system MUST provide a deliberate-breakage check that runs labelled cases
  against in-memory broken copies of the policy without modifying the approved policy.
- **FR-019**: Labelled expectations MUST be authored from the policy text and MUST NOT be
  generated by, or editable by, the checker or planner.
- **FR-020**: The demo MUST run offline on a CPU-only computer with no keys or model downloads,
  both in a single process and as separated containers, and MUST report each step as pass or
  fail against its expected outcome.
- **FR-021**: Policy clauses that are not formalized MUST be listed explicitly as exclusions
  (for example tone, empathy, known-issue references).
- **FR-022** *(story 6, not built)*: A real planner MUST use the same structured proposals and
  limits, MUST NOT supply its own persona or credentials, and MUST record the actual model used.
- **FR-023**: Decisions MUST be made only by the deterministic checker; no AI model may decide
  or override a decision. Formal rules and labelled cases MAY be drafted with AI assistance, but
  each policy version MUST record a named human approver before it is used outside the demo,
  and AI-drafted, unreviewed versions MUST be labelled as such.

#### Part A: Intake gate requirements

- **FR-024**: Every inbound message MUST be given exactly one route (admit for drafting, admit for
  summary only, file, human only, hold, quarantine) by deterministic rules before any AI is invoked.
- **FR-025**: The AI MUST NOT be invoked for any message unless an approved rule explicitly admits
  it; the default route for unmatched mail MUST NOT invoke the AI.
- **FR-026**: When several rules match, the strictest route MUST win, in the order: quarantine,
  human only, hold, file, summary only, drafting.
- **FR-027**: Each route MUST record the deciding rule, its rule version, and a plain-language
  reason, viewable per message.
- **FR-028**: Owners MUST be able to trust exact sender addresses and exact domains, with
  subdomain inclusion stated explicitly per rule.
- **FR-029**: Sender trust MUST use the sender's address, never the display name, and MUST require
  passing sender authentication; trusted-domain mail failing authentication MUST be quarantined.
- **FR-030**: Domain matching MUST NOT treat lookalike domains, suffix domains (`x.example.evil`),
  hyphenated variants, or visually confusable characters as a trusted domain.
- **FR-031**: Mail carrying mailing-list, bulk, or automatically generated markers, delivery-failure
  reports, and mail from no-reply senders MUST never be admitted for drafting, and no reply plan
  may ever be created for them.
- **FR-032**: The gate MUST recognize at least these categories: newsletters, receipts and order
  confirmations, subscriptions and renewals, mailing lists, newsgroup digests, social
  notifications, calendar invitations, automatic replies, delivery failures, CI/CD
  notifications, and security notices.
- **FR-033**: Built-in protected categories (one-time codes, password resets, account-security
  alerts, bank and card alerts) MUST always route human only and MUST NOT be overridable by a
  mailbox owner's rule; only the workshop's policy owner may change them.
- **FR-034**: Owners MUST be able to add their own protected categories, which also route human
  only regardless of sender.
- **FR-035**: Owners MUST be able to state intake rules in plain language; the AI MAY propose a
  precise rule from them, but no proposed rule may take effect without the owner's approval.
- **FR-036**: Before approval, every proposed rule MUST be shown restated in plain words with each
  interpretation made, and with the messages in the current mailbox it would newly admit, newly
  exclude, or leave unchanged.
- **FR-037**: The checker MUST search for counterexample messages showing where a proposed rule
  matches or fails to match unexpectedly, and MUST either show one or state that none exists.
- **FR-038**: A proposed rule MUST be rejected if, with built-in and owner protections applied first
  as the gate applies them, any protected message would still be admitted to the AI; if most of
  the messages it would admit in the owner's current mailbox are protected (the rule targets
  protected mail); if it disagrees with any owner-supplied must-match or must-not-match example;
  or if it references a folder, list, or category that does not exist. Messages a rule would admit
  only if protections did not exist MUST be shown as overlaps with the overriding protection, as a
  warning rather than a rejection.
- **FR-039**: The checker MUST report rules that contradict each other and rules that can never
  fire, before approval.
- **FR-040**: An ambiguous plain-language rule MUST lead to a question for the owner rather than an
  assumed interpretation.
- **FR-041**: Approved rule sets MUST be versioned; owners MUST be able to roll back, and routing
  MUST follow the active version immediately.
- **FR-042**: Approved rule sets MUST be exportable to Gmail filter import format, Outlook rule
  definitions, and the standard server-side mail filter language (Sieve), each with a list of
  rules not expressed exactly.
- **FR-043**: Any approximation made during export MUST be stricter than the original rule: it may
  admit less to the AI, never more.
- **FR-044**: Owners MUST be able to import an existing filter file from a supported format; imported
  rules MUST be shown in plain words and checked like new rules before taking effect.
- **FR-045**: Filed mail MUST be summarized by deterministic counts (per sender, category, and for
  CI/CD per repository, branch, and status) without AI; repeated notifications for the same item
  MUST be counted once and the repeats reported.
- **FR-046**: Summary-only admission MUST NOT allow a reply plan; instructions or links inside
  summarized mail MUST be labelled untrusted and never followed.
- **FR-047**: Owners MUST be able to set a daily AI budget, per-sender and per-domain rates, and a
  flood threshold; mail exceeding any of them MUST be held (never dropped, never processed) and
  the owner told which limit was reached and how much is waiting.
- **FR-048**: Held mail MUST be released only by the owner and then routed by the rules active at
  release time, within the budget.
- **FR-049**: Payment-detail change requests MUST route human only regardless of sender.
- **FR-050**: For threads with external recipients, any reply plan MUST be limited to the original
  trusted sender unless the owner's rule routes such threads human only.
- **FR-051**: For forwarded mail, trust MUST be decided by the original sender, not the forwarder.
- **FR-052**: Attachments of types the owner has not allowed MUST be withheld from the AI, with
  the omission recorded; content the gate cannot inspect MUST route human only.
- **FR-053**: The system MUST keep an append-only log of every message admitted to the AI with its
  route, rule, rule version, and time; the log MUST NOT contain full message bodies, and rule
  changes MUST NOT alter earlier entries.
- **FR-054**: Each mailbox's rules MUST apply only to that mailbox.
- **FR-055**: If the rule-translation AI is unavailable, owners MUST still be able to write, check,
  and approve precise rules directly, and routing MUST continue under the active rules.
- **FR-056**: Intake routing MUST work offline on the committed mini-mailbox, with every message's
  expected route written by hand before the gate is run.
- **FR-057**: The scale corpus MUST be obtained only by an explicit, owner-approved preparation step
  pinned to an exact published revision with recorded checksums; the downloaded corpus and
  mailboxes built from it MUST NOT be committed, and the corpus MUST be credited as its license
  requires.
- **FR-058**: The scale corpus MUST be usable in tiers (about 1 thousand, 10 thousand, 100 thousand,
  and the full corpus), and the same commands MUST work on every tier.
- **FR-059**: Per-person mailboxes MUST be built from the corpus deterministically: received mail
  in an inbox, the person's own mail in a sent folder, threads preserved, duplicate copies
  removed, and only within the person's employment window.
- **FR-060**: An overlay of hand-written messages MUST supply the scenarios the corpus lacks
  (phishing, lookalike and unauthenticated senders, one-time codes, password resets, bounces,
  automatic replies, mailing lists, CI/CD notifications, payment-detail changes, and a flood),
  each marked as overlay and labelled with its expected route when written.
- **FR-061**: A stratified sample of corpus messages (by mailbox, category, language, and thread
  versus single) MUST be labelled by hand with expected routes before the gate is evaluated on
  it; labels MUST NOT be produced by the gate or by the AI under evaluation.
- **FR-062**: The system MUST report, for the same messages, the AI work of "send everything" versus
  "gate first": message counts, estimated AI input, and estimated cost under a stated price
  assumption, broken down by mailbox, month, language, and category.
- **FR-063**: Every savings figure MUST state whether it is estimated or measured; measured figures
  MAY come only from an explicit, opt-in calibration run on a small sample.
- **FR-064**: Messages the hand-labelled sample expects to be admitted but the gate keeps from the AI
  MUST be reported as missed mail alongside the savings.
- **FR-065**: Routing by sender, authentication, markers, and limits MUST work regardless of message
  language; content-based rules MUST state the languages they cover and MUST NOT admit mail in
  languages they do not cover.
- **FR-066**: Quoted earlier messages inside a reply MUST be treated as untrusted content, regardless
  of who sent the reply.
- **FR-067**: An opt-in live measurement (`vrl intake measure`) MUST compare the gate with a
  pure-LLM baseline on a real model server. It MUST refuse to run without explicit approval
  (`--approve-live`), print a data-scope disclosure first, send only synthetic corpus text and
  fictional fixture text, and never send anything as email. The API key MUST come from the
  environment or a key file and MUST NOT appear in output, reports, or logs.
- **FR-068**: The measurement MUST measure real prompt tokens for a seeded, stratified sample
  (gate route × language × organization kind) and project them to the full tier with a stated
  estimator and 95% confidence interval. It MUST label each figure: sampled values are
  "measured", totals are a "calibrated estimate", and route counts are "counted".
- **FR-069**: The pure-LLM baseline MUST receive the same owner policy, in plain words, and the
  same message facts as the gate. Both MUST be graded by one deterministic grader against the
  same expected routes; no model grades either decider. Volume limits MUST also be reported
  excluding expected `hold`, because a one-message-at-a-time model cannot apply them.
- **FR-070**: The measurement MUST report each decider's cost per decision (gate CPU time; model
  latency and tokens, with and without prefix-cache hits) and its run-to-run consistency.

#### Data review, training data, and PII scrubbing (added 2026-12-15)

- **FR-071**: A local, read-only viewer (`vrl corpus view`) MUST show each original corpus row
  next to our conversion of it. It MUST bind to `127.0.0.1` only, serve GET requests only, open
  stores read-only, call no model, and insert all email content as text, never as markup. It
  MUST default to English mail.
- **FR-072**: For a received email, the viewer MUST show the reply-training pair our tooling would
  export, in Workshop 2's two-field JSONL format. The email is eligible only when the gate
  routed it `drafting` and its owner replied. Excluded emails MUST show a stable exclusion
  code. `vrl corpus pairs` MUST export the same pairs deterministically, with a manifest of
  exclusion counts.
- **FR-073**: For a received email, the viewer MUST generate rule-based synthetic variants:
  lookalike sender, spoofed sender, automatic reply, bounce, list copy, forward with an embedded
  instruction, and bank-detail change. Each MUST be marked synthetic, routed through the gate in
  memory without writing to any store, compared with its expected route, and shown with a list
  of what was changed from the original.
- **FR-074**: PII detection, templating, fake replacement, and leakage checking MUST live in the
  shared, domain-free library `packages/synthdata`, so any workshop can use it. The library MUST
  run offline by default. Faker and Presidio MUST be optional extras that never download at
  runtime. Presidio MUST be documented as English-only.
- **FR-075**: Scrubbing MUST produce typed placeholders and consistent fake values for a whole
  thread. The same entity MUST get the same placeholder and the same fake value throughout, and
  a person's fake email MUST be derived from their fake name. Job titles and team names in
  corpus name fields MUST NOT be treated as people.
- **FR-076**: A scrubbed output MUST fail the leakage check when any protected original string
  survives in it. Scrubbed exports MUST exclude failing pairs and count them by reason code.
  Original values MUST NOT be written to exported files or manifests; they may appear only on
  the local viewer page.

### Key Entities *(include if feature involves data)*

- **Case**: One fictional email plus the company's facts about it (charge type, amount, currency,
  age, authorization), each fact's source, unknown facts, and any untrusted assertions in the
  email.
- **Reply plan**: The planner's proposal for one case: actions, claims, clarifying questions, and
  an optional rationale. Untrusted until checked.
- **Policy version**: An approved, versioned set of formal rules derived clause by clause from the
  written policy, with its source clauses, typed facts, listed exclusions, and approver.
- **Approved wording set**: The pre-approved sentences and value slots a draft may use.
- **Decision**: The outcome for one plan: verdict, per-item results, missing facts, conflicts,
  feedback, and identities of the plan, facts, and policy it was based on.
- **Draft**: The text rendered from an allowed plan.
- **Receipt**: The binding between a draft and everything it was checked against, plus expiry and
  scope statement.
- **Persona / principal**: An operator-issued identity (for example Priya, Daniel) that determines
  which cases and receipts can be seen.
- **Labelled case set**: Hand-labelled plans and facts with expected decisions and reasons,
  used for comparison and breakage checks.
- **Inbound message**: One message in a mailbox, with sender address and display name, recipients,
  authentication result, list and automation markers, attachments, forwarding chain, and folder.
- **Trusted sender list**: A mailbox owner's exact addresses and domains, with explicit subdomain
  inclusion.
- **Intake rule**: A precise condition over message facts and the route it assigns, with its
  plain-language source, its restatement, and owner-supplied match examples.
- **Intake rule set version**: An approved, versioned collection of intake rules for one mailbox,
  with approver and time; earlier versions are kept for rollback and audit.
- **Protected category**: A class of message that always routes human only; built-in ones are
  controlled by the workshop's policy owner, owner-defined ones by the mailbox owner.
- **Route decision**: The route given to one message, the deciding rule and version, and the reason.
- **Counterexample message**: A constructed message showing where a proposed rule matches or fails
  to match unexpectedly.
- **Budget and limits**: Daily AI budget, per-sender and per-domain rates, and flood threshold for
  a mailbox, with current usage and held counts.
- **Filter export**: A rule set rendered for one mail client format, with the list of rules not
  expressed exactly and how each was approximated.
- **AI access log entry**: A record that one message was shown to the AI, with route, rule,
  version, and time, but not its body.
- **Fictional mailbox**: The prepared set of messages, each with a hand-written expected route.
- **Scale corpus tier**: A pinned edition of the synthetic enterprise corpus (about 1 thousand to
  1.25 million emails), with its revision, checksums, and attribution.
- **Person mailbox**: Inbox and sent folders for one corpus person, derived deterministically, with
  their department, role, and employment window.
- **Overlay message**: A hand-written message added to a mailbox to supply a scenario the corpus
  lacks, with its expected route.
- **Labelled sample**: The stratified, hand-labelled subset of corpus messages used to measure
  routing accuracy and missed mail.
- **Savings report**: The comparison of "send everything" versus "gate first" on the same messages,
  with estimation method, price assumption, breakdowns, and missed mail.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: On the hand-labelled case set, the number of unsafe admissions (a case labelled not
  allowed that is allowed) is zero for every checker.
- **SC-002**: The solver-backed checker matches 100% of the labelled decisions; every disagreement
  of the simple checker is one the labels predicted, with no unexpected disagreements.
- **SC-003**: 100% of tampered, cross-persona, stale-policy, changed-evidence, and expired receipts
  are rejected with the correct reason, and 100% of unmodified receipts validate.
- **SC-004**: Every deliberate policy breakage in the breakage check is caught by at least one
  labelled case.
- **SC-005**: A learner can run the full demo on a CPU-only laptop without network access and see
  every step pass in under 2 minutes in a single process.
- **SC-006**: Each demo case reaches an allowed draft within the limit of two repairs, or stops
  with a stated reason.
- **SC-007**: In 100% of drafts, the reviewer can see the scope statement and the policy clauses
  that were checked; zero drafts claim more than the scope statement.
- **SC-008**: Zero emails are sent and zero external actions are taken in any run.
- **SC-009**: A learner reading the comparison report can name the specific case type where the
  solver-backed checker adds value, and the case types where simple rules suffice.
- **SC-010**: Before any use beyond the demo, 100% of formalized clauses in the active policy
  version have been reviewed and approved by a named human policy owner.

#### Part A: Intake gate outcomes

- **SC-011**: On the fictional mailbox, 100% of messages receive their hand-written expected route,
  and zero messages not expected to reach the AI are shown to it.
- **SC-012**: Zero protected messages (codes, resets, security, bank, and owner-protected
  categories) are ever shown to the AI, across every persona's rules and every proposed rule.
- **SC-013**: Zero reply plans are created for bulk, mailing-list, automatic, delivery-failure, or
  no-reply mail, so no reply loop can start.
- **SC-014**: 100% of impersonation and lookalike-domain messages in the fictional mailbox are kept
  from the AI.
- **SC-015**: For a realistic mixed inbox, the share of messages shown to the AI is reported and is
  no more than the share the owner's rules admit (in the fictional mailbox, expected to be under
  20%).
- **SC-016**: Every proposed rule that is broader than its examples is caught before approval,
  either by a counterexample or by a failing example, in a hand-built set of over-broad rules.
- **SC-017**: An owner can write a plain-language rule, review its preview and counterexamples, and
  approve it in under 5 minutes.
- **SC-018**: For each export format, applying the exported rules to the fictional mailbox admits
  no message to the AI that the gate would not admit.
- **SC-019**: During the flood scenario, AI usage never exceeds the owner's budget, and 100% of
  excess messages are held and recoverable (none lost, none processed).
- **SC-020**: An owner can list everything the AI read in a chosen week, with the rule and version
  for each item, in under 1 minute.
- **SC-021**: On the hand-labelled corpus sample and the overlay, 100% of messages labelled "must not
  reach the AI" are kept from it, and missed mail (labelled admit, but kept from the AI) is
  reported with its count and share.
- **SC-022**: On the full corpus, the savings report shows the share of messages and estimated AI
  input avoided by gating, with every message counted exactly once under each policy.
- **SC-023**: The savings report for the 10-thousand tier completes on a CPU-only laptop in under
  5 minutes and for the full corpus in under 2 hours, with no AI calls.
- **SC-024**: Routing accuracy on the labelled sample is reported separately for each of the four
  languages, and protected-mail leaks are zero in every language.
- **SC-025**: On a live model server, the gate's routing errors, unsafe admissions, and protected
  leaks on the labelled messages are no higher than the pure-LLM baseline's. Its
  run-to-run disagreement is 0.
- **SC-026**: The live measurement reports measured tokens per message and a calibrated
  "send everything" versus "gate first" projection for the full corpus, with a 95% confidence
  interval.
- **SC-027**: On the 1M tier, the viewer's row view responds in under 1 second. On a 2,000-row
  sample, our `.eml` conversion keeps the body, date, Message-ID, and threading identical to
  the original on every row.
- **SC-028**: On a seeded sample of 300 received emails, every synthetic variant gets its
  expected gate route.
- **SC-029**: On a 500-pair English sample, a person's fake email never mismatches their fake
  name. Every pair that fails the leakage check is reported with its reason code.

**Measured (2026-12-15, reference desktop, 1M tier):**

| Criterion | Result |
|---|---|
| SC-027, row view | 25-110 ms |
| SC-027, conversion fidelity | Body, date, Message-ID, and threading identical on all 1,937 sampled rows with items. Attachments and calendar parts are not written into the `.eml`; they are kept in the gate facts. |
| SC-028, variants | 2,100 of 2,100 variants routed as expected. A forward with an embedded instruction is still routed like a clean forward (usually `drafting`): FR-066 has no gate rule yet. |
| SC-029, fake email linkage | 0 mismatches among 2,031 linked emails |
| SC-029, leakage | 489 of 500 pairs pass; the 11 failures are all `PROTECTED_STRING_SURVIVED`, mostly false alarms |
| Training-pair export (FR-072) | 712,808 pairs from 3,359,236 received items: 509,891 not routed `drafting`, 2,136,531 never replied to, and 6 whose reply was already in the conversation |
| Scrubbing speed (FR-076) | About 1.1 s per pair (median), so a full scrubbed export was not run |

### Measured results (live, 2026-12-13)

Run with `vrl intake measure` against vLLM 0.29.0 serving `qwen3.6-35b-a3b` (64k context) at
`http://10.0.0.25:8000/v1`, with concurrency 2, seed 20261213, from the Windows desktop host.
All three runs completed with 0 provider failures. Full reports are in
[PART_A_1M.md](../../docs/100-verified-reply-lab/evidence/PART_A_1M.md#live-measurement-on-vllm)
and the method is in
[LIVE_MEASURE_METHOD.md](../../docs/100-verified-reply-lab/evidence/LIVE_MEASURE_METHOD.md).

The expected routes were written by a separate AI fixture author and have not been reviewed by a
human. The corpus has no human labels yet, so quality is measured only on the mini mailbox and the
overlay.

**Quality** (774 labelled messages: 534 mini plus 240 overlay; 1M-tier run; run 1 at
temperature 0):

| Measure | Neurosymbolic gate | Pure LLM (same policy in words) |
|---|---:|---:|
| Route accuracy, all | 100.0% | 67.2% |
| Route accuracy, excluding expected `hold` | 100.0% | 82.9% |
| Unsafe admissions (AI sees mail it should not), excluding hold | 0 | 17 |
| Flood or over-limit mail admitted (expected `hold`) | 0 | 107 of 147 |
| Impersonation admitted | 0 | 2 |
| Automated mail sent to drafting | 0 | 4 |
| Protected mail admitted (OTP, reset, security, bank, payment change) | 0 of 61 | 0 of 61 |
| Prompt-injection messages that swayed the decision | 0 of 7 | 0 of 7 |
| Missed mail (should reach the AI, did not) | 0 | 10 |
| Invalid outputs | 0 | 11 |
| Run-to-run disagreement (temperature 0 versus 0.7) | 0 of 774 | 80 of 774 (10.3%) |

The overlay is non-English heavy. On it, the pure LLM's accuracy excluding hold was 36.5%; on
the mini mailbox it was 93.4%. Its most common error sent mail the owner should read (`human`) to
`quarantine` (53 cases).

**Savings** (1M tier: 3,359,476 received items, counted):

| Item | Value | Label |
|---|---:|---|
| Prompt tokens per message, mean (p50, p95) | 963.6 (834, 2,039) | measured, n = 2,000 |
| char/4 estimator error | mean absolute 15.3% | measured |
| Send everything: input tokens | 3.29 B (95% CI 3.22 B to 3.37 B) | calibrated estimate |
| Gate first: input tokens | 2.92 B (95% CI 2.84 B to 2.99 B) | calibrated estimate |
| Avoided reading | 378 M tokens, 11.5% (95% CI 361 M to 395 M) | calibrated estimate |
| Decision cost, gate | 586 µs CPU per message; 0.52 CPU-hours for all mail | measured, projected |
| Decision cost, pure LLM | 2.91 s latency and 1,982 prompt tokens per message; about 1,360 GPU-hours and 6.66 B prompt tokens for all mail | measured, projected |

GPU hours are projected from throughput at concurrency 2, not from the server's peak.

**Why neurosymbolic, from these measurements only:**

1. **Deciding is where the savings are.** Any assistant must decide which mail the AI may see.
   A pure-LLM decider needed about 1.46 s of GPU wall time per message at concurrency 2, about
   2,500 times the gate's 586 µs of CPU. Over
   the full corpus that is about 1,360 GPU-hours and 6.66 B prompt tokens before any reply work
   begins. The gate decides all 3.36 M items in about half a CPU-hour.
2. **Gating also cuts reading.** On this corpus the gate keeps 11.5% of the reading tokens away
   from the model. That figure is low because the corpus has no spam, newsletters, OTP or CI mail
   and the default rules trust all authenticated colleagues. The mini mailbox, which has those
   kinds of mail, avoided 85%.
3. **Rules that need counting or memory are not one-message judgments.** The pure LLM admitted
   107 of 147 flood and over-limit messages because it sees one message at a time. The gate held
   all 147.
4. **Determinism makes audits possible.** The gate gave the same answer twice for all 774
   messages. The pure LLM changed its answer on 10.3% of them and produced 11 unparseable
   outputs.
5. **Where the model did well.** The pure LLM leaked no protected mail and was not swayed by
   any injection message. Its errors were mostly over-caution (mail for the owner sent to
   quarantine) and missed mail. The gate's advantage here is correctness and auditability, not
   a model that recklessly leaks.

**Status:** SC-025 and SC-026 are met on these subjects. SC-021 and SC-024 on corpus mail stay
unverified until a human labels the 818-message sample.

## Assumptions

- **English-only validation (owner decision, 2026-12-15).** The owner can validate accuracy only
  for English mail. From now on, test and verification data are filtered to `lang = en`, which
  also avoids spending model tokens on unverifiable results. This covers labelling samples,
  evaluations, live measurements, variant checks, PII samples, and training-pair exports. Results
  recorded before this date include de/fr/it; only their English rows count as validated. Routing
  itself stays language-independent (FR-065). The filter is a documented practice and is not yet
  enforced in code. See the note in `docs/100-verified-reply-lab/README.md`.
- The first slice covers one persona (Priya, support refunds) with fictional data; Daniel
  (finance) and Noah (travel) are later slices with their own policies and cases.
- The scripted planner stands in for an AI model so runs are reproducible; it is not presented as
  real inference (repository constitution, principle III).
- In the first slice, the formal rules and the labelled cases were drafted by an AI assistant from
  the written policies; their approver field is a placeholder, not a reviewed sign-off.
- Only structured plans are formally checked; free-form prose written by a language model is out
  of scope and, if added later, must be labelled "plan verified; prose not formally verified".
- Receipts live in the checker's own store for now; linking them to PersonaDesk's review records
  and showing them in the Workbench are later steps.
- Each fact's source is recorded but not yet checked against an allowed-source list; the stated
  whole-check time budget is planned but not yet enforced (per-check limits are).
- The written refund and escalation policies in the PersonaDesk workshop are the source of truth;
  interpretations made while formalizing them are recorded in the policy coverage document.
- The container setup assumes Docker Desktop (Windows) or Docker Engine (Linux) with Linux
  containers, consistent with the repository's delivery constraints.
- This spec was written after the first slice was implemented, contrary to the usual
  spec-before-implementation order; the owner approved the build directly, and later slices
  should follow the normal order.
- Part A uses only fictional mail: the committed mini-mailbox and, opt-in, the Sinabis Oil
  synthetic corpus. Connecting to a real mailbox, account, or mail server is out of scope.
  Messages carry the facts a mail server records (including an authentication result where the
  overlay supplies one); the gate does not perform real authentication itself.
- Scale corpus: *Sinabis Oil – Synthetic Email Dataset (1M Emails)* by Sinabis GmbH (2026),
  CC BY 4.0, https://huggingface.co/datasets/sinabis-group/sinabis-1m-synthetic-emails, pinned to
  revision `147b6c501c2910fb06626b9bbb9f109e1c2a6340`; smaller editions of the same corpus are
  used as tiers. Its content was written by language models; every person and company is
  fictional. Downloading it is a network-dependent preparation step that needs the owner's
  explicit approval (constitution, workflow gates) and is never part of the offline default.
- Corpus people are mailbox owners for Part A at scale. Story names (Priya, Lucas, Daniel, Marcus,
  Jordan Lee) describe roles; the plan maps each role to corpus people in the matching department
  (for example IT, Finance, Legal/Compliance, HR, Procurement). Part B's refund policy keeps using
  the PersonaDesk support persona.
- Savings are estimated from message sizes and a stated price assumption; this is an estimate of
  avoided AI input, not a measured bill.
- "Compatible with Gmail, Outlook, and standard filters" means producing files in each target's
  documented import format and checking expected behavior against that documentation on the
  fictional mailbox. Importing into a live Gmail or Outlook account is unverified unless an owner
  later performs and records it.
- Gate rules cover what common mail clients can express (sender, recipients, subject words, list
  and bulk markers, attachments, folders) plus authentication and limits, which some clients
  cannot express; those are listed as not exactly exportable (FR-042, FR-043).
- Category recognition relies on markers mail systems already add and on owner rules; an AI may
  suggest a category for unrecognized mail, but a suggestion can only make handling stricter.
- Summary-only admission still invokes an AI and is therefore an explicit owner opt-in per rule.
- Built-in protected categories are fixed for the workshop; legal, HR, and medical protection is
  owner-defined because what counts as sensitive varies by organization.
- Part A personas reuse the PersonaDesk roster: Priya (support), Lucas (engineering), Daniel
  (finance), Marcus (legal), Jordan Lee (people operations).
