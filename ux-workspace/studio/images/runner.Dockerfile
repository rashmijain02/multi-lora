# AetherWorks Studio runner image: Workshop 4 (PersonaDesk) + runner service + real Hermes.
#
# Slice C (T-C12, research R20): Python 3.14 with external/hermes-agent installed offline, so a
# live run (contracts §18) can drive the real `hermes` through the model broker. Rehearsal runs
# are unchanged: the same runner service and Workshop 4 package, with scripts/fake_hermes.py as
# the deterministic controller.
#
# Build context: ux-workspace/studio/.state/build/runner (staged by scripts/prepare.py from an
# explicit allowlist; repository-shaped tree under /opt/studio; slice C adds
# workshops/040-personal-agent-multilora/scripts/setup_hermes.py). Named build contexts:
#   wheelhouse   ux-workspace/studio/.state/wheelhouse/runner-py314, written by
#                scripts/build_runner_wheelhouse.py: hermes-requirements.txt (uv.lock export of
#                Hermes core dependencies, hashes kept), build-requirements.txt (setuptools +
#                wheel, hash-pinned) and the wheels. Workshop 4's own runtime dependencies
#                (requests, ruamel.yaml) are satisfied by Hermes's pins; the helper checks it.
#                The Hermes export is uv's complete locked closure including uv.lock's
#                override-dependencies, so it installs with --no-deps (pip's resolver, and
#                `pip check`, would reject those overrides; upstream's PM accepts them).
#   hermes-src   external/hermes-agent (its own .dockerignore applies). Hermes refuses wheel
#                builds outside Nix, so it is installed editable from a root-owned, read-only
#                copy at /opt/hermes.
# No package index is used and nothing is installed at runtime.
#
# The container user studio-runner (UID 10103) is the PersonaDesk operator named in the fixed
# config/operators.json (images/operators.json); the learner's own operators file never ships.
#
# Slice B (T-B32a): the runner is a callee. It writes its inbound tokens into its own
# runner-secret volume (runner-secret/<caller>/inbound-token-<caller>, contracts §9) and its
# sealed-run exports into run-exports. Slice A's control-secret token is read once, read-only,
# as the migration source for runner-secret/control/inbound-token-control.
#
# Slice C: per-run Hermes homes live in the hermes-home volume (/var/lib/studio/hermes-home,
# 0700, runner only); each holds one run's broker token and is deleted after the run. The
# runner's token for the broker admin API is mounted read-only by Compose
# (STUDIO_BROKER_TOKEN_FILE); live runs stay disabled until STUDIO_BROKER_URL is set.
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 LANG=C.UTF-8

RUN groupadd -g 10103 studio-runner \
    && useradd -u 10103 -g 10103 -M -d /nonexistent -s /usr/sbin/nologin studio-runner

COPY --chown=root:root . /opt/studio/

ARG WORKSHOP=/opt/studio/workshops/040-personal-agent-multilora
RUN --mount=type=bind,from=wheelhouse,target=/wheels \
    --mount=type=bind,from=hermes-src,target=/src/hermes \
    set -eu; \
    python -m venv /opt/venv; \
    /opt/venv/bin/pip install --no-index --find-links /wheels --require-hashes --no-deps \
        -r /wheels/hermes-requirements.txt; \
    /opt/venv/bin/pip install --no-index --find-links /wheels --require-hashes \
        -r /wheels/build-requirements.txt; \
    mkdir -p /opt/hermes; \
    cp -a /src/hermes/. /opt/hermes/; \
    rm -rf /opt/hermes/tests /opt/hermes/tests-js /opt/hermes/website /opt/hermes/apps \
        /opt/hermes/ui-tui /opt/hermes/web /opt/hermes/nix /opt/hermes/.github; \
    test -f /opt/hermes/README.md || touch /opt/hermes/README.md; \
    /opt/venv/bin/pip install --no-index --no-deps --no-build-isolation -e /opt/hermes; \
    cp -a "$WORKSHOP" /tmp/pd-build; \
    /opt/venv/bin/pip install --no-index --no-deps --no-build-isolation /tmp/pd-build; \
    rm -rf /tmp/pd-build /opt/hermes/build /opt/hermes/*.egg-info; \
    /opt/venv/bin/python -I -c "import requests, ruamel.yaml, hermes_plugin, hermes_cli.main"; \
    /opt/venv/bin/pip uninstall -y setuptools wheel pip; \
    chmod -R a+rX,go-w /opt/hermes; \
    test -x /opt/venv/bin/personadesk; \
    test -x /opt/venv/bin/hermes; \
    HERMES_HOME=/tmp/hermes-smoke HOME=/tmp/hermes-smoke /opt/venv/bin/hermes config path; \
    rm -rf /tmp/hermes-smoke

RUN set -eu; \
    chmod -R a+rX,go-w /opt/studio; \
    install -d -o 10103 -g 10103 -m 0755 /var/lib/studio/personadesk-state \
        /var/lib/studio/personadesk-state/artifacts \
        /var/lib/studio/personadesk-state/artifacts/locks /var/lib/studio/playground-state \
        /var/lib/studio/run-exports; \
    install -d -o 10103 -g 10103 -m 0700 /var/lib/studio/hermes-home; \
    install -d -o 10103 -g 10103 -m 0700 /run/studio/runner-secret /run/studio/control-secret; \
    install -d -o root -g root -m 0755 /opt/studio/release; \
    ln -s /var/lib/studio/personadesk-state/artifacts "$WORKSHOP/artifacts"

ENV PATH=/opt/venv/bin:$PATH \
    STUDIO_WORKSHOP_ROOT=/opt/studio/workshops/040-personal-agent-multilora \
    STUDIO_PERSONADESK_DB=/var/lib/studio/personadesk-state/pd-priya.db \
    STUDIO_LEDGER_DB=/var/lib/studio/playground-state/ledger.sqlite3 \
    STUDIO_RUNNER_SECRET_DIR=/run/studio/runner-secret \
    STUDIO_LEGACY_SERVICE_TOKEN_FILE=/run/studio/control-secret/service-token \
    STUDIO_RUN_EXPORTS_DIR=/var/lib/studio/run-exports \
    STUDIO_RELEASE_INVENTORY=/opt/studio/release/inventory.json \
    STUDIO_HERMES_HOME_ROOT=/var/lib/studio/hermes-home \
    STUDIO_LIVE_HERMES_BIN=/opt/venv/bin/hermes \
    STUDIO_OPERATOR=studio-runner \
    STUDIO_RUNNER_HOST=0.0.0.0 \
    STUDIO_RUNNER_PORT=8780

USER 10103:10103
WORKDIR /opt/studio/workshops/040-personal-agent-multilora
EXPOSE 8780
ENTRYPOINT ["/opt/venv/bin/python", "-E", "-s", "-u", "/opt/studio/ux-workspace/studio/images/runner_entrypoint.py"]
