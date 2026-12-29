from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from doktok_core.aggregation.query_executor import execute_aggregate
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.tools.library import QueryDocumentsArgs, QueryDocumentsTool


def _row(doc_id: str, snippet: str, doc_date: date) -> dict[str, Any]:
    return {
        "document_id": doc_id,
        "title": "Körperzusammensetzung",
        "original_filename": f"{doc_id}.pdf",
        "document_date": doc_date,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        "snippet": snippet,
        "page_start": 2,
        "chunk_id": f"ch-{doc_id}",
        "person_names": ["Lucian Hanga"],
    }


def test_tier_b_narrows_wide_sql_pool_before_cap_and_checks_all_candidates() -> None:
    target = _row("doc-new", "Skelettmuskelmasse: 29.47kg gemessen", date(2026, 11, 23))
    other = _row("doc-old", "Skelettmuskelmasse 27.91kg", date(2025, 8, 25))
    count_calls: list[str] = []
    fetch_sqls: list[str] = []

    def runner(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        assert sql.count("%s") == len(params)
        if "COUNT(DISTINCT d.id)" in sql:
            count_calls.append(sql)
            if "d.title_tsv @@ to_tsquery" in sql:
                return [{"n": 2}]
            return [{"n": 6784}]
        if "SELECT d.id AS document_id" in sql:
            fetch_sqls.append(sql)
            return [target, other][: int(params[-1])]
        return []

    plan = AggregatePlan(
        is_aggregate=True,
        operation="list",
        limit=5,
        semantic_criteria="Muskelmasse Wert Dezember Lucian Hanga",
    )
    judged_prompts: list[str] = []

    def judge(prompt: str) -> str:
        judged_prompts.append(prompt)
        ids = re.findall(r'"document_id":\s*"([^"]+)"', prompt)
        return json.dumps({"keep_ids": ["doc-new"] if "doc-new" in ids else ids[:1]})

    res = execute_aggregate(
        plan,
        runner,
        judge=judge,
        tenant_id="dev",
        candidate_cap=400,
        judge_batch_size=20,
        judge_max_calls=1,
    )
    assert res.is_tier_b is True
    assert res.candidates_total == 2 and res.candidates_checked == 2
    assert res.all_candidates_checked is True
    assert res.total_count == 1 and res.items[0].document_id == "doc-new"
    assert fetch_sqls and "d.title_tsv @@ to_tsquery" in fetch_sqls[0]
    assert "29.47kg" in judged_prompts[0]
    assert any("6784" in a and "2" in a for a in res.assumptions)


def test_tier_b_does_not_narrow_when_base_pool_already_fits_snapshot() -> None:
    rows = [_row(f"d{i}", f"text {i}", date(2025, 1, i + 1)) for i in range(3)]
    count_sqls: list[str] = []

    def runner(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        assert sql.count("%s") == len(params)
        if "COUNT(DISTINCT d.id)" in sql:
            count_sqls.append(sql)
            return [{"n": len(rows)}]
        if "SELECT d.id AS document_id" in sql:
            return rows
        return []

    plan = AggregatePlan(is_aggregate=True, operation="list", semantic_criteria="paid invoice")
    res = execute_aggregate(
        plan, runner, judge=lambda p: json.dumps({"keep_ids": ["d0"]}), tenant_id="t"
    )
    assert len(count_sqls) == 1
    assert res.candidates_total == 3


def test_tier_b_and_collapse_falls_back_to_base_when_type_terms_exist() -> None:
    from doktok_core.aggregation.query_executor import _build_where
    from doktok_core.aggregation.semantic_executor import _narrow_semantic_where

    def runner(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": 0}]
        return []

    plan = AggregatePlan(
        is_aggregate=True,
        type_terms=["Muskelmasse"],
        semantic_criteria="muscle Muskelmasse nonexistxyzqwer",
    )
    w = _build_where("dev", plan, lambda s, p: [], [])
    w2, cnt, note = _narrow_semantic_where(w, plan, runner, 6784)
    assert w2.sql == w.sql and cnt == 6784 and note is None


def test_query_documents_tool_strips_possessive_entity() -> None:
    seen: list[AggregatePlan] = []

    def fake_runner(tid: str, plan: AggregatePlan) -> Any:
        seen.append(plan)
        from doktok_core.aggregation.query_executor import AggregateResult

        return AggregateResult(
            plan=plan,
            operation=plan.operation,
            total_count=0,
            returned_count=0,
            items=[],
            has_more=False,
            next_cursor=None,
            scope_label="s",
        )

    tool = QueryDocumentsTool(runner=fake_runner)
    tool.run("t", QueryDocumentsArgs(entity="Lucian Hangas"))
    assert seen and seen[0].entity == "Lucian Hanga"
