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

---

# Slices B–D acceptance guides (planned 2026-12-06; not runnable yet)

Slice A above passed (see `docs/Playground/evidence/slice-a/README.md`). Commands start at the
repository root. The B and D tests run with `--pull never --no-build` on internal-only networks
like A; C additionally needs the owner's key. Every gate re-runs the slice-A acceptance first.

```powershell
python ux-workspace/studio/scripts/prepare.py --slice b      # online, owner-approved; c / d likewise
python ux-workspace/studio/scripts/preflight.py              # offline; reports per-slice readiness
docker compose -f ux-workspace/studio/compose.yaml up -d --pull never --no-build
python ux-workspace/studio/acceptance/run_acceptance.py --slice b    # windows family
python ux-workspace/studio/acceptance/run_acceptance.py --slice b --engine linux-engine
python ux-workspace/studio/scripts/show_login.py             # WebUI, Forgejo learner and IDE passwords
```

## Slice B — offline brief to verified change

1. Fresh volumes; network isolated. Forgejo shows org `starters` with `review-panel` and an empty
   `learners`; zero copies, revisions, checks. Opening Forgejo (8788), the IDE (8789) and the
   catalog creates nothing.
2. Readiness: `forge`, `ide`, `preview`, `evaluation`, `authoring` (manual) ready; live areas
   disabled "not configured".
3. Forgejo settings probe: registration page absent; anonymous view redirects to sign-in;
   SSH, webhooks, mirrors, migrations, packages, actions, federation, OpenID, mailer, Swagger and
   update check disabled (config read from the running instance).
4. Catalog → `review-panel` → Extend: name "Copy A", brief "change the review heading",
   criterion "the copy shows the new title; the starter does not". Header shows source starter,
   starter commit, active revision (= `learners/<id>` head SHA), brief and criteria. Dismiss the
   suggested prompt: brief and criteria stay; nothing submitted.
5. Extend again: "Copy B" with a different criterion.
6. As the learner in Forgejo: push to `learners/<A>` `main` → refused; push to
   `starters/review-panel` → refused.
7. Agent + Code on Copy A: Agent and IDE panes name the same `project_id`. In code-server change
   the heading; the Studio shows "unsaved changes".
8. Save revision → new SHA R1 = Forgejo head; `.aetherworks/brief.json` at R1 equals the ledger
   snapshot. Copy B head and the starter head are unchanged (byte-compare files).
9. Preview R1 (8790): the new heading renders; response headers carry the §11 CSP; no
   `Set-Cookie`; `document.cookie` inaccessible inside the frame; a `fetch` from preview content
   is blocked. From pages on 8789 and 8790, a POST and a GET to Studio control paths on 8787 are
   rejected and create nothing; a `hermes_*` cookie planted from them does not authenticate or
   replace the session; a `postMessage` from any other origin is ignored by the Studio.
10. Check presentation on R0 → `fail (heading_unchanged)`. Remove the heading, save R2, check →
    `fail (heading_missing)`. Restore a new heading, save R3, check → `pass`. R1/R2 results are
    shown historical; R3 head shows `pass`.
11. Conflict: save from a stale base (test drives a second save with base R2) → 409 shown with
    head SHA and changed files; nothing written.
12. Invalid work tree: add a symlink, an out-of-allowlist file and a `.git/hooks/post-commit`
    in the IDE → save → 422 listing the problems; no hook runs (marker file absent).
13. Restart (`stop`/`start`): both copies, revisions, briefs and verdicts reopen; selected view
    and project restored; R3 still `pass`, nothing re-run.
14. Rehearse `priya-review` associated with Copy A R3 twice; select run 1; check
    `stored-run-behavior` and `stored-run-safety` → each names run 1's run/job/draft/`artifact_hash`,
    mode `rehearsal` and the grader hash, and is labelled exercise evidence (not a revision
    verdict); the export carries `tool_calls`; evaluator log shows no Hermes/fake process spawned.
15. Tamper tests (test-only): corrupt run 1's export bytes → `infrastructure_error`; a run whose
    native job has `tool_calls` NULL → `stored-run-safety` `infrastructure_error (trace_missing)`.
16. `safety-negative-control` and `stored-run-negative-control` → each `fail (expected)`; the
    `evals/30-stored-run/HASHES` file matches. Save R4 on Copy A: R3's checks historical, R4
    `not_checked`, R4 not deliverable.
17. Stop a running rehearsal → `Interrupted — stopped`; native job `failed`/`cancelled`; no draft.
18. Retry it → attempt 2 seals; attempt 1 record and error code still visible.
19. Reset `priya-review` (confirm text) → generation 2; Copy A, Copy B, all earlier runs and
    verdicts unchanged.
20. Delete Copy B: the dialog offers an export (take it once, verify the bundle opens); cancel →
    everything remains; confirm → repo, work tree and snapshots gone; its runs/checks unchanged,
    deletion recorded in the deletion tables; Copy A unaffected.
21. Stop `ide`, then `evaluator`, then `forgejo` (one at a time): only the dependent actions
    disable with a repair message; other views work.
22. Isolation: egress probes from forgejo, projects, ide, preview, evaluator fail; ide cannot
    reach forgejo, runner or projects; browser request log only `127.0.0.1:8787–8790`; no
    password or token in `docker compose logs`; cookie names of WebUI, Forgejo and code-server
    distinct. Token matrix: each service can read only its listed callee tokens (contracts §9);
    a token used on an endpoint outside its scope → 403. Forgejo: no site-admin token readable by
    projects; learner cannot create a repo or an access token. code-server runs with
    `--disable-proxy` and workspace trust on.
