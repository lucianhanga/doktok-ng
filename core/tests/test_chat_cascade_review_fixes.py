"""Regression tests for #1216 agentic grounding, person gate and Stage 6 reranker order."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import (
    ChatEvent,
    Citation,
    QueryFilters,
    SearchHit,
)
from doktok_core.agent.trace import TraceTimer
from doktok_core.chat.auto_cascade import (
    _gate_person_terms,
    _stream_agentic_stage,
    run_auto_cascade_stream,
)
from doktok_core.chat.escalation import draft_gate_failure
from doktok_core.chat.pipeline_common import relevance_map
from doktok_core.chat.query_expansion import SearchPlan


def _hit(
    cid: str, text: str, *, score: float = 0.9, rerank_score: float | None = None
) -> SearchHit:
    return SearchHit(
        document_id=f"doc-{cid}",
        chunk_id=cid,
        title=f"{cid}.pdf",
        original_filename=f"{cid}.pdf",
        snippet=text,
        text=text,
        score=score,
        rerank_score=rerank_score,
    )


def _stage7_events(
    inner_events: list[ChatEvent],
    *,
    fallback_text: str = "",
    fallback_hits: Sequence[SearchHit] = (),
) -> list[ChatEvent]:
    tr = TraceTimer()
    t0 = 0.0
    a7 = tr.begin("tool", "Agentic investigation (tools · web · judge)", detail="tools")

    def runner() -> Iterator[ChatEvent]:
        yield from inner_events

    return list(
        _stream_agentic_stage(
            a7,
            tr,
            t0,
            runner,
            overhead_tokens=0,
            rewritten=None,
            answer_language="en",
            fallback_hits=fallback_hits,
            fallback_text=fallback_text,
        )
    )


def test_agentic_failed_draft_fallback_is_never_marked_grounded() -> None:
    draft = "Previously failed deep draft claiming an unverified number 12345 with enough length"
    out = _stage7_events(
        [ChatEvent(type="done", grounded=False)],
        fallback_text=draft,
        fallback_hits=[_hit("c1", "some evidence text")],
    )
    dones = [e for e in out if e.type == "done"]
    assert len(dones) == 1 and dones[0].grounded is False
    sources = [e for e in out if e.type == "sources"]
    assert sources and sources[-1].citations == []
    text = "".join(e.delta for e in out if e.type == "token")
    assert draft in text
    steps = [e.trace_step for e in out if e.type == "step" and e.trace_step is not None]
    assert steps and steps[-1].verdict == "fail"


def test_agentic_error_without_done_is_ungrounded_even_with_fallback() -> None:
    out = _stage7_events(
        [ChatEvent(type="error", message="tool runner exploded")],
        fallback_text="Long enough fallback draft that should never be promoted to grounded",
        fallback_hits=[_hit("c1", "some evidence")],
    )
    assert [e.grounded for e in out if e.type == "done"] == [False]
    assert [e.citations for e in out if e.type == "sources"] == [[]]
    step_details = [
        e.trace_step.detail for e in out if e.type == "step" and e.trace_step is not None
    ]
    assert step_details and "tool runner exploded" in (step_details[-1] or "")

    partial = _stage7_events(
        [
            ChatEvent(type="token", delta="partial unverified claim"),
            ChatEvent(type="error", message="mid-stream crash"),
        ],
        fallback_text="fallback that must not be appended after partial tokens",
    )
    assert [e.grounded for e in partial if e.type == "done"] == [False]
    joined = "".join(e.delta for e in partial if e.type == "token")
    assert "fallback that must not be appended" not in joined


def test_agentic_grounded_inner_answer_passes_through_with_own_citations() -> None:
    inner_cit = Citation(
        index=1,
        document_id="inner-doc",
        chunk_id="inner-chunk",
        snippet="inner snippet",
        relevance=0.9,
    )
    answer = "Verified inner answer with full details and citation [1]."
    out = _stage7_events(
        [
            ChatEvent(type="token", delta=answer),
            ChatEvent(type="sources", citations=[inner_cit]),
            ChatEvent(type="done", grounded=True),
        ],
        fallback_text="unused fallback draft",
        fallback_hits=[_hit("fallback-chunk", "fallback evidence")],
    )
    assert [e.grounded for e in out if e.type == "done"] == [True]
    src = [e for e in out if e.type == "sources"][-1].citations
    assert src == [inner_cit]
    assert "".join(e.delta for e in out if e.type == "token").strip() == answer


def test_draft_gate_enforces_excluded_person_and_whole_word_target() -> None:
    mag_doc = _hit("m1", "Passport holder Magdalena Cotirlea only")
    assert (
        draft_gate_failure(
            "Here are the contact details [1].",
            [mag_doc],
            target_person_terms=["ion", "popescu"],
            exclude_person_terms=["Magdalena"],
        )
        == "cited span is about a different person"
    )
    # Target full name co-occurring with excluded name still backs the target.
    both_doc = _hit("both", "Magdalena mentioned alongside Ion Popescu")
    assert (
        draft_gate_failure(
            "Contact details [1].",
            [both_doc],
            target_person_terms=["ion", "popescu"],
            exclude_person_terms=["magdalena"],
        )
        is None
    )
    # "Information" / "Informationen" must not substring-match "ion".
    info_doc = _hit("info", "Informationen zur Wohnung")
    assert (
        draft_gate_failure(
            "Ion contact details [1].",
            [info_doc],
            target_person_terms=["ion"],
            exclude_person_terms=[],
        )
        == "cited span is about a different person"
    )
    assert (
        draft_gate_failure(
            "Ion contact details [1].",
            [info_doc],
            target_person_terms=["Ion Popescu"],
        )
        == "cited span is about a different person"
    )
    # Surname missing while given name present fails full-name requirement.
    ion_only = _hit("ion-only", "Ion is listed here without surname")
    assert (
        draft_gate_failure(
            "Details [1].",
            [ion_only],
            target_person_terms=["ion", "popescu"],
        )
        == "cited span is about a different person"
    )
    full_doc = _hit("full", "ION  POPESCU phone book entry")
    assert (
        draft_gate_failure(
            "Ion Popescu details [1].",
            [full_doc],
            target_person_terms=["Ion Popescu"],
            exclude_person_terms=["Magdalena"],
        )
        is None
    )
    umlaut_doc = _hit("uml", "Müller Jürgen steht im Telefonbuch")
    assert (
        draft_gate_failure(
            "Kontakt [1].",
            [umlaut_doc],
            target_person_terms=["Jürgen Müller"],
        )
        is None
    )


def test_gate_person_terms_keeps_all_target_tokens_and_excluded_from_plan() -> None:
    plan = SearchPlan(
        standalone="not Magdalena, I want Ion Popescu's number",
        entities=["Ion Popescu"],
        exclude_entities=["Magdalena"],
    )
    target, exclude = _gate_person_terms(plan)
    assert target == ["ion", "popescu"]
    assert exclude == ["magdalena"]


class _PlanModel:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def complete(self, prompt: str) -> str:
        return json.dumps(self.payload)


class _Drafts:
    def __init__(self, drafts: list[str]) -> None:
        self.drafts = list(drafts)
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        return "[[MEMORY_ANSWER:no]]"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        self.prompts.append(prompt)
        yield ChatChunk(
            kind="answer", text=self.drafts.pop(0) if self.drafts else "[[SUFFICIENT:no]]"
        )

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=10, answer_tokens=5, reasoning_tokens=0)


class _Retr:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        return list(self.hits)[:limit]


class _CustomReranker:
    def __init__(self, order: list[str], scores: dict[str, float]) -> None:
        self.order = order
        self.scores = scores

    def rerank(
        self, query: str, hits: Sequence[SearchHit], top_k: int | None = None
    ) -> list[SearchHit]:
        by_id = {h.chunk_id: h for h in hits}
        out = [
            by_id[cid].model_copy(update={"rerank_score": self.scores[cid]})
            for cid in self.order
            if cid in by_id
        ]
        return out[:top_k] if top_k is not None else out


def test_stage6_preserves_reranker_order_and_relevance_scores() -> None:
    raw_order = ["c-R5", "c-R4", "c-R3", "c-R2", "c-R1", "c-R0"]
    hits = [_hit(cid, f"evidence text for {cid}") for cid in raw_order]
    scores = {"c-R0": 0.97, "c-R2": 0.81}
    reranker = _CustomReranker(["c-R0", "c-R2"], scores)
    drafts = _Drafts(
        [
            "Fast draft lacks facts.\n[[SUFFICIENT:no]]",
            "Complete verified deep answer from reranked sources [1].\n[[SUFFICIENT:yes]]",
        ]
    )
    events = list(
        run_auto_cascade_stream(
            "t",
            "General fact question",
            understand_model=_PlanModel({"query": "General fact question"}),
            answer_model=drafts,
            retriever=_Retr(hits),
            reranker=reranker,
            limit=4,
        )
    )
    assert [e.grounded for e in events if e.type == "done"] == [True]
    rankings = [e.ranking for e in events if e.type == "ranking"]
    assert rankings
    selected = [r for r in rankings[-1] if r.selected]
    assert [r.chunk_id for r in selected] == [
        "c-R0",
        "c-R2",
        "c-R5",
        "c-R4",
        "c-R3",
        "c-R1",
    ]
    assert [r.relevance for r in selected] == [0.97, 0.81, None, None, None, None]
    assert len(relevance_map(list(reranker.rerank("", hits, None)))) == 2


def test_cascade_does_not_early_exit_on_information_substring_for_ion() -> None:
    info_hit = _hit("info", "Informationen zum Personenverkehr")
    drafts = _Drafts(
        [
            "Ion has a detail here [1].\n[[SUFFICIENT:yes]]",
            "Still not enough detail.\n[[SUFFICIENT:no]]",
        ]
    )
    agent_called: list[bool] = []

    def agent() -> Iterator[ChatEvent]:
        agent_called.append(True)
        yield ChatEvent(type="done", grounded=False)

    events = list(
        run_auto_cascade_stream(
            "t",
            "Ion contact",
            understand_model=_PlanModel({"query": "Ion contact", "entities": ["Ion"]}),
            answer_model=drafts,
            retriever=_Retr([info_hit]),
            agent_runner=agent,
        )
    )
    assert agent_called == [True]
    assert [e.grounded for e in events if e.type == "done"] == [False]
