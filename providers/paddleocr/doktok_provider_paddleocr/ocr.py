"""OCR via PaddleOCR (PP-OCRv5/v6), a drop-in ``OcrExtractor`` (ADR-0003).

PaddleOCR is a detection+recognition pipeline (DBNet + CTC), NOT a generative VLM, so it cannot
fall into the repeat-loops that produce garbage on sparse/stamp pages - it simply returns no text.
The output is kept shape-compatible with the previous OCR adapter: a single ``OcrPageResult`` with
the page text (lines joined in reading order) and a confidence (PaddleOCR's mean per-line score), so
nothing downstream in the pipeline changes.

PARALLELISM (M7.5): PaddleOCR CPU inference is single-threaded per ``predict`` AND holds the Python
GIL, so a thread pool of predictors collapses to ~1 core. To actually use the machine we run a pool
of ``pool_size`` worker PROCESSES (``ProcessPoolExecutor``), each owning one predictor built once in
an initializer; ``ocr_image`` dispatches a page to the pool and blocks for the result. Heavy work
runs in child interpreters (own GIL), so up to ``pool_size`` pages OCR truly in parallel. The
``paddleocr``/``paddlepaddle`` runtime is imported lazily, only inside the worker processes.
"""

from __future__ import annotations

import contextlib
import io
import logging
import multiprocessing as mp
import threading
from concurrent.futures import CancelledError, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any

from doktok_contracts.media import OcrPageResult, OcrTextLine

logger = logging.getLogger("doktok.ocr.paddle")

# A wedged pool child (deadlock, stuck engine) must fail the page - not block the caller forever
# (2026-10-26 scanned-PDF incident: a forked pool child deadlocked and hung the whole worker).
_PAGE_TIMEOUT_S = 600
# Hard input pixel cap before numpy decode and detection (mirrors RapidOCR #951): 50 MP pages
# otherwise go straight into Paddle detection and balloon child RSS (#1221).
_MAX_INPUT_PIXELS = 12_000_000
# Bounded drain of a swapped-out pool: running pages finish, queued futures cancel, and wedged
# children are SIGKILLed after this grace period so two pools never linger indefinitely.
_RECONFIGURE_DRAIN_TIMEOUT_S = 20.0
_MAX_CLEANED_POOLS = 64

# Per-worker-process predictor, built once by the pool initializer (spawn -> fresh interpreter).
_WORKER_ENGINE: Any = None


def _cap_cpu_threads(n: int) -> None:
    """Pin this worker process to ``n`` math-library threads. Must run BEFORE paddle/numpy import,
    so the BLAS/OMP backends read it - this is the reliable, cross-version way to cap CPU on
    Apple Silicon (no MKL-DNN) where PaddleOCR exposes no effective cpu_threads kwarg. Keeping each
    pool worker at 1 thread means parallelism comes from the process pool, not oversubscription.
    """
    import os

    n = max(1, n)
    for var in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",  # Apple Accelerate
        "NUMEXPR_NUM_THREADS",
    ):
        os.environ[var] = str(n)


def _worker_init(
    lang: str,
    det_model: str,
    rec_model: str,
    cpu_threads: int,
    preprocess: bool,
    enable_mkldnn: bool = True,
) -> None:
    global _WORKER_ENGINE
    _cap_cpu_threads(cpu_threads)
    from paddleocr import PaddleOCR

    logger.info(
        "PaddleOCR worker models (lang=%s, cpu_threads=%d, preprocess=%s)",
        lang,
        cpu_threads,
        preprocess,
    )
    # Standard path skips the unwarping + textline models (rendered pages are upright/flat and they
    # ~triple per-page latency). The Enhanced path enables them to fix curved/upside-down scans.
    # Page orientation (90/180/270) is handled by the explicit 4-way vote, not PaddleOCR's own
    # doc-orientation classifier (which proved unreliable), so that model stays off.
    # enable_mkldnn=False is required on some CPUs (e.g. Intel N95 / Alder Lake-N) where
    # PaddlePaddle's oneDNN kernels under the PIR executor abort with
    # "Unimplemented ... onednn_instruction.cc". Default True (faster where it works); the worker
    # sets it from DOKTOK_OCR_ENABLE_MKLDNN.
    _WORKER_ENGINE = PaddleOCR(
        lang=lang,
        text_detection_model_name=det_model,
        text_recognition_model_name=rec_model,
        use_doc_orientation_classify=False,
        use_doc_unwarping=preprocess,
        use_textline_orientation=preprocess,
        enable_mkldnn=enable_mkldnn,
    )


