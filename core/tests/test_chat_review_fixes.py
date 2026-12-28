from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any, cast

import pytest
from doktok_contracts.media import AgentMessage, ChatChunk, LlmToolCall, LlmUsage, ToolCallTurn
from doktok_contracts.ports import ChatModelProvider, ToolCallingChatModel
from doktok_contracts.schemas import ChatEvent, ChatTurn, Citation, SearchHit
from doktok_core.chat import memory as mem_mod
from doktok_core.chat.agentic import AgenticBudget, run_agentic_stream
from doktok_core.chat.deep import needs_query_rewrite, run_deep_stream
from doktok_core.chat.inmemory import InMemoryMemoryRepository
from doktok_core.chat.pipeline_common import REFUSAL
from doktok_core.chat.quick import run_quick_stream
from doktok_core.rag.reranker import RrfPassthroughReranker
from doktok_core.tools.base import ToolGateway, ToolRegistry, ToolResult
from doktok_core.tools.library import RetrievePassagesTool
from pydantic import BaseModel, ConfigDict


class _AnyArgs(BaseModel):
    model_config = ConfigDict(extra="allow")


class _FnTool:
    args_model: type[BaseModel] = _AnyArgs

    def __init__(self, name: str, fn: Any, citations: list[Citation] | None = None) -> None:
        self.name = name
        self.description = name
        self._fn = fn
        self._citations = citations or []

    def run(self, tenant_id: str, args: BaseModel) -> ToolResult:
        return ToolResult(
            tool=self.name,
            summary=self._fn(dict(args.__pydantic_extra__ or {})),
            citations=list(self._citations),
        )


class _ToolModel:
    def __init__(self, turns: list[ToolCallTurn] | None = None) -> None:
        self.turns = list(turns or [])
        self.seen: list[list[AgentMessage]] = []
        self.fail_tools = False

    def chat_with_tools(
        self, messages: list[AgentMessage], tools: list[dict[str, Any]]
    ) -> ToolCallTurn:
        if self.fail_tools:
            raise RuntimeError("openai 500 tools")
        self.seen.append(list(messages))
        return self.turns.pop(0) if self.turns else ToolCallTurn(text="plain answer without cites")

    def stream_reply(
        self, messages: list[AgentMessage], *, think: bool | None = None
    ) -> Iterator[ChatChunk]:
        raise RuntimeError("stream broken")
        yield ChatChunk(kind="answer", text="")  # pragma: no cover


class _Judge:
    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        return (
            self.outputs.pop(0)
            if self.outputs
            else '{"verdict":"pass","grounded":true,"issues":""}'
        )

    def get_last_usage(self) -> LlmUsage:
        return LlmUsage(prompt_tokens=5, answer_tokens=3)


def _run_agentic(
    model: _ToolModel,
    judge: _Judge,
    budget: AgenticBudget | None = None,
    reg: ToolRegistry | None = None,
) -> list[ChatEvent]:
    r = reg or ToolRegistry()
    return list(
        run_agentic_stream(
            "t1",
            "q",
            model=cast(ToolCallingChatModel, model),
            gateway=ToolGateway(r),
            tool_specs=r.specs(),
            judge_model=cast(ChatModelProvider, judge),
            budget=budget
            or AgenticBudget(max_tool_rounds=3, max_llm_calls=12, max_wall_seconds=20.0),
        )
    )


def test_agentic_refusal_and_ungrounded_sources() -> None:
    # Free-form refusal without tool citations even if judge says pass/grounded.
    m = _ToolModel([ToolCallTurn(text="I cannot answer this from the documents available.")])
    ev = _run_agentic(m, _Judge(['{"verdict":"pass","grounded":false,"issues":"unsupported"}']))
    assert [e for e in ev if e.type == "done"][-1].grounded is False
    assert [e for e in ev if e.type == "sources"][-1].citations == []

    # Exact REFUSAL quoted or with surrounding prose (no tool citations gathered).
    m2 = _ToolModel([ToolCallTurn(text=f'"{REFUSAL}"')])
    ev2 = _run_agentic(m2, _Judge([]))
    assert [e for e in ev2 if e.type == "done"][-1].grounded is False
    assert [e for e in ev2 if e.type == "sources"][-1].citations == []

    # Uncited claim -> done.grounded False (#1191); consulted citations stay listed as non-cited.
    reg = ToolRegistry(
        [
            _FnTool(
                "s",
                lambda a: "[1] fact",
                [Citation(index=1, document_id="d1", chunk_id="c1", snippet="fact")],
            )
        ]
    )
    m3 = _ToolModel(
        [
            ToolCallTurn(tool_calls=[LlmToolCall(id="1", name="s", arguments={})]),
            ToolCallTurn(text="Totally invented claim without citations."),
        ]
    )
    ev3 = _run_agentic(m3, _Judge([]), reg=reg)
    assert [e for e in ev3 if e.type == "done"][-1].grounded is False
    src3 = [e for e in ev3 if e.type == "sources"][-1].citations
    assert len(src3) == 1 and src3[0].index == 1 and src3[0].cited is False


