from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from datetime import date
from typing import Any

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import (
    ChatEvent,
    ChatTurn,
    GraphRetrieval,
    GraphTriple,
    QueryFilters,
    SearchHit,
)
from doktok_core.chat.pipeline_common import REFUSAL
from doktok_core.chat.quick import (
    QuickQueryPlan,
    parse_quick_understanding,
    run_quick,
    run_quick_stream,
)


class FakeAnswer:
    def __init__(self, chunks: list[ChatChunk]) -> None:
        self.chunks = chunks
        self.stream_calls: list[tuple[str, bool | None]] = []
        self.complete_calls = 0

    def complete(self, prompt: str) -> str:
        self.complete_calls += 1
        return "fallback"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        self.stream_calls.append((prompt, think))
        yield from self.chunks

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=200, answer_tokens=30, reasoning_tokens=5, estimated=False)


def _u(prompt_tokens: int = 40, answer_tokens: int = 20) -> LlmUsage:
    return LlmUsage(prompt_tokens=prompt_tokens, answer_tokens=answer_tokens, reasoning_tokens=0)


class _U:
    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.complete_prompts: list[str] = []
        self.stream_calls = 0
        self._u = _u(40, 20)

    def complete(self, prompt: str) -> str:
        self.complete_prompts.append(prompt)
        return self.raw

    def get_last_usage(self) -> LlmUsage:
        return self._u


class FakeRetriever:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits
        self.searches: list[tuple[str, QueryFilters | None]] = []

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        self.searches.append((query, filters))
        return list(self.hits)


class FakeGraph:
    def __init__(self, result: GraphRetrieval) -> None:
        self.result = result
        self.queries: list[str] = []

    def retrieve(self, tenant_id: str, question: str, *, limit: int = 10) -> GraphRetrieval:
        self.queries.append(question)
        return self.result


def _hit(cid: str = "c1", text: str = "Beitrag 120 EUR") -> SearchHit:
    return SearchHit(
        document_id="d1",
        chunk_id=cid,
        original_filename="police.pdf",
        snippet=text,
        text=text,
        score=0.03,
        page_start=3,
    )


def _text(events: list[ChatEvent], typ: str) -> str:
    return "".join(e.delta for e in events if e.type == typ)


def _base_kwargs(
    understand: _U, answer: FakeAnswer, retriever: FakeRetriever, graph: FakeGraph
) -> dict[str, Any]:
    return {
        "understand_model": understand,
        "answer_model": answer,
        "retriever": retriever,
        "graph_retriever": graph,
        "limit": 8,
        "reasoning": False,
    }


def test_parse_quick_understanding_dates_and_fallback() -> None:
    raw = json.dumps(
        {
            "query": "q2",
            "terms_en": ["car insurance", "premium"],
            "terms_de": ["Versicherung"],
            "terms_ro": [],
            "entities": ["M-net"],
            "category": "Finance",
            "date_from": "2023-01-01",
            "date_to": "bad-date",
        }
    )
    plan = parse_quick_understanding(raw, "orig q")
    assert isinstance(plan, QuickQueryPlan)
    assert plan.standalone == "q2"
    assert "car insurance" in plan.search_phrases and "Versicherung" in plan.search_phrases
    assert plan.entities == ["M-net"]
    assert plan.filters is not None and plan.filters.date_from == date(2023, 1, 1)
    assert plan.filters.date_to is None and plan.filters.category == "Finance"

    fb = parse_quick_understanding("garbage", "orig q")
    assert fb.standalone == "orig q" and fb.filters is None


