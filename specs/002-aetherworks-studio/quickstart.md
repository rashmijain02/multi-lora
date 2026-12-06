# Slice A acceptance guide (planned)

**Not runnable yet.** This is the acceptance procedure the slice-A implementation must pass.
Commands start at the repository root.

## Preparation (online, once, owner-approved)

```powershell
python ux-workspace/studio/scripts/prepare.py      # builds images, writes release inventory
python ux-workspace/studio/scripts/preflight.py    # offline check; lists anything missing
```

## Windows Docker Desktop host

```powershell
# Network disconnected from here on
docker compose -f ux-workspace/studio/compose.yaml up -d --pull never --no-build
docker compose -f ux-workspace/studio/compose.yaml --profile acceptance run --rm acceptance
python ux-workspace/studio/scripts/show_login.py   # local credential retrieval for a human learner
```

## Linux Docker Engine host (nested dind on this machine; research R7)

```powershell
docker compose -f ux-workspace/studio/compose.yaml --profile linux-engine up -d --pull never --no-build dind
docker compose -f ux-workspace/studio/compose.yaml --profile linux-engine run --rm linux-engine-acceptance
```

## What the acceptance test does

**Start and empty state**
1. Start the timer at `up`. Sign in with the generated local credential.
2. Assert zero PersonaDesk jobs and zero runs. Assert `/health` is data-free and is not readiness.

**Consent**
3. Before any consent, Studio shows Run unavailable with a reason and the Workbench shows no
   draft. Then grant consent for all three extensions: Workshop Hub, PersonaDesk Workbench and
   AetherWorks Studio.

**Browsing starts nothing**
4. Open Studio. Agent Focus shows live authoring unavailable with a reason and offers Browse demos.
5. Navigate Focus → Agent + Code (IDE not installed in this slice, with a reason) → Catalog.
6. Open a Hub doc and copy a starter prompt. Job and run counts are still zero.
7. Search `support`. Apply Planned and clear it. Planned cards show why they cannot run, and the
   KPI values match `GET catalog`. Return to Focus, then back to Catalog: the query and filter are
   preserved.

**Run and review**
8. Open Support Triage. The banner says rehearsal / deterministic worker / template writer.
9. Click Run. The timeline shows `Fixture selected → Job running → Awaiting review`.
10. Click the timeline item. The Workbench must show the same run, job, draft id and artifact hash
    as `GET runs/<id>` and the DB, and:
    - body contains KI-2211, ESC-PRIYA-001 and next update `2026-10-20T19:00:00+00:00`;
    - `policy:support-escalation` version and hash;
    - `send_email` blocked;
    - no approve, send or run controls.

    **Stop the timer. It must read ≤ 300 s.**

**Repeat and replay**
11. Run again: new run and job ids, identical body and policy hashes. Select the first run's
    timeline item: the Workbench shows the first job, not the latest.
12. Replay the first request's Idempotency-Key with the same body: same run id, job count
    unchanged. Same key with a different body: 409.

**Denials (none create work; job and run counts are checked after each)**
13. Each of these must be refused, with the result shown:
    - no login → 401;
    - missing or invalid CSRF token → 403;
    - cross-origin or no-Origin POST → 403;
    - unknown exercise or extra field → 400;
    - stale `subject_revision` → 409;
    - unknown control path → 404;
    - wrong-persona job id → 404;
    - direct sidecar call without a token → 401;
    - POST to the Hub or Workbench sidecar → 405;
    - every non-allowlisted WebUI write route, and the denied sensitive reads → 403.

**Failure honesty**
14. Failure injection (test-only runner config with `FAKE_HERMES_MODE`) shows "Run failed" and no
    draft. Kill the runner mid-run and restart: the run is `interrupted`, its native job is
    `failed`, and the Workbench shows no draft for it.

**Persistence**
15. `stop`/`start`: reopen the same run. Body and hash unchanged. Workbench consent retained.
    WAL-mode read-only access works after restart.

**Isolation and egress**
16. Egress probes (DNS lookup and TCP connect to a public address) from `review` and `runner`
    must fail. The browser request log contains only `127.0.0.1` URLs. No SMTP, IMAP or JMAP
    listener exists. The published port is bound to `127.0.0.1` only: `docker port` shows a
    `127.0.0.1` binding, and a connection to each of the host's non-loopback addresses is refused.
    On Docker Desktop, reaching it through `host.docker.internal` (Desktop's proxy to host
    loopback) is recorded as an observation, not a failure.
17. The control sidecar's service token is unreadable from the WebUI process UID. No password,
    token or draft body appears in `docker compose logs`.
18. Layout: repeat steps 4–10 keyboard-only at 1440 px, plus a smoke pass at 1024, 900 and 390 px,
    in dark and light themes, and at 200% zoom. Focus returns to the trigger. Measure contrast of
    the primary text tokens in the built shell (≥ 4.5:1).

Results go to `docs/Playground/evidence/slice-a/<host>.md` with versions, timings and verdicts.
No draft bodies, credentials or raw worker output in evidence. A **physically disconnected**
run (owner unplugs the network) is recorded separately as the strongest offline check.
