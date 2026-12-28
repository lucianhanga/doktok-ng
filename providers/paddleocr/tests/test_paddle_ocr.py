"""Tests for PaddleOCR result assembly (no paddle/paddlepaddle needed)."""

from __future__ import annotations

import pytest
from doktok_provider_paddleocr.ocr import PaddleOcr, assemble_lines, assemble_text


def test_assembles_lines_in_reading_order() -> None:
    # Lines given out of order; boxes are [x1, y1, x2, y2].
    result = {
        "rec_texts": ["world", "Hello", "second line"],
        "rec_scores": [0.9, 0.99, 0.95],
        "rec_boxes": [
            [120, 10, 200, 30],  # "world"  (row 0, right)
            [10, 12, 90, 30],  # "Hello"  (row 0, left)
            [10, 60, 200, 80],  # "second line" (row 1)
        ],
    }
    text, scores = assemble_text(result)
    assert text == "Hello\nworld\nsecond line"
    assert scores == [0.99, 0.9, 0.95]


def test_assemble_lines_returns_boxes_in_reading_order() -> None:
    # Same fixture as the ordering test; assemble_lines pairs each line with its bbox for the
    # positioned searchable-PDF text layer.
    result = {
        "rec_texts": ["world", "Hello"],
        "rec_scores": [0.9, 0.99],
        "rec_boxes": [[120, 10, 200, 30], [10, 12, 90, 30]],
    }
    lines = assemble_lines(result)
    assert [t for t, _ in lines] == ["Hello", "world"]  # reading order
    assert lines[0][1] == (10.0, 12.0, 90.0, 30.0)  # "Hello" box (x0,y0,x1,y1)
    # Lines without a usable box are dropped (the layer needs coordinates).
    assert assemble_lines({"rec_texts": ["x"], "rec_scores": [0.5]}) == []


def test_handles_polys_and_empty() -> None:
    poly_result = {
        "rec_texts": ["B", "A"],
        "rec_scores": [0.8, 0.85],
        "rec_polys": [
            [[10, 100], [50, 100], [50, 120], [10, 120]],  # "B" lower
            [[10, 10], [50, 10], [50, 30], [10, 30]],  # "A" upper
        ],
    }
    text, _ = assemble_text(poly_result)
    assert text == "A\nB"
    assert assemble_text({"rec_texts": [], "rec_scores": []}) == ("", [])


def test_ocr_image_uses_injected_engine() -> None:
    import io

    image_mod = pytest.importorskip("PIL.Image")  # decode needs pillow + numpy (the `engine` extra)
    pytest.importorskip("numpy")

    class FakeEngine:
        def predict(self, image: object) -> list[dict[str, object]]:
            return [
                {"rec_texts": ["page text"], "rec_scores": [0.97], "rec_boxes": [[0, 0, 10, 10]]}
            ]

    # A small valid PNG that PIL can decode without paddle installed.
    buffer = io.BytesIO()
    image_mod.new("RGB", (4, 4), "white").save(buffer, format="PNG")
    png = buffer.getvalue()
    ocr = PaddleOcr(engine=FakeEngine())
    result = ocr.ocr_image(png)
    assert result.text == "page text"
    assert result.confidence is not None and abs(result.confidence - 0.97) < 1e-6


def test_run_ocr_assembles_from_engine() -> None:
    import io

    image_mod = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")
    from doktok_provider_paddleocr.ocr import _run_ocr

    class FakeEngine:
        def predict(self, image: object) -> list[dict[str, object]]:
            return [{"rec_texts": ["hi"], "rec_scores": [0.8], "rec_boxes": [[0, 0, 5, 3]]}]

    buffer = io.BytesIO()
    image_mod.new("RGB", (6, 4), "white").save(buffer, format="PNG")  # width=6, height=4
    page = _run_ocr(FakeEngine(), buffer.getvalue())
    assert page.text == "hi" and page.confidence is not None and abs(page.confidence - 0.8) < 1e-6
    # The per-line box + image pixel size are carried through for the positioned/persisted layer.
    assert len(page.lines) == 1
    line = page.lines[0]
    assert (line.text, line.x0, line.y0, line.x1, line.y1) == ("hi", 0, 0, 5, 3)
    assert (page.width, page.height) == (6, 4)


def test_orientation_vote_picks_the_best_rotation() -> None:
    import io

    image_mod = pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")
    from doktok_provider_paddleocr.ocr import _run_ocr_vote

    class FakeEngine:
        # Confident only when the image is portrait (taller than wide) - i.e. correctly upright.
        def predict(self, image: object) -> list[dict[str, object]]:
            height, width = image.shape[:2]  # type: ignore[attr-defined]
            score = 0.99 if height > width else 0.3
            return [{"rec_texts": ["text"], "rec_scores": [score], "rec_boxes": [[0, 0, 5, 5]]}]

    buffer = io.BytesIO()
    image_mod.new("RGB", (40, 10), "white").save(buffer, format="PNG")  # landscape (sideways)
    page = _run_ocr_vote(FakeEngine(), buffer.getvalue())
    assert page.rotation == 90  # rotating 90deg makes it portrait -> highest-confidence orientation
    assert page.confidence == 0.99


