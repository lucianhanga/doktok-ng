from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from doktok_contracts.schemas import SearchHit
from doktok_core.rag.reranker import RrfPassthroughReranker
from doktok_core.tools.library import (
    ReadDocumentPagesTool,
    ReadPagesArgs,
    RetrieveArgs,
    RetrievePassagesTool,
)


def test_read_pages_filename_fallback() -> None:
    doc = SimpleNamespace(
        id="hex1", title="T", original_filename="0000367.pdf", storage_path="/s/hex1"
    )
    docs = SimpleNamespace(
        get=lambda t, d: doc if d == "hex1" else None,
        list_documents=lambda t, *, q=None, **k: (
            ([doc], 1, None) if q == "0000367.pdf" else ([], 0, None)
        ),
    )
    tool = ReadDocumentPagesTool(cast(Any, docs), read_bytes=lambda p: b"## Page 1\n751,68 Euro")
    res = tool.run("t1", ReadPagesArgs(document_id="0000367.pdf", page_start=1, page_end=1))
    assert res.ok and "751,68" in res.summary and res.citations[0].document_id == "hex1"


def test_retrieve_passages_graph_gated_diverse_and_shows_ids() -> None:
    class _G:
        def __init__(self) -> None:
            self.calls = 0

        def retrieve(self, t: str, q: str, *, limit: int = 10) -> Any:
            self.calls += 1
            return SimpleNamespace(hits=[])

    class _R:
        def search(self, t: str, q: str, limit: int = 10, **k: Any) -> list[SearchHit]:
            return [
                SearchHit(
                    chunk_id=f"c{i}", document_id="docA", text=f"t{i}", snippet="s", score=0.5
                )
                for i in range(4)
            ] + [SearchHit(chunk_id="cb", document_id="docB", text="other", snippet="s", score=0.4)]

    g = _G()
    tool = RetrievePassagesTool(
        cast(Any, _R()), reranker=RrfPassthroughReranker(), graph_retriever=cast(Any, g)
    )
    res = tool.run("t1", RetrieveArgs(query="Krankenversicherung 2022 Beitrag", limit=3))
    assert g.calls == 0
    assert {c.document_id for c in res.citations} == {"docA", "docB"}
    assert "id=docB" in res.summary
