# syntax=docker/dockerfile:1
# One image for the API and the worker.
#   API:    docker run chautari-backend api --host 0.0.0.0
#   Worker: docker run chautari-backend worker

ARG PYTHON_IMAGE=python:3.13.18-slim-trixie

# ---- build: resolve and install dependencies with uv -----------------------
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv
FROM ${PYTHON_IMAGE} AS build

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /src
# Dependencies first, so this layer is cached until the lock file changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project

COPY pyproject.toml uv.lock README.md ./
COPY app ./app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---- runtime: Python, the virtual environment, migrations, seed ------------
FROM ${PYTHON_IMAGE} AS runtime

LABEL org.opencontainers.image.title="chautari-backend" \
      org.opencontainers.image.description="Chautari API and worker"

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 chautari \
    && useradd --system --uid 10001 --gid chautari --no-create-home --shell /usr/sbin/nologin chautari

WORKDIR /app
COPY --from=build --chown=root:root /opt/venv /opt/venv
COPY --chown=root:root alembic.ini ./
COPY --chown=root:root migrations ./migrations
# For `chautari site:init`.
COPY --chown=root:root seed ./seed

USER 10001:10001
EXPOSE 8001

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(urllib.request.urlopen('http://127.0.0.1:8001/health/live', timeout=2).status != 200)"]

ENTRYPOINT ["chautari"]
CMD ["api", "--host", "0.0.0.0", "--port", "8001"]
