from __future__ import annotations

import json
import threading
import time
from collections.abc import AsyncIterator
from typing import Any, cast

from doktok_contracts.schemas import Citation
from doktok_core.chat.agentic import AgenticBudget, GlobalCitations, build_agentic_sources
from doktok_core.chat.agentic_pai import (
    run_agentic_pai,
    run_agentic_pai_stream,
)
from doktok_core.chat.pipeline_common import REFUSAL
from doktok_core.tools.base import Tool, ToolGateway, ToolRegistry, ToolResult
from doktok_core.tools.library import RetrieveArgs
from doktok_core.tools.web_search import InternetSearchTool, WebSearchHit
from pydantic import BaseModel
from pydantic_ai.models import Model as PaiModel
from pydantic_ai.models.function import DeltaToolCall, FunctionModel


class _Judge:
    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        return self.raw

    def get_last_usage(self) -> Any:
        return None


def _script_model(turns: list[Any], seen: list[list[Any]] | None = None) -> FunctionModel:
    queue_turns: list[Any] = list(turns)

    async def stream_fn(messages: list[Any], info: Any) -> AsyncIterator[Any]:
        if seen is not None:
            seen.append(list(messages))
        turn: Any = queue_turns.pop(0) if queue_turns else ["Fallback answer."]
        if turn and isinstance(turn[0], tuple):
            calls = {
                i: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id=tid)
                for i, (name, args, tid) in enumerate(turn)
            }
            yield calls
        else:
            for chunk in turn:
                yield chunk

    return FunctionModel(stream_function=stream_fn)


class _RetrieveTool:
    name = "retrieve_passages"
    description = "search documents"
    args_model = RetrieveArgs

    def run(self, tenant_id: str, args: RetrieveArgs) -> ToolResult:
        return ToolResult(
            tool=self.name,
            summary="[1] Krankenversicherung 2022: 751,68 Euro",
            citations=[
                Citation(
                    index=1,
                    document_id="dHex",
                    chunk_id="cHex",
                    original_filename="0000367.pdf",
                    page_start=1,
                    snippet="751,68 Euro",
                )
            ],
        )


class _NoArgs(BaseModel):
    pass


class _SlowTool:
    name = "slow"
    description = "slow test tool"
    args_model = _NoArgs

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def run(self, tenant_id: str, args: _NoArgs) -> ToolResult:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.2)
        with self.lock:
            self.active -= 1
        return ToolResult(tool=self.name, summary="ok")


def _run_stream(
    turns: list[Any],
    judge: _Judge,
    tools: list[Tool],
    budget: AgenticBudget | None = None,
    seen: list[list[Any]] | None = None,
) -> list[Any]:
    reg = ToolRegistry(tools)
    model: PaiModel = cast(PaiModel, _script_model(turns, seen))
    return list(
        run_agentic_pai_stream(
            "t1",
            "how much paid?",
            model=model,
            judge_model=cast(Any, judge),
            tools=tools,
            tool_gateway=ToolGateway(reg),
            budget=budget or AgenticBudget(max_llm_calls=10, max_wall_seconds=20.0),
        )
    )


def test_pai_streams_tools_draft_once_tokens_sources_ranking_and_judge() -> None:
    judge = _Judge('{"verdict":"pass","grounded":true,"issues":"","evidence_quote":"751,68 Euro"}')
    seen: list[list[Any]] = []
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "allianz 2022", "limit": 5}, "t1")],
            ["Paid **751.68 Euro** ", "[1]."],
        ],
        judge,
        [cast(Tool, _RetrieveTool())],
        seen=seen,
    )
    types = [e.type for e in events]
    assert "ranking" in types and types.index("ranking") < types.index("sources")
    assert "".join(e.delta for e in events if e.type == "token") == "Paid **751.68 Euro** [1]."
    assert any(e.type == "step_progress" for e in events)
    tool_steps = [
        e for e in events if e.type == "step" and e.trace_step and e.trace_step.kind == "retrieve"
    ]
    assert tool_steps and tool_steps[-1].trace_step.duration_ms is not None
    assert events[-1].type == "done" and events[-1].grounded is True

    # Model saw document_id in tool return text (so read_document_pages can be called by id).
    tool_msgs = [p.content for m in seen[1] for p in m.parts if p.part_kind == "tool-return"]
    assert any("id=dHex" in str(c) for c in tool_msgs)

    # Non-stream wrapper drains to RagAnswer cleanly.
    reg = ToolRegistry([cast(Tool, _RetrieveTool())])
    ans = run_agentic_pai(
        "t1",
        "q",
        model=cast(
            PaiModel,
            _script_model(
                [
                    [("retrieve_passages", {"query": "a", "limit": 5}, "t1")],
                    ["Answer [1]."],
                ]
            ),
        ),
        judge_model=cast(
            Any,
            _Judge('{"verdict":"pass","grounded":true,"evidence_quote":"751,68 Euro"}'),
        ),
        tools=[cast(Tool, _RetrieveTool())],
        tool_gateway=ToolGateway(reg),
    )
    assert ans.answer == "Answer [1]." and ans.metrics is not None and ans.ranking


