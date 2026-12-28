"""Agentic retrieve_passages recall improvements (#1240 follow-up):
- combines hybrid search with title/summary-aware fts_or_search lane,
- reranks on clean title+summary context while returning original chunk text/citations,
- caps chunks per document even without a reranker."""

from __future__ import annotations

from typing import Any, cast

from doktok_contracts.schemas import SearchHit
from doktok_core.rag.reranker import RrfPassthroughReranker
from doktok_core.tools.library import RetrieveArgs, RetrievePassagesTool

CARD_ID = "doc-card-actual"
TEMP_ID = "doc-temp-permit"


def _hit(doc_id: str, chunk_id: str, title: str, body: str, summary: str = "") -> SearchHit:
    return SearchHit(
        chunk_id=chunk_id,
        document_id=doc_id,
        original_filename=f"{doc_id}.pdf",
        title=title,
        summary=summary or None,
        snippet=body[:120],
        text=body,
        score=0.5,
    )


class _FakeRetriever:
    def __init__(self, search_hits: list[SearchHit], lex_hits: list[SearchHit]) -> None:
        self._search_hits = search_hits
        self._lex_hits = lex_hits
        self.fts_queries: list[list[str]] = []

    def search(self, tenant_id: str, query: str, limit: int = 10, **kw: Any) -> list[SearchHit]:
        return self._search_hits[:limit]

    def fts_or_search(
        self, tenant_id: str, phrases: list[str], limit: int = 20, **kw: Any
    ) -> list[SearchHit]:
        self.fts_queries.append(list(phrases))
        return self._lex_hits[:limit]


class _ContextScoringReranker:
    """Simulates an LLM reranker that can only match clean title/summary words if provided."""

    def __init__(self) -> None:
        self.seen_texts: list[str] = []

    def rerank(self, query: str, hits: list[SearchHit], *, top_k: int) -> list[SearchHit]:
        self.seen_texts = [h.text for h in hits]
        order = sorted(
            range(len(hits)),
            key=lambda i: (
                "deutscher führerschein" in hits[i].text.lower()
                and "daniel dennis hanga" in hits[i].text.lower()
            ),
            reverse=True,
        )
        return [hits[i] for i in order][:top_k]


def test_combines_lexical_lane_and_reranks_with_clean_metadata() -> None:
    temp_hits = [
        _hit(
            TEMP_ID,
            "tmp-c1",
            "Prüfungsbescheinigung zum Begleiteten Fahren",
            "2.DanielDennis B020RZ48750 temporaere Bescheinigung",
        ),
        _hit("doc-other-1", "o1", "Antrag", "driver license daniel text"),
        _hit("doc-other-2", "o2", "Antrag 2", "driver license daniel text"),
    ]
    card_hit = _hit(
        CARD_ID,
        "card-c1",
        "Deutscher Führerschein von Daniel Dennis Hanga",
        "1.Hanga 2.DanielDennis B020RZ48751",
        "Deutscher Führerschein für Daniel Dennis Hanga aus München.",
    )
    retr = _FakeRetriever(search_hits=temp_hits, lex_hits=[card_hit, temp_hits[0]])
    rr = _ContextScoringReranker()
    tool = RetrievePassagesTool(retr, reranker=rr)

    res = tool.run("dev", RetrieveArgs(query="Daniel driver license", limit=3))
    assert retr.fts_queries == [["Daniel driver license"]]
    assert rr.seen_texts and all("Document title:" in t and "Summary:" in t for t in rr.seen_texts)
    assert res.citations[0].document_id == CARD_ID
    assert card_hit.document_id in [c.document_id for c in res.citations]
    # Returned passage text and summary body must be original OCR text, not the rerank wrapper.
    assert "Document title:" not in res.summary
    assert "Passage text:" not in res.summary
    assert "title=Deutscher Führerschein von Daniel Dennis Hanga" in res.summary


def test_uses_fts_or_search_lane_without_reranker_and_caps_per_doc() -> None:
    many_doc_hits = [_hit("docA", f"a{i}", "Doc A", "same body") for i in range(5)]
    other = _hit("docB", "b0", "Doc B", "other body")
    retr = _FakeRetriever(search_hits=many_doc_hits, lex_hits=[other, many_doc_hits[0]])
    tool = RetrievePassagesTool(retr, reranker=None, graph_retriever=None)

    res = tool.run("t", RetrieveArgs(query="same", limit=3))
    docs = [c.document_id for c in res.citations]
    assert docs.count("docA") <= 2
    assert "docB" in docs
    assert RrfPassthroughReranker is not None


def test_handles_retriever_without_fts_or_search_attribute() -> None:
    class _MinimalR:
        def search(self, t: str, q: str, limit: int = 10) -> list[SearchHit]:
            return [_hit("only", "c0", "Only", "body")]

    from doktok_contracts.ports import Retriever

    tool = RetrievePassagesTool(cast(Retriever, _MinimalR()), reranker=RrfPassthroughReranker())
    res = tool.run("t", RetrieveArgs(query="body", limit=5))
    assert res.ok and len(res.citations) == 1