def _worker_ocr(image_png: bytes) -> OcrPageResult:
    return _run_ocr(_WORKER_ENGINE, image_png)


def _rotate_png(image_png: bytes, degrees: int) -> bytes:
    """Rotate a PNG clockwise by 90/180/270 (same convention as the searchable-PDF builder, so the
    chosen orientation's boxes line up with the rotated image)."""
    import io as _io

    from PIL import Image

    with Image.open(_io.BytesIO(image_png)) as image:
        rotated = image.rotate(-degrees, expand=True)  # PIL is counter-clockwise; negate for cw
        buffer = _io.BytesIO()
        rotated.save(buffer, format="PNG")
        return buffer.getvalue()


# Only rotate off upright when another orientation reads CLEARLY better. The Enhanced engine runs
# textline-orientation, which flips individual upside-down lines, so an upright page and its 180
# twin read about equally confidently - without this bias, noise can flip an already-upright page
# upside down (and reverse its reading order). A genuinely sideways page reads far better upright,
# clearing this margin; a genuine 180 page usually does too. (M8 bug fix)
_ROTATE_MARGIN = 1.15


def _score(page: OcrPageResult) -> float:
    """Rank an orientation: a correctly-upright page reads more confident text. Combine mean
    confidence with line count so a sideways page (few/low-confidence lines) loses."""
    if not page.lines or page.confidence is None:
        return 0.0
    return page.confidence * len(page.lines)


def _pick_orientation(scores: dict[int, float]) -> int:
    """Choose the winning angle, biased toward upright (0): pick a non-zero angle only when it beats
    upright by ``_ROTATE_MARGIN``. Pure, so the bias is unit-testable without an OCR engine."""
    upright = scores.get(0, 0.0)
    best = max(scores, key=lambda a: scores[a])
    if best != 0 and scores[best] < upright * _ROTATE_MARGIN:
        return 0
    return best


def _worker_ocr_vote(image_png: bytes) -> OcrPageResult:
    return _run_ocr_vote(_WORKER_ENGINE, image_png)


def _run_ocr_vote(engine: Any, image_png: bytes) -> OcrPageResult:
    """4-way orientation vote (Enhanced): OCR the page at 0/90/180/270 and keep the orientation that
    reads the most confident text (biased toward upright). The winner's text/boxes are in that
    rotated frame; ``rotation`` records the angle so the PDF + overlay present it upright."""
    pages: dict[int, OcrPageResult] = {}
    scores: dict[int, float] = {}
    for angle in (0, 90, 180, 270):
        png = image_png if angle == 0 else _rotate_png(image_png, angle)
        page = _run_ocr(engine, png)
        pages[angle] = page
        scores[angle] = _score(page)
    chosen = _pick_orientation(scores)
    best = pages[chosen]
    best.rotation = chosen
    return best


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
    """Background drain of an atomically swapped-out pool (daemon thread only).

    ``cancel_futures=True`` drops queued backlog immediately; in-flight pages finish in the old
    processes and then workers exit cleanly. A wedged child cannot block the drain forever: the
    timer SIGKILLs the captured leftover processes after ``_RECONFIGURE_DRAIN_TIMEOUT_S``.
    """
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


def _clamp(value: float, upper: int) -> float:
    return min(max(0.0, value), float(upper)) if upper > 0 else 0.0


def _run_ocr(engine: Any, image_png: bytes) -> OcrPageResult:
    """Decode the PNG, run the predictor, and assemble the page text + mean confidence + per-line
    boxes (in original input-image pixels, for the positioned searchable-PDF text layer and
    overlay) + the original image pixel size. Oversized inputs are downscaled to
    ``_MAX_INPUT_PIXELS`` for inference and boxes scaled back by the exact frame ratio (#1221).

    Pure given an ``engine`` (so it runs identically in-process for tests and in a worker process).
    """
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
    bgr = rgb[:, :, ::-1]  # PaddleOCR expects OpenCV (BGR) order
    results = engine.predict(bgr)

    texts: list[str] = []
    scores: list[float] = []
    lines: list[OcrTextLine] = []
    for item in results or []:
        page_text, page_scores = assemble_text(item)
        if page_text:
            texts.append(page_text)
        scores.extend(page_scores)
        for text, (x0, y0, x1, y1) in assemble_lines(item):
            lines.append(
                OcrTextLine(
                    text=text,
                    x0=_clamp(x0 * sx, orig_w),
                    y0=_clamp(y0 * sy, orig_h),
                    x1=_clamp(x1 * sx, orig_w),
                    y1=_clamp(y1 * sy, orig_h),
                )
            )
    confidence = sum(scores) / len(scores) if scores else None
    return OcrPageResult(
        text="\n".join(texts),
        confidence=confidence,
        lines=lines,
        width=int(orig_w),
        height=int(orig_h),
    )


