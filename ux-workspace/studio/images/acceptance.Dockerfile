# Acceptance harness for slice A (T-A01): pinned Playwright Python image + pytest.
# Build context: ux-workspace/studio (allowlist in ux-workspace/studio/.dockerignore). The build
# never contacts a package index: wheels come from the "wheelhouse" build context
# (ux-workspace/studio/.state/wheelhouse/acceptance, git-ignored), filled during the
# owner-approved online preparation (scripts/prepare.py, T-A38) by `pip download` of
# acceptance/requirements.txt inside the pinned Python base image.
# The base image ships the browsers (/ms-playwright, chromium-1200) but not the Python package.
# The harness runs as studio-learner, UID 10100 = the review image's hermes-webui, because it
# reads the generated WebUI password (mode 0600) from the read-only webui-state mount, as
# scripts/show_login.py does for a human learner.
FROM mcr.microsoft.com/playwright/python:v1.57.0-noble@sha256:3de745b23fc4b33fccbcb3f592ee52dd5c80ce79f19f839c825ce23364e403c1
COPY acceptance/requirements.txt /opt/acceptance/requirements.txt
RUN --mount=type=bind,from=wheelhouse,target=/wheels \
    python3 -m pip install --no-index --find-links /wheels --break-system-packages \
        --no-cache-dir -r /opt/acceptance/requirements.txt
COPY acceptance/ /opt/acceptance/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -u 10100 -m -s /usr/sbin/nologin studio-learner
USER studio-learner
WORKDIR /opt/acceptance
ENTRYPOINT ["python3", "-m", "pytest", "-p", "no:cacheprovider", "-rA", "test_slice_a.py"]
