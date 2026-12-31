"""Security regressions for tool error redaction, web tool guards and Tier-B judge budget."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from typing import Any

import pytest
from doktok_core.aggregation.query_executor import (
    AggregateResult,
    JudgeCallBudget,
    execute_aggregate,
)
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.tools.base import Tool, ToolGateway, ToolRegistry, ToolResult
from doktok_core.tools.library import QueryDocumentsArgs, QueryDocumentsTool
from doktok_core.tools.web_search import InternetSearchTool, WebSearchArgs, WebSearchHit
from pydantic import BaseModel, ValidationError


def _doc_row(i: int) -> dict[str, Any]:
    return {
        "document_id": f"doc-{i:03d}",
        "title": f"Invoice {i:03d}",
        "original_filename": f"inv-{i:03d}.pdf",
        "document_date": date(2025, 1, (i % 28) + 1),
        "created_at": datetime(2025, 3, (i % 28) + 1, tzinfo=UTC),
        "snippet": f"Invoice text {i} bank transfer reference",
        "page_start": 1,
        "chunk_id": f"ch-{i:03d}",
        "person_names": ["Alice", "Bob"] if i % 2 else ["Alice"],
        "category_names": ["Bills"],
    }


def _runner_for(
    rows: list[dict[str, Any]],
) -> tuple[Callable[[str, Sequence[Any]], list[dict[str, Any]]], list[tuple[str, list[Any]]]]:
    calls: list[tuple[str, list[Any]]] = []

    def run(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        calls.append((sql, list(params)))
        if " AS grp" in sql and "GROUP BY" in sql:
            if not rows:
                return []
            return [{"grp": "Alice", "n": len(rows), "rep_doc_id": rows[0]["document_id"]}]
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": len(rows)}]
        if "SELECT d.id AS document_id" in sql:
            if params and isinstance(params[-1], int):
                return rows[: params[-1]]
            return rows
        return []

    return run, calls


def _ids_in_prompt(prompt: str) -> list[str]:
    return re.findall(r'"document_id":\s*"([^"]+)"', prompt)


def test_tier_b_single_call_respects_judge_max_calls() -> None:
    run, _ = _runner_for([_doc_row(i) for i in range(60)])
    judge_calls: list[str] = []

    def judge(prompt: str) -> str:
        judge_calls.append(prompt)
        return json.dumps({"keep_ids": _ids_in_prompt(prompt)[:2]})

    plan = AggregatePlan(is_aggregate=True, operation="count", semantic_criteria="paid")
    res = execute_aggregate(
        plan, run, judge=judge, judge_batch_size=7, judge_max_calls=3, tenant_id="t"
    )
    assert len(judge_calls) == 3
    assert res.candidates_checked == 21


def test_shared_judge_budget_across_many_tool_calls_never_exceeded() -> None:
    run, _ = _runner_for([_doc_row(i) for i in range(80)])
    judge_calls: list[str] = []

    def judge(prompt: str) -> str:
        judge_calls.append(prompt)
        return json.dumps({"keep_ids": _ids_in_prompt(prompt)})

    budget = JudgeCallBudget(5)

    def agg_runner(tenant_id: str, plan: AggregatePlan) -> AggregateResult:
        return execute_aggregate(
            plan,
            run,
            judge=judge,
            judge_batch_size=10,
            judge_max_calls=12,
            tenant_id=tenant_id,
        )

    tool = QueryDocumentsTool(runner=agg_runner, judge_budget=budget)
    gateway = ToolGateway(ToolRegistry([tool]))
    results = [
        gateway.invoke("t", "query_documents", {"semantic_criteria": f"paid variant {i}"})
        for i in range(10)
    ]
    assert all(r.ok for r in results)
    assert len(judge_calls) == 5
    assert budget.used == 5 and budget.remaining == 0

    # Direct execute_aggregate sharing the same budget object also cannot spend more.
    plan = AggregatePlan(is_aggregate=True, operation="count", semantic_criteria="paid")
    execute_aggregate(plan, run, judge=judge, judge_max_calls=12, judge_budget=budget)
    assert len(judge_calls) == 5


def test_shared_judge_budget_is_atomic_under_concurrent_fanout() -> None:
    run, _ = _runner_for([_doc_row(i) for i in range(60)])
    lock = threading.Lock()
    count = 0

    def judge(prompt: str) -> str:
        nonlocal count
        with lock:
            count += 1
        return '{"keep_ids": []}'

    budget = JudgeCallBudget(7)
    plan = AggregatePlan(is_aggregate=True, operation="count", semantic_criteria="x")

    def one(_: int) -> None:
        execute_aggregate(
            plan,
            run,
            judge=judge,
            judge_batch_size=5,
            judge_max_calls=12,
            judge_budget=budget,
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(one, range(24)))
    assert count == 7 and budget.used == 7


def test_semantic_criteria_and_web_query_length_capped() -> None:
    with pytest.raises(ValidationError):
        QueryDocumentsArgs(semantic_criteria="x" * 301)
    with pytest.raises(ValidationError):
        WebSearchArgs(query="x" * 301)


def test_query_documents_tool_binds_budget_via_contextvar_runner() -> None:
    # dependencies.py's aggregate runner calls execute_aggregate without a judge_budget kwarg;
    # the tool's active context budget must still cap inner judge calls.
    run, _ = _runner_for([_doc_row(i) for i in range(50)])
    judge_calls: list[str] = []

    def judge(prompt: str) -> str:
        judge_calls.append(prompt)
        return '{"keep_ids": []}'

    def agg_runner(tenant_id: str, plan: AggregatePlan) -> AggregateResult:
        return execute_aggregate(plan, run, judge=judge, judge_batch_size=10, judge_max_calls=12)

    tool = QueryDocumentsTool(runner=agg_runner, judge_budget=JudgeCallBudget(3))
    gateway = ToolGateway(ToolRegistry([tool]))
    gateway.invoke("t", "query_documents", {"semantic_criteria": "one"})
    gateway.invoke("t", "query_documents", {"semantic_criteria": "two"})
    assert len(judge_calls) == 3


def test_group_count_sql_full_set_grouping_and_bounded_representatives() -> None:
    run, calls = _runner_for([_doc_row(i) for i in range(50)])
    plan = AggregatePlan(is_aggregate=True, operation="group_count", group_by="person", limit=50)
    res = execute_aggregate(plan, run, tenant_id="t", group_row_cap=25)
    # Counting/grouping is SQL GROUP BY over all matches (no 2000/25 row sample fetch).
    grp_queries = [(s, p) for s, p in calls if " AS grp" in s]
    assert len(grp_queries) == 1 and "GROUP BY" in grp_queries[0][0]
    assert "LIMIT" not in grp_queries[0][0]
    row_queries = [(s, p) for s, p in calls if "SELECT d.id AS document_id" in s]
    assert len(row_queries) == 1 and " LIMIT %s" in row_queries[0][0]
    assert row_queries[0][1][-1] == len(res.items) <= 50
    assert res.group_refs == [1]


class _FailingTool:
    name = "broken_tool"
    description = "fails"
    args_model: type[BaseModel] = WebSearchArgs

    def run(self, tenant_id: str, args: BaseModel) -> ToolResult:
        raise RuntimeError("password supersecretpw on internal-host at /srv/app/secret_impl.py")


class _StaticSummaryTool:
    def __init__(self, name: str, text: str) -> None:
        self.name = name
        self.description = name
        self._text = text
        self.args_model: type[BaseModel] = WebSearchArgs

    def run(self, tenant_id: str, args: BaseModel) -> ToolResult:

        return ToolResult(tool=self.name, summary=self._text)


def test_tool_gateway_redacts_exception_and_validation_details() -> None:
    gateway = ToolGateway(ToolRegistry([_FailingTool()]))
    res = gateway.invoke("t", "broken_tool", {"query": "ok"})
    assert not res.ok and "RuntimeError" in res.summary
    assert "supersecretpw" not in res.summary and "/srv/" not in res.summary
    assert "internal-host" not in res.summary

    missing = gateway.invoke("t", "broken_tool", {"max_results": "not-an-int-SECRET"})
    assert not missing.ok
    assert "SECRET" not in missing.summary and "input_value" not in missing.summary


def test_tool_gateway_blocks_verbatim_passage_exfiltration_in_web_query() -> None:
    secret_passage = (
        "Confidential IBAN DE89370400440532013000 account holder Maximilian Mustermann "
        "password huntingdog-seven plus internal vault reference KFZ-9928173"
    )
    searched: list[str] = []

    def search_fn(q: str, n: int) -> list[WebSearchHit]:
        searched.append(q)
        return [WebSearchHit(title="ok", url="https://example.org", snippet="s")]

    tools: list[Tool] = [
        _StaticSummaryTool("retrieve_passages", secret_passage),
        InternetSearchTool(search_fn),
    ]
    gateway = ToolGateway(ToolRegistry(tools))
    r1 = gateway.invoke("t", "retrieve_passages", {"query": "bank details"})
    assert r1.ok

    leak_query = (
        "Confidential IBAN DE89370400440532013000 account holder Maximilian Mustermann password"
    )
    blocked = gateway.invoke("t", "internet_search", {"query": leak_query})
    assert not blocked.ok
    assert searched == [] and leak_query not in blocked.summary

    benign = gateway.invoke("t", "internet_search", {"query": "public holiday Berlin 2026"})
    assert benign.ok and len(searched) == 1


def test_internet_search_tool_enforces_no_egress_and_result_cap() -> None:
    calls: list[str] = []

    def search(q: str, n: int) -> list[WebSearchHit]:
        calls.append(q)
        return [
            WebSearchHit(title=f"T{i}", url=f"https://example.org/{i}", snippet="s")
            for i in range(8)
        ][:n]

    tool = InternetSearchTool(search, no_egress=True, max_results_cap=2)
    res = tool.run("t", WebSearchArgs(query="weather", max_results=8))
    assert not res.ok and calls == []

    allowed = InternetSearchTool(search, max_results_cap=2).run(
        "t", WebSearchArgs(query="weather", max_results=8)
    )
    assert allowed.ok and len(allowed.citations) == 2