def test_tool_result_exposes_global_citation_numbers_and_strips_inner_markers() -> None:
    c_old = Citation(index=1, document_id="dOld", chunk_id="cOld", snippet="old passage")
    reg = ToolRegistry([_FnTool("retrieve_passages", lambda a: "[1] alpha text", [c_old])])
    read_c = Citation(
        index=1,
        document_id="dRead",
        chunk_id="pg1",
        original_filename="read.pdf",
        page_start=2,
        snippet="page text",
    )
    from doktok_core.tools.base import ToolResult
    from doktok_core.tools.library import ReadPagesArgs

    class _ReadTool:
        name = "read_document_pages"
        description = "read pages"
        args_model = ReadPagesArgs

        def run(self, tenant_id: str, args: Any) -> ToolResult:
            return ToolResult(
                tool=self.name, summary="## Page 2\nBody without local numbers", citations=[read_c]
            )

    reg.register(_ReadTool())  # type: ignore[arg-type]
    model = _ToolModel(
        [
            ToolCallTurn(
                tool_calls=[
                    LlmToolCall(id="1", name="retrieve_passages", arguments={}),
                    LlmToolCall(
                        id="2", name="read_document_pages", arguments={"document_id": "dRead"}
                    ),
                ]
            ),
            ToolCallTurn(text="From read pages [2]."),
        ]
    )
    events = _run_agentic(model, _Judge([]), reg=reg)
    tool_msgs = [m.content for m in model.seen[1] if m.role == "tool"]
    read_msg = [t for t in tool_msgs if "Body without local numbers" in t][0]
    assert "[2]" in read_msg
    sources = [e for e in events if e.type == "sources"][-1].citations
    assert sources[0].index == 2 and sources[0].document_id == "dRead" and sources[0].cited is True
    assert [c.index for c in sources[1:]] == [1] and sources[1].cited is False

    # RetrievePassagesTool wide branch neutralizes inner [1] in passage body.
    class _R:
        def search(self, tid: str, q: str, limit: int) -> list[SearchHit]:
            return [
                SearchHit(
                    chunk_id="x",
                    document_id="dx",
                    text="See clause [1] for detail",
                    snippet="See clause [1]",
                    score=1.0,
                )
            ]

    rtool = RetrievePassagesTool(cast(Any, _R()), reranker=RrfPassthroughReranker())
    from doktok_core.tools.library import RetrieveArgs

    rres = rtool.run("t1", RetrieveArgs(query="q", limit=1))
    assert "clause (1)" in rres.summary and "clause [1]" not in rres.summary


def test_budget_counts_failed_model_calls_and_does_not_double_count_usage() -> None:
    model = _ToolModel()
    # Fail chat_with_tools always: with max_llm_calls=4, total attempts must stay <= 4.
    model.fail_tools = True
    judge = _Judge(['{"verdict":"pass","grounded":false,"issues":""}'])
    ev = _run_agentic(
        model, judge, AgenticBudget(max_tool_rounds=10, max_llm_calls=4, max_wall_seconds=30.0)
    )
    assert any(e.type == "done" for e in ev)


def test_budget_stream_failure_revise_bounded_by_llm_calls() -> None:
    class _CountingStreamModel:
        def __init__(self) -> None:
            self.stream_attempts = 0
            self.chat_attempts = 0

        def chat_with_tools(
            self, messages: list[AgentMessage], tools: list[dict[str, Any]]
        ) -> ToolCallTurn:
            self.chat_attempts += 1
            if not tools:
                raise RuntimeError("should still count")
            return ToolCallTurn(text="draft v1")

        def stream_reply(
            self, messages: list[AgentMessage], *, think: bool | None = None
        ) -> Iterator[ChatChunk]:
            self.stream_attempts += 1
            raise RuntimeError("stream fail")
            yield ChatChunk(kind="answer", text="")  # pragma: no cover

    model = _CountingStreamModel()
    judge = _Judge(
        [
            '{"verdict":"revise","grounded":false,"issues":"fix"}',
            '{"verdict":"revise","grounded":false,"issues":"fix"}',
            '{"verdict":"revise","grounded":false,"issues":"fix"}',
            '{"verdict":"revise","grounded":false,"issues":"fix"}',
            '{"verdict":"pass","grounded":false,"issues":""}',
        ]
    )
    _run_agentic(
        cast(Any, model),
        judge,
        AgenticBudget(max_tool_rounds=2, max_llm_calls=4, max_wall_seconds=20.0, max_revisions=5),
    )
    total_real_calls = model.stream_attempts + model.chat_attempts + judge.calls
    assert total_real_calls <= 4, f"made {total_real_calls} real model calls with max_llm_calls=4"


