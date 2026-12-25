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
# Manifests + lockfile before source: third-party dependencies install without any workspace
# members (--no-install-workspace) and stay cached across source-only code changes. Keep this list
# in sync with [tool.uv.workspace].members in the root pyproject.toml (#926).
COPY pyproject.toml uv.lock README.md ./
COPY contracts/pyproject.toml contracts/pyproject.toml
COPY core/pyproject.toml core/pyproject.toml
COPY apps/backend/pyproject.toml apps/backend/pyproject.toml
COPY apps/worker/pyproject.toml apps/worker/pyproject.toml
COPY apps/mcp/pyproject.toml apps/mcp/pyproject.toml
COPY providers/ollama/pyproject.toml providers/ollama/pyproject.toml
COPY providers/openai/pyproject.toml providers/openai/pyproject.toml
COPY providers/paddleocr/pyproject.toml providers/paddleocr/pyproject.toml
COPY providers/rapidocr/pyproject.toml providers/rapidocr/pyproject.toml
COPY providers/projection/pyproject.toml providers/projection/pyproject.toml
COPY providers/gliner/pyproject.toml providers/gliner/pyproject.toml
COPY providers/reranker/pyproject.toml providers/reranker/pyproject.toml
COPY storage/postgres/pyproject.toml storage/postgres/pyproject.toml
COPY storage/filesystem/pyproject.toml storage/filesystem/pyproject.toml
COPY modalities/files/pyproject.toml modalities/files/pyproject.toml
COPY retrieval/hybrid/pyproject.toml retrieval/hybrid/pyproject.toml
COPY tools/builtin/pyproject.toml tools/builtin/pyproject.toml
COPY tools/mcp/pyproject.toml tools/mcp/pyproject.toml
# Install only the backend's dependency closure (--package doktok-api): the API never runs
# torch/GLiNER/OCR, so those stay out of the image.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package doktok-api --no-install-workspace
COPY . .
# Link only the workspace source packages in doktok-api's non-dev closure (--no-deps leaves the
# already-installed third-party environment untouched and runs in a couple of seconds).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python --no-deps \
    -e ./apps/backend -e ./contracts -e ./core -e ./modalities/files \
    -e ./providers/ollama -e ./providers/openai -e ./retrieval/hybrid -e ./storage/postgres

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
# Separate layers: .venv only changes when dependencies change, so source-only rebuilds do not
# re-create or re-export the multi-hundred-MB venv layer (#926).
COPY --from=builder --chown=doktok:doktok /app/.venv /app/.venv
COPY --exclude=./.venv --from=builder --chown=doktok:doktok /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER doktok
EXPOSE 8000
# Apply pending migrations as a fail-fast pre-traffic step (APP-1, #319), then serve. The migration
# run is advisory-locked, so the worker starting concurrently is safe.
CMD ["sh", "-c", "python -m doktok_api migrate && exec uvicorn doktok_api.main:app --host 0.0.0.0 --port 8000"]
