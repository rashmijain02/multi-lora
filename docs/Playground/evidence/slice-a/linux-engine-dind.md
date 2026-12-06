# Slice A acceptance: Linux Docker Engine (nested)

**Label:** Linux Docker Engine, nested in Docker Desktop's VM. This is a `docker:29.10.1-dind`
engine running on the Windows host, chosen by the owner (research R7). It is **not** evidence for
a bare-metal Linux host; that remains unverified.

**Run:** 2026-12-06 by the implementation lead. Inner engine 29.10.1. Images copied into the inner
engine with `docker save | docker load` (no pulls): runner, review, ingress, acceptance,
`python:3.12-slim`.
**Command (repo root):** `python ux-workspace/studio/acceptance/run_acceptance.py --engine linux-engine --down`

| Phase | Tests | Result |
|---|---|---|
| main | 15 | pass |
| failure | 1 | pass |
| interrupt-start / interrupt-check | 2 | pass |
| persistence | 1 | pass |

| Measurement | Value |
|---|---|
| `compose up` → first reviewable draft | **27.2 s** (target ≤ 300 s) |
| Browser requests in main phase | 954, all `127.0.0.1:8787` |
| Egress from `review` and `runner` | blocked |
| Service token readable by WebUI UID | no |
| Secrets or draft body in logs | none |

Raw results (local, git-ignored): `ux-workspace/studio/.state/acceptance-linux-engine/`.
