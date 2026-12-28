"""RapidOCR pool discard identity fencing and non-blocking atomic reconfigure tests."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import doktok_provider_rapidocr.ocr as ocr_mod
import pytest


class _Future:
    def __init__(self, fn: Callable[[], Any]) -> None:
        self._fn = fn

    def result(self, timeout: float | None = None) -> Any:
        return self._fn()


class _FakePopen:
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


def test_stale_discard_leaves_replacement_pool_untouched_and_cleans_old_once() -> None:
    proc0, proc1 = _FakePopen(), _FakePopen()
    p0, p1 = _Pool(1, procs=[proc0]), _Pool(1, procs=[proc1])
    ocr: Any = ocr_mod.RapidOcr(pool_size=1)
    ocr._pool = p0
    ocr._discard_pool(expected=p0)
    assert ocr._pool is None
    ocr._pool = p1

    # Late failure on P0 arrives after P1 installed: must not detach or kill P1, and P0 (already
    # cleaned) must not be cleaned twice.
    ocr._discard_pool(expected=p0)
    ocr._discard_pool(expected=p0)
    assert ocr._pool is p1
    assert p1.shutdown_calls == [] and proc1.kills == 0
    assert len(p0.shutdown_calls) == 1 and proc0.kills == 1


def test_ocr_image_broken_pool_race_discards_only_expected_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b_started = threading.Event()
    release_b = threading.Event()

    def slow_fail() -> Any:
        b_started.set()
        release_b.wait(5.0)
        raise BrokenProcessPool("P0 child died")

    p0 = _Pool(1, behavior=slow_fail, procs=[_FakePopen()])
    p1 = _Pool(1, procs=[_FakePopen()])
    seq = iter([p0, p1])
    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", lambda **kw: next(seq))

    ocr: Any = ocr_mod.RapidOcr(pool_size=1)
    results: list[Any] = []
    tb = threading.Thread(target=lambda: results.append(ocr.ocr_image(b"png")))
    tb.start()
    assert b_started.wait(2.0)

    # Thread A discards P0 and builds P1 on its own retry.
    ocr._discard_pool(expected=p0)
    assert ocr._executor() is p1
    release_b.set()
    tb.join(timeout=5.0)
    assert not tb.is_alive() and results == ["ok"]
    assert ocr._pool is p1 and p1.shutdown_calls == []


def test_rapid_reconfigure_nonblocking_and_swaps_atomically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pools: list[_Pool] = []

    def _factory(**kwargs: Any) -> _Pool:
        pool = _Pool(kwargs["max_workers"])
        pool.block_drain = True
        pools.append(pool)
        return pool

    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _factory)
    ocr: Any = ocr_mod.RapidOcr(pool_size=2)
    p0 = ocr._executor()

    t0 = time.monotonic()
    ocr.reconfigure(4)
    assert time.monotonic() - t0 < 0.3

    p1 = ocr._pool
    assert p1 is not None and p1 is not p0 and p1.max_workers == 4
    assert ocr.ocr_image(b"png") == "ok"
    assert p1.submits == 1 and p0.submits == 0
    assert p1.shutdown_calls == []  # new pool not drained; old pool drains in background
    assert p0.shutdown_calls == [(True, True)] or p0.shutdown_calls == []

    for pool in pools:
        pool.release_drain.set()
    deadline = time.monotonic() + 2.0
    while not p0.drain_exited.is_set() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert p0.drain_exited.is_set()
    assert p0.shutdown_calls == [(True, True)]
