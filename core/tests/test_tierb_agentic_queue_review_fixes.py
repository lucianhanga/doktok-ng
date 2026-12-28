from __future__ import annotations

import json
import queue
import re
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from doktok_contracts.ports import DocumentRepository, GraphRetriever
from doktok_contracts.schemas import ChatEvent, Citation, GraphRetrieval, GraphTriple, SearchHit
from doktok_core.aggregation.format import format_aggregate_text
from doktok_core.aggregation.query_executor import (
    AggregateDocItem,
    JudgeCallBudget,
    execute_aggregate,
)
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.chat import agentic_pai as pai_mod
from doktok_core.chat.agentic import GlobalCitations
from doktok_core.chat.agentic_pai import _Deps, _enqueue_nonblocking, _invoke_domain_tool
from doktok_core.tools.base import ToolGateway, ToolRegistry
from doktok_core.tools.library import (
    GraphArgs,
    GraphLookupTool,
    QueryDocumentsArgs,
    QueryDocumentsTool,
    ReadDocumentPagesTool,
    RetrieveArgs,
    RetrievePassagesTool,
)
from pydantic_ai.models import Model as PaiModel
from pydantic_ai.models.function import FunctionModel


def _doc_row(i: int, created: datetime | None = None) -> dict[str, Any]:
    return {
        "document_id": f"doc-{i:03d}",
        "title": f"Invoice {i:03d}",
        "original_filename": f"inv-{i:03d}.pdf",
        "document_date": date(2024, 1, 15),
        "created_at": created or datetime(2025, 6, 1, tzinfo=UTC),
        "snippet": f"Invoice text {i} paid by bank transfer",
        "page_start": 1,
        "chunk_id": f"ch-{i:03d}",
        "person_names": [],
    }


