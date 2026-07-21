# syntax=docker/dockerfile:1.7

FROM ghcr.io/astral-sh/uv:0.10.9 AS uv

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=uv /uv /uvx /bin/

RUN groupadd --system --gid 10001 vergi \
    && useradd --system --uid 10001 --gid 10001 --home-dir /app --shell /usr/sbin/nologin vergi

WORKDIR /app
COPY --chown=vergi:vergi pyproject.toml uv.lock README.md LICENSE ./
COPY --chown=vergi:vergi src ./src

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable \
    && mkdir -p /data \
    && chown vergi:vergi /data

ENV PATH="/app/.venv/bin:$PATH" \
    VERGI_MCP_HTTP_HOST=0.0.0.0 \
    VERGI_MCP_HTTP_PORT=8000 \
    VERGI_MCP_REMOTE_ENABLED=true \
    VERGI_MCP_ALLOW_FILE_INPUT=false \
    VERGI_MCP_ALLOWED_INPUT_DIRS=/data

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os,urllib.request; p=os.getenv('PORT',os.getenv('VERGI_MCP_HTTP_PORT','8000')); urllib.request.urlopen(f'http://127.0.0.1:{p}/healthz',timeout=3).read()"

CMD ["vergi-mcp-http"]
