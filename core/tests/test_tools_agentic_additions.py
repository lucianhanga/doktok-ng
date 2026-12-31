from __future__ import annotations

from types import SimpleNamespace
from typing import cast

from doktok_contracts.ports import (
    CategoryRepository,
    DocumentRepository,
    EntityRepository,
    GraphRetriever,
    RecordRepository,
    Retriever,
    StatsRepository,
)
from doktok_contracts.schemas import GraphRetrieval, SearchHit
from doktok_core.tools.library import (
    MemorySearchArgs,
    MemorySearchTool,
    ReadDocumentPagesTool,
    ReadPagesArgs,
    RetrieveArgs,
    RetrievePassagesTool,
    build_default_registry,
)


def _hit(cid: str, text: str, snippet: str | None = None) -> SearchHit:
    return SearchHit(
        chunk_id=cid,
        document_id=f"doc-{cid}",
        text=text,
        snippet=snippet if snippet is not None else text[:20],
        score=0.5,
    )


class _WideRetriever:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits
        self.seen_limits: list[int] = []

    def search(
        self, tenant_id: str, query: str, limit: int = 8, **kwargs: object
    ) -> list[SearchHit]:
        self.seen_limits.append(limit)
        return self.hits[:limit]


class _Reranker:
    def __init__(self) -> None:
        self.called = 0

    def rerank(self, query: str, hits: list[SearchHit], *, top_k: int) -> list[SearchHit]:
        self.called += 1
        return list(reversed(hits))[:top_k]


class _Graph:
    def __init__(self, hits: list[SearchHit]) -> None:
        self._hits = hits

    def retrieve(self, tenant_id: str, question: str, *, limit: int = 10) -> GraphRetrieval:
        return GraphRetrieval(hits=self._hits)


class _FakeDocs:
    def __init__(self, doc: object | None) -> None:
        self._doc = doc

    def get(self, tenant_id: str, document_id: str) -> object | None:
        return self._doc if document_id == "d1" else None


_CONTENT = (
    "Intro line\n\n## Page 1\nAlpha invoice total is 10.\n\n"
    "## Page 2\nBanana shipment arrived in Hamburg.\n\n## Page 3\nGamma closing notes.\n"
)


def test_read_document_pages_range_and_cap() -> None:
    doc = SimpleNamespace(
        id="d1", title="Invoice", original_filename="inv.pdf", storage_path="/store/d1"
    )
    tool = ReadDocumentPagesTool(
        cast(DocumentRepository, _FakeDocs(doc)),
        read_bytes=lambda path: _CONTENT.encode("utf-8"),
    )
    res = tool.run("t1", ReadPagesArgs(document_id="d1", page_start=2, page_end=2))
    assert res.ok is True
    assert "Banana shipment" in res.summary
    assert "Alpha invoice" not in res.summary and "Gamma" not in res.summary
    assert res.citations[0].page_start == 2 and res.citations[0].page_end == 2
    assert res.citations[0].index == 1 and res.citations[0].document_id == "d1"

    capped = tool.run("t1", ReadPagesArgs(document_id="d1", max_chars=500))
    assert capped.ok and len(capped.summary) <= 500


def test_read_document_pages_query_and_missing_doc() -> None:
    doc = SimpleNamespace(id="d1", title="Doc", original_filename="d.pdf", storage_path="/store/d1")
    tool = ReadDocumentPagesTool(
        cast(DocumentRepository, _FakeDocs(doc)),
        read_bytes=lambda path: _CONTENT.encode("utf-8"),
    )
    res = tool.run("t1", ReadPagesArgs(document_id="d1", query="banana hamburg"))
    assert "Banana shipment" in res.summary
    missing = tool.run("t1", ReadPagesArgs(document_id="nope"))
    assert missing.ok is False and missing.citations == []


def test_memory_search_tool() -> None:
    calls: list[tuple[str, str, int]] = []

    def recall(tid: str, q: str, lim: int) -> list[str]:
        calls.append((tid, q, lim))
        return ["User speaks Romanian", "User likes tea"] if "tea" in q else []

    tool = MemorySearchTool(recall)
    assert tool.name == "memory_search"
    res = tool.run("t1", MemorySearchArgs(query="tea", limit=3))
    assert calls == [("t1", "tea", 3)]
    assert "User speaks Romanian" in res.summary and "User likes tea" in res.summary
    assert res.citations == []
    empty = tool.run("t1", MemorySearchArgs(query="coffee"))
    assert "No relevant memories" in empty.summary


