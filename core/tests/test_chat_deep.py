from __future__ import annotations

import json
from collections.abc import Iterator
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
from doktok_core.chat.deep import needs_query_rewrite, run_deep, run_deep_stream
from doktok_core.chat.pipeline_common import REFUSAL


class _U:
    def __init__(self, raw: str = '{"query": "standalone q"}') -> None:
        self.raw = raw
        self.complete_calls: list[str] = []

    def complete(self, prompt: str) -> str:
        self.complete_calls.append(prompt)
        return self.raw

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=30, answer_tokens=10, reasoning_tokens=0)


class _Ans:
    def __init__(self, text: str = "Antwort [1]") -> None:
        self.text = text
        self.prompts: list[str] = []

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        self.prompts.append(prompt)
        yield ChatChunk(kind="answer", text=self.text)

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.text

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=300, answer_tokens=20, reasoning_tokens=0)


class _Ret:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits
        self.calls: list[tuple[str, int, QueryFilters | None]] = []

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        self.calls.append((query, limit, filters))
        return list(self.hits)


class _Graph:
    def __init__(self, res: GraphRetrieval | None = None) -> None:
        self.res = res or GraphRetrieval()
        self.calls: list[str] = []

    def retrieve(self, tenant_id: str, question: str, *, limit: int = 10) -> GraphRetrieval:
        self.calls.append(question)
        return self.res


class _Rerank:
    def __init__(self, score_sets: list[list[float | None]]) -> None:
        self.score_sets = score_sets
        self.calls = 0

    def rerank(self, query: str, hits: list[SearchHit], *, top_k: int) -> list[SearchHit]:
        scores = self.score_sets[min(self.calls, len(self.score_sets) - 1)]
        self.calls += 1
        out = []
        for i, h in enumerate(hits[:top_k]):
            sc = scores[i] if i < len(scores) else 0.5
            out.append(h.model_copy(update={"rerank_score": sc}))
        return out


def _hit(cid: str = "c1", vec: float | None = 0.8) -> SearchHit:
    return SearchHit(
        document_id="d1",
        chunk_id=cid,
        original_filename="doc.pdf",
        snippet="snippet text",
        text="full passage text",
        score=0.02,
        vector_score=vec,
        page_start=1,
    )


def _kw(u: _U, ans: _Ans, r: _Ret, g: _Graph, rr: _Rerank) -> dict[str, Any]:
    return {
        "understand_model": u,
        "answer_model": ans,
        "retriever": r,
        "reranker": rr,
        "graph_retriever": g,
        "limit": 5,
        "retrieve_k": 20,
        "cr_min_score": 0.25,
    }


def _token(events: list[ChatEvent]) -> str:
    return "".join(e.delta for e in events if e.type == "token")


def test_needs_query_rewrite_rules() -> None:
    hist = [ChatTurn(role="user", content="tell me about insurance")]
    assert needs_query_rewrite("When was Daniel Hanga born?", []) is False
    assert needs_query_rewrite("what about in March?", hist) is True
    assert (
        needs_query_rewrite(
            "What is the annual liability premium for our Berlin office lease contract?", hist
        )
        is False
    )


def test_deep_self_contained_keeps_standalone_and_expands_multilingual() -> None:
    u = _U()
    ans = _Ans()
    r = _Ret([_hit()])
    g = _Graph()
    rr = _Rerank([[0.9]])
    q = "What is the annual liability premium for our Berlin office lease contract?"
    ev = list(
        run_deep_stream(
            "t1", q, history=[ChatTurn(role="user", content="hi")], **_kw(u, ans, r, g, rr)
        )
    )
    # Self-contained turn keeps original question as standalone (no rewrite), but runs one
    # multilingual expansion call so cross-language terms reach retrieval (#953).
    assert len(u.complete_calls) == 1
    assert [e for e in ev if e.type == "meta"][0].rewritten_query is None
    m = [e for e in ev if e.type == "metrics"][0].metrics
    assert m is not None and m.overhead_tokens == 40


