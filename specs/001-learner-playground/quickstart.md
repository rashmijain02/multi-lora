# Planned validation quickstart

**Not runnable in this checkout yet.** This guide specifies acceptance for the proposed
[plan](plan.md), not evidence of an existing Docker stack. Preparation commands/images and
the curated runner/editor must be implemented and reviewed first.

## Preparation and host prerequisites

One learner, Docker Compose v2, Linux containers and browser. Support targets are Windows
Docker Desktop and Linux Docker Engine. Exact supported versions, RAM/disk floors, image
sizes and CPU architectures must be measured and published in `docs/Playground/` before
release. No host Python/Node/uv/npm/Git credentials, GPU or model keys on prepared startup.

Online preparation must resolve pinned submodules/dependencies, build or load approved
redistributable images, include all browser assets/fixtures/policies/docs and acceptance
browser binaries, and create an image-digest/lock/source/license inventory. No runtime install,
model download or registry pull. Preparing a new release may require network; restarting
the prepared release must not.

## Slice A learner acceptance

Commands below start at the repository/release root. Paths are proposed; do not execute
them until the corresponding Compose release exists. Never use `down -v` for stop/reset.

```powershell
# After preparation, with external network disconnected
docker compose -f ux-workspace\playground\compose.yaml up -d --pull never --no-build
docker compose -f ux-workspace\playground\compose.yaml ps
```

POSIX equivalent from the same root:

```sh
docker compose -f ux-workspace/playground/compose.yaml up -d --pull never --no-build
docker compose -f ux-workspace/playground/compose.yaml ps
```

1. Start timer at `up`. Open `http://127.0.0.1:8787`. Sign in using the local operator
   credential retrieval instruction supplied by the implemented release.
2. Grant Hub and Workbench sidecar proxy consent. Confirm "rehearsal / deterministic
   worker / template writer"; live unavailable without opt-in. A authoring/evaluation
   readiness remains unavailable until B, not misleadingly ready.
3. Browse Hub docs and prefill a prompt. No job has been started. Unpackaged/planned
   entries cannot launch.
4. Choose PersonaDesk support review and explicitly Run `priya-001`. Record generated run
   and job IDs; open exact run in read-only Workbench.
5. Within **300 seconds** from start, inspect canonical draft and policy evidence:
   Priya ownership, awaiting review, template writer, KI-2211, ESC-PRIYA-001, no promised
   fix date, next update `2026-10-20T19:00:00+00:00`, fixture/policy hashes, blocked send.
   Timer includes scripted login/consent/run, excludes initial preparation downloads.
6. Run a second time: distinct run/job IDs, same substantive draft and policy hashes.
   Replaying first request's transport key creates no additional run/job.
7. No approve/send/shell control appears in Workbench; no SMTP or external mailbox is
   needed. Any execution/policy failure is explicit, not a simulated pass.

## Persistence and recovery

```powershell
# Preserve volumes and saved results
docker compose -f ux-workspace\playground\compose.yaml stop
docker compose -f ux-workspace\playground\compose.yaml up -d --pull never --no-build
```

Reopen exact saved run: same job/draft/hash/body. Use the implemented scoped rehearsal-reset
action to create a new generation; saved evidence and other projects remain untouched.
Do not delete Docker volumes to reset fixtures.

Acceptance harness must exercise interrupted initialization, worker timeout/no-result/no-draft,
runner death and busy requests. It reports failed/interrupted and requires explicit retry;
persisted partial draft alone is not success. Missing local image, occupied ingress port or
insufficient storage produces an actionable preparation/start failure without overwriting state.

## Automated first-slice release test

Build a prepared acceptance-harness image and isolated Compose project; its browser/dependencies
must already be local. The implementation should supply one documented harness invocation,
not require host test tooling. It must execute actual PersonaDesk worker creation/storage
and real browser Workbench rendering; the current portal smoke's manually inserted drafts
are not a substitute.

Assertions:

- selected run/job/draft/hash agree between ledger, native DB, protected API and visible DOM;
- timing <=300 seconds on both supported host families, with recorded resources/versions;
- no external DNS/connect attempts by browser/app services; no model keys/GPU;
- no-login/no-consent/cross-site/CSRF/cross-persona/sidecar-write/unknown-action rejection;
- browsing/prefill creates no jobs; transport replay and busy handling do not duplicate work;
- read-only DB/WAL/shm access works after restart under actual Linux volume permissions;
- stop/start/reset preserves exact evidence and unrelated project state;
- no services reachable from another host; zero mail delivery;
- redacted diagnostics contain no keys, raw mail, prompts, hidden keys or worker tokens.

Record sanitized results under `docs/Playground/`. A failing assertion blocks A acceptance.
Do not label the complete feature delivered because A passes.

## B: offline authoring and independent checks

Create two named copies; edit title in one using browser only; save/preview that revision.
Original and other copy stay unchanged. Break a check, observe failed revision, fix/save
and check again. Old verdict stays historical; new ungraded revision begins not run.
Restart/reset one rehearsal: both copies/revisions and saved evidence survive.

Run protected Vally program graders against the **selected stored draft** and expected
unsafe negative control. Result identifies original run/draft/hash and protected grader.
Expected negative-control failure is successful sensitivity evidence; unexpected pass blocks
release. A UI title check is not a model-quality measurement. Four of five first-time
learners must finish copy/edit/preview/check in 15 minutes without facilitation.

## C: separate live gate

Only after explicit provider/endpoint/data-scope approval: OpenCode edits chosen learner
copy, learner inspects/retains/discards diff, real Hermes runs synthetic persona job, Vally
independently grades its exact stored output. Record actual agent/provider versions and
controller/writer provenance separately. Revoke/break provider: preserve work, report live
failure, and complete manual rehearsal path without silently simulating live success.

Planning stops here for owner review. No tasks, implementation or commits are included.
