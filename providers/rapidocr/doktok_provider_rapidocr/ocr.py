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
from concurrent.futures import CancelledError, ProcessPoolExecutor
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
# Bounded drain of a swapped-out pool: running pages finish, queued futures cancel, and wedged
# children are SIGKILLed after this grace period (#1221).
_RECONFIGURE_DRAIN_TIMEOUT_S = 20.0
_MAX_CLEANED_POOLS = 64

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


def _process_alive(proc: Any) -> bool:
    poll = getattr(proc, "poll", None)
    if callable(poll):
        return bool(poll() is None)
    is_alive = getattr(proc, "is_alive", None)
    if callable(is_alive):
        return bool(is_alive())
    return True


def _kill_pool_processes(procs: list[Any]) -> None:
    """SIGKILL lingering worker processes captured from ONE specific pool (never re-resolved)."""
    for proc in procs:
        with contextlib.suppress(Exception):
            if _process_alive(proc):
                kill = getattr(proc, "kill", None) or getattr(proc, "terminate", None)
                if callable(kill):
                    kill()


def _cleanup_broken_pool(broken: Any) -> None:
    """Non-blocking teardown of a failed/wedged pool plus reaping of its leftover children."""
    procs = list((getattr(broken, "_processes", None) or {}).values())
    with contextlib.suppress(Exception):
        try:
            broken.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            broken.shutdown(wait=False)
    _kill_pool_processes(procs)


def _drain_replaced_pool(pool: Any, procs: list[Any]) -> None:
    """Background drain of an atomically swapped-out pool (daemon thread only)."""
    timer = threading.Timer(_RECONFIGURE_DRAIN_TIMEOUT_S, _kill_pool_processes, args=(procs,))
    timer.daemon = True
    timer.start()
    try:
        with contextlib.suppress(Exception):
            try:
                pool.shutdown(wait=True, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=True)
    finally:
        timer.cancel()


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
        self._reconfigure_lock = threading.Lock()  # serializes live reconfigures (never with _lock)
        self._cleaned_pools: dict[int, None] = {}  # id(pool) already cleaned, FIFO-bounded to 64

    def _make_pool(self, pool_size: int) -> ProcessPoolExecutor:
        # spawn, not fork: the pool is created lazily inside a multi-threaded worker, and
        # forking inherits locked mutexes (numpy/OpenVINO/logging), which wedged pool children.
        return ProcessPoolExecutor(
            max_workers=pool_size,
            max_tasks_per_child=_MAX_TASKS_PER_CHILD,
            mp_context=mp.get_context("spawn"),
            initializer=_worker_init,
            initargs=(self._lang, self._cpu_threads, self._backend),
        )

    def reconfigure(self, pool_size: int) -> None:
        """Resize the worker pool live with an atomic swap and background drain.

        Installs the replacement pool under lock (submitters never see ``None`` and new submits go
        only to the new pool), then drains the old pool in a background daemon thread with
        ``cancel_futures=True`` and a bounded timer that kills wedged leftover children. Never
        blocks the caller on ``shutdown`` or runs two pools serving new work. No-op if unchanged
        or when an engine is injected.
        """
        target = max(1, pool_size)
        if self._engine is not None:
            self._pool_size = target
            return
        with self._reconfigure_lock, self._lock:
            if self._closed or target == self._pool_size:
                self._pool_size = target
                return
            logger.info("starting replacement RapidOCR process pool (workers=%d)", target)
            new_pool = self._make_pool(target)
            old = self._pool
            self._pool = new_pool
            self._pool_size = target
        if old is not None:
            procs = list((getattr(old, "_processes", None) or {}).values())
            threading.Thread(
                target=_drain_replaced_pool,
                args=(old, procs),
                name="rapidocr-pool-drain",
                daemon=True,
            ).start()
        logger.info("RapidOCR pool resized to %d workers", target)

    def shutdown(self) -> None:
        """Tear down the worker pool so its model-laden processes do not leak on worker stop."""
        with self._reconfigure_lock, self._lock:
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
                self._pool = self._make_pool(self._pool_size)
            return self._pool

    def ocr_image(self, image_png: bytes) -> OcrPageResult:
        if self._engine is not None:  # in-process (tests)
            return _run_ocr(self._engine, image_png)
        pool = self._executor()
        try:
            return pool.submit(_worker_ocr, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except BrokenProcessPool:
            # A pool child died (e.g. OOM-killed): discard ONLY the pool this future ran on (never
            # a healthy replacement installed by another thread) and retry once on current pool.
            self._discard_pool(expected=pool)
            return self._executor().submit(_worker_ocr, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except TimeoutError:
            # A wedged child never returns; drop the failed pool and kill its leftover workers.
            self._discard_pool(expected=pool)
            raise
        except CancelledError:
            # Queued page cancelled by a concurrent reconfigure drain: rerun on the current pool.
            return self._executor().submit(_worker_ocr, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except RuntimeError:
            # Pool shut down between _executor() and submit() (reconfigure/shutdown race).
            if self._closed:
                raise
            current = self._executor()
            if current is pool:
                raise
            return current.submit(_worker_ocr, image_png).result(timeout=_PAGE_TIMEOUT_S)

    def _mark_cleaned_locked(self, pool: Any) -> bool:
        key = id(pool)
        if key in self._cleaned_pools:
            return False
        self._cleaned_pools[key] = None
        while len(self._cleaned_pools) > _MAX_CLEANED_POOLS:
            self._cleaned_pools.pop(next(iter(self._cleaned_pools)))
        return True

    def _discard_pool(self, expected: Any | None = None) -> None:
        """Drop only the failed executor ``expected`` (never a healthy replacement pool). If
        ``self._pool`` is ``expected``, detach it under lock; otherwise leave ``self._pool``
        untouched and only clean ``expected`` itself. Each pool is cleaned at most once and all
        shutdown/kill work runs outside the lock."""
        with self._lock:
            if expected is not None and self._pool is not expected:
                target: Any = expected
            else:
                if self._closed:
                    return
                target = expected if expected is not None else self._pool
                if target is not None:
                    self._pool = None
            if target is None or not self._mark_cleaned_locked(target):
                return
        _cleanup_broken_pool(target)
