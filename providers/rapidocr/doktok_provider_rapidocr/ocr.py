"""RapidOCR adapter for the OcrExtractor port (M17 #375).

RapidOCR runs the SAME PP-OCR detection+recognition models as the PaddleOCR adapter, but exported to
ONNX and executed via ONNXRuntime (optionally the OpenVINO provider on Intel). On weak CPUs
this is markedly faster and lighter than PaddlePaddle's native CPU path - and it sidesteps the
PaddlePaddle oneDNN/PIR crash that forces mkldnn off on N95/Alder-Lake-N (where Paddle then crawls).

Output is shape-compatible with the PaddleOCR adapter: a single ``OcrPageResult`` per page with the
joined text, mean confidence, and per-line boxes. The engine is parallelised across worker processes
(one model-laden process per pool slot), mirroring the PaddleOCR adapter so the worker can resize
pool live and tear it down cleanly. The ``rapidocr`` runtime is imported lazily, inside the workers.
"""

from __future__ import annotations

import contextlib
import io
import logging
import multiprocessing as mp
import os
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any

from doktok_contracts.media import OcrPageResult, OcrTextLine

logger = logging.getLogger("doktok.ocr.rapid")

# A wedged pool child (deadlock, stuck engine) must fail the page - not block the caller forever,
# which previously hung the whole reconciler with a full pipe (2026-10-26 scanned-PDF incident).
_PAGE_TIMEOUT_S = 600  # generous: ~15s/page is typical on an N95; 4-way vote paths stay under this
# Hard input pixel cap before numpy decode and detection: RapidOCR's default limit_type='min'
# NEVER downscales large pages (ratio=1.0), so 50 MP pages went straight into OpenVINO det and
# ballooned a single pool child to 8.65 GB RSS until the cgroup OOM-killer killed it (#951).
_MAX_INPUT_PIXELS = 12_000_000
# Recycle pool children periodically to bound native OpenVINO heap fragmentation over long runs.
_MAX_TASKS_PER_CHILD = 40
_DET_MAX_SIDE = 2000

_WORKER_ENGINE: Any = None


def _cap_cpu_threads(n: int) -> None:
    """Pin this process to ``n`` math-library threads (must run BEFORE numpy/onnxruntime import) so
    ``pool_size`` processes do not oversubscribe the cores. Mirrors the PaddleOCR adapter."""
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "ORT_NUM_THREADS",
    ):
        os.environ[var] = str(n)


def _make_engine(backend: str, cpu_threads: int = 1) -> Any:
    """Construct a RapidOCR engine capped at max-side 2000 px detection (limit_type='max') and
    pinned to ``cpu_threads`` per model so pool workers do not multiply thread-local buffers."""
    threads = max(1, cpu_threads)
    if backend == "openvino":
        from rapidocr_openvino import RapidOCR

        return RapidOCR(
            det_limit_type="max",
            det_limit_side_len=_DET_MAX_SIDE,
            inference_num_threads=threads,
        )
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(
        det_limit_type="max",
        det_limit_side_len=_DET_MAX_SIDE,
        intra_op_num_threads=threads,
    )


def _worker_init(lang: str, cpu_threads: int, backend: str) -> None:
    global _WORKER_ENGINE
    _cap_cpu_threads(cpu_threads)
    logger.info(
        "RapidOCR worker engine (backend=%s, lang=%s, cpu_threads=%d)", backend, lang, cpu_threads
    )
    _WORKER_ENGINE = _make_engine(backend, cpu_threads)


def _worker_ocr(image_png: bytes) -> OcrPageResult:
    return _run_ocr(_WORKER_ENGINE, image_png)


_BBox = tuple[float, float, float, float]


def _ordered(result: Any) -> list[tuple[str, float | None, _BBox]]:
    """RapidOCR returns a list of ``[box, text, score]`` (box = 4 [x,y] points), or None. Return the
    lines as (text, score, axis-aligned bbox) in reading order (top-to-bottom, left-to-right)."""
    items: list[tuple[str, float | None, _BBox]] = []
    for entry in result or []:
        box, text, score = entry[0], str(entry[1]), entry[2]
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        try:
            conf: float | None = float(score)
        except (TypeError, ValueError):
            conf = None
        items.append((text, conf, bbox))
    # Reading order: row band (top), then left-to-right.
    items.sort(key=lambda it: (round(it[2][1] / 10.0), it[2][0]))
    return items


