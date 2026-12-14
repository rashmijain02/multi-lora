# Scripted translator fixtures

`scripted.json` holds fixed plain-language prompts and the precise rules (or clarifying
questions) the offline scripted translator returns for them (research R10). All owners,
domains, and messages are fictional (`.example` domains).

Entries cover the spec's Acme/Globex/Initech billing request, a narrower Acme billing rule, an
over-broad "anything containing acme" rule (its owner example must be rejected by the checker),
a rule that would let the AI read identity-provider mail (must be rejected as a protected
leak), a German request, an ambiguous request ("important customers") that returns a question,
and a multi-intent request split into separate rules.

Prompts match exactly. Every output is only a proposal labelled `scripted-translator`: it is
checked, previewed, and approved by the owner before it takes effect (FR-035). Owner examples
reference mini-mailbox keys whose expected routes were written by hand (FR-019).
