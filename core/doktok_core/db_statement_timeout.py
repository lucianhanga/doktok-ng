"""Context-local DB statement timeout scope shared with the Postgres connection pool (#1138)."""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator

_STATEMENT_TIMEOUT_MS: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "doktok_statement_timeout_ms", default=None
)


def current_statement_timeout_ms() -> int | None:
    return _STATEMENT_TIMEOUT_MS.get()


@contextlib.contextmanager
def statement_timeout_scope(timeout_ms: int | None) -> Iterator[None]:
    ms = None if timeout_ms is None else int(timeout_ms)
    if ms is None or ms <= 0:
        yield
        return
    token = _STATEMENT_TIMEOUT_MS.set(ms)
    try:
        yield
    finally:
        _STATEMENT_TIMEOUT_MS.reset(token)
