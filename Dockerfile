FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.12 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH" \
    WATCHER_CONFIG=/config/config.yaml \
    WATCHER_DB=/data/state.db

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY packages/tgpost/pyproject.toml packages/tgpost/pyproject.toml
COPY packages/tgpost/src packages/tgpost/src
COPY packages/ka_crawler/pyproject.toml packages/ka_crawler/pyproject.toml
COPY packages/ka_crawler/src packages/ka_crawler/src
COPY packages/md_crawler/pyproject.toml packages/md_crawler/pyproject.toml
COPY packages/md_crawler/src packages/md_crawler/src
COPY packages/watchconfig/pyproject.toml packages/watchconfig/pyproject.toml
COPY packages/watchconfig/src packages/watchconfig/src
COPY packages/watcher/pyproject.toml packages/watcher/pyproject.toml
COPY packages/watcher/src packages/watcher/src
RUN uv sync --frozen --no-dev --no-editable --package watcher \
    && useradd --system --uid 10001 --home-dir /nonexistent --no-create-home watcher \
    && mkdir /data /config \
    && chown watcher /data

USER watcher
VOLUME /data
ENTRYPOINT ["watcher"]
