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
from doktok_core.tools.library import AggregateArgs, RetrieveArgs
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


# --- Group 5: fail-closed budgets, judge, revision and numeric/tool evidence ---

import asyncio  # noqa: E402
from collections.abc import Mapping  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from doktok_contracts.schemas import AggregationBucket, AggregationResult  # noqa: E402
from doktok_core.chat import agentic_pai as pai_mod  # noqa: E402
from doktok_core.chat.agentic_pai import (  # noqa: E402
    _BudgetModel,
    _Deps,
    _draft_supported_by_structured_totals,
    _invoke_domain_tool,
    _RequestCounter,
    llm_remaining_ok,
)
from doktok_core.chat.language import refusal_for_language  # noqa: E402
from pydantic_ai import Agent as PaiAgent  # noqa: E402
from pydantic_ai import UsageLimitExceeded as PaiUsageLimitExceeded  # noqa: E402
from pydantic_ai.models import ModelRequestParameters  # noqa: E402
from pydantic_ai.models.function import FunctionModel as _FM  # noqa: E402


class _ScriptedJudge:
    def __init__(self, items: list[Any]) -> None:
        self.items = list(items)
        self.calls = 0
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        item = self.items.pop(0) if self.items else '{"verdict":"revise","grounded":false}'
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return str(item(prompt))
        return str(item)

    def get_last_usage(self) -> Any:
        return None


class _FakeClockJudge:
    def __init__(self, clock: list[float], advance: float, raw: str) -> None:
        self.clock = clock
        self.advance = advance
        self.raw = raw
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        self.clock[0] += self.advance
        return self.raw

    def get_last_usage(self) -> Any:
        return None


class _CountingGateway(ToolGateway):
    def __init__(self, registry: ToolRegistry) -> None:
        super().__init__(registry)
        self.invocations = 0

    def invoke(self, tenant_id: str, name: str, raw_args: Mapping[str, object]) -> ToolResult:
        self.invocations += 1
        return super().invoke(tenant_id, name, raw_args)


def _verification_steps(events: list[Any]) -> list[Any]:
    return [
        e.trace_step
        for e in events
        if e.type == "step" and e.trace_step is not None and e.trace_step.kind == "verification"
    ]


# 5.1 ---------------------------------------------------------------------------------------------


def test_default_budgets_and_llm_remaining_ok_preserve_main_spec_floors() -> None:
    b = AgenticBudget()
    assert b.max_tool_rounds == 4
    assert b.max_llm_calls == 12
    assert b.max_wall_seconds == 90.0
    assert max(b.max_tool_rounds * 4, 12) >= 12
    assert llm_remaining_ok(11, 12) is True
    assert llm_remaining_ok(12, 12) is False


def test_budget_model_counts_agent_and_judge_requests_before_delegating() -> None:
    calls = {"n": 0}

    def fn(messages: list[Any], info: Any) -> Any:
        calls["n"] += 1
        from pydantic_ai.messages import ModelResponse, TextPart

        return ModelResponse(parts=[TextPart(content="ok")])

    fm = _FM(function=fn)
    counter = _RequestCounter(5)
    for _ in range(3):
        assert counter.try_consume(judge=True) is True
    assert counter.total() == 3

    bm = _BudgetModel(fm, counter)
    params = ModelRequestParameters()
    asyncio.run(bm.request([], None, params))
    asyncio.run(bm.request([], None, params))
    assert calls["n"] == 2 and counter.total() == 5
    with pytest.raises(PaiUsageLimitExceeded):
        asyncio.run(bm.request([], None, params))
    assert calls["n"] == 2 and counter.total() == 5


def test_partial_requests_before_midstream_error_never_exceed_llm_budget() -> None:
    underlying_calls = {"n": 0}

    async def sf(messages: list[Any], info: Any) -> AsyncIterator[Any]:
        underlying_calls["n"] += 1
        if underlying_calls["n"] >= 4:
            yield "partial before boom"
            raise RuntimeError("provider 500 mid-stream")
        yield {
            0: DeltaToolCall(
                name="retrieve_passages",
                json_args=json.dumps({"query": f"q{underlying_calls['n']}"}),
                tool_call_id=f"t{underlying_calls['n']}",
            )
        }

    judge = _Judge('{"verdict":"pass","grounded":true}')
    reg = ToolRegistry([cast(Tool, _RetrieveTool())])
    budget = AgenticBudget(max_llm_calls=4, max_wall_seconds=20.0)
    events = list(
        run_agentic_pai_stream(
            "t1",
            "q",
            model=_FM(stream_function=sf),
            judge_model=cast(Any, judge),
            tools=[cast(Tool, _RetrieveTool())],
            tool_gateway=ToolGateway(reg),
            budget=budget,
        )
    )
    assert underlying_calls["n"] <= 4
    assert judge.calls == 0
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is False
    assert "".join(e.delta for e in events if e.type == "token") == refusal_for_language("en")


