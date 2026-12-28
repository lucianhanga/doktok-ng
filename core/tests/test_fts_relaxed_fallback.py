"""Unit tests for sparse-only relaxed FTS fallback and anchor-OR query builder (#1240)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, cast

from doktok_core.chat.query_expansion import build_anchor_tsquery
from doktok_retrieval_hybrid.retriever import HybridPostgresRetriever
from doktok_storage_postgres import Database


def _row(cid: str, rank: float) -> dict[str, Any]:
    return {
        "chunk_id": cid,
        "document_id": f"doc-{cid}",
        "page_start": 1,
        "page_end": 1,
        "text": cid,
        "original_filename": f"{cid}.jpg",
        "title": cid,
        "rank": rank,
    }


class _FakeCursor:
    def __init__(
        self, batches: list[list[dict[str, Any]]], calls: list[tuple[str, tuple[Any, ...]]]
    ):
        self._batches = batches
        self._calls = calls
        self._current: list[dict[str, Any]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> _FakeCursor:
        self._calls.append((sql, params))
        self._current = self._batches.pop(0) if self._batches else []
        return self

    def fetchall(self) -> list[dict[str, Any]]:
        return self._current


class _FakeConn:
    def __init__(self, cur: _FakeCursor) -> None:
        self._cur = cur

    def __enter__(self) -> _FakeConn:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def cursor(self, row_factory: Any = None) -> _FakeCursor:
        return self._cur


class _FakeDb:
    def __init__(self, batches: list[list[dict[str, Any]]]) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self._cur = _FakeCursor(batches, self.calls)

    @contextmanager
    def connection(self) -> Any:
        yield _FakeConn(self._cur)


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 4 for _ in texts]


def _retr(fake: _FakeDb) -> HybridPostgresRetriever:
    return HybridPostgresRetriever(cast(Database, fake), _Emb())


def test_relaxed_fallback_not_run_when_strict_has_enough_rows() -> None:
    fake = _FakeDb([[_row(f"c{i}", 1.0) for i in range(5)]])
    rows = _retr(fake)._fts_text_rows("t", ["alpha", "beta"], "'alpha':*", "'alpha':*", "", (), 20)
    assert [r["chunk_id"] for r in rows] == ["c0", "c1", "c2", "c3", "c4"]
    assert len(fake.calls) == 1  # no extra round-trip on healthy strict hits


def test_relaxed_fallback_runs_once_on_empty_strict_and_bounds_limit() -> None:
    strict_row = _row("strict0", 9.0)
    relaxed_rows = [_row("strict0", 3.0), _row("r1", 2.0), _row("r2", 1.5), _row("r3", 1.2)]
    fake = _FakeDb([[strict_row], relaxed_rows])
    rows = _retr(fake)._fts_text_rows("t", ["Führerschein", "Hanga"], "((strict))", "", "", (), 3)
    assert len(fake.calls) == 2
    assert [r["chunk_id"] for r in rows] == ["strict0", "r1", "r2"]  # strict first, deduped, capped
    relaxed_param = fake.calls[1][1][4]
    assert isinstance(relaxed_param, str) and " & " not in relaxed_param
    assert "'fuhrerschein':*" in relaxed_param and "'hanga':" in relaxed_param


def test_build_anchor_tsquery_folds_stopwords_and_caps() -> None:
    tsq = build_anchor_tsquery(["der Führerschein und 2.DanielDennis von Hanga/Name"])
    assert " & " not in tsq
    assert "'fuhrerschein':*" in tsq
    assert "'daniel':" in tsq and "'dennis':" in tsq and "'hanga':*" in tsq
    assert "'der'" not in tsq and "'von'" not in tsq
    many = build_anchor_tsquery(["alpha beta gamma delta epsilon zeta eta theta iota kappa"])
    assert len(many.split(" | ")) == 8
