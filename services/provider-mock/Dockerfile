# syntax=docker/dockerfile:1
# Build context: services/provider-mock (this directory).

FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.8 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so this layer is reused until the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim
RUN useradd --system --uid 10001 --create-home mock \
    && mkdir /data \
    && chown mock:mock /data
COPY --from=build --chown=mock:mock /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    MOCK_HOST=0.0.0.0 \
    MOCK_DB_PATH=/data/mock.sqlite
USER mock
WORKDIR /app
# Mount a volume here to keep bookings and idempotency records across container restarts.
VOLUME ["/data"]
EXPOSE 4010 4011
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=5 \
    CMD ["python", "-c", "import os, urllib.request; [urllib.request.urlopen('http://127.0.0.1:' + os.environ.get(name, default) + '/healthz', timeout=2) for name, default in (('MOCK_PUBLIC_PORT', '4010'), ('MOCK_CONTROL_PORT', '4011'))]"]
CMD ["python", "-m", "provider_mock"]
