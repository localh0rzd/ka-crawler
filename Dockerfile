FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    KA_CRAWLER_CONFIG=/config/config.yaml \
    KA_CRAWLER_DB=/data/state.db

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install . \
    && useradd --system --uid 10001 --home-dir /nonexistent --no-create-home ka \
    && mkdir /data /config \
    && chown ka /data

USER ka
VOLUME /data
ENTRYPOINT ["ka-crawler"]
