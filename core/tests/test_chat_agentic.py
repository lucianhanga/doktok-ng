from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from typing import Any, cast

from doktok_contracts.media import ChatChunk, LlmToolCall, LlmUsage, ToolCallTurn
from doktok_contracts.ports import ChatModelProvider, ToolCallingChatModel
from doktok_contracts.schemas import ChatEvent, Citation
from doktok_core.chat.agentic import (
    AgenticBudget,
    GlobalCitations,
    run_agentic,
    run_agentic_stream,
)
from doktok_core.tools.base import Tool, ToolGateway, ToolRegistry, ToolResult
from pydantic import BaseModel, ConfigDict


class _AnyArgs(BaseModel):
    model_config = ConfigDict(extra="allow")


class _FnTool:
    name: str
    description: str
    args_model: type[BaseModel] = _AnyArgs

    def __init__(self, name: str, fn: Any, citations: list[Citation] | None = None) -> None:
        self.name = name
        self.description = f"{name} tool"
        self._fn = fn
        self._citations = citations or []

    def run(self, tenant_id: str, args: BaseModel) -> ToolResult:
        summary = self._fn(dict(args.__pydantic_extra__ or {}))
        return ToolResult(tool=self.name, summary=summary, citations=list(self._citations))


class _Model:
    def __init__(
        self,
        tool_turns: list[ToolCallTurn],
        stream_chunks: list[list[str]] | None = None,
    ) -> None:
        self._turns = list(tool_turns)
        self._streams = list(stream_chunks or [])
        self.seen_messages: list[list[Any]] = []
        self.chat_calls = 0
        self.stream_calls = 0

    def chat_with_tools(self, messages: list[Any], tools: list[dict[str, Any]]) -> ToolCallTurn:
        self.chat_calls += 1
        self.seen_messages.append(list(messages))
        if self._turns:
            return self._turns.pop(0)
        return ToolCallTurn(text="Fallback answer.")

    def stream_reply(
        self, messages: list[Any], *, think: bool | None = None
    ) -> Iterator[ChatChunk]:
        self.stream_calls += 1
        chunks = self._streams.pop(0) if self._streams else ["Streamed answer."]
        for c in chunks:
            yield ChatChunk(kind="answer", text=c)

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=10, answer_tokens=5)


class _BoomModel(_Model):
    def chat_with_tools(self, messages: list[Any], tools: list[dict[str, Any]]) -> ToolCallTurn:
        raise RuntimeError("provider down")


class _Judge:
    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return (
            self.outputs.pop(0)
            if self.outputs
            else '{"verdict":"pass","grounded":true,"issues":""}'
        )

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=20, answer_tokens=8)


def _run(
    reg: ToolRegistry,
    model: _Model,
    judge: _Judge,
    budget: AgenticBudget | None = None,
) -> list[ChatEvent]:
    return list(
        run_agentic_stream(
            "t1",
            "What is the total?",
            model=cast(ToolCallingChatModel, model),
            gateway=ToolGateway(reg),
            tool_specs=reg.specs(),
            judge_model=cast(ChatModelProvider, judge),
            memories=["User prefers EUR"],
            budget=budget,
        )
    )


def test_parallel_tool_execution_and_cache() -> None:
    lock = threading.Lock()
    active = 0
    max_active = 0
    calls = 0

    def slow(args: dict[str, Any]) -> str:
        nonlocal active, max_active, calls
        with lock:
            active += 1
            calls += 1
            max_active = max(max_active, active)
        time.sleep(0.15)
        with lock:
            active -= 1
        return f"Result for {args.get('q')}"

    reg = ToolRegistry([_FnTool("slow_search", slow)])
    model = _Model(
        [
            ToolCallTurn(
                tool_calls=[
                    LlmToolCall(id="1", name="slow_search", arguments={"q": "a"}),
                    LlmToolCall(id="2", name="slow_search", arguments={"q": "b"}),
                ]
            ),
            ToolCallTurn(text="Done [1]."),
        ]
    )
    events = _run(reg, model, _Judge([]))
    assert max_active >= 2, f"expected parallel tools, max_active={max_active}"
    assert calls == 2
    assert "".join(e.delta for e in events if e.type == "token") == "Done [1]."


