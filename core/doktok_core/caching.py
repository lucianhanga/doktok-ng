"""Small thread-safe bounded TTL cache with per-key single-flight computation."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable


class BoundedTtlCache[T]:
    """Thread-safe TTL cache bounded by entry count; coalesces concurrent computes per key."""

    def __init__(
        self,
        ttl_seconds: float,
        *,
        max_entries: int = 512,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._max = max(1, max_entries)
        self._clock = clock
        self._guard = threading.Lock()
        self._values: dict[Hashable, tuple[float, T]] = {}
        self._locks: dict[Hashable, threading.Lock] = {}

    def get_or_compute(self, key: Hashable, compute: Callable[[], T]) -> T:
        now = self._clock()
        with self._guard:
            hit = self._values.get(key)
            if hit is not None and hit[0] > now:
                return hit[1]
            key_lock = self._locks.setdefault(key, threading.Lock())

        with key_lock:
            now = self._clock()
            with self._guard:
                hit = self._values.get(key)
                if hit is not None and hit[0] > now:
                    return hit[1]
            value = compute()
            expires_at = self._clock() + self._ttl
            with self._guard:
                if len(self._values) >= self._max and key not in self._values:
                    oldest_key = min(self._values, key=lambda k: self._values[k][0])
                    self._values.pop(oldest_key, None)
                    self._locks.pop(oldest_key, None)
                self._values[key] = (expires_at, value)
            return value