def test_pai_parallel_tools_execute_concurrently() -> None:
    slow = _SlowTool()
    events = _run_stream(
        [
            [
                ("slow", {}, "t1"),
                ("slow", {}, "t2"),
            ],
            ["done"],
        ],
        _Judge('{"verdict":"pass","grounded":false,"issues":"no citations"}'),
        [cast(Tool, slow)],
    )
    assert slow.max_active >= 2, f"expected concurrent tools, got {slow.max_active}"
    assert "".join(e.delta for e in events if e.type == "token") == "done"


def test_pai_usage_limit_stops_endless_tool_loop_gracefully() -> None:
    def endless_model() -> FunctionModel:
        counter = {"n": 0}

        async def sf(messages: list[Any], info: Any) -> AsyncIterator[Any]:
            counter["n"] += 1
            yield {
                0: DeltaToolCall(
                    name="retrieve_passages",
                    json_args='{"query":"loop"}',
                    tool_call_id=f"loop-{counter['n']}",
                )
            }

        return FunctionModel(stream_function=sf)

    reg = ToolRegistry([cast(Tool, _RetrieveTool())])
    t0 = time.monotonic()
    events = list(
        run_agentic_pai_stream(
            "t1",
            "loop forever",
            model=endless_model(),
            judge_model=cast(Any, _Judge('{"verdict":"pass"}')),
            tools=[cast(Tool, _RetrieveTool())],
            tool_gateway=ToolGateway(reg),
            budget=AgenticBudget(max_llm_calls=3, max_tool_rounds=30, max_wall_seconds=20.0),
        )
    )
    assert time.monotonic() - t0 < 15.0
    assert any(e.type == "done" for e in events)
    assert "".join(e.delta for e in events if e.type == "token").strip()


def test_pai_refusal_skips_judge_and_shows_reference_sources() -> None:
    judge = _Judge('{"verdict":"revise","grounded":false,"issues":"answer it"}')
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "missing", "limit": 5}, "t1")],
            [REFUSAL],
        ],
        judge,
        [cast(Tool, _RetrieveTool())],
    )
    assert judge.calls == 0
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is False
    src = [e for e in events if e.type == "sources"][-1].citations
    assert src and all(c.cited is False for c in src)
    rk = [e for e in events if e.type == "ranking"][-1].ranking
    assert rk  # Activity tab sources populated


def test_pai_web_search_tool_citations_carry_urls() -> None:
    tool = InternetSearchTool(
        lambda q, n: [WebSearchHit(title="OECD", url="https://ex.org/a", snippet="Fact 42")]
    )
    events = _run_stream(
        [
            [("internet_search", {"query": "oecd health", "max_results": 3}, "w1")],
            ["Fact 42 [1]."],
        ],
        _Judge('{"verdict":"pass","grounded":true,"evidence_quote":"Fact 42"}'),
        [cast(Tool, tool)],
    )
    src = [e for e in events if e.type == "sources"][-1].citations
    assert src and src[0].url == "https://ex.org/a" and src[0].source_kind == "web"


def _citation_pool(n: int = 120) -> list[Citation]:
    names = {92: "0006077.pdf", 93: "0005894.pdf"}
    return [
        Citation(
            index=i,
            document_id=f"doc-{i}",
            chunk_id=f"chunk-{i}",
            original_filename=names.get(i, f"{i:07d}.pdf"),
            snippet=f"snippet {i}",
        )
        for i in range(1, n + 1)
    ]


