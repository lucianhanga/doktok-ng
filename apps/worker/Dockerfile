# syntax=docker/dockerfile:1
# DokTok NG ingestion worker image. Build context = repo root (uv workspace):
#   docker build -f apps/worker/Dockerfile -t doktok-ng-worker .
# Bases are pinned by tag here; the publish workflow (#338) pins them by digest for reproducibility.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY . .
# Install the worker's complete frozen dependency closure, including PaddleOCR, RapidOCR/ONNX,
# and RapidOCR/OpenVINO. Both engines use opencv-contrib-python for cv2; remove the duplicate
# opencv-python distribution so installation order cannot change the runtime implementation.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package doktok-worker \
    && CONTRIB_VERSION="$(/app/.venv/bin/python -c 'import importlib.metadata; print(importlib.metadata.version("opencv-contrib-python"))')" \
    && uv pip uninstall --python /app/.venv/bin/python opencv-python \
    && uv pip install --python /app/.venv/bin/python --no-deps --force-reinstall \
        "opencv-contrib-python==${CONTRIB_VERSION}"

FROM python:3.12-slim-bookworm AS runtime
# libmagic1: MIME detection. libgl1/libglib2.0-0/libgomp1: PaddleOCR (OpenCV) runtime libraries.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 10001 doktok
WORKDIR /app
COPY --from=builder --chown=doktok:doktok /app /app
RUN /app/.venv/bin/python -c 'import cv2; assert cv2.__version__.startswith("4.10."); from paddleocr import PaddleOCR; from rapidocr_onnxruntime import RapidOCR; print(cv2.__version__, PaddleOCR.__name__, RapidOCR.__name__)'
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER doktok
# The worker handles SIGTERM (tears down the PaddleOCR pool to avoid orphan leaks), so give it a
# generous stop_grace_period in compose. It applies migrations on startup (advisory-locked, APP-1).
CMD ["doktok-worker"]