def test_deep_followup_rewrites_and_has_overhead_tokens() -> None:
    u = _U(
        json.dumps(
            {
                "query": "premium March 2024",
                "category": "Finance",
                "terms_en": ["insurance premium March"],
            }
        )
    )
    ans = _Ans()
    r = _Ret([_hit()])
    rr = _Rerank([[0.85]])
    ev = list(
        run_deep_stream(
            "t1",
            "what about in March?",
            history=[ChatTurn(role="user", content="premium?")],
            **_kw(u, ans, r, _Graph(), rr),
        )
    )
    assert len(u.complete_calls) == 1
    assert [e for e in ev if e.type == "meta"][0].rewritten_query == "premium March 2024"
    m = [e for e in ev if e.type == "metrics"][0].metrics
    assert m is not None and m.overhead_tokens == 40


def test_deep_graph_runs_without_english_regex_gate_and_in_prompt() -> None:
    u = _U()
    ans = _Ans()
    g = _Graph(
        GraphRetrieval(
            hits=[_hit("c1")],
            triples=[
                GraphTriple(
                    subject="Police", predicate="deckt", object="Haftpflicht", chunk_id="c1"
                )
            ],
        )
    )
    list(
        run_deep_stream(
            "t1",
            "Kfz Versicherung Beitrag Höhe",
            **_kw(u, ans, _Ret([_hit()]), g, _Rerank([[0.9]])),
        )
    )
    assert g.calls, "graph retriever was not called"
    assert "Known relationships" in ans.prompts[0]


def test_deep_strong_evidence_no_crag_retry_weak_evidence_one_retry() -> None:
    u = _U()
    r = _Ret([_hit()])
    rr_strong = _Rerank([[0.92]])
    ev_strong = list(
        run_deep_stream(
            "t1", "standalone long enough query", **_kw(u, _Ans(), r, _Graph(), rr_strong)
        )
    )
    assert rr_strong.calls == 1 and len(r.calls) == 1
    assert not any("Broadening" in (e.trace_step.label if e.trace_step else "") for e in ev_strong)

    u2 = _U(json.dumps({"query": "q", "category": "Finance"}))
    r2 = _Ret([_hit()])
    rr_weak = _Rerank([[0.05], [0.85]])
    ev_weak = list(
        run_deep_stream(
            "t1",
            "q2 what about it?",
            history=[ChatTurn(role="user", content="x")],
            **_kw(u2, _Ans(), r2, _Graph(), rr_weak),
        )
    )
    assert rr_weak.calls == 2 and len(r2.calls) == 2
    assert r2.calls[0][2] is not None and r2.calls[1][2] is None  # inferred filter relaxed on retry
    assert any("Broadening" in (e.trace_step.label if e.trace_step else "") for e in ev_weak)


def test_deep_low_vector_score_triggers_broadening() -> None:
    r = _Ret([_hit(vec=0.1)])
    rr = _Rerank([[None]])
    ev = list(
        run_deep_stream(
            "t1", "self contained enough query text", **_kw(_U(), _Ans(), r, _Graph(), rr)
        )
    )
    assert len(r.calls) == 2
    assert any("Broadening" in (e.trace_step.label if e.trace_step else "") for e in ev)


def test_deep_refusal_skips_compose_llm_and_run_deep_wrapper() -> None:
    u = _U()
    ans = _Ans("should not be called")
    ev = list(
        run_deep_stream(
            "t1",
            "standalone query with enough words",
            **_kw(u, ans, _Ret([]), _Graph(), _Rerank([[]])),
        )
    )
    assert ans.prompts == [] and _token(ev) == REFUSAL
    assert [e for e in ev if e.type == "done"][0].grounded is False

    res = run_deep(
        "t1",
        "standalone query with enough words",
        **_kw(_U(), _Ans("Ok [1]"), _Ret([_hit()]), _Graph(), _Rerank([[0.9]])),
    )
    assert res.answer == "Ok [1]" and res.grounded is True and res.citations
