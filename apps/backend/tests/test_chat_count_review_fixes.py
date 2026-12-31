from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from doktok_api.routers import chat as chat_mod
from doktok_core.aggregation.counting import CountLens, CountReport
from doktok_core.aggregation.query_executor import AggregateResult
from doktok_core.aggregation.query_plan import AggregatePlan


def _req() -> Any:
    settings = SimpleNamespace()
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


def _result(plan: AggregatePlan, total: int) -> AggregateResult:
    return AggregateResult(
        plan=plan,
        operation=plan.operation,
        total_count=total,
        returned_count=0,
        items=[],
        has_more=False,
        next_cursor=None,
        scope_label="all active documents",
    )


@pytest.fixture(autouse=True)
def _stub_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: lambda s, p: [])
    monkeypatch.setattr(chat_mod, "_try_aggregation", lambda *a, **k: None)


def test_count_shortcut_entity_zero_returns_grounded_exact_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = AggregatePlan(
        is_aggregate=True, operation="count", entity="M-Net", type_terms=["Rechnung"]
    )
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    monkeypatch.setattr(chat_mod, "execute_aggregate", lambda p, *a, **k: _result(p, 0))
    ans = chat_mod._try_document_aggregate("How many M-Net invoices are there?", _req(), "t1")
    assert ans is not None and ans.grounded and "0" in ans.answer and ans.citations == []


def test_count_shortcut_unfiltered_kind_zero_still_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = AggregatePlan(
        is_aggregate=True, operation="count", doc_type="invoice", type_terms=["invoice"]
    )
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    monkeypatch.setattr(chat_mod, "execute_aggregate", lambda p, *a, **k: _result(p, 0))
    ans = chat_mod._try_document_aggregate("How many invoices are there?", _req(), "t1")
    assert ans is not None and ans.grounded and "0" in ans.answer


def test_try_count_zero_entity_report_returns_none_to_rag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_mod, "_try_llm_enumeration", lambda *a, **k: None)
    monkeypatch.setattr(chat_mod, "parse_count_intent", lambda q: SimpleNamespace(entity="M-Net"))
    monkeypatch.setattr(chat_mod, "get_document_repository", lambda r: object())
    monkeypatch.setattr(chat_mod, "get_entity_repository", lambda r: object())
    report = CountReport(
        entity="M-Net",
        doc_type=None,
        lenses=[
            CountLens("with it in the title or name", 0, False, []),
            CountLens("that mention it", 0, False, []),
        ],
    )
    monkeypatch.setattr(chat_mod, "count_documents", lambda *a, **k: report)
    assert chat_mod._try_count("How many M-Net invoices are there?", _req(), "t1") is None


def test_endpoint_entity_zero_aggregate_returns_exact_zero_without_rag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from collections.abc import Iterator

    from doktok_api.main import create_app
    from doktok_contracts.ports import AuditLogRepository, ChatThreadRepository
    from doktok_contracts.schemas import ChatEvent
    from doktok_core.audit.inmemory import InMemoryAuditLogRepository
    from doktok_core.chat.inmemory import InMemoryChatThreadRepository
    from doktok_core.config import Settings
    from doktok_core.registry import build_registry
    from fastapi.testclient import TestClient

    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)

    plan = AggregatePlan(is_aggregate=True, operation="count", entity="Nonexistent Corp ZZZ")
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    monkeypatch.setattr(chat_mod, "execute_aggregate", lambda p, *a, **k: _result(p, 0))

    called: list[str] = []

    def fake_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        called.append("level")
        yield ChatEvent(type="token", delta="RAG semantic answer")
        yield ChatEvent(type="sources", citations=[])
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", fake_level)
    monkeypatch.setattr(chat_mod, "_maybe_title_thread", lambda *a, **k: None)
    reg = build_registry()
    reg.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    app = create_app(settings=settings, registry=reg)
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/chat",
            json={
                "question": "How many Nonexistent Corp ZZZ documents are there?",
                "agent_mode": "quick",
            },
            headers={"Authorization": "Bearer tok-a"},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["grounded"] is True and "0" in resp.json()["answer"]
    assert "Nonexistent Corp ZZZ" in resp.json()["answer"]
    assert called == []
