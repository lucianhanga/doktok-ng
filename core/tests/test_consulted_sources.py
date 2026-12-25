from __future__ import annotations

import json
from collections.abc import Iterator

from doktok_contracts.media import ChatChunk
from doktok_contracts.schemas import QueryFilters, SearchHit
from doktok_core.chat.deep import run_deep
from doktok_core.chat.pipeline_common import build_answer_prompt, citations_for_answer
from doktok_core.chat.quick import run_quick
from doktok_core.rag.reranker import RrfPassthroughReranker


class _U:
    def complete(self, prompt: str) -> str:
        return json.dumps({"query": "Allianz contribution 2022", "type_terms": []})


class _Ans:
    def __init__(self, text: str) -> None:
        self.text = text

    def complete(self, prompt: str) -> str:
        return self.text

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        yield ChatChunk(kind="answer", text=self.text)


class _Ret:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        return self.hits[:limit]


def _hits() -> list[SearchHit]:
    return [
        SearchHit(
            chunk_id=f"c{i}",
            document_id=f"d{i}",
            title=f"Doc {i}",
            original_filename=f"doc{i}.pdf",
            snippet=f"snippet {i}",
            text=f"passage body {i}",
            score=0.03 - i * 0.005,
            vector_score=0.7 - i * 0.05,
            page_start=1,
        )
        for i in (1, 2, 3)
    ]


def test_citations_for_answer_default_unchanged_and_consulted_opt_in() -> None:
    hits = _hits()
    rel = {h.chunk_id: 0.9 for h in hits}
    default_cits = citations_for_answer("Answer [2].", hits, rel)
    assert [c.index for c in default_cits] == [2]

    all_cits = citations_for_answer("Answer [2].", hits, rel, include_consulted=True)
    assert [c.index for c in all_cits] == [1, 2, 3]
    assert [c.cited for c in all_cits] == [False, True, False]
    assert all_cits[1].document_id == "d2"  # [2] maps to original passage 2, never renumbered

    comma = citations_for_answer("Answer [1, 3].", hits, rel, include_consulted=True)
    assert [c.cited for c in comma] == [True, False, True]


def test_deep_returns_all_consulted_sources_with_cited_flags() -> None:
    ans = run_deep(
        "t1",
        "What did Lucian pay to Allianz in 2022?",
        understand_model=_U(),  # type: ignore[arg-type]
        answer_model=_Ans("Allianz confirmed €751.68 [2]."),  # type: ignore[arg-type]
        retriever=_Ret(_hits()),  # type: ignore[arg-type]
        reranker=RrfPassthroughReranker(),
        limit=3,
    )
    assert len(ans.citations) == 3
    assert [c.index for c in ans.citations] == [1, 2, 3]
    assert [c.cited for c in ans.citations] == [False, True, False]


def test_quick_returns_all_consulted_sources_with_cited_flags() -> None:
    ans = run_quick(
        "t1",
        "What did Lucian pay to Allianz in 2022?",
        understand_model=_U(),  # type: ignore[arg-type]
        answer_model=_Ans("Allianz confirmed €751.68 [1]."),  # type: ignore[arg-type]
        retriever=_Ret(_hits()),  # type: ignore[arg-type]
        limit=3,
    )
    assert len(ans.citations) == 3
    assert [c.index for c in ans.citations] == [1, 2, 3]
    assert [c.cited for c in ans.citations] == [True, False, False]


def test_prompt_asks_for_all_supporting_citations_as_separate_brackets() -> None:
    p = build_answer_prompt("q", _hits(), [])
    assert "[2] [5]" in p or "[1] [2]" in p
