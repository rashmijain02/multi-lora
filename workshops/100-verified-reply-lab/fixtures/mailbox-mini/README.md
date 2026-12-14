# Mini mailbox (offline Part A fixtures)

All people, companies, and messages here are fictional. Every domain uses the reserved
`.example` top-level domain: the internal company is `northwind.example` (identity provider
`id.northwind.example`, CI `ci.northwind.example`, Git `git.northwind.example`), customers are
`acme.example`, `globex.example`, and `initech.example`, the supplier is
`contoso-supply.example`, and free mail is `freemail.example`. Lookalikes include
`acme.example.evil.example`, `acme-example.example`, `globex.example.co`, a Cyrillic
`acmе.example`, and the punycode `xn--glbex-kye.example`.

## Layout

```text
fixtures/mailbox-mini/
  <owner>/Inbox/NNNN-<slug>.eml   one RFC 5322 message per file (UTF-8, LF line endings)
  <owner>/rules.v1.json           the owner's starting rule set (schema intake-ruleset/1)
  expected-routes.json            hand-written expected route, folder, and reason per message
```

Owners: `priya` (support; trust, impersonation, limits), `lucas` (engineering; noise and the
CI/CD burst), `daniel` (finance; payroll and payment changes), `marcus` (legal privilege), and
`jordan-lee` (people operations; HR cases). Message keys are `mini:<owner>:<file stem>`.

| Owner | Messages | Main scenarios |
|---|---:|---|
| priya | 108 | trusted customers and colleagues (US7), impersonation, lookalikes, failed or missing authentication, markers, business risk (US14), compromised-address burst, per-domain burst, and subscription bombing (US13) |
| lucas | 369 | 69 noise and other messages (US8, US9, US14) plus the 300-message CI/CD burst (US12) |
| daniel | 23 | payment-change requests in four languages, external CC, payroll protection, bank alerts |
| marcus | 17 | legal-privilege protection in four languages, built-in protections |
| jordan-lee | 17 | HR-case protection in four languages, built-in protections |

The CI/CD burst (`lucas/Inbox/3001-*.eml` to `3300-*.eml`) is generated deterministically by
`scripts/make_cicd_fixture.py` (fixed seed); rerun it from the workshop root with
`uv run python scripts/make_cicd_fixture.py`. Build notifications carry
`X-VRL-Build: <repository>/<branch>/<build>/<status>`; several notifications share one build.

## Header conventions

Required: `From`, `To`, `Date`, `Subject`, `Message-ID`. Optional: `Cc`, `List-Id`,
`List-Unsubscribe`, `Precedence`, `Auto-Submitted`, `Authentication-Results: mx.example;
dmarc=pass|fail` (absent means `none`), `Content-Language` (`en`, `de`, `fr`, `it`), and the
workshop headers `X-VRL-Scenario`, `X-VRL-Forwarded-From`, `X-VRL-Inspectable: false`, and
`X-VRL-Build`. Bounces are `multipart/report; report-type=delivery-status`; calendar invites
carry a `text/calendar` part.

## Expectation-authoring rule

Expected routes are written by hand from the specification (stories 7 to 14, FR-024 to FR-056)
and each owner's stated intent, **before** the gate runs and never from gate output (FR-019,
FR-056, FR-061). If the gate disagrees with an expected route, the disagreement is reported and
resolved against the specification; the expectation is not edited to match the gate.
