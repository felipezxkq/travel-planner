# syntax=docker/dockerfile:1
# Build context: services/core. One image, three commands (migrate, api, worker); see compose.yaml.

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.8 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so this layer is reused until the lockfile changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim
# Non-root, with a pre-created documents directory so a fresh named volume inherits its ownership.
RUN useradd --system --uid 10001 --create-home app \
    && mkdir -p /data/documents \
    && chown -R app:app /data
COPY --from=build --chown=app:app /app/.venv /app/.venv
COPY --chown=app:app alembic.ini /app/alembic.ini
COPY --chown=app:app migrations /app/migrations
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    TP_DOCUMENTS_DIR=/data/documents \
    TP_MIGRATIONS_DIR=/app
USER app
WORKDIR /app
EXPOSE 8000
STOPSIGNAL SIGTERM
# Exec form: the Python process is PID 1 and receives SIGTERM directly (graceful shutdown).
CMD ["uvicorn", "travel_core.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "10"]
