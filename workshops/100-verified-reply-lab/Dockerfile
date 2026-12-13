# Verified Reply Lab: one image for the verifier host and the agent-side demo client.
# Build context: workshops/100-verified-reply-lab. Policies, cases, and operator files are
# mounted at runtime (verifier only); none are baked into the image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH

RUN pip install uv==0.13.5

WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY verified_reply ./verified_reply
RUN uv sync --frozen --no-dev --no-editable \
    && rm -rf /root/.cache

RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin vrl \
    && mkdir -p /ledger /state \
    && chown 10001:10001 /ledger /state

WORKDIR /state
USER 10001:10001
EXPOSE 8790
ENTRYPOINT ["vrl"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8790", "--policy-dir", "/policy", \
     "--case-dir", "/cases", "--operator-dir", "/operator", \
     "--ledger", "/ledger/ledger.sqlite3"]
