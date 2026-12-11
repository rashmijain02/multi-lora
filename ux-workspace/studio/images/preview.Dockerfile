# AetherWorks Studio preview server (contracts §11, research R15): serves immutable revision
# snapshots from the read-only revision-snapshots volume with a sandbox CSP and no cookies.
# Build context: ux-workspace/studio; allowlist in images/preview.Dockerfile.dockerignore.
# Stdlib only; no packages are installed. Same pinned base as the ingress (digest recorded in
# the release inventory by scripts/prepare.py).
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY preview/preview_server.py /opt/preview/preview_server.py
ENV STUDIO_PREVIEW_ROOT=/var/lib/studio/revision-snapshots
USER 65532:65532
EXPOSE 8790
ENTRYPOINT ["python", "-I", "/opt/preview/preview_server.py"]
