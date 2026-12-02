FROM python:3.12.8-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.11 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.12.8-slim
RUN useradd --system --uid 10001 --home /app traceback
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY tracebackEngine ./tracebackEngine
COPY apps/__init__.py ./apps/__init__.py
COPY apps/api ./apps/api
COPY apps/worker ./apps/worker
COPY migrations ./migrations
COPY alembic.ini ./
RUN mkdir -p /app/artifacts && chown traceback /app/artifacts
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER traceback
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn apps.api.main:app --host 0.0.0.0 --port 8000"]
