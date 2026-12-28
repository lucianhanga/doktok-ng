"""Pool discard identity fencing, child reaping, non-blocking reconfigure and pixel cap tests."""

from __future__ import annotations

import io
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import doktok_provider_paddleocr.ocr as ocr_mod
import pytest
from PIL import Image


class _Future:
    def __init__(self, fn: Callable[[], Any]) -> None:
        self._fn = fn

    def result(self, timeout: float | None = None) -> Any:
        return self._fn()


class _FakePopen:
    """Popen-like process handle (poll()/kill()) whose kill count persists."""

    def __init__(self, alive: bool = True) -> None:
        self.alive = alive
        self.kills = 0

    def poll(self) -> int | None:
        return None if self.alive else 0

    def kill(self) -> None:
        self.kills += 1


class _Pool:
    def __init__(
        self,
        max_workers: int = 1,
        *,
        behavior: Callable[[], Any] | None = None,
        procs: list[_FakePopen] | None = None,
    ) -> None:
        self.max_workers = max_workers
        self.behavior = behavior
        self.submits = 0
        self.shutdown_calls: list[tuple[bool, bool | None]] = []
        self.shutting_down = False
        self.block_drain = False
        self.release_drain = threading.Event()
        self.drain_exited = threading.Event()
        self._processes = dict(enumerate(procs or []))

    def submit(self, fn: Any, *args: Any) -> _Future:
        if self.shutting_down:
            raise RuntimeError("cannot schedule new futures after shutdown")
        self.submits += 1
        return _Future(lambda: self.behavior() if self.behavior else "ok")

    def shutdown(self, wait: bool = True, cancel_futures: bool | None = None) -> None:
        self.shutdown_calls.append((wait, cancel_futures))
        self.shutting_down = True
        if wait and self.block_drain:
            self.release_drain.wait(timeout=5.0)
            self.drain_exited.set()


def test_stale_discard_leaves_replacement_pool_untouched_and_cleans_old_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc0, proc1 = _FakePopen(), _FakePopen()
    p0, p1 = _Pool(2, procs=[proc0]), _Pool(2, procs=[proc1])
    ocr: Any = ocr_mod.PaddleOcr(pool_size=2)
    ocr._pool = p1

    # P0 failed and was replaced by P1 without cleanup; late P0 failure discards expected=p0.
    ocr._discard_pool(expected=p0)
    ocr._discard_pool(expected=p0)  # second discard of same P0 is a no-op
    assert ocr._pool is p1
    assert p1.shutdown_calls == [] and proc1.kills == 0
    assert len(p0.shutdown_calls) == 1 and p0.shutdown_calls[0] == (False, True)
    assert proc0.kills == 1


def test_discard_concurrent_ocr_image_race_keeps_p1_and_retries_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_b = threading.Event()
    b_started = threading.Event()

    def slow_fail() -> Any:
        b_started.set()
        release_b.wait(5.0)
        raise BrokenProcessPool("P0 child OOM")

    proc0, proc1 = _FakePopen(), _FakePopen()
    p0, p1 = _Pool(1, behavior=slow_fail, procs=[proc0]), _Pool(1, procs=[proc1])
    seq = iter([p0, p1])
    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", lambda **kw: next(seq))

    ocr: Any = ocr_mod.PaddleOcr(pool_size=1)
    results: list[Any] = []
    tb = threading.Thread(target=lambda: results.append(ocr.ocr_image(b"png")))
    tb.start()
    assert b_started.wait(2.0)

    # Thread A discards P0 and builds healthy P1 on its retry before thread B's P0 future raises.
    ocr._discard_pool(expected=p0)
    assert ocr._executor() is p1
    release_b.set()
    tb.join(timeout=5.0)
    assert not tb.is_alive() and results == ["ok"]
    assert ocr._pool is p1
    assert p1.shutdown_calls == [] and proc1.kills == 0
    assert len(p0.shutdown_calls) == 1 and proc0.kills == 1


def test_paddle_timeout_kills_failed_pool_children_with_popen_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alive_proc, dead_proc = _FakePopen(alive=True), _FakePopen(alive=False)
    wedged = _Pool(
        1, behavior=lambda: (_ for _ in ()).throw(TimeoutError()), procs=[alive_proc, dead_proc]
    )
    fresh = _Pool(1)
    pools = iter([wedged, fresh])
    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", lambda **kw: next(pools))

    ocr: Any = ocr_mod.PaddleOcr(pool_size=1)
    with pytest.raises(TimeoutError):
        ocr.ocr_image(b"png")
    assert ocr._pool is None
    assert wedged.shutdown_calls == [(False, True)]
    assert alive_proc.kills == 1  # wedged native child SIGKILLed
    assert dead_proc.kills == 0  # already-exited child never killed (no pid-reuse hazard)

    # Rebuild next time on a fresh pool.
    assert ocr.ocr_image(b"png") == "ok"
    assert ocr._pool is fresh