def _collector_with_pool(n: int = 120) -> GlobalCitations:
    gc = GlobalCitations()
    gc.add_many(_citation_pool(n))
    return gc


def test_build_agentic_sources_keeps_high_cited_indices_on_ungrounded() -> None:
    gc = _collector_with_pool(120)
    sources = build_agentic_sources(gc, "Brief an Dr. Keilmann [92] [93] und [32].")
    by_idx = {c.index: c for c in sources}
    assert {32, 92, 93} <= set(by_idx)
    assert by_idx[92].cited is True and by_idx[92].document_id == "doc-92"
    assert by_idx[93].cited is True and by_idx[93].document_id == "doc-93"
    assert by_idx[92].original_filename == "0006077.pdf"
    assert by_idx[32].cited is True
    assert 92 in {c.index for c in sources if c.cited}
    assert len(sources) == 20
    assert all(c.cited is False for c in sources if c.index not in {32, 92, 93})
    assert [c.index for c in sources[:3]] == [32, 92, 93]


def test_build_agentic_sources_never_truncates_more_than_20_cited() -> None:
    gc = _collector_with_pool(120)
    answer = " ".join(f"[{i}]" for i in range(90, 111))
    sources = build_agentic_sources(gc, answer)
    assert len(sources) == 21
    assert {c.index for c in sources} == set(range(90, 111))
    assert all(c.cited is True for c in sources)
    assert [c.index for c in sources] == sorted(range(90, 111))


def test_build_agentic_sources_no_explicit_markers_returns_consulted_uncited() -> None:
    gc = _collector_with_pool(120)
    sources = build_agentic_sources(gc, "Answer without citation markers.")
    assert len(sources) == 20
    assert [c.index for c in sources] == list(range(1, 21))
    assert all(c.cited is False for c in sources)


class _BulkRetrieveTool:
    name = "retrieve_passages"
    description = "search documents"
    args_model = RetrieveArgs

    def run(self, tenant_id: str, args: RetrieveArgs) -> ToolResult:
        cites = _citation_pool(120)
        summary = "\n".join(f"[{c.index}] {c.snippet}" for c in cites)
        return ToolResult(tool=self.name, summary=summary, citations=cites)


def test_pai_stream_emits_all_cited_sources_with_revise_verdict() -> None:
    tools = [cast(Tool, _BulkRetrieveTool())]
    budget = AgenticBudget(max_llm_calls=10, max_revisions=0, max_wall_seconds=20.0)
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "keilmann", "limit": 20}, "t1")],
            ["Der Brief an Dr. Keilmann [92] [93] und [32]."],
        ],
        _Judge('{"verdict":"revise","grounded":false,"issues":"needs more evidence"}'),
        tools,
        budget=budget,
    )
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is False
    sources = [e for e in events if e.type == "sources"][-1].citations
    by_idx = {c.index: c for c in sources}
    assert {32, 92, 93} <= set(by_idx)
    assert by_idx[92].cited is True and by_idx[92].original_filename == "0006077.pdf"
    assert by_idx[93].cited is True and by_idx[93].original_filename == "0005894.pdf"
    assert by_idx[32].cited is True
    assert 92 in {c.index for c in sources if c.cited}
    assert len(sources) == 20
    assert all(c.cited is False for c in sources if c.index not in {32, 92, 93})
    rk = [e for e in events if e.type == "ranking"][-1].ranking
    assert {r.chunk_id for r in rk if r.cited} == {"chunk-32", "chunk-92", "chunk-93"}
    types = [e.type for e in events]
    assert types.index("ranking") < types.index("sources") < types.index("metrics")
    assert types.index("metrics") < types.index("done")


def test_pai_stream_grounded_answer_cited_flags_and_done_grounded() -> None:
    tools = [cast(Tool, _BulkRetrieveTool())]
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "keilmann", "limit": 20}, "t1")],
            ["Confirmed from sources [92] and [5]."],
        ],
        _Judge('{"verdict":"pass","grounded":true,"issues":""}'),
        tools,
    )
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is True
    sources = [e for e in events if e.type == "sources"][-1].citations
    assert [c.index for c in sources[:2]] == [5, 92]
    assert sources[0].cited is True and sources[1].cited is True
    assert len(sources) == 20
    assert all(c.cited is False for c in sources[2:])
