from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import (
    ChatEvent,
    ChatTurn,
    QueryFilters,
    SearchHit,
    TraceStep,
)
from doktok_core.chat.auto_cascade import run_auto_cascade_stream


class _PlanModel:
    def __init__(self, plan: dict[str, object]) -> None:
        self.plan = plan
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return json.dumps(self.plan)

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=10, answer_tokens=5, reasoning_tokens=0)


class _Drafts:
    def __init__(self, drafts: list[str]) -> None:
        self.drafts = list(drafts)
        self.stream_prompts: list[str] = []
        self.complete_calls = 0

    def complete(self, prompt: str) -> str:
        self.complete_calls += 1
        return "[[MEMORY_ANSWER:no]]"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        self.stream_prompts.append(prompt)
        text = self.drafts.pop(0) if self.drafts else "fallback draft"
        yield ChatChunk(kind="answer", text=text)

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=20, answer_tokens=10, reasoning_tokens=0)


class _Retr:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        return list(self.hits)[:limit]


class _Rerank:
    def rerank(
        self, query: str, hits: Sequence[SearchHit], top_k: int | None = None
    ) -> list[SearchHit]:
        return list(hits)[:top_k] if top_k is not None else list(hits)


def _hit(doc: str, text: str, title: str = "passport.pdf") -> SearchHit:
    return SearchHit(
        document_id=doc,
        chunk_id=f"ch-{doc}",
        original_filename=title,
        title=title,
        snippet=text,
        text=text,
        score=0.9,
    )


def _agent_events(called: list[bool]) -> Iterator[ChatEvent]:
    called.append(True)
    yield ChatEvent(type="meta")
    t1 = TraceStep(kind="tool", label="Reading passport page 1", detail="tool read")
    t2 = TraceStep(
        kind="verification", label="Judge verdict", verdict="pass", detail="quote matched"
    )
    yield ChatEvent(type="step_start", trace_step=t1)
    yield ChatEvent(type="step", trace_step=t1, delta=t1.label)
    yield ChatEvent(type="step_start", trace_step=t2)
    yield ChatEvent(type="step", trace_step=t2, delta=t2.label)
    yield ChatEvent(type="token", delta="Verified Viviana passport number 601709740516 [1].")
    yield ChatEvent(type="done", grounded=True)


def _steps(events: list[ChatEvent], *, completed_only: bool = True) -> list[TraceStep]:
    return [
        e.trace_step
        for e in events
        if (not completed_only or e.type == "step") and e.trace_step is not None
    ]


def test_gate_failure_fast_then_deep_passes_on_real_cited_span() -> None:
    bad = _hit("bad", "Malaysia Digital Arrival Card Viviana Cotirlea reference 998877665544")
    good = _hit("good", "ROMANIA PASSPORT COTIRLEA VIVIANA passport Nr 601709740516")
    plan = _PlanModel(
        {
            "query": "What is the passport number of Viviana Cotirlea?",
            "entities": ["Viviana Cotirlea"],
            "doc_type": "passport",
            "intent_kind": "document_lookup",
        }
    )
    drafts = _Drafts(
        [
            "Viviana's passport number is 601709740516 [1].\n[[SUFFICIENT:yes]]",
            "Viviana's Romanian passport number is 601709740516 [2].\n[[SUFFICIENT:yes]]",
        ]
    )
    agent_called: list[bool] = []
    events = list(
        run_auto_cascade_stream(
            "t",
            "What is the passport number of Viviana Cotirlea?",
            understand_model=plan,
            answer_model=drafts,
            retriever=_Retr([bad, good]),
            reranker=_Rerank(),
            agent_runner=lambda: _agent_events(agent_called),
        )
    )
    assert agent_called == []
    assert "601709740516" in "".join(e.delta for e in events if e.type == "token")
    step_details = [s.detail for s in _steps(events)]
    assert any(
        "Verification gate failed (identifier/owner/kind check) → auto-escalating." in d
        for d in step_details
    )


