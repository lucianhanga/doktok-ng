# syntax=docker/dockerfile:1
# DokTok NG ingestion worker image. Build context = repo root (uv workspace):
#   docker build -f apps/worker/Dockerfile -t doktok-ng-worker .
# Bases are pinned by tag here; the publish workflow (#338) pins them by digest for reproducibility.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_HTTP_TIMEOUT=600 \
    UV_HTTP_RETRIES=5 \
    UV_CONCURRENT_DOWNLOADS=2
WORKDIR /app
# Manifests + lockfile before source: dependency and OCR-runtime layers stay cached across
# source-only code changes. Keep this list in sync with [tool.uv.workspace].members (#926).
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
# Install only the worker's dependency closure (--package doktok-worker) plus the OCR runtimes,
# all BEFORE source is copied so they are never reinstalled on a code-only change.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package doktok-worker --no-install-workspace
# Bake the PaddleOCR runtime into the image (not in the lockfile; mirrors `make ocr-paddle`). (#317)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python paddleocr paddlepaddle pillow numpy
# RapidOCR engines (M17 #375): ONNX (any CPU) + OpenVINO (<2025 API for rapidocr-openvino).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python rapidocr-onnxruntime rapidocr-openvino "openvino<2025"
COPY . .
# Link only workspace source packages in doktok-worker's non-dev closure. --no-deps avoids any
# dependency resolution or version overwrite of the OCR runtime above.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python --no-deps \
    -e ./apps/worker -e ./contracts -e ./core -e ./modalities/files \
    -e ./providers/ollama -e ./providers/openai -e ./providers/paddleocr \
    -e ./providers/projection -e ./providers/rapidocr -e ./storage/filesystem -e ./storage/postgres

FROM python:3.12-slim-bookworm AS runtime
# libmagic1: MIME detection. libgl1/libglib2.0-0/libgomp1: PaddleOCR (OpenCV) runtime libraries.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 doktok
WORKDIR /app
# Separate layers: .venv only changes when dependencies change, so source-only rebuilds do not
# re-create or re-export the large venv layer (#926).
COPY --from=builder --chown=doktok:doktok /app/.venv /app/.venv
COPY --exclude=./.venv --from=builder --chown=doktok:doktok /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER doktok
# The worker handles SIGTERM (tears down the PaddleOCR pool to avoid orphan leaks), so give it a
# generous stop_grace_period in compose. It applies migrations on startup (advisory-locked, APP-1).
CMD ["doktok-worker"]