def _run_ocr(engine: Any, image_png: bytes) -> OcrPageResult:
    """Decode the PNG, run RapidOCR, and assemble page text + mean confidence + per-line boxes."""
    import numpy as np
    from PIL import Image

    with Image.open(io.BytesIO(image_png)) as im:
        rgb_img = im.convert("RGB")
    orig_w, orig_h = rgb_img.size
    if orig_w > 0 and orig_h > 0 and orig_w * orig_h > _MAX_INPUT_PIXELS:
        scale = (_MAX_INPUT_PIXELS / (orig_w * orig_h)) ** 0.5
        rgb_img = rgb_img.resize(
            (max(1, int(orig_w * scale)), max(1, int(orig_h * scale))),
            Image.Resampling.BILINEAR,
        )
    rgb = np.array(rgb_img)
    height, width = rgb.shape[:2]
    sx = orig_w / width
    sy = orig_h / height
    bgr = rgb[:, :, ::-1]  # RapidOCR/OpenCV convention
    result, _elapse = engine(bgr)

    ordered = _ordered(result)
    texts = [t for t, _, _ in ordered if t.strip()]
    scores = [s for _, s, _ in ordered if s is not None]
    lines = [
        OcrTextLine(text=t, x0=b[0] * sx, y0=b[1] * sy, x1=b[2] * sx, y1=b[3] * sy)
        for t, _, b in ordered
        if t.strip()
    ]
    return OcrPageResult(
        text="\n".join(texts),
        confidence=(sum(scores) / len(scores)) if scores else None,
        lines=lines,
        width=int(orig_w),
        height=int(orig_h),
    )


class RapidOcr:
    """``OcrExtractor`` backed by RapidOCR (ONNX/OpenVINO), parallelised across worker processes."""

    def __init__(
        self,
        *,
        lang: str = "german",
        engine: Any = None,
        pool_size: int = 1,
        cpu_threads: int = 1,
        backend: str = "onnxruntime",
    ) -> None:
        self._lang = lang
        self._engine = engine  # injected predictor (tests) -> runs in-process, no pool
        self._pool_size = max(1, pool_size)
        self._cpu_threads = max(1, cpu_threads)
        self._backend = backend
        self._closed = False
        self._pool: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()

    def reconfigure(self, pool_size: int) -> None:
        """Resize the worker pool live (between ingest scans). No-op if unchanged or injected."""
        target = max(1, pool_size)
        with self._lock:
            if self._engine is not None or target == self._pool_size:
                self._pool_size = target
                return
            old = self._pool
            self._pool = None
            self._pool_size = target
        if old is not None:
            old.shutdown(wait=True)
            logger.info("RapidOCR pool resized to %d workers", target)

    def shutdown(self) -> None:
        """Tear down the worker pool so its model-laden processes do not leak on worker stop."""
        with self._lock:
            self._closed = True
            pool = self._pool
            self._pool = None
        if pool is not None:
            pool.shutdown(wait=True)
            logger.info("RapidOCR process pool shut down")

    def _executor(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._closed:
                raise RuntimeError("RapidOCR pool is shut down")
            if self._pool is None:
                logger.info("starting RapidOCR process pool (workers=%d)", self._pool_size)
                # spawn, not fork: the pool is created lazily inside a multi-threaded worker, and
                # forking inherits locked mutexes (numpy/OpenVINO/logging), which wedged the pool
                # children deterministically (2026-10-26). Spawn pays a few seconds of interpreter
                # startup per child, once per pool.
                self._pool = ProcessPoolExecutor(
                    max_workers=self._pool_size,
                    max_tasks_per_child=_MAX_TASKS_PER_CHILD,
                    mp_context=mp.get_context("spawn"),
                    initializer=_worker_init,
                    initargs=(self._lang, self._cpu_threads, self._backend),
                )
            return self._pool

    def ocr_image(self, image_png: bytes) -> OcrPageResult:
        if self._engine is not None:  # in-process (tests)
            return _run_ocr(self._engine, image_png)
        try:
            return self._executor().submit(_worker_ocr, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except BrokenProcessPool:
            # A pool child died (e.g. OOM-killed): the executor is permanently broken, and without
            # a rebuild EVERY later document fails until the worker restarts. Drop it and retry the
            # page once on a fresh pool; a repeat failure propagates (the next call rebuilds again).
            self._discard_pool()
            return self._executor().submit(_worker_ocr, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except TimeoutError:
            # A wedged child never returns; the future stays queued/running, so drop the pool and
            # let the page failure propagate - the document retries on a fresh pool.
            self._discard_pool()
            raise

    def _discard_pool(self) -> None:
        """Drop the current executor so the next ``_executor()`` builds a fresh pool. No-op when
        shut down or when a concurrent caller already replaced it."""
        with self._lock:
            if self._closed:
                return
            broken, self._pool = self._pool, None
        if broken is not None:
            # A broken pool may raise on teardown; there is nothing to join, so don't block.
            with contextlib.suppress(Exception):
                try:
                    broken.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    broken.shutdown(wait=False)
            # Kill lingering pool children stuck in native inference (holding multi-GB RAM).
            for proc in list((getattr(broken, "_processes", None) or {}).values()):
                with contextlib.suppress(Exception):
                    if proc.is_alive():
                        proc.kill()
