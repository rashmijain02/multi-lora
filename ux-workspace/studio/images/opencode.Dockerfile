# AetherWorks Studio OpenCode image (contracts §17; research R19; T-C10).
# A small supervisor (opencode/supervisor.py) starts one `opencode serve` per proposal with
# cwd = agent-workspace/<proposal_id> and that proposal's broker token; config
# opencode/opencode.json ("update": "disable", the broker as the only provider).
#
# Build context: ux-workspace/studio; allowlist in images/opencode.Dockerfile.dockerignore.
# The OpenCode 2.3.2 release tarball and the release SHA256SUMS are downloaded at prepare time
# into .state/vendor/opencode-2.3.2/ (git-ignored) and verified twice: here against the pinned
# hash of SHA256SUMS and against the tarball's line in it. Nothing is downloaded by this build
# except the base distribution's ripgrep package (OpenCode's glob/grep tools need `rg`; without
# it OpenCode tries to fetch ripgrep from GitHub at runtime, which has no route here).
#
# Runtime: user 1001 (group 1000 = the projects service's group, so the agent can edit the
# group-writable proposal workspace and the projects service can read/remove what it writes;
# the supervisor runs with umask 002). Networks agent-net + model-net only (no egress route).
# Mounts only agent-workspace and the opencode-secret volume.

FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS verify
ARG OPENCODE_VERSION=2.3.2
ARG OPENCODE_ASSET=opencode-linux-x64.tar.gz
ARG OPENCODE_SUMS_SHA256=e048092ace7fe33004c526100df2b10c258269ba460de6e2b17ff52b718d95ad
ARG OPENCODE_TARBALL_SHA256=563b5d663637226b6e3bb4bb6803281bc39b0d2cd88db06d674b6420aab009b0
COPY .state/vendor/opencode-2.3.2/SHA256SUMS .state/vendor/opencode-2.3.2/opencode-linux-x64.tar.gz /vendor/
RUN set -eu; \
    cd /vendor; \
    echo "${OPENCODE_SUMS_SHA256}  SHA256SUMS" | sha256sum -c -; \
    grep -E "^[0-9a-f]{64}  ${OPENCODE_ASSET}\$" SHA256SUMS > asset.sum; \
    test "$(wc -l < asset.sum)" -eq 1; \
    test "$(cut -d' ' -f1 asset.sum)" = "${OPENCODE_TARBALL_SHA256}"; \
    sha256sum -c asset.sum; \
    mkdir /out; \
    tar -xzf "${OPENCODE_ASSET}" -C /out opencode; \
    chmod 0755 /out/opencode

FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LANG=C.UTF-8

RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends ripgrep; \
    rm -rf /var/lib/apt/lists/*; \
    rg --version | head -1 > /opt/ripgrep-version.txt; \
    groupadd -g 1000 studio-projects; \
    useradd -u 1001 -g 1000 -M -d /nonexistent -s /usr/sbin/nologin studio-opencode

COPY --from=verify --chown=root:root /out/opencode /opt/opencode/bin/opencode
COPY --chown=root:root opencode/supervisor.py opencode/opencode.json /opt/studio/ux-workspace/studio/opencode/
COPY --chown=root:root control/service_auth.py /opt/studio/ux-workspace/studio/control/service_auth.py
COPY --chown=root:root images/healthcheck.py /opt/studio/ux-workspace/studio/images/healthcheck.py

RUN set -eu; \
    chmod -R a+rX,go-w /opt/studio /opt/opencode; \
    HOME=/tmp /opt/opencode/bin/opencode --version | tee /opt/opencode/version.txt; \
    grep -qx "opencode v2.3.2" /opt/opencode/version.txt; \
    rm -rf /tmp/* /tmp/.[!.]* 2>/dev/null || true; \
    install -d -o 1001 -g 1000 -m 2775 /var/lib/studio/agent-workspace; \
    install -d -o 1001 -g 1000 -m 0700 /run/studio/opencode-secret /run/opencode-state; \
    python -I -c "import sys; sys.path[:0] = ['/opt/studio/ux-workspace/studio/opencode', \
'/opt/studio/ux-workspace/studio/control']; import supervisor"

ENV STUDIO_OPENCODE_HOST=0.0.0.0 \
    STUDIO_OPENCODE_PORT=8786 \
    STUDIO_AGENT_WORKSPACE=/var/lib/studio/agent-workspace \
    STUDIO_OPENCODE_STATE=/run/opencode-state \
    STUDIO_OPENCODE_SECRET_DIR=/run/studio/opencode-secret \
    STUDIO_OPENCODE_BIN=/opt/opencode/bin/opencode \
    STUDIO_OPENCODE_VERSION=2.3.2 \
    STUDIO_BROKER_MODEL_URL=http://broker:4100/v1

USER 1001:1000
WORKDIR /opt/studio/ux-workspace/studio/opencode
EXPOSE 8786
ENTRYPOINT ["python", "-I", "-u", "/opt/studio/ux-workspace/studio/opencode/supervisor.py"]
