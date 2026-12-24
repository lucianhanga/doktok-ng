# syntax=docker/dockerfile:1
# DokTok NG backend (FastAPI) image. Build context = repo root (uv workspace):
#   docker build -f apps/backend/Dockerfile -t doktok-ng-backend .
# Bases are pinned by tag here; the publish workflow (#338) pins them by digest for reproducibility.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_HTTP_TIMEOUT=600 \
    UV_HTTP_RETRIES=5 \
    UV_CONCURRENT_DOWNLOADS=2
WORKDIR /app
COPY . .
# Install only the backend's dependency closure (--package doktok-api), NOT the whole workspace
# root: the API never runs torch/GLiNER/OCR, so those stay out of the image. The cache mount keeps
# package downloads across builds, so a code-only change rebuilds in seconds instead of
# re-downloading the world.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package doktok-api

FROM python:3.12-slim-bookworm AS runtime
# libmagic1: content-based MIME detection (python-magic), used by the upload path.
# postgresql-client-17: the portable one-file backup (M12 Phase 1) runs `pg_dump` over DATABASE_URL
#   from the backend; the client major MUST be >= the server (pg17), and bookworm's default client is
#   15, so we add the PGDG apt repo and pin v17. tar/gzip/openssl assemble + encrypt the archive
#   (gzip/tar ship in the base; openssl is added explicitly so the encrypted download works).
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends libmagic1 ca-certificates curl gnupg openssl tar gzip; \
    install -d /usr/share/postgresql-common/pgdg; \
    curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc; \
    echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends postgresql-client-17; \
    apt-get purge -y --auto-remove curl gnupg; \
    rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 doktok
WORKDIR /app
COPY --from=builder --chown=doktok:doktok /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER doktok
EXPOSE 8000
# Apply pending migrations as a fail-fast pre-traffic step (APP-1, #319), then serve. The migration
# run is advisory-locked, so the worker starting concurrently is safe.
CMD ["sh", "-c", "python -m doktok_api migrate && exec uvicorn doktok_api.main:app --host 0.0.0.0 --port 8000"]
