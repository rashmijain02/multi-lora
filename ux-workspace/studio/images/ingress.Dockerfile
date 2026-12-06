# AetherWorks Studio ingress (research R8): fixed TCP forward to review:8787.
# Build context: ux-workspace/studio (allowlist in ux-workspace/studio/.dockerignore).
# Stdlib only; no packages are installed. Base pinned to an exact tag; its digest is recorded in
# the release inventory by scripts/prepare.py.
FROM python:3.12.16-slim
COPY images/ingress.py /opt/ingress/ingress.py
USER 65532:65532
EXPOSE 8787
ENTRYPOINT ["python", "-I", "/opt/ingress/ingress.py"]