def test_full_model_budget_exhaustion_leaves_no_judge_calls_and_counts_12_requests() -> None:
    underlying_calls = {"n": 0}

    async def sf(messages: list[Any], info: Any) -> AsyncIterator[Any]:
        underlying_calls["n"] += 1
        if underlying_calls["n"] == 12:
            yield "Answer after 12 model calls."
            return
        yield {
            0: DeltaToolCall(
                name="retrieve_passages",
                json_args=json.dumps({"query": f"distinct-{underlying_calls['n']}"}),
                tool_call_id=f"call-{underlying_calls['n']}",
            )
        }

    judge = _Judge('{"verdict":"pass","grounded":true}')
    tools = [cast(Tool, _RetrieveTool())]
    reg = ToolRegistry(tools)
    events = list(
        run_agentic_pai_stream(
            "t1",
            "q",
            model=_FM(stream_function=sf),
            judge_model=cast(Any, judge),
            tools=tools,
            tool_gateway=ToolGateway(reg),
            budget=AgenticBudget(max_llm_calls=12, max_wall_seconds=20.0),
        )
    )
    assert underlying_calls["n"] == 12
    assert judge.calls == 0
    assert [e for e in events if e.type == "done"][-1].grounded is False


def test_cumulative_tool_budget_shared_across_initial_and_revision_passes() -> None:
    # Pass 1: 10 tool calls then final draft; revision: 5 more tool calls.
    seq: list[Any] = [
        [("retrieve_passages", {"query": f"p1-{i}"}, f"a{i}") for i in range(10)],
        ["Draft after ten tools"],
        [("retrieve_passages", {"query": f"p2-{i}"}, f"b{i}") for i in range(5)],
        ["Revised text"],
    ]
    model = _script_model(seq)
    tools = [cast(Tool, _RetrieveTool())]
    gw = _CountingGateway(ToolRegistry(tools))
    judge = _ScriptedJudge(
        [
            '{"verdict":"revise","grounded":false,"issues":"more"}',
            '{"verdict":"revise","grounded":false,"issues":"still"}',
        ]
    )
    events = list(
        run_agentic_pai_stream(
            "t1",
            "q",
            model=model,
            judge_model=cast(Any, judge),
            tools=tools,
            tool_gateway=gw,
            budget=AgenticBudget(max_tool_rounds=3, max_llm_calls=10, max_wall_seconds=30.0),
        )
    )
    assert gw.invocations <= 12
    assert len([e for e in events if e.type == "done"]) == 1


def test_invoke_domain_tool_atomic_tool_budget_without_gateway_call() -> None:
    gw_calls = {"n": 0}

    class _Gw(ToolGateway):
        def invoke(self, tenant_id: str, name: str, raw_args: Mapping[str, object]) -> ToolResult:
            gw_calls["n"] += 1
            return ToolResult(tool=name, summary=f"sum {gw_calls['n']} EUR", ok=True)

    deps = _Deps(
        tenant_id="t1",
        gateway=_Gw(ToolRegistry()),
        tool_names={"aggregate_transactions"},
        gc=GlobalCitations(),
        max_tool_calls=12,
    )
    outputs = []
    for i in range(15):
        ctx = SimpleNamespace(deps=deps, tool_call_id=f"c{i}")
        outputs.append(_invoke_domain_tool(cast(Any, ctx), "aggregate_transactions", {"q": str(i)}))
    assert gw_calls["n"] == 12
    assert deps.tool_calls == 12
    assert deps.budget_exhausted is True
    assert "budget exhausted" in outputs[-1].lower()
    assert len(deps.tool_facts) == 12


# 5.2 ---------------------------------------------------------------------------------------------