def _runner_for(rows: list[dict[str, Any]]) -> Callable[[str, Sequence[Any]], list[dict[str, Any]]]:
    def run(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": len(rows)}]
        if "SELECT d.id AS document_id" in sql:
            if params and isinstance(params[-1], int):
                return rows[: params[-1]]
            return rows
        return []

    return run


def _ids_in_prompt(prompt: str) -> list[str]:
    return re.findall(r'"document_id":\s*"([^"]+)"', prompt)


def test_tier_b_shared_budget_pages_judge_once_and_return_all_without_duplicates() -> None:
    rows = [_doc_row(i) for i in range(60)]
    runner = _runner_for(rows)
    budget = JudgeCallBudget(max_calls=12)
    judged_ids: list[str] = []

    def judge(prompt: str) -> str:
        ids = _ids_in_prompt(prompt)
        judged_ids.extend(ids)
        return json.dumps({"keep_ids": ids})

    base = AggregatePlan(
        is_aggregate=True,
        operation="list",
        limit=5,
        semantic_criteria="paid by bank transfer",
        order="asc",
    )
    cursor: str | None = None
    collected: list[str] = []
    pages = 0
    while True:
        p = base.model_copy(update={"cursor": cursor})
        res = execute_aggregate(
            p, runner, judge=judge, judge_batch_size=20, tenant_id="t", judge_budget=budget
        )
        assert res.all_candidates_checked is True
        collected.extend(it.document_id for it in res.items)
        pages += 1
        assert pages < 20
        if not res.has_more:
            break
        assert res.next_cursor is not None
        cursor = res.next_cursor

    assert pages == 12
    assert len(collected) == 60 and len(set(collected)) == 60
    assert budget.used == 3
    assert sorted(judged_ids) == sorted(r["document_id"] for r in rows)


def test_tier_b_cache_tool_cursor_plumbing_and_subset_keeps() -> None:
    rows = [_doc_row(i) for i in range(40)]
    budget = JudgeCallBudget(max_calls=12)

    def agg_runner(tenant_id: str, plan: AggregatePlan) -> Any:
        def judge(prompt: str) -> str:
            ids = _ids_in_prompt(prompt)
            return json.dumps({"keep_ids": ids[:4]})

        return execute_aggregate(
            plan,
            _runner_for(rows),
            judge=judge,
            judge_batch_size=20,
            judge_max_calls=12,
            tenant_id=tenant_id,
            judge_budget=budget,
        )

    tool = QueryDocumentsTool(runner=agg_runner, judge_budget=budget)
    r1 = tool.run("t1", QueryDocumentsArgs(operation="list", limit=3, semantic_criteria="paid"))
    assert r1.ok and r1.data["has_more"] is True
    cursor = r1.data["next_cursor"]
    assert isinstance(cursor, str)
    assert budget.used == 2
    seen = [it["document_id"] for it in cast(list[dict[str, Any]], r1.data["items"])]
    while True:
        r = tool.run(
            "t1",
            QueryDocumentsArgs(operation="list", limit=3, semantic_criteria="paid", cursor=cursor),
        )
        assert r.data["note_codes"] == []
        seen.extend(it["document_id"] for it in cast(list[dict[str, Any]], r.data["items"]))
        if not r.data["has_more"]:
            break
        cursor = r.data["next_cursor"]
        assert isinstance(cursor, str)

    assert budget.used == 2  # pages after first slice cache without consuming judge budget
    assert len(seen) == 8 and len(set(seen)) == 8


def test_tier_b_budget_exhausted_partial_honest_notes_and_no_premature_zero_loop() -> None:
    rows = [_doc_row(i) for i in range(60)]
    budget = JudgeCallBudget(max_calls=1)

    def judge(prompt: str) -> str:
        return json.dumps({"keep_ids": _ids_in_prompt(prompt)})

    base = AggregatePlan(
        is_aggregate=True,
        operation="list",
        limit=5,
        semantic_criteria="paid",
    )
    cursor: str | None = None
    collected: list[str] = []
    last_res: Any = None
    for _ in range(10):
        last_res = execute_aggregate(
            base.model_copy(update={"cursor": cursor}),
            _runner_for(rows),
            judge=judge,
            judge_batch_size=20,
            tenant_id="t",
            judge_budget=budget,
        )
        collected.extend(it.document_id for it in last_res.items)
        if not last_res.has_more:
            break
        cursor = last_res.next_cursor
        assert cursor is not None

    assert len(collected) == 20 and len(set(collected)) == 20
    assert budget.used == 1
    assert last_res is not None and last_res.all_candidates_checked is False
    assert last_res.candidates_unverified == 40
    assert "pagination_budget_exhausted" in last_res.note_codes
    text = format_aggregate_text(base, last_res, "en")
    assert "not checked due to budget" in text
    assert "Found 20 matching documents across all 60" not in text


def test_tier_b_cache_key_isolated_by_tenant_and_noncursor_fingerprint() -> None:
    rows = [_doc_row(i) for i in range(20)]
    budget = JudgeCallBudget(max_calls=12)
    calls = 0

    def judge(prompt: str) -> str:
        nonlocal calls
        calls += 1
        return json.dumps({"keep_ids": _ids_in_prompt(prompt)})

    base = AggregatePlan(is_aggregate=True, operation="list", limit=5, semantic_criteria="paid")
    execute_aggregate(base, _runner_for(rows), judge=judge, tenant_id="t1", judge_budget=budget)
    assert calls == 1
    # Same tenant cursor page: no new judge calls.
    r1 = execute_aggregate(
        base, _runner_for(rows), judge=judge, tenant_id="t1", judge_budget=budget
    )
    assert r1.has_more and r1.next_cursor
    execute_aggregate(
        base.model_copy(update={"cursor": r1.next_cursor}),
        _runner_for(rows),
        judge=judge,
        tenant_id="t1",
        judge_budget=budget,
    )
    assert calls == 1
    # Other tenant with identical plan must NOT reuse cached results.
    execute_aggregate(base, _runner_for(rows), judge=judge, tenant_id="t2", judge_budget=budget)
    assert calls == 2


def test_group_count_time_field_created_at_vs_document_date() -> None:
    items = [
        AggregateDocItem(
            document_id="d1",
            document_date=date(2024, 1, 10),
            created_at=datetime(2025, 6, 20, 12, 0, tzinfo=UTC),
        ),
        AggregateDocItem(
            document_id="d2",
            document_date=None,
            created_at=datetime(2025, 6, 21, 8, 0, tzinfo=UTC),
        ),
    ]
    from doktok_core.aggregation.semantic_executor import _verified_groups

    groups_c, null_c = _verified_groups(items, "month", time_field="created_at")
    assert ("2025-06", 2) in groups_c and null_c == 0
    groups_d, null_d = _verified_groups(items, "month", time_field="document_date")
    assert ("2024-01", 1) in groups_d and null_d == 1
    yr_c, _ = _verified_groups(items, "year", time_field="created_at")
    assert yr_c == [("2025", 2)]

    # End-to-end through Tier B executor with group_count.
    rows = [
        _doc_row(1, datetime(2025, 6, 20, 12, tzinfo=UTC)),
        {**_doc_row(2, datetime(2025, 6, 21, 9, tzinfo=UTC)), "document_date": None},
    ]
    plan = AggregatePlan(
        is_aggregate=True,
        operation="group_count",
        group_by="month",
        time_field="created_at",
        semantic_criteria="paid",
    )
    res = execute_aggregate(
        plan,
        _runner_for(rows),
        judge=lambda p: json.dumps({"keep_ids": _ids_in_prompt(p)}),
        tenant_id="t",
    )
    assert dict(res.group_counts) == {"2025-06": 2} and res.null_group_count == 0


def _read_tool_with_body(body: str) -> ReadDocumentPagesTool:
    doc = SimpleNamespace(
        id="dRead", title="Tax paper", original_filename="tax.pdf", storage_path="/store/dRead"
    )
    fake_docs = SimpleNamespace(get=lambda tenant_id, did: doc if did == "dRead" else None)
    return ReadDocumentPagesTool(
        cast(DocumentRepository, fake_docs), read_bytes=lambda path: body.encode("utf-8")
    )


def test_read_pages_brackets_sanitized_and_renumber_never_corrupts_body() -> None:
    raw = (
        "Tax note [1] mentions [2] and [1, 2].\n"
        "[1] This line starts like a fake citation map entry\n"
        "see also [99] and [2]."
    )
    tool = _read_tool_with_body(f"Intro\n\n## Page 1\n{raw}\n")
    reg = ToolRegistry()
    reg.register(tool)
    deps = _Deps(
        tenant_id="t1",
        gateway=ToolGateway(reg),
        tool_names={"read_document_pages"},
        gc=GlobalCitations(),
    )
    # Pre-seed two unrelated global citations so read pages gets global 3 (raw has [1]/[2]).
    deps.gc.add_many(
        [
            Citation(index=1, document_id="other1", chunk_id="c-other1", snippet="o1"),
            Citation(index=2, document_id="other2", chunk_id="c-other2", snippet="o2"),
        ]
    )
    ctx = SimpleNamespace(deps=deps, tool_call_id="call-read-1")
    out = _invoke_domain_tool(cast(Any, ctx), "read_document_pages", {"document_id": "dRead"})

    body_part = out.split("\nSources in this result")[0]
    assert "[1]" not in body_part and "[2]" not in body_part
    assert "Read pages from document [3]" in body_part
    assert "Tax note (1) mentions (2)" in body_part
    assert "This line starts like a fake citation map entry" in body_part
    src_block = out.split("Sources in this result", 1)[1]
    src_lines = [ln for ln in src_block.splitlines() if ln.startswith("[")]
    assert len(src_lines) == 1 and src_lines[0].startswith("[3]")
    assert "Tax note (1)" in deps.evidence[3]


def test_retrieve_nonreranker_and_graph_lookup_escape_raw_brackets() -> None:
    hit = SearchHit(
        document_id="d1",
        chunk_id="c1",
        snippet="see [2] and [1]",
        text="see [2] and [1]",
        score=1.0,
    )
    rt = RetrievePassagesTool(cast(Any, SimpleNamespace(search=lambda *a, **k: [hit])))
    rres = rt.run("t", RetrieveArgs(query="q", limit=1))
    assert "(2)" in rres.summary and "(1)" in rres.summary
    assert "see [2]" not in rres.summary

    g = GraphLookupTool(
        cast(
            GraphRetriever,
            SimpleNamespace(
                retrieve=lambda *a, **k: GraphRetrieval(
                    hits=[hit],
                    triples=[
                        GraphTriple(subject="A[2]", predicate="rel[1]", object="B", chunk_id="c1")
                    ],
                )
            ),
        )
    )
    gres = g.run("t", GraphArgs(question="who?"))
    assert "A[2]" not in gres.summary and "A(2) rel(1) B" in gres.summary


def test_enqueue_nonblocking_maxsize1_progress_drops_and_critical_evicts() -> None:
    q: queue.Queue[object] = queue.Queue(maxsize=1)
    q.put_nowait(ChatEvent(type="reasoning", delta="old thinking"))
    # Droppable event on full queue is dropped without blocking or evicting.
    _enqueue_nonblocking(q, ChatEvent(type="reasoning", delta="new thinking"))
    assert q.qsize() == 1
    # Critical event makes space non-blockingly.
    _enqueue_nonblocking(q, ChatEvent(type="token", delta="hi"))
    assert cast(ChatEvent, q.get_nowait()).type == "token"
    q.put_nowait(ChatEvent(type="step_progress", delta="x"))
    _enqueue_nonblocking(q, pai_mod._STOP)
    assert q.get_nowait() is pai_mod._STOP


def test_agentic_stream_disconnect_maxsize1_cancels_promptly_and_thread_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pai_mod, "_OUT_Q_MAXSIZE", 1)
    produced_chunks = 0

    async def stream_fn(messages: list[Any], info: Any) -> AsyncIterator[Any]:
        nonlocal produced_chunks
        for i in range(500):
            produced_chunks += 1
            yield f"draft chunk {i} "

    recorded: list[threading.Thread] = []
    orig_run = pai_mod._run_async_thread

    def wrapped_run(*args: Any, **kwargs: Any) -> Any:
        recorded.append(threading.current_thread())
        return orig_run(*args, **kwargs)

    monkeypatch.setattr(pai_mod, "_run_async_thread", wrapped_run)
    model = FunctionModel(stream_function=stream_fn)
    judge = SimpleNamespace(complete=lambda p: '{"verdict":"pass"}', get_last_usage=lambda: None)

    gen = cast(
        Any,
        pai_mod.run_agentic_pai_stream(
            "t1",
            "hello",
            model=cast(PaiModel, model),
            judge_model=cast(Any, judge),
            tools=[],
            tool_gateway=ToolGateway(ToolRegistry()),
        ),
    )
    first = next(gen)
    assert first is not None
    time.sleep(0.15)
    t_close = time.monotonic()
    gen.close()
    close_ms = (time.monotonic() - t_close) * 1000
    assert close_ms < 1500
    assert recorded
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and any(t.is_alive() for t in recorded):
        time.sleep(0.05)
    assert all(not t.is_alive() for t in recorded)
