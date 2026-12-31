from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence

import pytest
from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import (
    ChatEvent,
    ChatTurn,
    Citation,
    GraphRetrieval,
    GraphTriple,
    QueryFilters,
    SearchHit,
    TraceStep,
)
from doktok_core.chat.auto_cascade import run_auto_cascade_stream


class _Understand:
    def __init__(self) -> None:
        self.raw = json.dumps(
            {
                "query": "When did Viviana Cotirlea become a German citizen?",
                "search_queries": [
                    "Einbürgerung Viviana Cotirlea Datum",
                    "German citizenship naturalisation date",
                ],
                "terms_en": ["German citizenship"],
                "terms_de": ["Einbürgerung"],
                "terms_ro": ["cetățenie"],
                "entities": ["Viviana Cotirlea"],
                "category": None,
                "date_from": None,
                "date_to": None,
            }
        )
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        return self.raw

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=100, answer_tokens=40, reasoning_tokens=0)


class _AnswerModel:
    def __init__(self, memory_reply: str, drafts: list[str]) -> None:
        self.memory_reply = memory_reply
        self.drafts = list(drafts)
        self.complete_prompts: list[str] = []
        self.stream_prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.complete_prompts.append(prompt)
        return self.memory_reply

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        self.stream_prompts.append(prompt)
        text = self.drafts.pop(0) if self.drafts else "fallback answer"
        yield ChatChunk(kind="answer", text=text)

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=300, answer_tokens=90, reasoning_tokens=0)


class _Retriever:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits
        self.calls: list[str] = []

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        self.calls.append(query)
        return self.hits[:limit]


class _Reranker:
    def rerank(
        self, query: str, hits: Sequence[SearchHit], top_k: int | None = None
    ) -> list[SearchHit]:
        out = list(hits)
        return out[:top_k] if top_k is not None else out


class _Graph:
    def retrieve(self, tenant_id: str, text: str, limit: int = 10) -> GraphRetrieval:
        return GraphRetrieval(
            hits=[],
            triples=[
                GraphTriple(subject="Viviana Cotirlea", predicate="RESIDES_IN", object="Berlin")
            ],
        )


def _hit(cid: str, name: str, snippet: str, score: float = 0.8) -> SearchHit:
    return SearchHit(
        document_id=f"doc-{cid}",
        chunk_id=f"ch-{cid}",
        original_filename=name,
        page_start=1,
        snippet=snippet,
        text=snippet,
        score=score,
        vector_score=0.8,
    )


def _hits() -> list[SearchHit]:
    return [
        _hit(
            "a",
            "Einbürgerungsurkunde.pdf",
            "Viviana Cotirlea erwirbt die deutsche Staatsangehörigkeit am 14. Mai 2018",
        ),
        _hit("b", "Antrag.pdf", "Antrag vom 12.01.2017 gestellt", 0.7),
    ]


def _run(
    answer: _AnswerModel,
    *,
    memories: Sequence[str] | None = ("Viviana wohnt seit 2014 in Berlin.",),
    agent_runner: Callable[[], Iterator[ChatEvent]] | None = None,
) -> list[ChatEvent]:
    retr = _Retriever(_hits())
    return list(
        run_auto_cascade_stream(
            "t1",
            "when did viviana cotirlea bekame a german citizen?",
            understand_model=_Understand(),
            answer_model=answer,
            retriever=retr,
            reranker=_Reranker(),
            graph_retriever=_Graph(),
            recall_memories=(lambda q: memories) if memories is not None else None,
            answer_language="en",
            agent_runner=agent_runner,
        )
    )


def _completed_labels(events: list[ChatEvent]) -> list[str]:
    return [e.trace_step.label for e in events if e.type == "step" and e.trace_step]


def _final_tokens(events: list[ChatEvent]) -> str:
    return "".join(e.delta for e in events if e.type == "token")