class PaddleOcr:
    """``OcrExtractor`` backed by PaddleOCR, parallelised across worker processes."""

    def __init__(
        self,
        *,
        lang: str = "german",
        det_model: str = "PP-OCRv5_mobile_det",
        rec_model: str = "latin_PP-OCRv5_mobile_rec",
        engine: Any = None,
        pool_size: int = 1,
        cpu_threads: int = 1,
        preprocess: bool = False,
        orient_vote: bool = False,
        enable_mkldnn: bool = True,
    ) -> None:
        # ``lang='german'`` selects the Latin recognizer (German/English/most European scripts). The
        # mobile det+rec models are ~40% faster than the medium defaults at ~0.98 confidence.
        self._lang = lang
        self._det_model = det_model
        self._rec_model = rec_model
        # An injected predictor (tests) runs IN-PROCESS - no subprocess pool is started.
        self._engine = engine
        self._pool_size = max(1, pool_size)
        # Threads per worker process; with one core per worker, real parallelism is the pool size.
        self._cpu_threads = max(1, cpu_threads)
        # Enhanced path: unwarp + textline-orientation models, and the 4-way orientation vote.
        self._preprocess = preprocess
        self._orient_vote = orient_vote
        self._enable_mkldnn = enable_mkldnn
        self._closed = False  # set by shutdown(); blocks pool rebuild after a graceful stop
        self._pool: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()  # guards lazy pool creation and atomic swaps
        self._reconfigure_lock = threading.Lock()  # serializes live reconfigures (never with _lock)
        # Insertion-ordered id(pool) map of already-cleaned broken pools (bounded to last 64), so a
        # pool's children are killed at most once and never confused with a replacement pool.
        self._cleaned_pools: dict[int, None] = {}

    def _make_pool(self, pool_size: int) -> ProcessPoolExecutor:
        # spawn, not fork: the pool is created lazily inside a multi-threaded worker, and
        # forking inherits locked mutexes which can deadlock the children.
        return ProcessPoolExecutor(
            max_workers=pool_size,
            mp_context=mp.get_context("spawn"),
            initializer=_worker_init,
            initargs=(
                self._lang,
                self._det_model,
                self._rec_model,
                self._cpu_threads,
                self._preprocess,
                self._enable_mkldnn,
            ),
        )

    def reconfigure(self, pool_size: int) -> None:
        """Resize the worker pool live (M7.6 settings) while OCR may be in flight.

        Atomically swaps ``self._pool`` under lock so submitters never observe ``None`` and all new
        page submits go to the new pool. The previous pool is drained in a background daemon thread
        (running pages finish, queued futures cancel, wedged children killed after a grace period),
        so the calling ingest thread never blocks on ``shutdown`` or overlaps two full model pools
        serving new work. No-op if the size is unchanged or an engine is injected.
        """
        target = max(1, pool_size)
        if self._engine is not None:
            self._pool_size = target
            return
        with self._reconfigure_lock, self._lock:
            if self._closed or target == self._pool_size:
                self._pool_size = target
                return
            logger.info("starting replacement PaddleOCR process pool (workers=%d)", target)
            new_pool = self._make_pool(target)
            old = self._pool
            self._pool = new_pool
            self._pool_size = target
        if old is not None:
            procs = list((getattr(old, "_processes", None) or {}).values())
            threading.Thread(
                target=_drain_replaced_pool,
                args=(old, procs),
                name="paddleocr-pool-drain",
                daemon=True,
            ).start()
        logger.info("PaddleOCR pool resized to %d workers", target)

    def shutdown(self) -> None:
        """Tear down the worker pool so its model-laden spawn processes do not leak (become
        launchd-owned orphans, ~1 GB each) when the worker stops. Once closed, the pool is NOT
        rebuilt (so a page still in flight at Ctrl-C can't resurrect it). Safe to call repeatedly
        and when no pool was ever started or an in-process engine is used."""
        with self._reconfigure_lock, self._lock:
            self._closed = True
            pool = self._pool
            self._pool = None
        if pool is not None:
            pool.shutdown(wait=True)
            logger.info("PaddleOCR process pool shut down")

    def _executor(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._closed:
                raise RuntimeError("PaddleOCR pool is shut down")
            if self._pool is None:
                logger.info("starting PaddleOCR process pool (workers=%d)", self._pool_size)
                self._pool = self._make_pool(self._pool_size)
            return self._pool

    def ocr_image(self, image_png: bytes) -> OcrPageResult:
        if self._engine is not None:  # in-process (tests)
            return (
                _run_ocr_vote(self._engine, image_png)
                if self._orient_vote
                else _run_ocr(self._engine, image_png)
            )
        # Dispatch to a worker process; many caller threads submitting here drive real
        # cross-page parallelism across ``pool_size`` cores. The 4-way vote (Enhanced) OCRs each
        # page at all four orientations, so it is ~4x slower - opt-in only.
        worker = _worker_ocr_vote if self._orient_vote else _worker_ocr
        pool = self._executor()
        try:
            return pool.submit(worker, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except BrokenProcessPool:
            # A pool child died (e.g. OOM-killed): discard ONLY the pool this future ran on (a
            # concurrent failure may already have replaced it with a healthy pool) and retry once.
            self._discard_pool(expected=pool)
            return self._executor().submit(worker, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except TimeoutError:
            # A wedged child never returns; drop the failed pool and kill its leftover workers so
            # they do not linger holding RAM - the page failure propagates for retry on a new pool.
            self._discard_pool(expected=pool)
            raise
        except CancelledError:
            # Queued page cancelled by a concurrent reconfigure drain: rerun on the current pool.
            return self._executor().submit(worker, image_png).result(timeout=_PAGE_TIMEOUT_S)
        except RuntimeError:
            # Pool shut down between _executor() and submit() (reconfigure/shutdown race).
            if self._closed:
                raise
            current = self._executor()
            if current is pool:
                raise
            return current.submit(worker, image_png).result(timeout=_PAGE_TIMEOUT_S)

    def _mark_cleaned_locked(self, pool: Any) -> bool:
        key = id(pool)
        if key in self._cleaned_pools:
            return False
        self._cleaned_pools[key] = None
        while len(self._cleaned_pools) > _MAX_CLEANED_POOLS:
            self._cleaned_pools.pop(next(iter(self._cleaned_pools)))
        return True

    def _discard_pool(self, expected: Any | None = None) -> None:
        """Discard the failed executor ``expected`` only if it is still the current pool (or clean
        just ``expected`` once if a concurrent caller already swapped in a replacement). Never
        holds the lock while shutting down, and never cleans the same executor twice."""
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


def _as_list(value: Any) -> list[Any]:
    return [] if value is None else list(value)


_BBox = tuple[float, float, float, float]  # (x0, y0, x1, y1) in image pixels


def _ordered(result: Any) -> list[tuple[str, float | None, _BBox | None]]:
    """Recognized lines in reading order (top-to-bottom, left-to-right) with score + bbox.

    ``result`` is PaddleOCR's per-image result (a dict with ``rec_texts``/``rec_scores`` and either
    ``rec_boxes`` [x1,y1,x2,y2] or ``rec_polys``/``dt_polys`` [[x,y]x4]).
    """
    texts = _as_list(result.get("rec_texts"))
    scores = [float(s) for s in _as_list(result.get("rec_scores"))]
    boxes = result.get("rec_boxes")
    polys = result.get("rec_polys")
    if polys is None:
        polys = result.get("dt_polys")

    def bbox(i: int) -> _BBox | None:
        if boxes is not None and i < len(boxes):
            b = boxes[i]
            return (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        if polys is not None and i < len(polys):
            pts = polys[i]
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            return (min(xs), min(ys), max(xs), max(ys))
        return None

    def top_left(i: int) -> tuple[float, float]:
        bb = bbox(i)
        return (bb[1], bb[0]) if bb else (float(i), 0.0)

    # Bucket the y-coordinate so lines on the same row sort left-to-right.
    order = sorted(range(len(texts)), key=lambda i: (round(top_left(i)[0] / 10.0), top_left(i)[1]))
    return [(str(texts[i]), (scores[i] if i < len(scores) else None), bbox(i)) for i in order]


def assemble_text(result: Any) -> tuple[str, list[float]]:
    """Join a result's recognized lines in reading order; returns the text + per-line scores."""
    items = _ordered(result)
    text = "\n".join(t for t, _, _ in items)
    scores = [s for _, s, _ in items if s is not None]
    return text, scores


def assemble_lines(result: Any) -> list[tuple[str, _BBox]]:
    """Recognized lines (non-empty, with a box) in reading order, for the positioned text layer."""
    return [(t, bb) for t, _, bb in _ordered(result) if bb is not None and t.strip()]
