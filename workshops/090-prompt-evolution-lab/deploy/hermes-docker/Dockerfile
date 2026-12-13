# syntax=docker/dockerfile:1
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 ReplyOps contributors
#
# ReplyOps on a real, self-hosted Hermes Agent (see docs/090-prompt-evolution-lab/HERMES_DOCKER.md).
# Build context: the repository root. Built by compose.yaml in this folder.
#
# Base: the Hermes Agent image built unchanged from the pinned external/hermes-agent
# submodule (compose service "hermes-agent-base"). Its Debian base is pinned by digest there,
# and uv and Python 3.14 come from Hermes' own sha-verified pm lock; nothing here adds a
# second toolchain authority.
#
# Added on top, all read-only for the runtime users:
#   /opt/multi-lora/workshops/040-personal-agent-multilora  PersonaDesk plugin (+ ReplyOps hooks)
#   /opt/multi-lora/workshops/090-prompt-evolution-lab      ReplyOps package, prompts, fixtures
#   /opt/replyops/venv   the lab's locked environment (uv.lock: DSPy 3.5.0, Faker, Presidio,
#                        spaCy en_core_web_sm). Kept OUT of Hermes' sealed /opt/hermes/.venv;
#                        `hermes replyops` reaches it through the plugin's replyops_python
#                        setting (replyops/worker.py).
#   /opt/hermes-webui    the WebUI fork with the ReplyOps extension, and /opt/webui/venv
#                        (Hermes' venv via a .pth plus hash-locked PyYAML).
#   operators alice, bob, carol: separate Linux users in the hermes group.

ARG HERMES_BASE=hermes_base
FROM ${HERMES_BASE}

USER root
ENV UV=/opt/hermes/tools/uv-0.13.5-linux-x64/uv \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1

# A Windows checkout with core.autocrlf=true gives the submodule's extensionless s6-overlay
# files (s6-rc.d/*/type, run, finish, cont-init.d/*) CRLF endings (its .gitattributes pins
# only *.sh and Dockerfile to LF), and s6-rc-compile then refuses to boot. Normalize them.
RUN find /etc/s6-overlay/s6-rc.d /etc/cont-init.d /opt/hermes/docker/s6-rc.d \
        /opt/hermes/docker/cont-init.d -type f -exec sed -i 's/\r$//' {} +

# socat: the loopback LiteLLM forwarder (see rootfs/etc/s6-overlay/s6-rc.d/litellm-forward).
RUN apt-get -o Acquire::Retries=3 update && \
    apt-get -o Acquire::Retries=3 install -y --no-install-recommends socat && \
    rm -rf /var/lib/apt/lists/* && \
    test -x "$UV"

# Operators: one Linux account each, primary group hermes (gid 10000). Each has a Hermes home
# of its own (/home/<user>/.hermes; Hermes keeps its install state and secrets owner-only), and
# all of them share the ReplyOps home /var/lib/replyops (hermes:hermes, set-group-ID 2770),
# which holds the registry and each profile's job ledger. ReplyOps takes the operator from the
# effective UID (replyops/identity.py); there is no other way to name one.
RUN for spec in alice:10001 bob:10002 carol:10003; do \
        name="${spec%%:*}"; uid="${spec##*:}"; \
        useradd -u "$uid" -g hermes -m -d "/home/$name" -s /bin/bash "$name"; \
    done

# 1) Locked lab environment. Copy the two project manifests and the lock first so the
#    dependency layer is cached across source edits.
WORKDIR /opt/multi-lora
COPY workshops/040-personal-agent-multilora/pyproject.toml workshops/040-personal-agent-multilora/
COPY workshops/090-prompt-evolution-lab/pyproject.toml workshops/090-prompt-evolution-lab/uv.lock \
     workshops/090-prompt-evolution-lab/
RUN UV_PROJECT_ENVIRONMENT=/opt/replyops/venv "$UV" sync --frozen \
        --python /usr/local/bin/python3 \
        --project workshops/090-prompt-evolution-lab \
        --no-install-project --no-install-package personadesk-workshop

# 2) Sources (read-only), then install the two local projects (editable) into the venv.
COPY --chmod=a+rX,go-w workshops/040-personal-agent-multilora/ workshops/040-personal-agent-multilora/
COPY --chmod=a+rX,go-w workshops/090-prompt-evolution-lab/ workshops/090-prompt-evolution-lab/
RUN UV_PROJECT_ENVIRONMENT=/opt/replyops/venv "$UV" sync --frozen \
        --python /usr/local/bin/python3 --project workshops/090-prompt-evolution-lab && \
    /opt/replyops/venv/bin/python -I -c "import dspy, faker, presidio_analyzer, spacy, \
en_core_web_sm, replyops.worker, hermes_plugin; print('replyops venv ok', dspy.__version__)" && \
    find /opt/replyops/venv /opt/multi-lora -name '*.egg-info' -prune -o -type d -exec chmod a+rx {} + && \
    rm -rf workshops/090-prompt-evolution-lab/config/operators.json

# 3) WebUI fork: its own small venv that sees the sealed Hermes venv through a .pth file.
COPY --chmod=a+rX,go-w external/hermes-webui/ /opt/hermes-webui/
COPY workshops/090-prompt-evolution-lab/deploy/hermes-docker/webui-requirements.txt /tmp/
RUN "$UV" venv /opt/webui/venv --python /usr/local/bin/python3 && \
    "$UV" pip install --python /opt/webui/venv/bin/python --require-hashes \
        -r /tmp/webui-requirements.txt && \
    site="$(/opt/webui/venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')" && \
    hsite="$(/opt/hermes/.venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')" && \
    echo "$hsite" > "$site/hermes-agent-venv.pth" && \
    /opt/webui/venv/bin/python -I -c "import yaml, cryptography, openai; print('webui venv ok')" && \
    rm /tmp/webui-requirements.txt

# 4) Wrappers, the forwarder service and the boot-time provisioning.
COPY --chmod=0755 workshops/090-prompt-evolution-lab/deploy/hermes-docker/rootfs/opt/replyops/bin/ \
     /opt/replyops/bin/
COPY workshops/090-prompt-evolution-lab/deploy/hermes-docker/rootfs/etc/s6-overlay/ \
     /etc/s6-overlay/
COPY --chmod=0755 workshops/090-prompt-evolution-lab/deploy/hermes-docker/rootfs/etc/cont-init.d/ \
     /etc/cont-init.d/
RUN chmod 0755 /etc/s6-overlay/s6-rc.d/litellm-forward/run && \
    mkdir -p /var/lib/replyops/state /var/lib/hermes-webui /data/hf-helpdesk && \
    chown -R hermes:hermes /var/lib/replyops && \
    chmod 2770 /var/lib/replyops /var/lib/replyops/state && \
    chown alice:hermes /var/lib/hermes-webui && chmod 0700 /var/lib/hermes-webui

# The operator wrapper (umask 0007 for the group-shared ReplyOps home; an operator's own Hermes
# home) is first on PATH, ahead of Hermes' own docker-exec shim, which it then calls.
ENV PATH="/opt/replyops/bin:${PATH}" \
    REPLYOPS_HOME=/var/lib/replyops \
    REPLYOPS_LITELLM_BASE=http://127.0.0.1:4000 \
    HERMES_WEBUI_AGENT_DIR=/opt/hermes \
    HERMES_WEBUI_PYTHON=/opt/webui/venv/bin/python
VOLUME [ "/opt/data", "/var/lib/replyops", "/home" ]
WORKDIR /opt/data
