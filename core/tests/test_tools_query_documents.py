from __future__ import annotations

from datetime import UTC, date, datetime
from typing import cast

from doktok_contracts.ports import (
    CategoryRepository,
    DocumentRepository,
    EntityRepository,
    GraphRetriever,
    RecordRepository,
    Retriever,
    StatsRepository,
)
from doktok_core.aggregation.query_executor import AggregateDocItem, AggregateResult
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.tools.base import ToolGateway, ToolRegistry
from doktok_core.tools.library import (
    QueryDocumentsArgs,
    QueryDocumentsTool,
    build_default_registry,
)


def _fake_result(plan: AggregatePlan) -> AggregateResult:
    items = [
        AggregateDocItem(
            document_id=f"doc-{i}",
            title=f"Invoice {i}",
            original_filename=f"inv{i}.pdf",
            document_date=date(2025, 1, i),
            created_at=datetime(2025, 2, 1, tzinfo=UTC),
            snippet=f"Snippet {i}",
            page_start=1,
            chunk_id=f"ch-{i}",
        )
        for i in range(1, 4)
    ]
    return AggregateResult(
        plan=plan,
        operation=plan.operation,
        total_count=10,
        returned_count=len(items),
        items=items,
        has_more=True,
        next_cursor="NEXTCURSOR123",
        scope_label="title/filename kind match",
        is_tier_b=bool(plan.semantic_criteria),
        candidates_total=20 if plan.semantic_criteria else 10,
        candidates_checked=20 if plan.semantic_criteria else 10,
        candidates_unverified=0 if plan.semantic_criteria else 0,
        all_candidates_checked=True,
    )


def test_query_documents_tool_through_gateway_returns_data_and_citations() -> None:
    seen: list[tuple[str, AggregatePlan]] = []

    def runner(tid: str, plan: AggregatePlan) -> AggregateResult:
        seen.append((tid, plan))
        return _fake_result(plan)

    gateway = ToolGateway(ToolRegistry([QueryDocumentsTool(runner=runner)]))
    res = gateway.invoke(
        "tenant-xyz",
        "query_documents",
        {
            "operation": "list",
            "doc_type": "invoice",
            "type_terms": ["Rechnung", "invoice"],
            "limit": 3,
            "cursor": None,
        },
    )
    assert res.ok is True
    assert seen and seen[0][0] == "tenant-xyz" and seen[0][1].operation == "list"
    assert res.data["total_count"] == 10 and res.data["returned_count"] == 3
    assert res.data["next_cursor"] == "NEXTCURSOR123" and res.data["has_more"] is True
    assert isinstance(res.data["items"], list) and len(res.data["items"]) == 3
    assert "NEXTCURSOR123" in res.summary and "cursor" in res.summary.lower()
    assert len(res.citations) == 3
    assert all(c.source_kind == "document" for c in res.citations)

    # Pydantic validation through gateway: limit > 200 rejected.
    bad = gateway.invoke("tenant-xyz", "query_documents", {"operation": "list", "limit": 500})
    assert bad.ok is False
    assert len(seen) == 1  # invalid call never reached executor

    # Semantic criteria drive Tier B flag in data.
    sem = gateway.invoke(
        "tenant-xyz",
        "query_documents",
        {"operation": "count", "semantic_criteria": "already paid by bank transfer"},
    )
    assert sem.ok and sem.data["is_tier_b"] is True


def test_query_documents_args_defaults_and_registry_wiring() -> None:
    a = QueryDocumentsArgs()
    assert a.operation == "count" and a.limit == 50 and a.time_field == "document_date"

    def runner(tid: str, plan: AggregatePlan) -> AggregateResult:
        return _fake_result(plan)

    reg = build_default_registry(
        documents=cast(DocumentRepository, object()),
        entities=cast(EntityRepository, object()),
        retriever=cast(Retriever, object()),
        records=cast(RecordRepository, object()),
        graph_retriever=cast(GraphRetriever, object()),
        stats=cast(StatsRepository, object()),
        categories=cast(CategoryRepository, object()),
        aggregate_query_runner=runner,
    )
    # Extremum without explicit limit defaults to 1 (list default stays 50).
    captured: list[AggregatePlan] = []

    def cap_runner(tid: str, plan: AggregatePlan) -> AggregateResult:
        captured.append(plan)
        return _fake_result(plan)

    ext_gw = ToolGateway(ToolRegistry([QueryDocumentsTool(runner=cap_runner)]))
    assert ext_gw.invoke("t", "query_documents", {"operation": "extremum"}).ok
    assert captured[0].limit == 1
    assert ext_gw.invoke("t", "query_documents", {"operation": "extremum", "limit": 5}).ok
    assert captured[1].limit == 5

    assert "query_documents" in reg.names()
    t = reg.get("query_documents")
    assert isinstance(t, QueryDocumentsTool)
