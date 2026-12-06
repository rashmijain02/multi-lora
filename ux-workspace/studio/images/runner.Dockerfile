# AetherWorks Studio runner image (T-A36): Workshop 2 (PersonaDesk) package + runner service.
#
# Build context: ux-workspace/studio/.state/build/runner (staged by scripts/prepare.py from an
# explicit allowlist; repository-shaped tree under /opt/studio). Named build context
# "wheelhouse": ux-workspace/studio/.state/wheelhouse/runner, holding the wheels exported from
# workshops/personal-agent-multilora/uv.lock (requirements.txt, with hashes) plus a pinned
# setuptools for the local package build (build-requirements.txt). No package index is used and
# nothing is installed at runtime.
#
# The container user studio-runner (UID 10103) is the PersonaDesk operator named in the fixed
# config/operators.json (images/operators.json); the learner's own operators file never ships.
#
# Slice B (T-B32a): the runner is a callee only. It writes its inbound tokens into its own
# runner-secret volume (runner-secret/<caller>/inbound-token-<caller>, contracts §9) and its
# sealed-run exports into run-exports. Slice A's control-secret token is read once, read-only,
# as the migration source for runner-secret/control/inbound-token-control.
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 LANG=C.UTF-8

RUN groupadd -g 10103 studio-runner \
    && useradd -u 10103 -g 10103 -M -d /nonexistent -s /usr/sbin/nologin studio-runner

COPY --chown=root:root . /opt/studio/

ARG WORKSHOP=/opt/studio/workshops/personal-agent-multilora
RUN --mount=type=bind,from=wheelhouse,target=/wheels \
    set -eu; \
    python -m venv /opt/venv; \
    /opt/venv/bin/pip install --no-index --find-links /wheels --require-hashes \
        -r /wheels/requirements.txt; \
    /opt/venv/bin/pip install --no-index --find-links /wheels --require-hashes \
        -r /wheels/build-requirements.txt; \
    cp -a "$WORKSHOP" /tmp/pd-build; \
    /opt/venv/bin/pip install --no-index --no-deps --no-build-isolation /tmp/pd-build; \
    rm -rf /tmp/pd-build; \
    /opt/venv/bin/pip uninstall -y setuptools pip; \
    test -x /opt/venv/bin/personadesk

RUN set -eu; \
    chmod -R a+rX,go-w /opt/studio; \
    install -d -o 10103 -g 10103 -m 0755 /var/lib/studio/personadesk-state \
        /var/lib/studio/personadesk-state/artifacts \
        /var/lib/studio/personadesk-state/artifacts/locks /var/lib/studio/playground-state \
        /var/lib/studio/run-exports; \
    install -d -o 10103 -g 10103 -m 0700 /run/studio/runner-secret /run/studio/control-secret; \
    install -d -o root -g root -m 0755 /opt/studio/release; \
    ln -s /var/lib/studio/personadesk-state/artifacts "$WORKSHOP/artifacts"

ENV PATH=/opt/venv/bin:$PATH \
    STUDIO_WORKSHOP_ROOT=/opt/studio/workshops/personal-agent-multilora \
    STUDIO_PERSONADESK_DB=/var/lib/studio/personadesk-state/pd-priya.db \
    STUDIO_LEDGER_DB=/var/lib/studio/playground-state/ledger.sqlite3 \
    STUDIO_RUNNER_SECRET_DIR=/run/studio/runner-secret \
    STUDIO_LEGACY_SERVICE_TOKEN_FILE=/run/studio/control-secret/service-token \
    STUDIO_RUN_EXPORTS_DIR=/var/lib/studio/run-exports \
    STUDIO_RELEASE_INVENTORY=/opt/studio/release/inventory.json \
    STUDIO_OPERATOR=studio-runner \
    STUDIO_RUNNER_HOST=0.0.0.0 \
    STUDIO_RUNNER_PORT=8780

USER 10103:10103
WORKDIR /opt/studio/workshops/personal-agent-multilora
EXPOSE 8780
ENTRYPOINT ["/opt/venv/bin/python", "-E", "-s", "-u", "/opt/studio/ux-workspace/studio/images/runner_entrypoint.py"]