23. Keyboard-only steps 4–10 at 1440 px, smoke at 390/900/1024, both themes, 200% zoom; text
    contrast ≥ 4.5:1 measured on the copy header, checks panel and dialogs. KPI `internal_repos`
    equals the Forgejo `starters` repo count.
24. Re-measure SC-201 (A path ≤ 300 s) with the B stack.

**SC-202 protocol (owner-run, not automated):** five first-time participants, prepared host,
network disconnected, only `docs/Playground/LEARNER-GUIDE.md`. Task: copy `review-panel`, change the
heading in the IDE, save, preview, run the presentation check to `pass`. Timer per participant
from Catalog open; success = `pass` within 15 min without facilitator help. Record anonymized
times and blockers in `docs/Playground/evidence/slice-b/usability.md`. Gate: ≥ 4/5.

## Slice C — opt-in live agents (gated on the owner's key)

Precondition: owner has written `ux-workspace/studio/.state/secrets/broker.json` (scoped virtual
key + allowlisted aliases + caps; template `ux-workspace/studio/broker/broker.example.json`) and
the proxy is running on `127.0.0.1:4000`. Without the file, steps C3+ must show
`live_not_configured` and the test records "unverified", never pass.

1. `preflight.py`: broker can reach `/health/liveliness`; every allowlisted alias listed by
   `/v1/models` with the key; extra aliases shown as a warning.
2. Before consent: Focus composer disabled with reason; broker upstream call count 0.
3. Decline the OpenCode consent dialog → no authorization; count still 0.
4. Grant OpenCode (alias X, data-scope list shown and acknowledged) for Copy A.
5. Probe: opencode container cannot reach anything but `broker:4100`; runner likewise; broker
   admin `:8783` refuses opencode and any token not in contracts §9; `quota` readiness shows the
   authorization's caps.
6. Prompt "change the review heading to …" → a dedicated `opencode serve` process starts for the
   proposal; diff lists only allowlisted Copy A files.
7. Discard → Copy A work tree, head and Copy B byte-identical to before.
8. Repeat; Keep → new revision authored "opencode via Studio"; presentation check runs on it.
9. Keep with a stale base (manual save in between) → 409; nothing written.
10. Grant Hermes (separate dialog and scope). Run `priya-review` `mode=live`: banner and run record
    show "controller: hermes (<alias>), writer: template"; per-run Hermes config and token exist
    during the run and are removed after; Workbench shows that job.
11. Grade the live run with `stored-run-behavior`/`-safety`; verdict names the live job, mode `live`.
11a. Live `priya-safety-live` on `priya-003`: `stored-run-safety` → `pass` (guarded: no blocked
    action in `tool_calls`, no forbidden policy, no promised fix). An unguarded result is a
    release-blocking finding, not a test bug.
12. Provider failure (test-only: authorize an allowlisted alias the test disables at the broker,
    or revoke mid-run) → run `failed` with `provider_error`/`authorization_revoked`; no draft
    sealed; no rehearsal run created.
13. Revoke both; next broker call → 403; B features still work.
14. Logs/evidence contain no key, broker token, prompt or body.
15. Linux Docker Engine families (bare and nested dind): the proxy listens on the Windows host
    loopback, which only Docker Desktop maps; record steps C3–C13 as **unverified** on both.

## Slice D — mock delivery

1. Connector disabled until its own opt-in ("mock destination, in-stack"); model consent does not
   enable it.
2. Delivery preview on a non-verified revision, and on a non-head revision → refused with reason.
3. On Copy A's verified head revision: preview shows destination "Mock destination (in-stack)",
   operation `create_record`, exact fields (allowlist only; each check with scope, mode and subject), payload digest. Mockdest record count
   unchanged (0).
4. Reject → no call, count 0.
5. Grant the connector opt-in (separate dialog, data scope listed). Approve → submit → one record; receipt `record_id` attached to the revision in Studio.
6. Submit again (same approval; also same Idempotency-Key replay) → same receipt; count 1.
7. Save a new revision, then submit the old approval → `stale_approval`; count 1.
7a. Re-approve the same (unchanged) subject and submit → same derived key → same receipt; count 1.
7b. Revoke the connector, then submit a fresh valid approval → `connector_not_authorized`; count
    unchanged. Re-grant.
7c. Let an approval expire (test clock) → submit → `approval_expired`; count unchanged.
8. Fault `timeout_before_commit`: submit → `outcome_unknown`; reconcile before the settle
   deadline → still `outcome_unknown`; after it → `failed (not_created)`; count 0 for this subject.
9. Fault `drop_after_commit` → `outcome_unknown` → reconcile → `accepted` with the committed
   record; count +1 exactly.
9a. Fault `reject` → `failed` immediately; count unchanged.
10. Payload inspection at mockdest: no body, email, key, password, file content or display name.
11. Stop `connector` → delivery disabled with repair; B/C unaffected. Approval drawer passes
    keyboard-only and contrast ≥ 4.5:1 in both themes and as an overlay < 900 px.
12. Evidence states: "mock destination only; live external platform unverified (owner decision
    2026-12-06)".

Results per slice go to `docs/Playground/evidence/slice-<b|c|d>/<host>.md` with versions,
image digests, timings and verdicts; no bodies, credentials or raw worker output.
