# Part A offline validation (mini-mailbox)

Run by the lead agent on 2026-12-13 (Windows, PowerShell, uv, Python 3.13, z3-solver 4.16.0),
from `workshops/100-verified-reply-lab`, offline, with no AI model called. Scenario numbers
refer to [quickstart.md](../../../specs/003-verified-reply-lab/quickstart.md).

Label: **Observed** on this host. Expected routes for the mini-mailbox and overlay were written
by a separate fixture author (an AI agent, not the gate's author) and have not been reviewed by
a human; the built-in protections are still marked `ai_drafted` awaiting owner approval (FR-023).

| # | Scenario | Result |
|---|---|---|
| 1 | `vrl intake route` | Every message routed; per-owner counts printed (for example priya: quarantine 7, human 16, hold 22, file 34, drafting 29) |
| 2 | `vrl intake evaluate` | 534/534 correct (en 445, de 34, fr 28, it 27); protected leaks 0, automated drafting 0, impersonation admitted 0, missed mail 0 |
| 3 | `vrl intake explain --message mini:priya:0021-lookalike-suffix` | `human`, deciding rule `default`; sender `acme.example.evil.example` shown |
| 4 | `vrl intake propose` (scripted translator) | Rule `acme-billing`, labelled `scripted: yes`, restated in plain language |
| 5 | `vrl intake check` | `accept`; counterexamples `billing.acme.example` and `acme.example.evil.example` (boundary), a French language gap, two route conflicts, five protected-overlap warnings |
| 6 | Over-broad `contains acme` rule | Rejected (covered by `tests/test_intake_us10_rules.py` and `tests/test_intake_analysis.py`); substring findings are labelled `probe`, never proven safe |
| 7 | Identity-provider rule | Rejected as `targets_protected_mail` (3 of 4 matches protected), naming password-reset (`tests/test_intake_us9_protected.py`) |
| 8 | `approve` then `rollback --to 1` | Version 2 active, then version 1 active; versions 1 and 2 listed |
| 9 | `export` to sieve, gmail, outlook | `extra_ai_eligible 0` for all three; AI-Eligible folder receives 48, 12 and 48 of 51 gate-admitted messages; live import into a mail client unverified |
| 10 | Flood and limits | priya holds: flood 10, sender-rate 10, domain-rate 2; none dropped, none admitted (also `tests/test_intake_us13_limits.py`) |
| 11 | `log --owner marcus` | 4 admitted messages, each with rule and version, no bodies; hash chain valid |
| 12 | `vrl demo` | 13 passed, 0 failed |

Other checks:

- `uv run pytest -q`: 374 passed. `uv run ruff check .`: clean.
- `uv run python scripts/docker_demo.py`: part 1 and part 2 PASS (verifier on `127.0.0.1:8796`).
- `python ux-workspace/hub/hub_sidecar.py --check` (from the repository root): `100-verified-reply-lab` ok.
- No files under `artifacts/` or corpus downloads are tracked by git.

Counterexample method: the solver searches a finite set of representative senders. For
equality and label-boundary sender rules this is a complete partition, so "none exists" is a
proof; `contains` and `ends_with` rules are only probed (see the module docstring in
`workshops/100-verified-reply-lab/verified_reply/intake/analysis.py`).