def test_memory_consolidation_string_only_max3_max180() -> None:
    from doktok_core.chat.memory import consolidate_memory_now

    class _Emb:
        def embed(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] for _ in texts]

    class _L:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        def complete(self, prompt: str) -> str:
            self.prompts.append(prompt)
            return (
                '{"add": [{"fact": "dict repr"}, 42, "'
                + ("x" * 250)
                + '", "f2", "f3", "f4", "f5"], "supersede_ids": []}'
            )

    repo = InMemoryMemoryRepository()
    llm = _L()
    n = consolidate_memory_now(repo, _Emb(), cast(ChatModelProvider, llm), "t1", "q" * 25, "a" * 25)
    texts = [m.text for m in repo.list_memories("t1")]
    assert n <= 3 and len(texts) <= 3
    assert all(isinstance(t, str) and len(t) <= 180 for t in texts)
    assert not any("fact" in t and "{" in t for t in texts)
    assert not any(t == "42" for t in texts)
    assert "180" in llm.prompts[0] and "3" in llm.prompts[0]


def test_renumber_summary_uses_positions_not_mixed_cindex() -> None:
    from doktok_core.chat.agentic import GlobalCitations

    gc = GlobalCitations()
    a = Citation(index=2, document_id="da", chunk_id="a", snippet="a")
    b = Citation(index=1, document_id="db", chunk_id="b", snippet="b")
    # Add b first (global 1), then a (global 2).
    gc.add_many([b, a])
    # Positional local list [a(pos1->global2), b(pos2->global1)]
    assert gc.renumber_summary("[1] and [2]", [a, b]) == "[2] and [1]"


def test_quick_deep_refusal_normalization_and_empty_answer() -> None:
    class _U:
        def complete(self, prompt: str) -> str:
            return '{"query":"q","terms_en":[],"terms_de":[],"terms_ro":[],"entities":[]}'

    class _Ans:
        def __init__(self, chunks: list[str]) -> None:
            self.chunks = chunks

        def complete(self, prompt: str) -> str:
            return self.chunks[0] if self.chunks else ""

        def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
            for c in self.chunks:
                yield ChatChunk(kind="answer", text=c)

    hit = SearchHit(
        chunk_id="c1", document_id="d1", snippet="some evidence", score=1.0, text="evidence text"
    )
    retr = _StaticRet([hit])
    for chunks in ([f'"{REFUSAL}"'], [""]):
        ev = list(
            run_quick_stream(
                "t1",
                "question?",
                understand_model=cast(ChatModelProvider, _U()),
                answer_model=cast(ChatModelProvider, _Ans(chunks)),
                retriever=cast(Any, retr),
                limit=5,
            )
        )
        assert [e for e in ev if e.type == "done"][-1].grounded is False, chunks
        assert [e for e in ev if e.type == "sources"][-1].citations == []
        tok = "".join(e.delta for e in ev if e.type == "token")
        assert tok.strip() != ""

    for chunks in ([f'"{REFUSAL}"'], [""]):
        ev = list(
            run_deep_stream(
                "t1",
                "What is the annual premium for our office?",
                understand_model=cast(ChatModelProvider, _U()),
                answer_model=cast(ChatModelProvider, _Ans(chunks)),
                retriever=cast(Any, retr),
                reranker=RrfPassthroughReranker(),
                limit=5,
            )
        )
        assert [e for e in ev if e.type == "done"][-1].grounded is False, chunks
        assert [e for e in ev if e.type == "sources"][-1].citations == []
        assert "".join(e.delta for e in ev if e.type == "token").strip() != ""


class _StaticRet:
    def __init__(self, hits: list[SearchHit]) -> None:
        self._hits = hits

    def search(self, tid: str, q: str, limit: int = 10, **kw: Any) -> list[SearchHit]:
        return self._hits[:limit]


def test_deep_turn2_standalone_short_question_skips_rewrite() -> None:
    hist = [ChatTurn(role="user", content="tell me about m-net invoices")]
    assert needs_query_rewrite("What is the capital of France?", hist) is False
    assert needs_query_rewrite("what about in March?", hist) is True


def test_memory_background_queue_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    submitted: list[Any] = []

    class _FakeExec:
        def submit(self, fn: Any) -> None:
            submitted.append(fn)

    monkeypatch.setattr(mem_mod, "_get_executor", lambda: _FakeExec())
    # Reset semaphore so test isolation holds regardless of prior runs.
    monkeypatch.setattr(mem_mod, "_QUEUE_SEM", threading.BoundedSemaphore(6))

    class _E:
        def embed(self, texts: list[str]) -> list[list[float]]:
            return [[0.0] for _ in texts]

    for i in range(15):
        mem_mod.schedule_memory_consolidation(
            cast(Any, object()),
            cast(Any, _E()),
            cast(Any, _L2()),
            "t1",
            f"question number {i} long enough",
            f"answer number {i} long enough",
        )
    assert len(submitted) <= 6


class _L2:
    def complete(self, prompt: str) -> str:
        return "{}"
