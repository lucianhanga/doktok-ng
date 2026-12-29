from __future__ import annotations

import json
import re
from collections.abc import Iterator, Sequence

from doktok_contracts.media import ChatChunk, LlmUsage
from doktok_contracts.schemas import (
    ChatEvent,
    GraphRetrieval,
    GraphTriple,
    QueryFilters,
    SearchHit,
)
from doktok_core.chat.auto_cascade import run_auto_cascade_stream


class _Understand:
    def __init__(self, entities: list[str]) -> None:
        self.raw = json.dumps(
            {
                "query": "Finde Lucian Hanga den letzten Eintrag zur Muskelmasse.",
                "search_queries": [
                    "Lucian Hanga Muskelmasse letzter Eintrag",
                    "Lucian Hanga Muskelmasse Körperzusammensetzung",
                    "Lucian Hanga muscle mass latest record",
                ],
                "entities": entities,
            }
        )

    def complete(self, prompt: str) -> str:
        return self.raw

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=10, answer_tokens=10, reasoning_tokens=0)


class _Drafts:
    def __init__(self, drafts: Sequence[str], *, cite_old_in_first: bool = False) -> None:
        self.drafts = list(drafts)
        self.cite_old_in_first = cite_old_in_first
        self.prompts: list[str] = []
        self.complete_prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.complete_prompts.append(prompt)
        return "[[MEMORY_ANSWER:yes]] stale memory answer"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        self.prompts.append(prompt)
        if self.cite_old_in_first and len(self.prompts) == 1:
            m = re.search(r"\[(\d+)\] \(old-2025\.pdf", prompt)
            idx = m.group(1) if m else "1"
            text = f"Der letzte Muskelmassewert ist 27,91 kg [{idx}].\n[[SUFFICIENT:yes]]"
        else:
            m = re.search(r"\[(\d+)\] \(new-2026\.pdf", prompt)
            idx = m.group(1) if m else "1"
            text = (
                f"Der letzte Muskelmassewert beträgt 29,47 kg vom 23.11.2026 "
                f"[{idx}].\n[[SUFFICIENT:yes]]"
            )
        yield ChatChunk(kind="answer", text=text)

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=20, answer_tokens=10, reasoning_tokens=0)


class _Retr:
    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        # Old doc first in raw search order; recency prioritization must promote new doc.
        return [
            SearchHit(
                document_id="doc-old",
                chunk_id="ch-old",
                original_filename="old-2025.pdf",
                title="Körperzusammensetzung",
                snippet="Skelettmuskelmasse 27.91kg Datum 25.Aug.2025 Name Hanga Lucian",
                text="Skelettmuskelmasse 27.91kg Datum 25.Aug.2025 Name Hanga Lucian",
                score=0.05,
                document_date="2025-08-25",
            ),
            SearchHit(
                document_id="doc-new",
                chunk_id="ch-new",
                original_filename="new-2026.pdf",
                title="Körperzusammensetzung und Muskelwerte",
                snippet="Skelettmuskelmasse: 29.47kg",
                text=(
                    "seca mBCA Name:Hanga,Lucian Datum derMessung:23.Nov.2026 "
                    "Skelettmuskelmasse: 29.47kg"
                ),
                score=0.01,
                document_date="2026-11-23",
            ),
        ][:limit]


class _Graph:
    def __init__(self) -> None:
        self.seen_texts: list[str] = []

    def retrieve(self, tenant_id: str, text: str, *, limit: int = 10) -> GraphRetrieval:
        self.seen_texts.append(text)
        return GraphRetrieval(
            hits=[
                SearchHit(
                    document_id="doc-address",
                    chunk_id="ch-addr",
                    original_filename="adresse.pdf",
                    title="Adresse",
                    snippet="Braunaugenstr. 53 München Anschrift Arbeitnehmer",
                    text="Braunaugenstr. 53 München Anschrift Arbeitnehmer",
                    score=0.05,
                    document_date="2024-01-01",
                )
            ],
            triples=[
                GraphTriple(subject="Lician Hanga", predicate="RESIDES_IN", object="münchen hbf"),
            ],
        )


class _Rerank:
    def rerank(
        self, query: str, hits: Sequence[SearchHit], top_k: int | None = None
    ) -> list[SearchHit]:
        return list(hits)[:top_k] if top_k is not None else list(hits)


def _tokens(events: list[ChatEvent]) -> str:
    return "".join(e.delta for e in events if e.type == "token")


def test_recency_self_check_guard_overrides_stale_sufficient_and_escalates_to_deep() -> None:
    graph = _Graph()
    ans = _Drafts(["unused"], cite_old_in_first=True)
    events = list(
        run_auto_cascade_stream(
            "t",
            "finde Lucian Hangar letzte Muskelmasse",
            understand_model=_Understand(["Lucian Hangas"]),
            answer_model=ans,
            retriever=_Retr(),
            reranker=_Rerank(),
            graph_retriever=graph,
            recall_memories=lambda q: ["Lucian Hanga Muskelmasse war 25 kg"],
            answer_language="de",
        )
    )
    # Memory-only shortcut skipped for recency; stale Fast answer escalated, Deep answered newest.
    assert ans.complete_prompts == []
    assert len(ans.prompts) == 2
    labels = [e.trace_step.label for e in events if e.type == "step" and e.trace_step]
    assert "Try answer & self-check" in labels
    assert "Add Deep / RAG sources & try again" in labels
    s5 = next(
        e.trace_step
        for e in events
        if e.type == "step" and e.trace_step and e.trace_step.label == "Try answer & self-check"
    )
    assert s5.verdict == "revise"
    assert "27,91" not in _tokens(events) and "29,47" in _tokens(events)
    done = [e for e in events if e.type == "done"]
    assert done and done[-1].grounded is True
    # Prompt includes document dates and recency self-check instruction.
    assert "document date 2026-11-23" in ans.prompts[0]
    assert "Recency self-check rule" in ans.prompts[0]
    # Graph seed is cleaned entity only; off-topic RESIDES_IN / address stay out of prompt.
    assert graph.seen_texts and all(
        "Hangas" not in t and "Muskelmasse" not in t for t in graph.seen_texts
    )
    assert "RESIDES_IN" not in ans.prompts[0]
    assert "Braunaugenstr" not in ans.prompts[0]


def test_recency_fast_passes_when_draft_cites_newest_doc() -> None:
    ans = _Drafts(["unused"], cite_old_in_first=False)
    events = list(
        run_auto_cascade_stream(
            "t",
            "finde Lucian Hanga letzte Muskelmasse",
            understand_model=_Understand(["Lucian Hanga"]),
            answer_model=ans,
            retriever=_Retr(),
            reranker=_Rerank(),
            answer_language="de",
        )
    )
    assert len(ans.prompts) == 1
    assert "29,47" in _tokens(events)
    done = [e for e in events if e.type == "done"]
    assert done and done[-1].grounded is True