def _spy_run_stream_timeouts(monkeypatch: pytest.MonkeyPatch) -> list[float | None]:
    captured: list[float | None] = []
    orig = PaiAgent.run_stream_events

    def spy(self: Any, *args: Any, **kwargs: Any) -> Any:
        captured.append(kwargs.get("timeout"))
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(PaiAgent, "run_stream_events", spy)
    return captured


def test_revision_pass_timeout_uses_remaining_wall_after_50s_elapsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(pai_mod, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    timeouts = _spy_run_stream_timeouts(monkeypatch)
    judge = _FakeClockJudge(clock, 50.0, '{"verdict":"revise","grounded":false,"issues":"tighten"}')
    events = _run_stream(
        [["First draft answer."], ["Second draft answer."]],
        cast(Any, judge),
        [],
        budget=AgenticBudget(max_llm_calls=10, max_revisions=1, max_wall_seconds=90.0),
    )
    assert len(timeouts) == 2
    assert timeouts[0] == pytest.approx(90.0)
    assert timeouts[1] is not None and timeouts[1] <= 40.0
    assert timeouts[1] > 35.0
    assert events[-1].type == "done"


@pytest.mark.parametrize(
    "budget",
    [
        AgenticBudget(max_llm_calls=10, max_wall_seconds=0.0),
        AgenticBudget(max_llm_calls=0, max_wall_seconds=90.0),
    ],
)
def test_pass_starting_with_exhausted_budget_or_deadline_never_invokes_model(
    budget: AgenticBudget,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeouts = _spy_run_stream_timeouts(monkeypatch)
    judge = _Judge('{"verdict":"pass","grounded":true}')
    events = _run_stream(
        [["Draft should never run."]],
        judge,
        [],
        budget=budget,
    )
    assert timeouts == []
    assert judge.calls == 0
    text = "".join(e.delta for e in events if e.type == "token")
    assert text == refusal_for_language("en")
    assert [e for e in events if e.type == "done"][-1].grounded is False


# 5.3 ---------------------------------------------------------------------------------------------


def test_judge_non_transient_runtime_error_zero_retries_ungrounded_despite_citation() -> None:
    judge = _ScriptedJudge([RuntimeError("judge backend exploded")])
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
            ["Paid **751,68 Euro** [1]."],
        ],
        cast(Any, judge),
        [cast(Tool, _RetrieveTool())],
    )
    assert judge.calls == 1
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is False
    vs = _verification_steps(events)
    assert vs and all(v.verdict != "pass" for v in vs)
    assert vs[-1].verdict == "fail" and vs[-1].status == "failed"


def test_judge_timeout_twice_retries_once_and_fails_closed() -> None:
    judge = _ScriptedJudge([TimeoutError("slow 1"), TimeoutError("slow 2"), '{"verdict":"pass"}'])
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
            ["Paid **751,68 Euro** [1]."],
        ],
        cast(Any, judge),
        [cast(Tool, _RetrieveTool())],
    )
    assert judge.calls == 2
    assert [e for e in events if e.type == "done"][-1].grounded is False
    vs = _verification_steps(events)
    assert vs[-1].verdict == "fail" and vs[-1].status == "failed"


def test_judge_transient_503_once_then_pass_succeeds_and_counts_budget() -> None:
    class _Http503(Exception):
        status_code = 503

    judge = _ScriptedJudge(
        [
            _Http503("bad gateway"),
            '{"verdict":"pass","grounded":true,"evidence_quote":"751,68 Euro"}',
        ]
    )
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
            ["Paid **751,68 Euro** [1]."],
        ],
        cast(Any, judge),
        [cast(Tool, _RetrieveTool())],
        budget=AgenticBudget(max_llm_calls=10, max_wall_seconds=30.0),
    )
    assert judge.calls == 2
    assert [e for e in events if e.type == "done"][-1].grounded is True
    vs = _verification_steps(events)
    assert vs[-1].verdict == "pass"

    # Tight budget: pass used 2 model requests of max_llm_calls=3 -> only 1 judge call fits, no ret
    tight_judge = _ScriptedJudge(
        [
            _Http503("bad gateway"),
            '{"verdict":"pass","grounded":true,"evidence_quote":"751,68 Euro"}',
        ]
    )
    tight_events = _run_stream(
        [
            [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
            ["Paid **751,68 Euro** [1]."],
        ],
        cast(Any, tight_judge),
        [cast(Tool, _RetrieveTool())],
        budget=AgenticBudget(max_llm_calls=3, max_wall_seconds=30.0),
    )
    assert tight_judge.calls == 1
    assert [e for e in tight_events if e.type == "done"][-1].grounded is False


@pytest.mark.parametrize(
    "raw",
    [
        "This answer looks fine to me, ship it.",
        "{}",
        "[1, 2, 3]",
        '{"verdict":"maybe","grounded":true}',
        '{"verdict":"pass","grounded":"true"}',
        '{"verdict":"pass"}',
    ],
)
def test_malformed_or_ungrounded_judge_output_fails_closed_one_call(raw: str) -> None:
    judge = _ScriptedJudge([raw, '{"verdict":"pass","grounded":true}'])
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
            ["Paid **751,68 Euro** [1]."],
        ],
        cast(Any, judge),
        [cast(Tool, _RetrieveTool())],
    )
    assert judge.calls == 1
    assert [e for e in events if e.type == "done"][-1].grounded is False
    vs = _verification_steps(events)
    assert vs and all(v.verdict != "pass" for v in vs)
    assert vs[-1].verdict == "fail"


