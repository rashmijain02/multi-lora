# AetherWorks Studio evaluator (contracts §9, §12, §15; research R16; T-B24/T-B32).
# Owns every check and verdict: presentation check on frozen revision snapshots, stored-run
# Vally checks on sealed run exports, and both negative controls.
#
# Build context: ux-workspace/studio/.state/build/evaluator, staged by scripts/prepare.py from an
# explicit allowlist (repository-shaped tree):
#   ux-workspace/studio/evaluator/*.py, ux-workspace/studio/images/{healthcheck,sqlite_holder}.py
#   workshops/070-agent-evals-vally/{package.json, package-lock.json, scripts/vally.mjs, evals/,
#     graders/check-draft.mjs, hidden/priya.expected.json, vally-hermes-executor/{package.json,src/}}
# Workshop 7's npm dependencies (Vally 0.20.0) are installed with `npm ci` from its lockfile in
# the "w6deps" stage, which is the only step that uses the npm registry and runs only while
# scripts/prepare.py builds this image (no install scripts are run). Nothing is installed at
# runtime; the evaluator only ever starts npm with a fixed script name (eval:stored:behavior,
# eval:stored:safety, eval:stored:control, eval:safety:control), and Workshop 7's
# scripts/vally.mjs turns Vally telemetry off.
#
# Runtime = the pinned Python base plus the node/npm binaries of the pinned Node 22 image (both
# Debian 13; node needs only libstdc++/libgcc_s, present in the Python base).
#
# Grader assets are root-owned and read-only (and the container root filesystem is read-only):
# the hash-locked evals/30-stored-run files, graders/check-draft.mjs and the hidden key cannot be
# changed by the evaluator, the learner or any other service (constitution IV).
# User studio-eval, UID/GID 10104: owns evaluation-state and evaluator-secret; reads the runner's
# and projects' evaluator tokens through group 10104 (secret-grant one-shot).
FROM node:22.23.5-trixie-slim@sha256:f0960f8dc047f358e3fb428f36ccba21732194fa5f0cac849f401e63e62fb9e6 AS node

FROM node AS w6deps
WORKDIR /opt/studio/workshops/070-agent-evals-vally
COPY workshops/070-agent-evals-vally/package.json workshops/070-agent-evals-vally/package-lock.json ./
COPY workshops/070-agent-evals-vally/vally-hermes-executor/ ./vally-hermes-executor/
RUN set -eu; \
    npm ci --ignore-scripts --no-audit --no-fund --include=dev; \
    test -d node_modules/@microsoft/vally-cli; \
    test "$(node -p 'require("@microsoft/vally-cli/package.json").version')" = 0.20.0; \
    rm -rf /root/.npm

FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LANG=C.UTF-8

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN set -eu; \
    ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm; \
    node --version; npm --version; \
    groupadd -g 10104 studio-eval; \
    useradd -u 10104 -g 10104 -M -d /nonexistent -s /usr/sbin/nologin studio-eval

COPY --chown=root:root . /opt/studio/
COPY --from=w6deps --chown=root:root /opt/studio/workshops/070-agent-evals-vally/node_modules \
    /opt/studio/workshops/070-agent-evals-vally/node_modules

RUN set -eu; \
    chmod -R a+rX,go-w /opt/studio; \
    find /opt/studio/workshops/070-agent-evals-vally -path '*/node_modules' -prune -o -type f \
        -exec chmod 0444 {} +; \
    install -d -o 10104 -g 10104 -m 0755 /var/lib/studio/evaluation-state; \
    install -d -o 10104 -g 10104 -m 0700 /run/studio/evaluator-secret; \
    install -d -o root -g root -m 0755 /run/studio/runner-secret /run/studio/projects-secret; \
    cd /opt/studio/workshops/070-agent-evals-vally; \
    python -I -c "import sys; sys.path.insert(0, '/opt/studio/ux-workspace/studio/evaluator'); \
import stored_run as SR; from pathlib import Path; bad = SR.verify_locked_hashes(Path('.')); \
sys.exit('hash-locked Workshop 7 files differ: %s' % bad if bad else 0)"

ENV STUDIO_EVALUATOR_HOST=0.0.0.0 \
    STUDIO_EVALUATOR_PORT=8782 \
    STUDIO_EVALUATION_DB=/var/lib/studio/evaluation-state/evaluations.sqlite3 \
    STUDIO_EVALUATOR_SECRET_DIR=/run/studio/evaluator-secret \
    STUDIO_REVISION_SNAPSHOTS=/var/lib/studio/revision-snapshots \
    STUDIO_RUN_EXPORTS_DIR=/var/lib/studio/run-exports \
    STUDIO_WORKSHOP6=/opt/studio/workshops/070-agent-evals-vally \
    STUDIO_NPM_BIN=/usr/local/bin/npm \
    HOME=/tmp \
    VALLY_TELEMETRY_OPTOUT=1 \
    NO_UPDATE_NOTIFIER=1

USER 10104:10104
WORKDIR /opt/studio/workshops/070-agent-evals-vally
EXPOSE 8782
# images/sqlite_holder.py keeps the WAL index of the evaluation ledger alive for read-only
# readers (acceptance harness), as images/runner_entrypoint.py does for the runner.
ENTRYPOINT ["python", "-I", "-u", "/opt/studio/ux-workspace/studio/images/sqlite_holder.py", \
            "--db", "/var/lib/studio/evaluation-state/evaluations.sqlite3", "--", \
            "python", "-I", "-u", "/opt/studio/ux-workspace/studio/evaluator/evaluator_service.py"]
