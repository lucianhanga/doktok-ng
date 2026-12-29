from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import (
    ChatTurn,
    GraphRetrieval,
    QueryFilters,
    SearchHit,
)
from doktok_core.chat.auto_cascade import run_auto_cascade_stream
from doktok_core.chat.corpus_asr import (
    CandidateName,
    CorpusHints,
    build_corpus_hints,
)
from doktok_core.chat.deep import run_deep, run_deep_stream
from doktok_core.chat.pipeline_common import format_history_labeled
from doktok_core.chat.query_expansion import SEARCH_PLAN_PROMPT
from doktok_core.chat.quick import run_quick, run_quick_stream


class _Understand:
    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.raw

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=20, answer_tokens=10, reasoning_tokens=0)


class _Answer:
    def complete(self, prompt: str) -> str:
        return "Antwort [1]"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        yield ChatChunk(kind="answer", text="Antwort [1]")

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=50, answer_tokens=5, reasoning_tokens=0)


class _Reranker:
    def rerank(
        self, query: str, hits: Sequence[SearchHit], top_k: int | None = None
    ) -> list[SearchHit]:
        return list(hits)[: (top_k or len(hits))]


class _Graph:
    def retrieve(self, tenant_id: str, question: str, *, limit: int = 10) -> GraphRetrieval:
        return GraphRetrieval()


class _Retriever:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        self.queries.append(query)
        return [
            SearchHit(
                document_id="d1",
                chunk_id="c1",
                original_filename="doc.pdf",
                page_start=1,
                snippet="Hanga Führerschein Dokument Inhalt",
                text="Hanga Führerschein Dokument Inhalt",
                score=0.9,
            )
        ]


def _build_hints(question: str, alts: Sequence[str]) -> CorpusHints:
    del question, alts
    return build_corpus_hints(
        "Wo ist der hangar von Daniel?",
        [CandidateName("hangar", "Hanga", "Lucian Hanga", 40)],
    )


def _raw_plan() -> str:
    return json.dumps(
        {
            "query": "Wo ist der Hanga von Daniel?",
            "search_queries": ["Hanga Dokument", "Hanga Einbürgerung"],
            "terms_en": ["Hanga document"],
            "terms_de": ["Hanga Dokument"],
            "terms_ro": ["document Hanga"],
            "entities": ["Hanga", "Daniel"],
            "intent_kind": "fact_qa",
        }
    )


def test_auto_cascade_prompt_hints_and_entity_fix_and_detail() -> None:
    u = _Understand(_raw_plan())
    seen_alts: list[list[str]] = []

    def provider(q: str, alts: Sequence[str]) -> CorpusHints:
        seen_alts.append(list(alts))
        return _build_hints(q, alts)

    events = list(
        run_auto_cascade_stream(
            "t1",
            "Wo ist der hangar von Daniel?",
            understand_model=u,
            answer_model=_Answer(),
            retriever=_Retriever(),
            reranker=_Reranker(),
            graph_retriever=_Graph(),
            recall_memories=None,
            corpus_hints_provider=provider,
            asr_alternatives=["Wo ist der Hanga von Daniel?"],
        )
    )
    assert len(u.prompts) == 1
    prompt = u.prompts[0]
    assert "Corpus-checked hints" in prompt
    assert "Hanga" in prompt
    assert "alternative hypotheses" in prompt
    assert "Wo ist der Hanga von Daniel?" in prompt
    assert seen_alts == [["Wo ist der Hanga von Daniel?"]]

    meta = next(e for e in events if e.type == "meta")
    assert meta.rewritten_query is not None
    assert "Hanga" in meta.rewritten_query
    assert "hangar" not in meta.rewritten_query.lower()

    steps = [e.trace_step for e in events if e.type == "step" and e.trace_step]
    cc_steps = [s for s in steps if s.kind == "corpus_check"]
    assert len(cc_steps) == 1 and "Hanga" in (cc_steps[0].detail or "")
    u_step = next(s for s in steps if s.kind == "understand")
    detail = u_step.detail or u_step.output_summary or ""
    assert "Corpus ASR fix" in detail and "Hanga" in detail


def test_auto_cascade_default_prompt_byte_identical() -> None:
    q = "Wo ist der hangar von Daniel?"
    u = _Understand(_raw_plan())
    list(
        run_auto_cascade_stream(
            "t1",
            q,
            understand_model=u,
            answer_model=_Answer(),
            retriever=_Retriever(),
            reranker=_Reranker(),
            graph_retriever=_Graph(),
            recall_memories=None,
        )
    )
    expected = SEARCH_PLAN_PROMPT.format(
        question=q, history=format_history_labeled([], max_turns=6)
    )
    assert u.prompts == [expected]


