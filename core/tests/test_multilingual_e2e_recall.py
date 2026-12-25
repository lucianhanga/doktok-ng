from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import QueryFilters, SearchHit
from doktok_core.chat.deep import run_deep
from doktok_core.chat.quick import run_quick
from doktok_core.rag.reranker import RrfPassthroughReranker

TARGET_TEXT = (
    "BUNDESREPUBLIK DEUTSCHLAND Einburgerungsurkunde Viviana Cornelia Cotirlea "
    "erwarb die deutsche Staatsangehorigkeit durch Einburgerung am 20. Januar 2012."
)


class _U:
    def __init__(self, raw: str) -> None:
        self.raw = raw

    def complete(self, prompt: str) -> str:
        return self.raw

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=30, answer_tokens=20)


class _Ans:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return "Viviana Cotirlea wurde am 20. Januar 2012 deutscher Staatsbürger [1]."

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        yield ChatChunk(kind="answer", text=self.complete(prompt))


class _SimulatedCorpusRetriever:
    """Models prod behavior: English question vector ranks target poorly, German keyword query
    ranks it #1. `fts_search` simulates umlaut-folded prefix OR-FTS finding it #1."""

    def __init__(self) -> None:
        self.target = SearchHit(
            chunk_id="urkunde-c1",
            document_id="doc-urkunde",
            title="Einbürgerungsurkunde von Viviana Cornelia Cotirlea",
            snippet=TARGET_TEXT,
            text=TARGET_TEXT,
            page_start=1,
            score=0.02,
        )

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        q = query.lower()
        noise = [
            SearchHit(
                chunk_id=f"noise-{i}",
                document_id=f"doc-noise-{i}",
                snippet=f"Bank statement transaction {i}",
                text="Bank statement",
                score=0.05 - i * 0.001,
            )
            for i in range(limit)
        ]
        if "einb" in q or "staatsangehor" in q or "einburgerung" in q:
            return [self.target, *noise[: limit - 1]]
        return noise

    def fts(self, phrases: Any, limit: int, filters: QueryFilters | None) -> list[SearchHit]:
        joined = " ".join(phrases).lower()
        if "cotirlea" in joined and ("einbürgerung" in joined or "einburgerung" in joined):
            return [self.target]
        return []


UNDERSTAND_JSON = json.dumps(
    {
        "query": "When did Viviana Cotirlea become a German citizen?",
        "search_queries": [
            "Viviana Cotirlea Einbürgerung Datum deutsche Staatsangehörigkeit",
            "Viviana Cotirlea German citizenship date",
            "Viviana Cotirlea cetățenie germană dată",
        ],
        "terms_en": ["German citizenship"],
        "terms_de": ["Einbürgerung", "deutsche Staatsbürgerschaft"],
        "terms_ro": ["cetățenie germană"],
        "entities": ["Viviana Cotirlea"],
    }
)


def test_quick_recovers_german_document_for_english_question() -> None:
    r = _SimulatedCorpusRetriever()
    ans = _Ans()
    res = run_quick(
        "t1",
        "when viviana cotirlea bekame a german citizen?",
        understand_model=_U(UNDERSTAND_JSON),
        answer_model=ans,
        retriever=r,
        fts_search=r.fts,
        limit=10,
    )
    assert ans.prompts and TARGET_TEXT[:60] in ans.prompts[0]
    assert res.grounded is True
    assert any(c.document_id == "doc-urkunde" for c in res.citations)


def test_deep_self_contained_recovers_german_document() -> None:
    r = _SimulatedCorpusRetriever()
    ans = _Ans()
    res = run_deep(
        "t1",
        "when viviana cotirlea bekame a german citizen?",
        understand_model=_U(UNDERSTAND_JSON),
        answer_model=ans,
        retriever=r,
        reranker=RrfPassthroughReranker(),
        fts_search=r.fts,
        limit=10,
    )
    assert ans.prompts and TARGET_TEXT[:60] in ans.prompts[0]
    assert res.grounded is True