def test_reconfigure_nonblocking_atomic_swap_and_background_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pools: list[_Pool] = []

    def _factory(**kwargs: Any) -> _Pool:
        pool = _Pool(kwargs["max_workers"])
        pool.block_drain = True
        pools.append(pool)
        return pool

    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _factory)
    ocr: Any = ocr_mod.PaddleOcr(pool_size=2)
    p0 = ocr._executor()

    t0 = time.monotonic()
    ocr.reconfigure(5)
    assert time.monotonic() - t0 < 0.3  # must NOT block on old.shutdown

    p1 = ocr._pool
    assert p1 is not None and p1 is not p0 and p1.max_workers == 5
    assert ocr._pool_size == 5
    deadline = time.monotonic() + 2.0
    while not p0.shutting_down and time.monotonic() < deadline:
        time.sleep(0.005)
    assert p0.shutdown_calls == [(True, True)]
    assert not p0.drain_exited.is_set()  # old drain still running in background

    # All new submits after the swap go ONLY to the new pool.
    assert ocr.ocr_image(b"png") == "ok"
    assert p1.submits == 1 and p0.submits == 0

    # Stale reference race: submit to old pool raises RuntimeError -> retried on current pool.
    real_executor = ocr._executor
    calls = iter([p0])
    monkeypatch.setattr(ocr, "_executor", lambda: next(calls, real_executor()))
    assert ocr.ocr_image(b"png") == "ok"
    assert p1.submits == 2 and p0.submits == 0
    monkeypatch.setattr(ocr, "_executor", real_executor)

    # Queued page cancelled by cancel_futures=True drain is also retried on current pool.
    p0.behavior = lambda: (_ for _ in ()).throw(CancelledError())
    p0.shutting_down = False
    it = iter([p0])
    monkeypatch.setattr(ocr, "_executor", lambda: next(it, real_executor()))
    assert ocr.ocr_image(b"png") == "ok"
    assert p1.submits == 3
    monkeypatch.setattr(ocr, "_executor", real_executor)

    # Concurrent hammering during repeated reconfigures: never None, never unhandled errors.
    for pool in pools:
        pool.release_drain.set()
    stop = threading.Event()
    errors: list[BaseException] = []
    results: list[Any] = []

    def hammer() -> None:
        while not stop.is_set():
            try:
                results.append(ocr.ocr_image(b"png"))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

    workers = [threading.Thread(target=hammer) for _ in range(4)]
    for w in workers:
        w.start()
    try:
        for size in (3, 6, 2, 4):
            ocr.reconfigure(size)
    finally:
        stop.set()
        for w in workers:
            w.join(timeout=5.0)
    assert not errors and results and all(r == "ok" for r in results)
    assert ocr._pool is not None and ocr.ocr_image(b"png") == "ok"

    for pool in pools:
        pool.release_drain.set()
        if pool.block_drain and pool.shutting_down and pool is not ocr._pool:
            assert pool.drain_exited.wait(2.0)


def _png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_paddle_pixel_cap_downscales_and_rescales_boxes_to_original_frame() -> None:
    seen_shapes: list[tuple[int, int]] = []

    class _Engine:
        def predict(self, image: Any) -> list[dict[str, Any]]:
            h, w = image.shape[:2]
            seen_shapes.append((w, h))
            return [
                {
                    "rec_texts": ["inbounds", "oob", "full"],
                    "rec_scores": [0.9, 0.8, 0.7],
                    "rec_boxes": [
                        [100, 50, 300, 120],
                        [-50, -20, w + 100, h + 200],
                        [0, 0, w, h],
                    ],
                }
            ]

    page = ocr_mod._run_ocr(_Engine(), _png(4500, 3000))  # 13.5 MP > 12 MP cap
    assert len(seen_shapes) == 1
    w, h = seen_shapes[0]
    assert w * h <= ocr_mod._MAX_INPUT_PIXELS
    assert w * h > 0.95 * ocr_mod._MAX_INPUT_PIXELS
    # Reported frame size is the original input image so overlay/PDF scale matches page pixels.
    assert (page.width, page.height) == (4500, 3000)

    sx, sy = 4500 / w, 3000 / h
    by_text = {ln.text: ln for ln in page.lines}
    ib = by_text["inbounds"]
    assert ib.x0 == pytest.approx(100 * sx, rel=1e-6)
    assert ib.y0 == pytest.approx(50 * sy, rel=1e-6)
    assert ib.x1 == pytest.approx(300 * sx, rel=1e-6)
    assert ib.y1 == pytest.approx(120 * sy, rel=1e-6)

    full = by_text["full"]
    assert full.x0 == pytest.approx(0.0) and full.y0 == pytest.approx(0.0)
    assert full.x1 == pytest.approx(4500) and full.y1 == pytest.approx(3000)

    oob = by_text["oob"]
    assert (oob.x0, oob.y0) == (0.0, 0.0)  # never negative
    assert (oob.x1, oob.y1) == (4500.0, 3000.0)  # never out of original bounds


def test_paddle_small_image_not_downscaled() -> None:
    seen: list[tuple[int, int]] = []

    class _Engine:
        def predict(self, image: Any) -> list[dict[str, Any]]:
            seen.append((image.shape[1], image.shape[0]))
            return [{"rec_texts": ["hi"], "rec_scores": [1.0], "rec_boxes": [[1, 2, 5, 6]]}]

    page = ocr_mod._run_ocr(_Engine(), _png(20, 10))
    assert seen == [(20, 10)]
    assert (page.width, page.height) == (20, 10)
    assert page.lines[0].x0 == 1.0 and page.lines[0].y0 == 2.0