def test_per_turn_cache_deduplicates_identical_tool_calls() -> None:
    calls = 0

    def fn(args: dict[str, Any]) -> str:
        nonlocal calls
        calls += 1
        return "cached"

    reg = ToolRegistry([_FnTool("t", fn)])
    model = _Model(
        [
            ToolCallTurn(
                tool_calls=[
                    LlmToolCall(id="1", name="t", arguments={"x": 1}),
                    LlmToolCall(id="2", name="t", arguments={"x": 1}),
                ]
            ),
            ToolCallTurn(text="Answer."),
        ]
    )
    _run(reg, model, _Judge([]))
    assert calls == 1


def test_global_citations_renumber_and_sources() -> None:
    c1 = Citation(index=1, document_id="dA", chunk_id="cA", snippet="Alpha snippet")
    c2 = Citation(index=1, document_id="dB", chunk_id="cB", snippet="Beta snippet")
    reg = ToolRegistry(
        [
            _FnTool("search_a", lambda a: "[1] Alpha passage", [c1]),
            _FnTool("search_b", lambda a: "[1] Beta passage", [c2]),
        ]
    )
    model = _Model(
        [
            ToolCallTurn(
                tool_calls=[
                    LlmToolCall(id="1", name="search_a", arguments={}),
                    LlmToolCall(id="2", name="search_b", arguments={}),
                ]
            ),
            ToolCallTurn(text="Beta supports this [2]."),
        ]
    )
    events = _run(reg, model, _Judge([]))
    sources = [e for e in events if e.type == "sources"][-1].citations
    assert sources[0].index == 2 and sources[0].chunk_id == "cB" and sources[0].cited is True
    assert [c.index for c in sources[1:]] == [1] and sources[1].cited is False
    second_msgs = model.seen_messages[1]
    tool_texts = [m.content for m in second_msgs if m.role == "tool"]
    joined = "\n".join(tool_texts)
    assert "[1] Alpha passage" in joined and "[2] Beta passage" in joined
    assert "[1] Beta passage" not in joined


def test_global_citations_swap_no_cascade_and_dedup() -> None:
    gc = GlobalCitations()
    c1 = Citation(index=1, document_id="d1", chunk_id="x", snippet="s1")
    c2 = Citation(index=2, document_id="d2", chunk_id="y", snippet="s2")
    assert gc.add_many([c1, c2, c1]) == [1, 2, 1]
    assert gc.renumber_summary("[1] and [2]", [c2, c1]) == "[2] and [1]"
    assert len(gc.citations()) == 2
    assert [c.index for c in gc.citations()] == [1, 2]


def test_draft_uses_step_progress_and_tokens_only_final_once() -> None:
    reg = ToolRegistry([])
    model = _Model([ToolCallTurn(text="Draft text [1] with sources.")])
    events = _run(reg, model, _Judge([]))
    progress = "".join(e.delta for e in events if e.type == "step_progress")
    assert "Draft text [1] with sources." in progress
    token_events = [i for i, e in enumerate(events) if e.type == "token"]
    judge_done = [
        i
        for i, e in enumerate(events)
        if e.type == "step" and e.trace_step and e.trace_step.kind == "verification"
    ]
    assert judge_done and all(i > judge_done[0] for i in token_events)
    assert "".join(e.delta for e in events if e.type == "token") == "Draft text [1] with sources."


def test_revise_loop_respects_max_revisions() -> None:
    reg = ToolRegistry([])
    model = _Model(
        [ToolCallTurn(text="First draft."), ToolCallTurn(text="Revised answer.")],
    )
    judge = _Judge(
        [
            json.dumps({"verdict": "revise", "grounded": False, "issues": "Add citation"}),
            json.dumps({"verdict": "revise", "grounded": True, "issues": "Still bad"}),
            json.dumps({"verdict": "pass", "grounded": True, "issues": ""}),
        ]
    )
    events = _run(reg, model, judge, AgenticBudget(max_revisions=1))
    final_text = "".join(e.delta for e in events if e.type == "token")
    assert final_text == "Revised answer."
    assert len(judge.prompts) == 2
    drafts = [
        e for e in events if e.type == "step" and e.trace_step and e.trace_step.kind == "draft"
    ]
    assert len(drafts) == 2