def test_both_drafts_fail_gate_escalates_to_agentic_and_forwards_inner_steps() -> None:
    bad = _hit("bad", "Viviana Cotirlea insurance social card 998877665544")
    plan = _PlanModel(
        {
            "query": "What is the passport number of Viviana Cotirlea?",
            "entities": ["Viviana Cotirlea"],
            "doc_type": "passport",
        }
    )
    drafts = _Drafts(
        [
            "Viviana passport is 601709740516 [1].\n[[SUFFICIENT:yes]]",
            "Viviana passport is 601709740516 [1].\n[[SUFFICIENT:yes]]",
        ]
    )
    agent_called: list[bool] = []
    events = list(
        run_auto_cascade_stream(
            "t",
            "What is the passport number of Viviana Cotirlea?",
            understand_model=plan,
            answer_model=drafts,
            retriever=_Retr([bad]),
            reranker=_Rerank(),
            agent_runner=lambda: _agent_events(agent_called),
        )
    )
    assert agent_called == [True]
    completed = _steps(events)
    assert completed[-1].label == "Agentic investigation (tools · web · judge)"
    assert any(s.kind == "tool" and s.label == "Reading passport page 1" for s in completed)
    verifs = [s for s in completed if s.kind == "verification"]
    assert verifs and verifs[0].verdict == "pass" and "quote matched" in verifs[0].detail
    assert any(
        e.type == "step_start" and e.trace_step and e.trace_step.kind == "tool" for e in events
    )
    details = [s.detail for s in completed]
    assert sum("Verification gate failed" in d for d in details) == 2


def test_streak_two_goes_straight_to_agentic_skipping_memory_and_drafts() -> None:
    history = [
        ChatTurn(role="user", content="Find Viviana's Romanian passport"),
        ChatTurn(role="assistant", content="Wrong Magdalena answer"),
        ChatTurn(role="user", content="this is the german one"),
        ChatTurn(role="assistant", content="Wrong arrival card answer"),
    ]
    plan = _PlanModel({"query": "Find Viviana passport", "entities": ["Viviana Cotirlea"]})
    drafts = _Drafts(["should never run"])
    recalled: list[str] = []
    agent_called: list[bool] = []

    def _recall(q: str) -> list[str]:
        recalled.append(q)
        return ["memory"]

    events = list(
        run_auto_cascade_stream(
            "t",
            "this is not Magdalena, I want Viviana",
            understand_model=plan,
            answer_model=drafts,
            retriever=_Retr([_hit("d1", "Viviana passport")]),
            recall_memories=_recall,
            history=history,
            agent_runner=lambda: _agent_events(agent_called),
        )
    )
    assert agent_called == [True]
    assert recalled == [] and drafts.stream_prompts == []
    labels = [s.label for s in _steps(events)]
    assert "Escalated to Agentic (repeated correction)" in labels
    assert "Gather Fast sources (index + KAG)" not in labels
    assert any(s.kind == "verification" for s in _steps(events))


def test_exclusions_and_feedback_notes_filter_hits_and_inform_prompt() -> None:
    bad = _hit("doc-bad", "BAD_DOC_SECRET_MARKER Viviana passport 111111111")
    good = _hit("doc-good", "Viviana Cotirlea passport number 601709740516 ROMANIA")
    magdalena = _hit("doc-mag", "Passport of Magdalena Cotirlea only")
    plan = _PlanModel(
        {
            "query": "Find Viviana passport",
            "entities": ["Viviana Cotirlea"],
            "exclude_entities": ["Magdalena Cotirlea"],
            "doc_type": "passport",
        }
    )
    drafts = _Drafts(["Viviana passport number is 601709740516 [1].\n[[SUFFICIENT:yes]]"])
    events = list(
        run_auto_cascade_stream(
            "t",
            "What is Viviana's passport number?",
            understand_model=plan,
            answer_model=drafts,
            retriever=_Retr([bad, magdalena, good]),
            exclude_document_ids={"doc-bad"},
            feedback_notes=["Magdalena is the wrong person, I want Viviana"],
        )
    )
    assert drafts.stream_prompts
    prompt = drafts.stream_prompts[0]
    assert "BAD_DOC_SECRET_MARKER" not in prompt
    assert "Passport of Magdalena Cotirlea only" not in prompt
    assert "601709740516" in prompt
    assert "Magdalena is the wrong person" in prompt
    assert "Do NOT cite or reuse excluded documents" in prompt
    assert "601709740516" in "".join(e.delta for e in events if e.type == "token")


def test_multi_hop_intent_routes_directly_to_agentic() -> None:
    plan = _PlanModel(
        {
            "query": "Compare Viviana's passport and insurance expiry",
            "intent_kind": "multi_hop",
            "entities": ["Viviana Cotirlea"],
        }
    )
    drafts = _Drafts(["unused"])
    agent_called: list[bool] = []
    events = list(
        run_auto_cascade_stream(
            "t",
            "Compare Viviana's passport and insurance expiry",
            understand_model=plan,
            answer_model=drafts,
            retriever=_Retr([_hit("d1", "text")]),
            agent_runner=lambda: _agent_events(agent_called),
        )
    )
    assert agent_called == [True]
    assert drafts.stream_prompts == []
    labels = [s.label for s in _steps(events)]
    assert "Complex multi-part question → Agentic" in labels
    assert "Gather Fast sources (index + KAG)" not in labels
