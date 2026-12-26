from __future__ import annotations

import threading
from collections.abc import Callable

from doktok_core.caching import BoundedTtlCache


def test_ttl_hit_and_expiry_and_max_entries() -> None:
    clock = [0.0]
    cache: BoundedTtlCache[int] = BoundedTtlCache(10.0, max_entries=2, clock=lambda: clock[0])
    calls = []

    def make(v: int) -> Callable[[], int]:
        def _run() -> int:
            calls.append(v)
            return v

        return _run

    assert cache.get_or_compute("a", make(1)) == 1
    assert cache.get_or_compute("a", make(99)) == 1
    assert calls == [1]
    clock[0] = 11.0
    assert cache.get_or_compute("a", make(2)) == 2
    cache.get_or_compute("b", make(3))
    clock[0] = 12.0
    cache.get_or_compute("c", make(4))  # evicts oldest (a) when exceeding max=2
    assert cache.get_or_compute("b", make(99)) == 3
    assert cache.get_or_compute("c", make(99)) == 4


def test_concurrent_same_key_computes_once() -> None:
    cache: BoundedTtlCache[str] = BoundedTtlCache(10.0)
    barrier = threading.Barrier(8)
    calls = []

    def work() -> str:
        barrier.wait()
        return cache.get_or_compute("k", _slow_compute)

    def _slow_compute() -> str:
        calls.append(1)
        import time

        time.sleep(0.05)
        return "v"

    out: list[str] = []
    ts = [threading.Thread(target=lambda: out.append(work())) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert out == ["v"] * 8
    assert calls == [1]