def test_quick_multilingual_terms_reach_fts_and_kag_and_two_llm_calls() -> None:
    u = _U(
        json.dumps(
            {
                "query": "Hauptversicherung Praemie",
                "terms_en": ["car insurance premium"],
                "terms_de": ["Kfz-Versicherung Beitrag"],
                "terms_ro": ["asigurare auto prima"],
                "entities": ["Versicherung"],
                "category": None,
            }
        )
    )
    ans = FakeAnswer(
        [ChatChunk(kind="answer", text="Antwort "), ChatChunk(kind="answer", text="[1].")]
    )
    r = FakeRetriever([_hit()])
    g = FakeGraph(GraphRetrieval(hits=[], triples=[]))
    fts_calls: list[list[str]] = []

    def fts(phrases: Sequence[str], limit: int, filters: QueryFilters | None) -> list[SearchHit]:
        fts_calls.append(list(phrases))
        return [_hit("c2", "car insurance premium 120")]

    g.result = GraphRetrieval(
        hits=[],
        triples=[GraphTriple(subject="A", predicate="insured_by", object="B", chunk_id="c1")],
    )
    events = list(
        run_quick_stream(
            "t1", "Was kostet die Versicherung?", fts_search=fts, **_base_kwargs(u, ans, r, g)
        )
    )

    assert len(u.complete_prompts) == 1 and u.stream_calls == 0
    assert len(ans.stream_calls) == 1 and ans.complete_calls == 0
    assert (
        fts_calls
        and "car insurance premium" in fts_calls[0]
        and "asigurare auto prima" in fts_calls[0]
    )
    assert g.queries and ("car insurance" in g.queries[0] or "asigurare" in g.queries[0])
    assert not [e for e in events if e.type == "reasoning"]
    assert _text(events, "token") == "Antwort [1]."
    done = [e for e in events if e.type == "done"][0]
    assert done.grounded is True
    metrics = [e for e in events if e.type == "metrics"][0].metrics
    assert metrics is not None and metrics.overhead_tokens == 60
    metas = [e for e in events if e.type == "meta"]
    assert metas and metas[0].rewritten_query == "Hauptversicherung Praemie"
    steps_done = [e.trace_step for e in events if e.type == "step" and e.trace_step]
    assert [s.kind for s in steps_done] == ["understand", "retrieve", "compose"]


def test_quick_memory_and_role_labeled_history_in_answer_prompt() -> None:
    u = _U('{"query": "q", "terms_en": []}')
    ans = FakeAnswer([ChatChunk(kind="answer", text="Ok [1]")])
    r = FakeRetriever([_hit()])
    g = FakeGraph(GraphRetrieval())
    hist = [
        ChatTurn(role="user", content="Buna"),
        ChatTurn(role="assistant", content="Salut"),
        ChatTurn(role="system", content="earlier summary"),
    ]
    list(
        run_quick_stream(
            "t1",
            "q",
            recall_memories=lambda _q: ["User speaks Romanian"],
            history=hist,
            **_base_kwargs(u, ans, r, g),
        )
    )
    prompt = ans.stream_calls[0][0]
    assert (
        "User speaks Romanian" in prompt and "User: Buna" in prompt and "Assistant: Salut" in prompt
    )
    assert "User: earlier summary" not in prompt


def test_quick_refuses_without_answer_llm_when_no_evidence() -> None:
    u = _U('{"query": "q", "terms_en": []}')
    ans = FakeAnswer([ChatChunk(kind="answer", text="should not run")])
    r = FakeRetriever([])
    g = FakeGraph(GraphRetrieval())
    events = list(
        run_quick_stream(
            "t1",
            "q",
            recall_memories=lambda _q: ["some memory"],
            **_base_kwargs(u, ans, r, g),
        )
    )
    assert not ans.stream_calls
    assert _text(events, "token") == REFUSAL
    assert [e for e in events if e.type == "done"][0].grounded is False


def test_quick_understand_failure_falls_back_and_run_quick_returns_raganswer() -> None:
    u = _U("not json")
    ans = FakeAnswer([ChatChunk(kind="answer", text="A [1]")])
    r = FakeRetriever([_hit()])
    g = FakeGraph(GraphRetrieval())
    result = run_quick("t1", "original question", **_base_kwargs(u, ans, r, g))
    assert result.answer == "A [1]" and result.grounded is True and result.citations
    assert result.filters is None
    assert r.searches and r.searches[0][0] == "original question"
