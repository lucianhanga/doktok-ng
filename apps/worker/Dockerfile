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
COPY . .
# Install only the worker's dependency closure (--package doktok-worker). The cache mount keeps the
# wheel downloads across builds: a code-only change no longer re-downloads the OCR runtimes.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package doktok-worker
# Bake the PaddleOCR runtime into the image so it can never be pruned by a later `uv sync` (the
# extra is intentionally not in the lockfile; this mirrors `make ocr-paddle`). (#317)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python paddleocr paddlepaddle pillow numpy
# Also bake the RapidOCR engine options (M17 #375): same PP-OCR models, much faster on weak CPUs.
# ONNX (any CPU) + OpenVINO (Intel; ~20x vs Paddle on the N95). rapidocr-openvino uses the old
# `openvino.runtime` API removed in openvino 2025+, so pin openvino<2025. The OpenCV runtime libs
# (libgl1/libglib2.0-0) are already installed below for PaddleOCR.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python rapidocr-onnxruntime rapidocr-openvino "openvino<2025"

FROM python:3.12-slim-bookworm AS runtime
# libmagic1: MIME detection. libgl1/libglib2.0-0/libgomp1: PaddleOCR (OpenCV) runtime libraries.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 doktok
WORKDIR /app
COPY --from=builder --chown=doktok:doktok /app /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER doktok
# The worker handles SIGTERM (tears down the PaddleOCR pool to avoid orphan leaks), so give it a
# generous stop_grace_period in compose. It applies migrations on startup (advisory-locked, APP-1).
CMD ["doktok-worker"]