def test_judge_sleeping_past_remaining_wall_bounded_by_deadline() -> None:
    class _SlowJudge:
        calls = 0

        def complete(self, prompt: str) -> str:
            self.calls += 1
            time.sleep(4.0)
            return '{"verdict":"pass","grounded":true}'

        def get_last_usage(self) -> Any:
            return None

    judge = _SlowJudge()
    t0 = time.monotonic()
    events = _run_stream(
        [["Direct unverified claim [1]."]],
        cast(Any, judge),
        [],
        budget=AgenticBudget(max_llm_calls=10, max_wall_seconds=1.2, max_revisions=0),
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 2.2, f"judge exceeded remaining wall budget: {elapsed:.2f}s"
    assert [e for e in events if e.type == "done"][-1].grounded is False
    assert judge.calls == 1


# 5.4 ---------------------------------------------------------------------------------------------


def _stream_with_model(
    model: Any,
    judge: Any,
    tools: list[Tool] | None = None,
    budget: AgenticBudget | None = None,
    answer_language: str | None = None,
) -> list[Any]:
    tool_list = tools or []
    reg = ToolRegistry(tool_list)
    return list(
        run_agentic_pai_stream(
            "t1",
            "how much paid?",
            model=model,
            judge_model=judge,
            tools=tool_list,
            tool_gateway=ToolGateway(reg),
            budget=budget or AgenticBudget(max_llm_calls=12, max_wall_seconds=20.0),
            answer_language=answer_language,
        )
    )


@pytest.mark.parametrize("lang", ["en", "de", "ro"])
def test_failed_revision_never_emits_rejected_draft_or_partial_tokens(lang: str) -> None:
    req_count = {"n": 0}
    d1 = "REJECTED_DRAFT_D1_751,68_Euro"

    async def sf(messages: list[Any], info: Any) -> AsyncIterator[Any]:
        req_count["n"] += 1
        if req_count["n"] == 1:
            yield d1
        elif req_count["n"] == 2:
            yield "LEAKED_PARTIAL_REVISION_CHUNK "
            raise RuntimeError("provider stream failure during revision")
        else:  # pragma: no cover - defensive extra turns
            yield "UNEXPECTED_EXTRA_TURN"

    judge = _ScriptedJudge(['{"verdict":"revise","grounded":false,"issues":"fix number"}'])
    events = _stream_with_model(
        _FM(stream_function=sf),
        judge,
        answer_language=lang,
    )
    out = "".join(e.delta for e in events if e.type == "token")
    assert out == refusal_for_language(lang)
    assert d1 not in out and "LEAKED_PARTIAL_REVISION_CHUNK" not in out
    assert len([e for e in events if e.type == "metrics"]) == 1
    assert len([e for e in events if e.type == "done"]) == 1
    assert events[-1].grounded is False
    assert req_count["n"] == 2


def test_empty_revision_output_emits_safe_refusal_not_prior_draft() -> None:
    turns = [["DRAFT_D1_SHOULD_NOT_REAPPEAR"], ["   "]]
    judge = _ScriptedJudge(['{"verdict":"revise","grounded":false,"issues":"fix"}'])
    events = _stream_with_model(_script_model(turns), cast(Any, judge), answer_language="de")
    out = "".join(e.delta for e in events if e.type == "token")
    assert out == refusal_for_language("de")
    assert "DRAFT_D1_SHOULD_NOT_REAPPEAR" not in out
    assert len([e for e in events if e.type == "metrics"]) == 1
    assert len([e for e in events if e.type == "done"]) == 1
    assert events[-1].grounded is False


def test_successful_revision_emits_only_revised_text_once_in_30_char_slices() -> None:
    d1 = "D1 initial draft that gets rejected by judge."
    d2 = "Confirmed concise revised answer [1]."
    judge = _ScriptedJudge(
        [
            '{"verdict":"revise","grounded":false,"issues":"be concise"}',
            '{"verdict":"pass","grounded":true,"issues":""}',
        ]
    )
    events = _stream_with_model(
        _script_model(
            [
                [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
                [d1],
                [d2],
            ]
        ),
        cast(Any, judge),
        [cast(Tool, _RetrieveTool())],
    )
    tokens = [e.delta for e in events if e.type == "token"]
    assert "".join(tokens) == d2
    assert all(len(t) <= 30 for t in tokens)
    assert d1 not in "".join(tokens)
    assert len([e for e in events if e.type == "metrics"]) == 1
    assert len([e for e in events if e.type == "done"]) == 1
    assert events[-1].grounded is True


# 5.5 ---------------------------------------------------------------------------------------------


class _RefusingAggregateTool:
    name = "aggregate_transactions"
    description = "sum transactions"
    args_model = AggregateArgs

    def __init__(self) -> None:
        self.ran = 0

    def run(self, tenant_id: str, args: AggregateArgs) -> ToolResult:
        self.ran += 1
        return ToolResult(
            tool=self.name,
            summary="Unfiltered global transaction sums are disabled. Provide a merchant.",
            data={"count": 0, "operation": args.operation, "refused": True},
            ok=False,
        )


def test_refused_tool_excluded_from_tool_facts_support_and_trace_done() -> None:
    rt = _RefusingAggregateTool()
    tools = [cast(Tool, rt)]
    reg = ToolRegistry(tools)
    gw = ToolGateway(reg)

    deps = _Deps(
        tenant_id="t1",
        gateway=gw,
        tool_names={"aggregate_transactions"},
        gc=GlobalCitations(),
    )
    out = _invoke_domain_tool(
        cast(Any, SimpleNamespace(deps=deps, tool_call_id="call-ref-1")),
        "aggregate_transactions",
        {"operation": "sum", "direction": "debit"},
    )
    assert "disabled" in out
    assert deps.tool_facts == []
    assert deps.structured_totals == []
    assert deps.records["call-ref-1"][0] is False

    events = _stream_with_model(
        _script_model(
            [
                [
                    (
                        "aggregate_transactions",
                        {"operation": "sum", "direction": "debit"},
                        "r1",
                    )
                ],
                ["The unfiltered total is 4200 EUR."],
            ]
        ),
        cast(Any, _Judge('{"verdict":"pass","grounded":true}')),
        tools,
    )
    agg_steps = [
        e.trace_step
        for e in events
        if e.type == "step"
        and e.trace_step
        and e.trace_step.kind not in ("understand", "verification", "draft")
    ]
    assert agg_steps and all(s.status != "done" for s in agg_steps)
    assert [e for e in events if e.type == "done"][-1].grounded is False


def test_valid_numeric_tool_populates_structured_totals_in_judge_prompt() -> None:
    class _AggTool:
        name = "aggregate_transactions"
        description = "sum transactions"
        args_model = AggregateArgs

        def run(self, tenant_id: str, args: AggregateArgs) -> ToolResult:
            return ToolResult(
                tool=self.name,
                summary="Hoefner debit total: 751,68 EUR across 3 transactions.",
                data={
                    "operation": "sum",
                    "count": 3,
                    "totals": [{"currency": "EUR", "amount_minor": 75168, "count": 3}],
                    "direction": "debit",
                    "merchant": "Hoefner",
                    "date_from": "2025-01-01",
                    "date_to": "2025-12-31",
                },
                citations=[
                    Citation(
                        index=1,
                        document_id="stmt1",
                        chunk_id="stmt1-1",
                        original_filename="stmt.pdf",
                        snippet="Hoefner debit total: 751,68 EUR",
                    )
                ],
            )

    judge = _ScriptedJudge(['{"verdict":"pass","grounded":true,"issues":""}'])
    tools = [cast(Tool, _AggTool())]
    events = _stream_with_model(
        _script_model(
            [
                [("aggregate_transactions", {"operation": "sum", "merchant": "Hoefner"}, "t1")],
                ["Total paid was 751,68 EUR [1]."],
            ]
        ),
        judge,
        tools,
    )
    assert [e for e in events if e.type == "done"][-1].grounded is True
    assert judge.calls == 1  # exact structured total match -> no unnecessary revise
    assert vs_pass_verdicts(events) == 1
    assert "Structured SQL totals" in judge.prompts[0]
    assert "75168" in judge.prompts[0] and "Hoefner" in judge.prompts[0]


# 5.6 ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "totals", "expected"),
    [
        (
            "Total is 751,68 EUR [1].",
            [{"totals": [{"currency": "EUR", "amount_minor": 75168}]}],
            True,
        ),
        ("Total is 1.234,56 € [2].", [{"totals": [{"amount_minor": 123456}]}], True),
        ("Total is 1234.56 EUR.", [{"totals": [{"amount_minor": 123456}]}], True),
        ("Total is 999,00 EUR [1].", [{"totals": [{"amount_minor": 75168}]}], False),
        ("Totals are 751,68 EUR and 20,00 EUR.", [{"totals": [{"amount_minor": 75168}]}], False),
        ("There are 7 documents [1].", [{"total_count": 7, "totals": [{"count": 7}]}], True),
        ("There are 8 documents [1].", [{"total_count": 7, "totals": [{"count": 7}]}], False),
        ("Paid 751,68 EUR [1] [2].", [], False),
    ],
)
def test_draft_supported_by_structured_totals_rules(
    text: str, totals: list[dict[str, Any]], expected: bool
) -> None:
    assert _draft_supported_by_structured_totals(text, totals) is expected


def test_numeric_pass_without_quote_and_without_total_flips_revise_then_ungrounded() -> None:
    tools = [cast(Tool, _RetrieveTool())]
    # Pass 1: numeric draft + valid [1] citation, judge pass+grounded WITHOUT quote -> flips revise.
    # Revision runs, still unsupported with max_revisions=1 -> grounded=false at the end.
    judge = _ScriptedJudge(
        [
            '{"verdict":"pass","grounded":true,"issues":""}',
            '{"verdict":"pass","grounded":true,"issues":""}',
        ]
    )
    events = _stream_with_model(
        _script_model(
            [
                [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
                ["Paid total is 999,99 Euro [1]."],
                ["Still unverified 999,99 Euro [1]."],
            ]
        ),
        cast(Any, judge),
        tools,
        budget=AgenticBudget(max_llm_calls=12, max_revisions=1, max_wall_seconds=20.0),
    )
    vs = _verification_steps(events)
    assert len(vs) >= 2
    assert vs[0].verdict == "revise"  # flipped pass -> revise on first pass
    assert all(v.verdict != "pass" for v in vs)
    assert judge.calls == 2  # revision actually ran and was judged
    assert [e for e in events if e.type == "done"][-1].grounded is False


def test_numeric_pass_unsupported_quote_ungrounded_when_revision_window_unavailable() -> None:
    tools = [cast(Tool, _RetrieveTool())]
    judge = _Judge('{"verdict":"pass","grounded":true,"evidence_quote":"9999 nonexistent quote"}')
    events = _run_stream(
        [
            [("retrieve_passages", {"query": "allianz", "limit": 5}, "t1")],
            ["Paid total is 999,99 Euro [1]."],
        ],
        judge,
        tools,
        budget=AgenticBudget(max_llm_calls=12, max_revisions=0, max_wall_seconds=20.0),
    )
    vs = _verification_steps(events)
    assert vs[-1].verdict == "revise"
    assert [e for e in events if e.type == "done"][-1].grounded is False


def test_count_total_from_aggregate_data_structure_matches_count_draft() -> None:
    agg = AggregationResult(
        operation="count",
        count=4,
        by_currency=[AggregationBucket(currency="EUR", total_minor=10000, count=4)],
    )
    totals_entry = {
        "operation": agg.operation,
        "total_count": agg.count,
        "totals": [
            {"currency": b.currency, "amount_minor": b.total_minor, "count": b.count}
            for b in agg.by_currency
        ],
    }
    assert _draft_supported_by_structured_totals("There are 4 transactions [1].", [totals_entry])


def vs_pass_verdicts(events: list[Any]) -> int:
    return sum(1 for v in _verification_steps(events) if v.verdict == "pass")