def test_memory_direct_answer_skips_remaining_stages_and_emits_no_marker() -> None:
    ans = _AnswerModel("Viviana became a German citizen on 14 May 2018.\n[[MEMORY_ANSWER:yes]]", [])
    events = _run(ans)
    assert _completed_labels(events) == [
        "Understand, correct & translate",
        "Check memory for a direct answer",
    ]
    assert "14 May 2018" in _final_tokens(events)
    assert "MEMORY_ANSWER" not in _final_tokens(events)
    done = [e for e in events if e.type == "done"]
    assert len(done) == 1 and done[0].grounded is True
    # Memory detail includes the memory texts themselves in the flow.
    step2 = [e for e in events if e.type == "step"][1].trace_step
    assert step2 is not None and "Memory text:" in step2.detail
    assert "wohnt seit 2014" in step2.detail


def test_fast_stage_sufficient_streams_clean_tokens_and_kag_detail() -> None:
    ans = _AnswerModel(
        "[[MEMORY_ANSWER:no]]",
        ["Viviana Cotirlea became a German citizen on 14 May 2018 [1].\n[[SUFFICIENT:yes]]"],
    )
    events = _run(ans)
    assert _completed_labels(events) == [
        "Understand, correct & translate",
        "Check memory for a direct answer",
        "Build context from memory",
        "Gather Fast sources (index + KAG)",
        "Try answer & self-check",
    ]
    tokens = _final_tokens(events)
    assert "SUFFICIENT" not in tokens
    assert "14 May 2018" in tokens
    steps = [e.trace_step for e in events if e.type == "step" and e.trace_step]
    assert any("KAG: Viviana Cotirlea" in (s.detail or "") for s in steps)
    assert any("Einbürgerungsurkunde.pdf" in (s.detail or "") for s in steps)
    sources = [e for e in events if e.type == "sources"]
    assert sources and len(sources[-1].citations) > 0


def test_deep_rag_stage_auto_continuation_then_answers() -> None:
    ans = _AnswerModel(
        "[[MEMORY_ANSWER:no]]",
        [
            "Too vague draft.\n[[SUFFICIENT:no]]",
            "Viviana Cotirlea was naturalised on 14 May 2018 in Berlin [1].\n[[SUFFICIENT:yes]]",
        ],
    )
    events = _run(ans)
    labels = _completed_labels(events)
    assert labels[-1] == "Add Deep / RAG sources & try again"
    assert "Agentic investigation (tools · web · judge)" not in labels
    tokens = _final_tokens(events)
    assert "Too vague" not in tokens and "SUFFICIENT" not in tokens
    assert "14 May 2018" in tokens
    s6 = [e.trace_step for e in events if e.type == "step" and e.trace_step][-1]
    assert "RAG doc: Einbürgerungsurkunde.pdf" in (s6.detail or "")
    assert "14. Mai 2018" in (s6.detail or "")


def test_full_agentic_escalation_wraps_inner_events_and_forwards_steps() -> None:
    ans = _AnswerModel(
        "[[MEMORY_ANSWER:no]]",
        ["Draft one weak.\n[[SUFFICIENT:no]]", "Draft two still weak.\n[[SUFFICIENT:no]]"],
    )
    inner_cit = Citation(
        index=1,
        document_id="doc-web",
        chunk_id="cw",
        original_filename="guide.pdf",
        snippet="citizenship",
    )

    def _agent() -> Iterator[ChatEvent]:
        yield ChatEvent(type="meta")
        yield ChatEvent(
            type="step",
            trace_step=TraceStep(kind="tool", label="Counting documents", detail="passports=3"),
        )
        yield ChatEvent(type="token", delta="Agentic verified answer: 14 May 2018.")
        yield ChatEvent(type="sources", citations=[inner_cit])
        yield ChatEvent(type="done", grounded=True)

    events = _run(ans, agent_runner=_agent)
    labels = _completed_labels(events)
    assert labels[-1] == "Agentic investigation (tools · web · judge)"
    assert "Counting documents" in labels
    assert len(labels) == 8
    assert _final_tokens(events).count("Agentic verified answer: 14 May 2018.") == 1
    assert len([e for e in events if e.type == "done"]) == 1
    sources = [e for e in events if e.type == "sources"]
    assert len(sources) == 1 and sources[0].citations[0].document_id == "doc-web"
    s7 = [e.trace_step for e in events if e.type == "step" and e.trace_step][-1]
    assert "Counting documents" in (s7.detail or "")