def test_budget_max_llm_calls_bounds_model_calls() -> None:
    reg = ToolRegistry([_FnTool("t", lambda a: "ok")])
    model = _Model(
        [
            ToolCallTurn(tool_calls=[LlmToolCall(id=f"c{i}", name="t", arguments={"n": i})])
            for i in range(30)
        ]
    )
    budget = AgenticBudget(max_tool_rounds=20, max_llm_calls=4, max_wall_seconds=30.0)
    t0 = time.monotonic()
    events = _run(reg, model, _Judge([]), budget)
    assert time.monotonic() - t0 < 5.0
    assert model.chat_calls <= budget.max_llm_calls
    assert any(e.type == "done" for e in events)


def test_judge_unparseable_json_accepts_once_without_loop() -> None:
    reg = ToolRegistry([])
    model = _Model([ToolCallTurn(text="Answer without citation.")])
    judge = _Judge(["Sorry, here is my review in prose: looks good!"])
    events = _run(reg, model, judge)
    assert len(judge.prompts) == 1
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is False
    assert "".join(e.delta for e in events if e.type == "token") == "Answer without citation."


def test_catastrophic_model_error_still_emits_complete_sequence() -> None:
    reg = ToolRegistry([])
    events = _run(reg, _BoomModel([]), _Judge([]))
    assert isinstance(events[-1], ChatEvent) and events[-1].type == "done"
    assert "".join(e.delta for e in events if e.type == "token")
    ans = run_agentic(
        "t1",
        "q",
        model=cast(ToolCallingChatModel, _Model([ToolCallTurn(text="OK.")])),
        gateway=ToolGateway(reg),
        tool_specs=[],
        judge_model=cast(ChatModelProvider, _Judge([])),
    )
    assert ans.answer == "OK." and ans.metrics is not None
    _ = Tool


def test_revise_can_call_tools_for_more_evidence() -> None:
    c2 = Citation(index=1, document_id="d2", chunk_id="cExtra", snippet="extra fact")
    reg = ToolRegistry([_FnTool("search_extra", lambda a: "[1] extra detail", [c2])])
    model = _Model(
        [
            ToolCallTurn(text="Initial draft."),
            ToolCallTurn(tool_calls=[LlmToolCall(id="e1", name="search_extra", arguments={})]),
        ],
        stream_chunks=[["Revised draft with ", "[1]."]],
    )
    judge = _Judge(
        [
            json.dumps({"verdict": "revise", "grounded": False, "issues": "Need more evidence"}),
            json.dumps({"verdict": "pass", "grounded": True, "issues": ""}),
        ]
    )
    events = _run(reg, model, judge, AgenticBudget(max_revisions=1, max_llm_calls=12))
    final = "".join(e.delta for e in events if e.type == "token")
    assert final == "Revised draft with [1]."
    assert model.stream_calls == 1
    sources = [e for e in events if e.type == "sources"][-1].citations
    assert any(c.index == 1 and c.document_id == "d2" for c in sources)


def test_legacy_agentic_ungrounded_keeps_explicit_citations() -> None:
    c1 = Citation(index=1, document_id="dA", chunk_id="cA", snippet="Alpha")
    c2 = Citation(index=1, document_id="dB", chunk_id="cB", snippet="Beta")
    reg = ToolRegistry(
        [
            _FnTool("search_a", lambda a: "[1] Alpha passage", [c1]),
            _FnTool("search_b", lambda a: "[1] Beta passage", [c2]),
        ]
    )
    model = _Model(
        [
            ToolCallTurn(
                tool_calls=[
                    LlmToolCall(id="1", name="search_a", arguments={}),
                    LlmToolCall(id="2", name="search_b", arguments={}),
                ]
            ),
            ToolCallTurn(text="Beta supports this [2]."),
        ]
    )
    judge = _Judge([json.dumps({"verdict": "revise", "grounded": False, "issues": "weak"})])
    events = _run(reg, model, judge, AgenticBudget(max_revisions=0, max_llm_calls=12))
    done = [e for e in events if e.type == "done"][-1]
    assert done.grounded is False
    sources = [e for e in events if e.type == "sources"][-1].citations
    assert sources and sources[0].index == 2 and sources[0].chunk_id == "cB"
    assert sources[0].cited is True
    assert all(c.cited is False for c in sources[1:])
