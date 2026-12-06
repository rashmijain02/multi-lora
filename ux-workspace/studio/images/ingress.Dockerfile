# AetherWorks Studio ingress (research R8, R12): fixed TCP forwards from a constant table,
# 8787->review:8787, 8788->forgejo:3000, 8789->ide:8080, 8790->preview:8790.
# Build context: ux-workspace/studio (allowlist in ux-workspace/studio/.dockerignore).
# Stdlib only; no packages are installed. Base pinned to an exact tag; its digest is recorded in
# the release inventory by scripts/prepare.py.
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY images/ingress.py /opt/ingress/ingress.py
USER 65532:65532
EXPOSE 8787 8788 8789 8790
ENTRYPOINT ["python", "-I", "/opt/ingress/ingress.py"]
