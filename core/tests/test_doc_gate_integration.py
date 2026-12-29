"""Integration tests for doc_gate wiring into tools and cascade Deep stage (#1306)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import ChatEvent, QueryFilters, SearchHit
from doktok_core.chat.auto_cascade import run_auto_cascade_stream
from doktok_core.tools.library import RetrieveArgs, RetrievePassagesTool


def _mk(doc_id: str, cid: str, text: str) -> SearchHit:
    return SearchHit(
        document_id=doc_id,
        chunk_id=cid,
        original_filename=f"{doc_id}.pdf",
        title=f"Title {doc_id}",
        summary=f"Summary for {doc_id}",
        snippet=text[:80],
        text=text,
        score=0.01,
        document_date="2026-11-23",
    )


class _FakeRetriever:
    def __init__(self, hits: list[SearchHit]) -> None:
        self._hits = hits

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        return self._hits[:limit]


class _RecordingReranker:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def rerank(
        self, query: str, hits: Sequence[SearchHit], top_k: int | None = None
    ) -> list[SearchHit]:
        self.calls.append([h.document_id for h in hits])
        out = list(hits)
        return out[:top_k] if top_k is not None else out


class _GateModel:
    def __init__(self, response: str) -> None:
        self.response = response
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.response


def test_retrieve_passages_tool_filters_docs_before_reranker() -> None:
    # 20 docs x 2 chunks -> 40 chunks > keep 12 so gate runs.
    pool = [
        _mk(f"doc{d}", f"doc{d}-c{c}", f"relevant measurement body {d} {c}")
        for d in range(1, 21)
        for c in range(1, 3)
    ]
    rr = _RecordingReranker()
    gate = _GateModel('{"docs":[{"id":20,"score":0.95},{"id":19,"score":0.85}]}')
    tool = RetrievePassagesTool(_FakeRetriever(pool), reranker=rr, doc_gate_model=gate)
    res = tool.run("t", RetrieveArgs(query="Muskelmasse Hanga", limit=12))

    assert len(gate.prompts) == 1
    assert len(rr.calls) == 1
    # Only surviving docs' chunks (max 3 per doc via run_doc_gate) reached chunk reranker.
    assert set(rr.calls[0]) == {"doc20", "doc19"}
    assert len(rr.calls[0]) == 4  # 2 original chunks per doc in pool -> both kept (<= cap 3)
    cited_docs = {c.document_id for c in (res.citations or [])}
    assert cited_docs == {"doc20", "doc19"}


def test_retrieve_passages_tool_without_gate_model_or_on_gate_failure_keeps_full_pool() -> None:
    pool = [_mk(f"doc{d}", f"doc{d}-c1", "body") for d in range(1, 19)]
    rr1 = _RecordingReranker()
    res1 = RetrievePassagesTool(_FakeRetriever(pool), reranker=rr1).run(
        "t", RetrieveArgs(query="q", limit=6)
    )
    assert len(res1.citations or []) == 6

    class _BoomGate:
        def complete(self, prompt: str) -> str:
            raise RuntimeError("gate down")

    rr2 = _RecordingReranker()
    res2 = RetrievePassagesTool(_FakeRetriever(pool), reranker=rr2, doc_gate_model=_BoomGate()).run(
        "t", RetrieveArgs(query="q", limit=6)
    )
    assert len(res2.citations or []) == 6
    assert len(rr2.calls) == 1  # full pool reached reranker (fail-open)


class _Understand:
    def complete(self, prompt: str) -> str:
        return json.dumps(
            {
                "query": "Muscle mass of Testperson",
                "search_queries": ["Testperson muscle mass"],
                "entities": ["Testperson"],
            }
        )

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=10, answer_tokens=10, reasoning_tokens=0)


class _Answerer:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        return "{}"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            yield ChatChunk(
                kind="answer",
                text="Fast draft insufficient.\n[[SUFFICIENT:no]]",
            )
        else:
            yield ChatChunk(kind="answer", text="Final answer [1].\n[[SUFFICIENT:yes]]")

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=20, answer_tokens=10, reasoning_tokens=0)


def test_cascade_deep_stage_applies_doc_gate_when_model_given_and_skips_when_none() -> None:
    # 20 docs each 2 chunks -> pool > 12 docs so gate runs at Deep.
    pool = [
        _mk(f"d{d}", f"d{d}-{c}", f"Muscle mass detail {d}-{c}")
        for d in range(1, 21)
        for c in range(1, 3)
    ]

    class _R:
        def search(
            self,
            tenant_id: str,
            query: str,
            limit: int = 10,
            *,
            filters: QueryFilters | None = None,
        ) -> list[SearchHit]:
            return pool[:limit]

    # Case A: doc_gate_model=None -> no gate LLM prompt, reranker sees unfiltered pool.
    rr_none = _RecordingReranker()
    ans_none = _Answerer()
    list(
        run_auto_cascade_stream(
            "t",
            "Muscle mass of Testperson",
            understand_model=_Understand(),
            answer_model=ans_none,
            retriever=_R(),
            reranker=rr_none,
            recall_memories=lambda q: [],
            limit=4,
            retrieve_k=30,
        )
    )
    assert len(ans_none.prompts) == 2  # Fast draft insufficient -> escalated to Deep

    # Case B: gate model given -> selects only top-2 doc IDs in prompt; reranker sees only those.
    rr_gate = _RecordingReranker()
    gate = _GateModel('{"docs":[{"id":20,"score":0.9},{"id":19,"score":0.8}]}')
    ans_g = _Answerer()
    events: list[ChatEvent] = list(
        run_auto_cascade_stream(
            "t",
            "Muscle mass of Testperson",
            understand_model=_Understand(),
            answer_model=ans_g,
            retriever=_R(),
            reranker=rr_gate,
            recall_memories=lambda q: [],
            limit=4,
            retrieve_k=30,
            doc_gate_model=gate,
        )
    )
    assert len(gate.prompts) == 1, "gate LLM should be called once for Deep"
    assert rr_gate.calls
    # group_doc_candidates order follows pool order: id=20 -> d20, id=19 -> d19.
    deep_reranked_docs = set(rr_gate.calls[-1])
    assert deep_reranked_docs == {"d20", "d19"}
    s6 = [
        e.trace_step
        for e in events
        if e.type == "step" and e.trace_step and "Deep / RAG" in e.trace_step.label
    ]
    assert s6 and "doc gate" in (s6[-1].detail or "")
