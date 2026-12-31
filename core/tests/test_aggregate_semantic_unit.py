from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any

import pytest
from doktok_core.aggregation.format import format_aggregate_text
from doktok_core.aggregation.query_executor import execute_aggregate
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.aggregation.semantic_executor import apply_reversible_step


def _doc_row(i: int, title: str | None = None) -> dict[str, Any]:
    return {
        "document_id": f"doc-{i:03d}",
        "title": title if title is not None else f"Invoice {i:03d}",
        "original_filename": f"inv-{i:03d}.pdf",
        "document_date": date(2025, 1, (i % 28) + 1) if i % 7 else None,
        "created_at": datetime(2025, 3, (i % 28) + 1, tzinfo=UTC),
        "snippet": f"Invoice text {i} bank transfer reference",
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


def test_apply_reversible_step_rolls_back_on_zero_collapse() -> None:
    snapshots: list[list[str]] = [["a", "b", "c"]]
    labels: list[str] = ["initial"]
    committed = apply_reversible_step(snapshots, labels, "narrow-title", ["a", "b", "c"], [])
    assert committed is False
    assert snapshots == [["a", "b", "c"]] and labels == ["initial"]

    committed2 = apply_reversible_step(
        snapshots, labels, "narrow-title", ["a", "b", "c"], ["a", "b"]
    )
    assert committed2 is True
    assert snapshots[-1] == ["a", "b"] and labels[-1] == "narrow-title"


def test_tier_b_dedup_hallucinated_drop_and_time_ordering() -> None:
    rows = [_doc_row(i) for i in range(1, 6)]
    runner = _runner_for(rows)

    def judge(prompt: str) -> str:
        ids = _ids_in_prompt(prompt)
        # Duplicate valid id, a hallucinated id, and two others; order scrambled.
        chosen = [ids[2], ids[2], "hallucinated-id", ids[0]]
        return json.dumps({"keep_ids": chosen})

    plan = AggregatePlan(
        is_aggregate=True,
        operation="list",
        doc_type="invoice",
        order="desc",
        limit=50,
        semantic_criteria="paid by bank transfer",
    )
    res = execute_aggregate(plan, runner, judge=judge, tenant_id="t")
    assert res.is_tier_b is True and res.all_candidates_checked is True
    assert res.total_count == 2  # doc-003 and doc-001 only, deduped; hallucinated dropped
    assert {it.document_id for it in res.items} == {"doc-003", "doc-001"}
    assert res.candidates_checked == 5 and res.candidates_unverified == 0
    dates = [it.document_date for it in res.items if it.document_date is not None]
    assert dates == sorted(dates, reverse=True)


@pytest.mark.parametrize("failure_mode", ["malformed", "exception"])
def test_failed_or_malformed_batch_is_unverified_not_rejected(failure_mode: str) -> None:
    rows = [_doc_row(i) for i in range(40)]
    runner = _runner_for(rows)
    calls: list[int] = []

    def judge(prompt: str) -> str:
        calls.append(len(calls))
        ids = _ids_in_prompt(prompt)
        if len(calls) == 1:
            if failure_mode == "exception":
                raise RuntimeError("provider boom")
            return "Sorry, I cannot judge these documents."  # malformed / non-JSON
        return json.dumps({"keep_ids": ids[:3]})

    plan = AggregatePlan(
        is_aggregate=True,
        operation="count",
        semantic_criteria="paid by bank transfer",
    )
    res = execute_aggregate(
        plan, runner, judge=judge, judge_batch_size=20, judge_max_calls=2, tenant_id="t"
    )
    # First 20 failed verification -> unverified; second 20 checked and found 3 matches.
    assert res.candidates_total == 40
    assert res.candidates_checked == 20
    assert res.candidates_unverified == 20
    assert res.total_count == 3
    assert res.unverified_failed_batches == 1
    assert res.all_candidates_checked is False
    text = format_aggregate_text(plan, res, "en")
    assert (
        "Verified 3 matching documents out of 20 checked candidates "
        "(20 of 40 candidate documents not checked due to budget)"
    ) in text


def test_judge_budget_cap_partial_scope_exact_math() -> None:
    rows = [_doc_row(i) for i in range(35)]
    runner = _runner_for(rows)

    def judge(prompt: str) -> str:
        ids = _ids_in_prompt(prompt)
        return json.dumps({"keep_ids": ids[:2]})

    plan = AggregatePlan(is_aggregate=True, operation="count", semantic_criteria="semantic x")
    partial = execute_aggregate(
        plan, runner, judge=judge, judge_batch_size=20, judge_max_calls=1, tenant_id="t"
    )
    assert partial.total_count == 2
    assert partial.candidates_checked == 20
    assert partial.candidates_unverified == 15
    assert partial.candidates_total == 35
    assert (
        "Verified 2 matching documents out of 20 checked candidates "
        "(15 of 35 candidate documents not checked due to budget)"
    ) in format_aggregate_text(plan, partial, "en")

    full = execute_aggregate(
        plan, runner, judge=judge, judge_batch_size=20, judge_max_calls=2, tenant_id="t"
    )
    # Two batches of 20 and 15 -> 4 distinct kept (2 per batch).
    assert full.all_candidates_checked is True and full.total_count == 4
    assert (
        "Found 4 matching documents across all 35 candidate documents (all verified)"
        in format_aggregate_text(plan, full, "en")
    )


def test_zero_collapse_title_narrowing_rolls_back_in_executor() -> None:
    rows = [_doc_row(i, title=f"Dokument {i}") for i in range(1, 4)]
    runner = _runner_for(rows)

    def judge(prompt: str) -> str:
        return json.dumps({"keep_ids": _ids_in_prompt(prompt)})

    plan = AggregatePlan(
        is_aggregate=True,
        operation="count",
        type_terms=["Führerschein"],
        semantic_criteria="contains a handwritten signature",
    )
    res = execute_aggregate(plan, runner, judge=judge, tenant_id="t")
    assert res.rolled_back_steps
    assert res.total_count == 3  # rollback preserved candidates; naive 0-title filter would give 0
    assert any(step.get("rolled_back") for step in res.filter_steps)


def test_tier_b_cursor_pagination_enumerates_all_verified_without_duplicates() -> None:
    rows = [_doc_row(i) for i in range(12)]
    runner = _runner_for(rows)

    def judge(prompt: str) -> str:
        return json.dumps({"keep_ids": _ids_in_prompt(prompt)})

    base = AggregatePlan(
        is_aggregate=True,
        operation="list",
        order="desc",
        limit=5,
        semantic_criteria="semantic match all",
    )
    cursor: str | None = None
    seen: list[str] = []
    for _ in range(10):
        page_plan = base.model_copy(update={"cursor": cursor})
        res = execute_aggregate(page_plan, runner, judge=judge, tenant_id="t")
        seen.extend(it.document_id for it in res.items)
        assert res.total_count == 12
        if not res.has_more:
            break
        assert res.next_cursor is not None
        cursor = res.next_cursor
    assert len(seen) == 12 and len(set(seen)) == 12
    assert set(seen) == {r["document_id"] for r in rows}


def test_tier_b_group_count_representative_items_and_group_refs_partial_budget() -> None:
    from doktok_core.aggregation.format import format_aggregate_answer
    from doktok_core.aggregation.query_executor import JudgeCallBudget

    rows = []
    for i in range(1, 46):
        r = _doc_row(i)
        r["person_names"] = ["Anna"] if i % 2 else ["Ben"]
        rows.append(r)
    runner = _runner_for(rows)
    plan = AggregatePlan(
        is_aggregate=True,
        operation="group_count",
        group_by="person",
        doc_type="invoice",
        semantic_criteria="paid by bank transfer",
    )
    budget = JudgeCallBudget(1)
    res = execute_aggregate(
        plan,
        runner,
        judge=lambda p: json.dumps({"keep_ids": _ids_in_prompt(p)}),
        judge_budget=budget,
        judge_batch_size=20,
        tenant_id="t",
    )
    assert res.is_tier_b is True and res.candidates_unverified > 0
    assert dict(res.group_counts)  # non-empty verified groups
    assert len(res.items) == len(dict(res.group_counts))
    assert res.group_refs == list(range(1, len(res.items) + 1))
    for ref, item in zip(res.group_refs, res.items, strict=True):
        assert ref is not None and item.document_id

    ans = format_aggregate_answer(plan, res, "en")
    assert ans.grounded and len(ans.citations) == len(res.items)
    for i, (name, n) in enumerate(res.group_counts):
        ref = res.group_refs[i]
        assert ref is not None
        assert f"- {name}: {n} [{ref}]" in ans.answer
        assert ans.citations[ref - 1].document_id  # real member citation exists