def test_quick_stream_and_non_stream_receive_hints_and_fixes() -> None:
    for use_non_stream in (False, True):
        u = _Understand(_raw_plan())
        kwargs = {
            "understand_model": u,
            "answer_model": _Answer(),
            "retriever": _Retriever(),
            "graph_retriever": _Graph(),
            "corpus_hints_provider": _build_hints,
            "asr_alternatives": ["Wo ist der Hanga von Daniel?"],
        }
        if use_non_stream:
            ans = run_quick("t1", "Wo ist der hangar von Daniel?", **kwargs)  # type: ignore[arg-type]
            assert ans.rewritten_query is not None
        else:
            events = list(run_quick_stream("t1", "Wo ist der hangar von Daniel?", **kwargs))  # type: ignore[arg-type]
            meta = next(e for e in events if e.type == "meta")
            assert meta.rewritten_query is not None and "Hanga" in meta.rewritten_query
        assert "Corpus-checked hints" in u.prompts[0]
        assert "Wo ist der Hanga von Daniel?" in u.prompts[0]
        if not use_non_stream:
            cc = [
                e.trace_step
                for e in events
                if e.type == "step" and e.trace_step and e.trace_step.kind == "corpus_check"
            ]
            assert len(cc) == 1


def test_deep_stream_and_non_stream_receive_hints_and_fixes() -> None:
    hist = [
        ChatTurn(role="user", content="Erzähl von Daniel."),
        ChatTurn(role="assistant", content="Daniel hat Dokumente."),
    ]
    for use_non_stream in (False, True):
        u = _Understand(_raw_plan())
        retr = _Retriever()
        kwargs = {
            "understand_model": u,
            "answer_model": _Answer(),
            "retriever": retr,
            "reranker": _Reranker(),
            "graph_retriever": _Graph(),
            "history": hist,
            "corpus_hints_provider": _build_hints,
            "asr_alternatives": ["Wo ist der Hanga von Daniel?"],
        }
        if use_non_stream:
            run_deep("t1", "Wo ist der hangar von Daniel?", **kwargs)  # type: ignore[arg-type]
        else:
            list(run_deep_stream("t1", "Wo ist der hangar von Daniel?", **kwargs))  # type: ignore[arg-type]
        assert "Corpus-checked hints" in u.prompts[0]
        assert any("Hanga" in q for q in retr.queries)


def test_raising_provider_degrades_gracefully_in_all_three() -> None:
    def bad_provider(q: str, alts: Sequence[str]) -> CorpusHints:
        raise RuntimeError("db down")

    u1 = _Understand(_raw_plan())
    ev1 = list(
        run_auto_cascade_stream(
            "t1",
            "Wo ist der hangar von Daniel?",
            understand_model=u1,
            answer_model=_Answer(),
            retriever=_Retriever(),
            reranker=_Reranker(),
            corpus_hints_provider=bad_provider,
        )
    )
    assert any(e.type == "done" for e in ev1)
    assert "Corpus-checked hints" not in u1.prompts[0]

    u2 = _Understand(_raw_plan())
    ev2 = list(
        run_quick_stream(
            "t1",
            "Wo ist der hangar von Daniel?",
            understand_model=u2,
            answer_model=_Answer(),
            retriever=_Retriever(),
            corpus_hints_provider=bad_provider,
            asr_alternatives=["alt one"],
        )
    )
    assert any(e.type == "done" for e in ev2)
    assert "Corpus-checked hints" not in u2.prompts[0]
    # Alternatives still included in prompt even when provider fails.
    assert "alt one" in u2.prompts[0]

    u3 = _Understand(_raw_plan())
    ev3 = list(
        run_deep_stream(
            "t1",
            "Wo ist der hangar von Daniel?",
            understand_model=u3,
            answer_model=_Answer(),
            retriever=_Retriever(),
            reranker=_Reranker(),
            corpus_hints_provider=bad_provider,
        )
    )
    assert any(e.type == "done" for e in ev3)
    assert "Corpus-checked hints" not in u3.prompts[0]


