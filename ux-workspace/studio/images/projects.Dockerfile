# AetherWorks Studio projects service (contracts §9, §10, §11, §14; research R11; T-B17/T-B32).
# Copies, revisions, brief snapshots, previews and confirmed deletion; the only service that
# writes Forgejo (org-owner scoped token from forge-secret, read-only) and Git.
#
# Build context: ux-workspace/studio; allowlist in images/projects.Dockerfile.dockerignore
# (projects/*.py, control/service_auth.py, starters/review-panel/, images/healthcheck.py).
# Base pinned by digest; git comes from the base distribution's package index, which is used
# only while scripts/prepare.py builds this image (the version is recorded in the inventory).
# Nothing is installed at runtime.
#
# User 1000:1000 on purpose (UID alignment, T-B32):
#   * forge-secret is written by the rootless Forgejo (UID 1000, files 0400), read here;
#   * learner-projects is shared with the IDE (code-server user 1000), so the work trees this
#     service writes are the learner's own files (STUDIO_WORKTREE_OWNER=1000:1000 is a no-op
#     chown);
#   * its own inbound tokens (projects-secret, 0400) are granted to the control sidecar and the
#     evaluator by the secret-grant one-shot (group read).
# Git always runs with hooks disabled, no global/system config and an explicit git dir (gitops.py).
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LANG=C.UTF-8

RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends git; \
    rm -rf /var/lib/apt/lists/*; \
    git --version > /opt/git-version.txt; \
    groupadd -g 1000 studio-projects; \
    useradd -u 1000 -g 1000 -M -d /nonexistent -s /usr/sbin/nologin studio-projects

COPY --chown=root:root projects/ /opt/studio/ux-workspace/studio/projects/
COPY --chown=root:root control/service_auth.py /opt/studio/ux-workspace/studio/control/service_auth.py
COPY --chown=root:root starters/review-panel/ /opt/studio/ux-workspace/studio/starters/review-panel/
COPY --chown=root:root images/healthcheck.py /opt/studio/ux-workspace/studio/images/healthcheck.py

RUN set -eu; \
    chmod -R a+rX,go-w /opt/studio; \
    install -d -o 1000 -g 1000 -m 0755 /var/lib/studio/project-state \
        /var/lib/studio/project-git /var/lib/studio/revision-snapshots; \
    install -d -o 1000 -g 1000 -m 2775 /var/lib/studio/learner-projects; \
    install -d -o 1000 -g 1000 -m 0700 /run/studio/projects-secret; \
    install -d -o root -g root -m 0755 /run/studio/forge-secret /run/studio/evaluator-secret; \
    python -I -c "import sys; sys.path[:0] = ['/opt/studio/ux-workspace/studio/projects', \
'/opt/studio/ux-workspace/studio/control']; import project_service"

ENV STUDIO_PROJECTS_HOST=0.0.0.0 \
    STUDIO_PROJECTS_PORT=8781 \
    STUDIO_PROJECTS_DB=/var/lib/studio/project-state/projects.sqlite3 \
    STUDIO_PROJECT_GIT=/var/lib/studio/project-git \
    STUDIO_LEARNER_PROJECTS=/var/lib/studio/learner-projects \
    STUDIO_REVISION_SNAPSHOTS=/var/lib/studio/revision-snapshots \
    STUDIO_PROJECTS_SECRET_DIR=/run/studio/projects-secret \
    STUDIO_FORGE_SECRET_DIR=/run/studio/forge-secret

USER 1000:1000
WORKDIR /opt/studio/ux-workspace/studio/projects
EXPOSE 8781
ENTRYPOINT ["python", "-I", "-u", "/opt/studio/ux-workspace/studio/projects/project_service.py"]
