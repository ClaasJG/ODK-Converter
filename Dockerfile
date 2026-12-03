# syntax=docker/dockerfile:1

ARG PYTHON_IMAGE=docker.io/library/python:3.14-slim

# ---------------------------------------------------------------- build stage
FROM ${PYTHON_IMAGE} AS build

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    POETRY_NO_INTERACTION=1 \
    POETRY_VIRTUALENVS_IN_PROJECT=1

RUN pip install "poetry==2.5.1"

WORKDIR /app
# Dependencies first, so this layer is cached until the lock file changes.
COPY pyproject.toml poetry.lock README.md ./
RUN poetry install --only main --no-root

COPY src ./src
RUN poetry install --only main
# Precompile, so the runtime (PYTHONDONTWRITEBYTECODE) neither compiles on every start nor
# prints the SyntaxWarnings of some dependencies (xltpl) each time; they appear here once.
RUN .venv/bin/python -m compileall -q .venv/lib src 2>/dev/null || true

# -------------------------------------------------------------- runtime stage
FROM ${PYTHON_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:${PATH}" \
    TEMPLATES_DIR=/templates \
    OUTPUT_DIR=/output

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin converter \
 && mkdir -p /templates /output \
 && chown converter /output

WORKDIR /app
COPY --from=build /app/.venv ./.venv
COPY --from=build /app/src ./src

USER converter
ENTRYPOINT ["odk-converter"]
