# syntax=docker/dockerfile:1
# Build context: services/assistant.

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.8 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim
RUN useradd --system --uid 10001 --create-home app
COPY --from=build --chown=app:app /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1
USER app
WORKDIR /app
EXPOSE 8100
STOPSIGNAL SIGTERM
CMD ["uvicorn", "travel_assistant.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8100", "--timeout-graceful-shutdown", "10"]
