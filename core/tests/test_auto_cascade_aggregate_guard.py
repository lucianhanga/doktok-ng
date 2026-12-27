from __future__ import annotations

import json
from collections.abc import Iterator

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import (
    GraphRetrieval,
    QueryFilters,
    SearchHit,
)
from doktok_core.chat.auto_cascade import run_auto_cascade_stream


class _Understand:
    def complete(self, prompt: str) -> str:
        return json.dumps(
            {
                "query": "How many passports?",
                "search_queries": ["Reisepass"],
                "terms_en": ["passport"],
                "terms_de": ["Reisepass"],
                "terms_ro": [],
                "entities": [],
                "category": None,
                "date_from": None,
                "date_to": None,
            }
        )

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=10, answer_tokens=5, reasoning_tokens=0)


class _AnswerModel:
    def __init__(self) -> None:
        self.complete_prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.complete_prompts.append(prompt)
        # If stage 2 memory check runs, it claims a confident stale memory answer.
        return "You have 3 passports from memory.\n[[MEMORY_ANSWER:yes]]"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        yield ChatChunk(
            kind="answer",
            text="Grounded answer from fresh sources with enough detail [[SUFFICIENT:yes]]",
        )

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=10, answer_tokens=10, reasoning_tokens=0)


class _Retriever:
    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        return [
            SearchHit(
                document_id="d1",
                chunk_id="c1",
                original_filename="pass.pdf",
                snippet="Passport document",
                text="Passport document",
                score=0.9,
            )
        ]


class _Graph:
    def retrieve(self, tenant_id: str, text: str, limit: int = 10) -> GraphRetrieval:
        return GraphRetrieval()


def test_memory_direct_answer_skipped_for_aggregate_question() -> None:
    ans = _AnswerModel()
    events = list(
        run_auto_cascade_stream(
            "t",
            "How many passports are in my documents?",
            understand_model=_Understand(),
            answer_model=ans,
            retriever=_Retriever(),
            reranker=None,
            recall_memories=lambda q: ["User has 3 passports according to an old note"],
        )
    )
    steps = [e.trace_step for e in events if e.type == "step" and e.trace_step is not None]
    m2 = next(s for s in steps if s.label == "Check memory for a direct answer")
    assert "aggregate" in m2.detail.lower() or "memory" in m2.detail.lower()
    # Memory direct-answer LLM prompt never called (answer_model.complete_prompts empty).
    assert ans.complete_prompts == []
    full_text = "".join(e.delta for e in events if e.type == "token")
    assert "You have 3 passports from memory." not in full_text
    assert full_text.strip()
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is True
