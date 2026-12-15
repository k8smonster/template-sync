# syntax=docker/dockerfile:1.7
FROM python:3.13-slim AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv

COPY requirements.txt /tmp/requirements.txt

RUN --mount=type=cache,target=/root/.cache/pip \
    /opt/venv/bin/pip install \
        --require-hashes \
        --only-binary=:all: \
        -r /tmp/requirements.txt

FROM python:3.13-slim AS runtime

ENV VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=build --chown=65534:65534 /opt/venv /opt/venv
COPY --chown=65534:65534 template_sync /app/template_sync

ARG REVISION=unknown
ENV REVISION=$REVISION \
    EXIT_DELAY=3

USER 65534:65534
ENTRYPOINT ["python", "-P", "-m", "template_sync"]