def test_no_engine_dispatches_to_worker_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without an injected engine, ocr_image submits to the process pool. Here we stub the executor
    # with an inline one and a fake worker engine, so no real subprocess/paddle is needed.
    import doktok_provider_paddleocr.ocr as ocr_mod

    class _Future:
        def __init__(self, value: object) -> None:
            self._value = value

        def result(self, timeout: float | None = None) -> object:
            return self._value

    class _InlineExecutor:
        def submit(self, fn: object, *args: object) -> _Future:
            return _Future(fn(*args))  # type: ignore[operator]

    class FakeEngine:
        def predict(self, image: object) -> list[dict[str, object]]:
            return [{"rec_texts": ["X"], "rec_scores": [0.9], "rec_boxes": [[0, 0, 5, 5]]}]

    pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")
    import io

    monkeypatch.setattr(ocr_mod, "_WORKER_ENGINE", FakeEngine())
    monkeypatch.setattr(PaddleOcr, "_executor", lambda self: _InlineExecutor())

    buffer = io.BytesIO()
    __import__("PIL.Image")
    from PIL import Image

    Image.new("RGB", (4, 4), "white").save(buffer, format="PNG")
    result = PaddleOcr(pool_size=4).ocr_image(buffer.getvalue())
    assert result.text == "X" and result.confidence is not None


def test_reconfigure_resizes_the_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    import doktok_provider_paddleocr.ocr as ocr_mod

    shutdowns: list[tuple[bool, bool | None]] = []
    drained = threading.Event()

    class _FakePool:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs
            self.max_workers = kwargs.get("max_workers")

        def shutdown(self, wait: bool, cancel_futures: bool | None = None) -> None:
            shutdowns.append((wait, cancel_futures))
            drained.set()

    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _FakePool)
    ocr = PaddleOcr(pool_size=4)
    first = ocr._executor()  # build the pool at size 4
    ocr.reconfigure(8)  # atomic swap -> new pool installed immediately, old pool drained async

    assert drained.wait(2.0)
    assert ocr._pool is not None and ocr._pool is not first
    assert ocr._pool_size == 8
    assert shutdowns == [(True, True)]  # old pool drained with cancel_futures=True
    ocr.reconfigure(8)  # same size -> no-op
    assert shutdowns == [(True, True)]


def test_reconfigure_with_injected_engine_is_noop() -> None:
    ocr = PaddleOcr(engine="fake-engine")
    ocr.reconfigure(8)
    assert ocr._pool_size == 8  # size recorded, but there is no pool to tear down


def test_executor_built_lazily_with_pool_size(monkeypatch: pytest.MonkeyPatch) -> None:
    import doktok_provider_paddleocr.ocr as ocr_mod

    captured: dict[str, object] = {}

    class _FakePool:
        def __init__(
            self,
            *,
            max_workers: int,
            initializer: object,
            initargs: tuple[object, ...],
            **_kwargs: object,
        ) -> None:
            captured["max_workers"] = max_workers
            captured["initargs"] = initargs

    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _FakePool)
    ocr = PaddleOcr(pool_size=6)
    first = ocr._executor()
    assert ocr._executor() is first  # built once, then reused
    assert captured["max_workers"] == 6
    assert captured["initargs"] == (
        "german",
        "PP-OCRv5_mobile_det",
        "latin_PP-OCRv5_mobile_rec",
        1,
        False,  # preprocess off by default (standard profile)
        True,  # enable_mkldnn default (M13 deploy work)
    )


def test_preprocess_flag_passed_to_worker_init(monkeypatch: pytest.MonkeyPatch) -> None:
    import doktok_provider_paddleocr.ocr as ocr_mod

    captured: dict[str, tuple[object, ...]] = {}

    class _FakePool:
        def __init__(
            self,
            *,
            max_workers: int,
            initializer: object,
            initargs: tuple[object, ...],
            **_kwargs: object,
        ) -> None:
            captured["initargs"] = initargs

    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _FakePool)
    PaddleOcr(pool_size=1, preprocess=True)._executor()
    assert captured["initargs"][-1] is True  # enhanced profile enables the preprocessors


def test_shutdown_tears_down_the_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    import doktok_provider_paddleocr.ocr as ocr_mod

    calls: dict[str, object] = {}

    class _FakePool:
        def __init__(self, **_kwargs: object) -> None: ...

        def shutdown(self, wait: bool) -> None:
            calls["wait"] = wait

    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _FakePool)
    ocr = PaddleOcr(pool_size=2)
    ocr._executor()  # start the pool
    ocr.shutdown()
    assert calls["wait"] is True  # joined so spawn workers exit instead of orphaning
    assert ocr._pool is None
    ocr.shutdown()  # idempotent: safe with no pool running
    # Once closed the pool is NOT rebuilt - a page in flight at Ctrl-C can't resurrect it.
    with pytest.raises(RuntimeError, match="shut down"):
        ocr._executor()