def test_no_memories_recall_disabled_still_cascades() -> None:
    ans = _AnswerModel(
        "should not be called",
        ["Direct fast answer grounded well enough for tests [1].\n[[SUFFICIENT:yes]]"],
    )
    events = _run(ans, memories=None)
    assert len(_completed_labels(events)) == 5
    assert _final_tokens(events).startswith("Direct fast answer")


def test_stage2_done_origin_and_early_pass_origin_tags() -> None:
    ans = _AnswerModel("Viviana became a German citizen on 14 May 2018.\n[[MEMORY_ANSWER:yes]]", [])
    done = [e for e in _run(ans) if e.type == "done"]
    assert len(done) == 1 and done[0].grounded is True and done[0].answer_origin == "memory_only"

    ans5 = _AnswerModel(
        "[[MEMORY_ANSWER:no]]",
        ["Viviana Cotirlea became a German citizen on 14 May 2018 [1].\n[[SUFFICIENT:yes]]"],
    )
    done5 = [e for e in _run(ans5) if e.type == "done"]
    assert len(done5) == 1 and done5[0].answer_origin == "document_rag"

    ans6 = _AnswerModel(
        "[[MEMORY_ANSWER:no]]",
        [
            "Too vague draft.\n[[SUFFICIENT:no]]",
            "Viviana Cotirlea was naturalised on 14 May 2018 in Berlin [1].\n[[SUFFICIENT:yes]]",
        ],
    )
    done6 = [e for e in _run(ans6) if e.type == "done"]
    assert len(done6) == 1 and done6[0].answer_origin == "document_rag"

    def _ok_agent() -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="Verified answer [1]")
        yield ChatEvent(
            type="sources",
            citations=[Citation(index=1, document_id="d1", chunk_id="c1", snippet="x")],
        )
        yield ChatEvent(type="done", grounded=True)

    ans7 = _AnswerModel(
        "[[MEMORY_ANSWER:no]]",
        ["Draft one weak.\n[[SUFFICIENT:no]]", "Draft two still weak.\n[[SUFFICIENT:no]]"],
    )
    done7 = [e for e in _run(ans7, agent_runner=_ok_agent) if e.type == "done"]
    assert len(done7) == 1 and done7[0].answer_origin == "agentic_verified"


@pytest.mark.parametrize("prior_rejections", [1, 3])
def test_stage2_memory_llm_skipped_when_streak_positive(prior_rejections: int) -> None:
    history: list[ChatTurn] = []
    for _ in range(prior_rejections):
        history.append(ChatTurn(role="user", content="this is the german one"))
        history.append(ChatTurn(role="assistant", content="Wrong answer"))
    history.append(ChatTurn(role="assistant", content="Prior assistant context"))

    answer = _AnswerModel(
        "Viviana became a German citizen on 14 May 2018.\n[[MEMORY_ANSWER:yes]]",
        ["weak draft"],
    )
    events = list(
        run_auto_cascade_stream(
            "t1",
            "this is not Magdalena, I want Viviana",
            understand_model=_Understand(),
            answer_model=answer,
            retriever=_Retriever(_hits()),
            reranker=_Reranker(),
            recall_memories=lambda q: ["Viviana wohnt seit 2014 in Berlin."],
            history=history,
            answer_language="en",
            agent_runner=None,
        )
    )
    # Zero LLM calls to the memory-check prompt.
    assert not any("SAVED MEMORY ALONE" in p for p in answer.complete_prompts)
    done = [e for e in events if e.type == "done"]
    assert len(done) == 1
    assert "Viviana became a German citizen on 14 May 2018" not in _final_tokens(events)
    s2 = [
        e.trace_step
        for e in events
        if e.type == "step"
        and e.trace_step
        and e.trace_step.label == "Check memory for a direct answer"
    ]
    assert len(s2) == 1 and "streak" in (s2[0].detail or "") and "skipped" in (s2[0].detail or "")
