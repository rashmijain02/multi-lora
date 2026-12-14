# Overlay templates

Hand-written fictional messages for the scenarios the Sinabis Oil corpus lacks (FR-060):
phishing, lookalike and unauthenticated senders, one-time codes, password resets, bounces,
automatic replies, mailing lists, CI/CD notifications, payment-detail changes, and a flood.
They use corpus-style domains: the company `sinabis-oil.com`, its subdomain
`services.sinabis-oil.com`, the lookalike `sinabiszon.com` (versus the group domain
`sinabiszon.de`), and external phishing domains under `.example`.

## Template format (`overlay-template/1`)

```json
{"schema": "overlay-template/1", "template_id": "otp", "scenario": "otp",
 "parameters": {"owner_address": "...", "owner_name": "...", "date": "..."},
 "messages": [{"id": "otp-code",
   "headers": {"From": "...", "To": "{owner_name} <{owner_address}>",
               "Authentication-Results": "mx.example; dmarc=pass"},
   "subject": {"en": "...", "de": "...", "fr": "...", "it": "..."},
   "body": {"en": "...", "de": "...", "fr": "...", "it": "..."},
   "date_offset_minutes": 0,
   "expected": {"route": "human", "folder": null, "reason": "..."}}]}
```

A message's date is the `date` parameter plus `date_offset_minutes`. Optional keys:
`attachments` and `mime: "delivery-status"` (render as a bounce). The expected route does not
depend on which language is chosen.

## Baseline overlay rule set

Expected routes assume each corpus mailbox owner uses this baseline rule set (plus the
built-in protections in `policies/intake/protections.v1.json`):

```json
{"schema": "intake-ruleset/1", "owner": "<owner>", "version": 1,
 "trusted": {"addresses": [], "domains": [{"domain": "sinabis-oil.com", "include_subdomains": false}]},
 "folders": [], "attachment_types_allowed": ["pdf"], "protected": [],
 "limits": {"daily_ai_budget": 200, "per_sender_per_hour": 5, "per_domain_per_hour": 50,
            "flood_threshold": null},
 "rules": [{"rule_id": "trusted-drafting", "route": "drafting",
            "condition": {"all": [{"sender.trusted": {"is": true}}, {"auth.result": {"is": "pass"}}]}}]}
```

The flood template must be injected at a time with no other mail from its sender in the same
hour.

## Expectation-authoring rule

All content is fictional. Expected routes were written by hand from the specification when
each template was written, never from gate output (FR-060, FR-061).
