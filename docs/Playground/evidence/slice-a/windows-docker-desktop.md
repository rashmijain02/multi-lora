# Slice A acceptance: Windows Docker Desktop

**Run:** 2026-12-06 by the implementation lead. **Host:** Windows 11 Enterprise 10.0.26300,
Docker Desktop 4.97, Linux engine 29.9.2, Compose v5.6.1, 24 CPU, 32 GB. No GPU used, no keys.
**Command (repo root):** `python ux-workspace/studio/acceptance/run_acceptance.py --engine host --down`
after `prepare.py --reuse-wheelhouse`, `preflight.py` (21/21) and removal of earlier test volumes,
so the run started from empty state.

| Phase | Tests | Result |
|---|---|---|
| main (quickstart steps 1–13, 16–18) | 15 | pass |
| failure (step 14a, injected worker error) | 1 | pass |
| interrupt-start / interrupt-check (14b, runner killed and restarted) | 2 | pass |
| persistence (15, stop/start) | 1 | pass |

| Measurement | Value |
|---|---|
| `compose up` → first reviewable draft in the Workbench (incl. scripted login, consent, Run) | **24.3 s** (target ≤ 300 s) |
| Browser requests in main phase | 956, all `127.0.0.1:8787` |
| DNS / TCP egress from `review` and `runner` | blocked (`gaierror`, `OSError`) |
| SMTP / IMAP / JMAP listeners | none (all refused) |
| Host LAN addresses on 8787 | not reached (timeouts) |
| Service token readable by WebUI UID | no (`Permission denied`) |
| Password, token or draft body in `compose logs` (153 KB) | none |

Raw results (local, git-ignored): `ux-workspace/studio/.state/lead/host-result/`.