def test_pick_orientation_biases_to_upright_on_near_tie() -> None:
    from doktok_provider_paddleocr.ocr import _pick_orientation

    # 180 edges out 0 but within the margin -> keep upright (the reported re-OCR upside-down bug:
    # textline-orientation makes an upright page and its 180 twin read about equally).
    assert _pick_orientation({0: 1.0, 90: 0.2, 180: 1.05, 270: 0.2}) == 0
    # A genuinely sideways page reads far better upright -> still rotates.
    assert _pick_orientation({0: 0.3, 90: 0.99, 180: 0.3, 270: 0.2}) == 90
    # A genuine upside-down page (clearly better at 180) still flips.
    assert _pick_orientation({0: 0.5, 90: 0.2, 180: 0.9, 270: 0.2}) == 180


def test_broken_pool_is_rebuilt_and_page_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    # An OOM-killed pool child breaks the whole ProcessPoolExecutor (BrokenProcessPool). ocr_image
    # must rebuild the pool and retry the page instead of failing every later document until the
    # worker restarts (the production outage from 2026-10-24).
    from concurrent.futures.process import BrokenProcessPool

    import doktok_provider_paddleocr.ocr as ocr_mod

    class _Future:
        def __init__(self, value: object) -> None:
            self._value = value

        def result(self, timeout: float | None = None) -> object:
            return self._value

    class _BrokenPool:
        def submit(self, fn: object, *args: object) -> _Future:
            raise BrokenProcessPool("A child process terminated abruptly")

        def shutdown(self, wait: bool = True) -> None: ...

    class _WorkingPool:
        def submit(self, fn: object, *args: object) -> _Future:
            return _Future(fn(*args))  # type: ignore[operator]

        def shutdown(self, wait: bool = True) -> None: ...

    pool_kinds = iter([_BrokenPool, _WorkingPool])
    builds: list[object] = []

    def _factory(**kwargs: object) -> object:
        pool = next(pool_kinds)()
        builds.append(pool)
        return pool

    class FakeEngine:
        def predict(self, image: object) -> list[dict[str, object]]:
            return [{"rec_texts": ["X"], "rec_scores": [0.9], "rec_boxes": [[0, 0, 5, 5]]}]

    pytest.importorskip("PIL.Image")
    pytest.importorskip("numpy")
    monkeypatch.setattr(ocr_mod, "_WORKER_ENGINE", FakeEngine())
    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _factory)

    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, format="PNG")
    ocr = PaddleOcr(pool_size=2)
    assert ocr.ocr_image(buffer.getvalue()).text == "X"
    assert len(builds) == 2  # the broken pool was replaced, not reused
    # Later pages keep using the rebuilt pool - no further rebuilds.
    assert ocr.ocr_image(buffer.getvalue()).text == "X"
    assert len(builds) == 2


def test_pool_uses_spawn_context_and_page_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pool must spawn (fork inside the multi-threaded worker deadlocks children) and every
    page call must carry a timeout so a wedged child can never hang the worker (2026-10-26)."""
    from typing import Any

    import doktok_provider_paddleocr.ocr as mod

    captured: dict[str, Any] = {}
    sentinel = object()

    class _FakeFuture:
        def result(self, timeout: float | None = None) -> Any:
            captured["timeout"] = timeout
            return sentinel

    class _FakePool:
        def __init__(self, **kwargs: Any) -> None:
            captured["kwargs"] = kwargs

        def submit(self, fn: Any, payload: bytes) -> _FakeFuture:
            return _FakeFuture()

        def shutdown(self, wait: bool = True) -> None:
            pass

    monkeypatch.setattr(mod, "ProcessPoolExecutor", _FakePool)
    ocr = PaddleOcr(pool_size=2)
    assert ocr.ocr_image(b"png") is sentinel
    assert captured["kwargs"]["mp_context"].get_start_method() == "spawn"
    assert captured["timeout"] == mod._PAGE_TIMEOUT_S


def test_wedged_child_discards_pool_and_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    from typing import Any

    import doktok_provider_paddleocr.ocr as mod

    class _WedgedFuture:
        def result(self, timeout: float | None = None) -> Any:
            raise TimeoutError

    class _FakePool:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def submit(self, fn: Any, payload: bytes) -> _WedgedFuture:
            return _WedgedFuture()

        def shutdown(self, wait: bool = True) -> None:
            pass

    monkeypatch.setattr(mod, "ProcessPoolExecutor", _FakePool)
    ocr = PaddleOcr(pool_size=1)
    with pytest.raises(TimeoutError):
        ocr.ocr_image(b"png")
    assert ocr._pool is None  # wedged pool dropped so the next call rebuilds fresh
