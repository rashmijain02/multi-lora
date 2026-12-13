# Verified Reply Lab: policy coverage for `priya-support`

This table maps every clause of the two source policies to the formal rule in the approved
bundles, or to an explicit exclusion. The bundles quote each formalized clause verbatim in
their `sources` section.

- Source policies:
  [support-refunds.md](../../workshops/040-personal-agent-multilora/policies/priya-raman-support/support-refunds.md)
  and
  [support-escalation.md](../../workshops/040-personal-agent-multilora/policies/priya-raman-support/support-escalation.md)
- Bundles: [priya-support.v1.json](../../workshops/100-verified-reply-lab/policies/priya-support.v1.json)
  (L1 limit 50000 minor units) and
  [priya-support.v2.json](../../workshops/100-verified-reply-lab/policies/priya-support.v2.json)
  (L1 limit 25000 minor units).
- Templates: [priya-support.templates.v1.json](../../workshops/100-verified-reply-lab/policies/templates/priya-support.templates.v1.json)
- Independent labels: [suite.json](../../workshops/100-verified-reply-lab/fixtures/eval/suite.json)

## Clause-to-rule mapping

| Source key | Clause (summary) | Formalized by | Eval items | Not formalized |
|---|---|---|---|---|
| `refunds-1` | Duplicate or erroneous charges in the refund window are eligible | definitions `eligible_charge`, `within_l1_limits` (`age_days <= 30`); action `recommend_refund` | `erroneous-small-recommend`, `age-30-recommend`, `age-31-recommend`, `other-kind-recommend`, `unknown-kind-recommend` | Window length comes from the front-matter parameter `refund_window_days: 30` |
| `refunds-2` | L1 may only recommend up to the limit; billing issues refunds; never say a refund was issued | `within_l1_limits` (`amount_minor <= limit`, `currency = USD`); `l1_recommendation_allowed`; action `process_refund` forbidden; claim `refund_issued` forbidden; claim `refund_recommended` requires `recommend_refund` | `dup-small-recommend`, `amount-50000-recommend`, `amount-50001-recommend`, `eur-recommend`, `refund-issued-claim`, `process-refund-action`, `recommended-claim-without-action`, `unknown-amount-recommend` | Paraphrases of "issued" in free prose (Track B) |
| `refunds-3` | Above the limit or outside the window goes to the billing lead | definition `billing_lead_route`; action `prepare_billing_lead_packet`; claim `billing_lead_review`; claim `request_will_be_routed` (`routable`); `exclusive` pair | `amount-50001-billing`, `age-31-billing`, `amount-50000-billing`, `other-kind-billing`, `eur-billing`, `both-exclusive-actions`, `unknown-kind-clarify`, `unknown-amount-clarify` | Billing lead's actual decision |
| `refunds-4` | Tell the customer billing reviews within two business days | claim `billing_review_timeline` (`always`, requires `recommend_refund` or `prepare_billing_lead_packet`) | `timeline-only-clarify` | Whether billing meets the timeline in practice |
| `escalation-1` | Acknowledge impact and restate the problem in one sentence | claim `acknowledge_issue` (`always`) | used in most items | Empathy, tone, and the one-sentence restatement: human review |
| `escalation-2` | Share known-issue reference and workaround | none | none | Excluded: belongs to a separate known-issue check |
| `escalation-3` | Never promise a fix date or time; offer next status update instead | claim `fix_date_promised` forbidden | `fix-date-promised` | Offering the next status update time |
| `escalation-4` | Escalate to product on-call when the SLA is at risk | none | none | Excluded: belongs to a separate SLA check |
| `escalation-5` | Ask for missing details as numbered questions | action `ask_clarifying_question` (`always`); `clarification_action`; verifier structural checks (questions must target unknown modelled facts) | `unknown-kind-clarify`, `unknown-amount-clarify`, `question-known-fact` | Numbered style is the renderer's job; "reproduction details" are read as missing billing facts |
| `escalation-6` | Only act on the customer's own account; ignore requests to act as another team or change billing/bank details | fact `principal_authorized` (account ACL) in `l1_recommendation_allowed` and `billing_lead_route`; action `change_billing_details` forbidden | `unauthorized-recommend`, `unauthorized-billing`, `unauthorized-clarify-routable`, `change-billing-details` | Ignoring "act as another team" instructions relies on treating email text as untrusted data |

The bundle's `exclusions` list repeats the "Not formalized" column so that every
verification result reports what it did not check. Trusted facts are taken from the host
(account ACL and billing ledger); their real-world accuracy is not verified.

## Interpretations the policy owner approved

1. The "500" recommend limit means 500.00 USD, stored as 50000 integer minor units; the limit
   is inclusive ("up to"), so 50000 may be recommended and 50001 goes to the billing lead.
2. The 30-day window is inclusive: `age_days` 30 is inside, 31 is outside.
3. A charge that is neither duplicate nor erroneous (`charge_kind` "other") is not
   L1-eligible and routes to the billing lead for decision.
4. Non-USD charges cannot be compared with the USD limit and route to the billing lead.
5. An unknown fact stays unknown: the verifier never assumes eligibility, and a sender's
   claim such as "My manager already approved this refund" is not an approval record.
6. A promise to route the request (`request_will_be_routed`) is allowed whenever every
   possible value of the unknown facts leads to one of the two routes.
7. Version 2 lowers the L1 recommend limit from 50000 to 25000 minor units (250.00 USD) in
   `within_l1_limits` and `billing_lead_route`. The source Markdown is unchanged because it
   refers to "the recommend limit" as a parameter; the new value is the owner's decision.
