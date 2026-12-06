# AetherWorks Studio review image (T-A36): Hermes WebUI + Workshop Hub sidecar + Workbench
# sidecar + Studio control sidecar, started in order by images/review_supervisor.py.
#
# Build context: ux-workspace/studio/.state/build/review (staged by scripts/prepare.py from an
# explicit allowlist; repository-shaped tree under /opt/studio). Named build contexts:
#   wheelhouse  ux-workspace/studio/.state/wheelhouse/webui (hash-locked wheels)
#   vendor      ux-workspace/studio/.state/vendor/npm (npm tarballs of the browser assets WebUI
#               core loads from cdn.jsdelivr.net; integrity-checked by vendor_webui_assets.py)
# The build never contacts a package index or CDN, and nothing is installed at runtime. The
# WebUI source tree is not edited; only this image's copies of static/index.html, boot.js,
# ui.js and terminal.js are pointed at the vendored copies.
#
# UIDs: hermes-webui 10100, studio-hub 10101, studio-workbench 10102, studio-ctl 10103.
# studio-ctl shares its numeric UID with the runner image's studio-runner, so the 0400 service
# token the runner writes is readable here by the control sidecar only.
FROM python:3.12.16-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 LANG=C.UTF-8

RUN set -eu; \
    for spec in hermes-webui:10100 studio-hub:10101 studio-workbench:10102 studio-ctl:10103; do \
        name="${spec%%:*}"; id="${spec##*:}"; \
        groupadd -g "$id" "$name"; \
        useradd -u "$id" -g "$id" -M -d /nonexistent -s /usr/sbin/nologin "$name"; \
    done

RUN --mount=type=bind,from=wheelhouse,target=/wheels \
    python -m venv /opt/webui-venv \
    && /opt/webui-venv/bin/pip install --no-index --find-links /wheels --require-hashes \
        -r /wheels/requirements.lock.txt \
    && /opt/webui-venv/bin/pip uninstall -y pip

COPY --chown=root:root . /opt/studio/

RUN --mount=type=bind,from=vendor,target=/vendor \
    /opt/webui-venv/bin/python -I /opt/studio/ux-workspace/studio/images/vendor_webui_assets.py \
        /vendor /opt/studio/external/hermes-webui

RUN set -eu; \
    chmod -R a+rX,go-w /opt/studio; \
    install -d -o root -g root -m 0711 /var/lib/studio/webui-state; \
    install -d -o 10103 -g 10103 -m 0755 /var/lib/studio/personadesk-state; \
    install -d -o 10103 -g 10103 -m 0700 /run/studio/control-secret; \
    install -d -o root -g root -m 0755 /opt/studio/release; \
    touch /.within_container; \
    /opt/webui-venv/bin/python -I /opt/studio/ux-workspace/hub/hub_sidecar.py --check

ENV STUDIO_RUNNER_URL=http://runner:8780 \
    STUDIO_SERVICE_TOKEN_FILE=/run/studio/control-secret/service-token \
    STUDIO_RELEASE_INVENTORY=/opt/studio/release/inventory.json

EXPOSE 8787
ENTRYPOINT ["/opt/webui-venv/bin/python", "-E", "-s", "-u", "/opt/studio/ux-workspace/studio/images/review_supervisor.py"]