def test_deterministic_phrase_fix_corrects_all_pipelines_when_llm_ignores_hint() -> None:
    q = "how much muscle mass and fat has luchean hunger"
    raw_llm = json.dumps(
        {
            "query": "How much muscle mass and fat does Luchean Hunger have?",
            "search_queries": ["Luchean Hunger Muskelmasse", "Luchean Hunger body fat"],
            "entities": ["Luchean Hunger"],
            "intent_kind": "fact_qa",
        }
    )

    def provider(question: str, _alts: Sequence[str]) -> CorpusHints:
        return build_corpus_hints(
            question,
            [CandidateName("luchean", "Lucian", "Lucian Hanga", 1749)],
            phrase_matches=[("luchean hunger", "Lucian Hanga", 1749)],
        )

    # Auto cascade (Simple mode)
    ev = list(
        run_auto_cascade_stream(
            "t1",
            q,
            understand_model=_Understand(raw_llm),
            answer_model=_Answer(),
            retriever=_Retriever(),
            reranker=_Reranker(),
            graph_retriever=_Graph(),
            corpus_hints_provider=provider,
        )
    )
    meta = next(e for e in ev if e.type == "meta")
    assert meta.rewritten_query is not None and "Lucian Hanga" in meta.rewritten_query
    assert "luchean" not in meta.rewritten_query.lower()
    u_step = next(
        e.trace_step
        for e in ev
        if e.type == "step" and e.trace_step and e.trace_step.kind == "understand"
    )
    assert "Corpus ASR fix" in (u_step.detail or "") and "Lucian Hanga" in (u_step.detail or "")
    assert "Entities: Lucian Hanga" in (u_step.detail or "")

    # Quick stream
    retr_q = _Retriever()
    ev_q = list(
        run_quick_stream(
            "t1",
            q,
            understand_model=_Understand(raw_llm),
            answer_model=_Answer(),
            retriever=retr_q,
            graph_retriever=_Graph(),
            corpus_hints_provider=provider,
        )
    )
    meta_q = next(e for e in ev_q if e.type == "meta")
    assert meta_q.rewritten_query is not None and "Lucian Hanga" in meta_q.rewritten_query

    # Deep stream
    retr_d = _Retriever()
    ev_d = list(
        run_deep_stream(
            "t1",
            q,
            understand_model=_Understand(raw_llm),
            answer_model=_Answer(),
            retriever=retr_d,
            reranker=_Reranker(),
            graph_retriever=_Graph(),
            corpus_hints_provider=provider,
        )
    )
    assert any("Lucian Hanga" in rq and "luchean" not in rq.lower() for rq in retr_d.queries)
    assert any(e.type == "done" for e in ev_d)


def test_post_llm_entity_linker_runs_in_auto_quick_and_deep() -> None:
    q = "when was viviana last time in a cruise"
    raw_llm = json.dumps(
        {
            "query": "When was Viviana Cortirlea last on a cruise?",
            "search_queries": ["Viviana Cortirlea Kreuzfahrt"],
            "entities": ["Viviana Cortirlea", "Honolulu"],
            "intent_kind": "fact_qa",
        }
    )

    def empty_hints(question: str, _alts: Sequence[str]) -> CorpusHints:
        return build_corpus_hints(question, [], protected_exact={"honolulu": "Honolulu"})

    def linker(_q: str, ents: Sequence[str]) -> tuple[dict[str, str], dict[str, str]]:
        assert "Viviana Cortirlea" in ents
        return {"cortirlea": "Cotirlea"}, {"honolulu": "Honolulu"}

    ev = list(
        run_auto_cascade_stream(
            "t1",
            q,
            understand_model=_Understand(raw_llm),
            answer_model=_Answer(),
            retriever=_Retriever(),
            reranker=_Reranker(),
            graph_retriever=_Graph(),
            corpus_hints_provider=empty_hints,
            entity_linker=linker,
        )
    )
    meta = next(e for e in ev if e.type == "meta")
    assert meta.rewritten_query is not None and "Viviana Cotirlea" in meta.rewritten_query
    assert "cortirlea" not in meta.rewritten_query.lower()

    ev_q = list(
        run_quick_stream(
            "t1",
            q,
            understand_model=_Understand(raw_llm),
            answer_model=_Answer(),
            retriever=_Retriever(),
            graph_retriever=_Graph(),
            corpus_hints_provider=empty_hints,
            entity_linker=linker,
        )
    )
    meta_q = next(e for e in ev_q if e.type == "meta")
    assert meta_q.rewritten_query is not None and "Viviana Cotirlea" in meta_q.rewritten_query

    retr_d = _Retriever()
    list(
        run_deep_stream(
            "t1",
            q,
            understand_model=_Understand(raw_llm),
            answer_model=_Answer(),
            retriever=retr_d,
            reranker=_Reranker(),
            graph_retriever=_Graph(),
            corpus_hints_provider=empty_hints,
            entity_linker=linker,
        )
    )
    assert any("Viviana Cotirlea" in rq and "cortirlea" not in rq.lower() for rq in retr_d.queries)