def test_retrieve_passages_reranker_and_graph_wide_pool() -> None:
    retr = _WideRetriever([_hit("c1", "first"), _hit("c2", "second"), _hit("c3", "third")])
    rr = _Reranker()
    graph = _Graph([_hit("c4", "fourth graph hit")])
    tool = RetrievePassagesTool(
        retr,
        reranker=rr,
        graph_retriever=graph,
    )
    res = tool.run("t1", RetrieveArgs(query="q", limit=2))
    assert rr.called == 1
    assert retr.seen_limits[0] >= 20
    assert len(res.citations) == 2
    assert "fourth graph hit" in res.summary or "third" in res.summary


def test_build_default_registry_registers_new_tools() -> None:
    reg = build_default_registry(
        documents=cast(DocumentRepository, _FakeDocs(None)),
        entities=cast(EntityRepository, None),
        retriever=cast(Retriever, _WideRetriever([])),
        records=cast(RecordRepository, None),
        graph_retriever=cast(GraphRetriever, _Graph([])),
        stats=cast(StatsRepository, None),
        categories=cast(CategoryRepository, None),
        memory_recall=lambda t, q, n: [],
    )
    assert "read_document_pages" in reg.names()
    assert "memory_search" in reg.names()


# --- Group 5.5: tool refusals and structured totals ----------------------------------------------


def test_aggregate_transactions_refusal_is_non_ok_with_refused_flag() -> None:
    from doktok_contracts.schemas import AggregationBucket, AggregationResult
    from doktok_core.tools.base import is_tool_ok, is_tool_refusal
    from doktok_core.tools.library import AggregateArgs, AggregateTransactionsTool

    class _Records:
        def aggregate(self, tenant_id: str, intent: object) -> AggregationResult:
            return AggregationResult(
                operation="sum",
                count=3,
                by_currency=[AggregationBucket(currency="EUR", total_minor=4200, count=3)],
            )

    tool = AggregateTransactionsTool(
        cast(RecordRepository, _Records()), cast(DocumentRepository, object())
    )
    refused = tool.run("t1", AggregateArgs(operation="sum", direction="debit"))
    assert refused.ok is False
    assert refused.data["refused"] is True
    assert is_tool_ok(refused) is False and is_tool_refusal(refused) is True
    assert "merchant" in refused.summary.lower()

    by_merchant = tool.run(
        "t1", AggregateArgs(operation="sum", merchant="Hoefner", direction="debit")
    )
    assert by_merchant.ok is True and is_tool_ok(by_merchant) is True
    assert is_tool_refusal(by_merchant) is False
    assert by_merchant.data["totals"] == [{"currency": "EUR", "amount_minor": 4200, "count": 3}]
    assert by_merchant.data["direction"] == "debit"
    assert by_merchant.data["merchant"] == "Hoefner"
    assert by_merchant.data["date_from"] is None and by_merchant.data["date_to"] is None

    by_count = tool.run("t1", AggregateArgs(operation="count", merchant="Hoefner"))
    assert by_count.ok is True and by_count.data["total_count"] == 3
    assert by_count.data["totals"] == [{"currency": "EUR", "amount_minor": 4200, "count": 3}]


def test_count_documents_exposes_total_count_and_totals() -> None:
    from doktok_core.tools.library import CountArgs, CountDocumentsTool

    class _Docs:
        def list_document_ids(
            self, tenant_id: str, **kwargs: object
        ) -> tuple[list[str], int, bool]:
            return ["d1", "d2"], 2, False

        def get(self, tenant_id: str, doc_id: str) -> None:
            return None

    class _Entities:
        def mention_document_ids(self, tenant_id: str, term: str) -> tuple[list[str], int, bool]:
            return ["d1"], 1, False

    tool = CountDocumentsTool(
        cast(DocumentRepository, _Docs()), cast(EntityRepository, _Entities())
    )
    res = tool.run("t1", CountArgs(entity="m-net"))
    assert res.ok is True
    assert res.data["total_count"] == 2
    assert res.data["totals"] == [{"count": 2}, {"count": 1}]
