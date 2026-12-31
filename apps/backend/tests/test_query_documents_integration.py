from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from doktok_api import dependencies as deps
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import AuditLogRepository, ChatThreadRepository
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.tools import ToolGateway
from fastapi import Request
from fastapi.testclient import TestClient


def _rows_for_tenant(tid: str) -> list[dict[str, Any]]:
    if tid != "tenant-A":
        return []
    return [
        {
            "document_id": did,
            "title": f"Invoice {did}",
            "original_filename": f"{did}.pdf",
            "document_date": date(2025, 1, i + 1),
            "created_at": datetime(2025, 2, 1, tzinfo=UTC),
            "snippet": "paid by bank transfer" if did in ("d1", "d3") else "unpaid",
            "page_start": 1,
            "chunk_id": f"ch-{did}",
            "person_names": [],
        }
        for i, did in enumerate(("d1", "d2", "d3", "d4"))
    ]


def _sql_runner(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
    tid = next((p for p in params if isinstance(p, str) and p.startswith("tenant-")), "")
    rows = _rows_for_tenant(tid)
    if "COUNT(DISTINCT d.id)" in sql:
        return [{"n": len(rows)}]
    if "SELECT d.id AS document_id" in sql:
        return rows
    return []


class _JudgeModel:
    def complete(self, prompt: str, think: bool | None = None) -> str:
        ids = re.findall(r'"document_id":\s*"([^"]+)"', prompt)
        keep = [i for i in ids if i in ("d3", "d1")]
        return json.dumps({"keep_ids": list(reversed(keep))})


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def test_query_documents_registered_in_backend_di_and_tenant_scoped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(  # type: ignore[call-arg]
        env="test", tenant_tokens={"tok": "t-a"}, _env_file=None
    )
    app_state = SimpleNamespace(settings=settings)
    req = cast(Request, SimpleNamespace(app=SimpleNamespace(state=app_state), headers={}))
    monkeypatch.setattr(
        deps,
        "require_tenant",
        lambda r, h: SimpleNamespace(user_id="u1", tenant_id="t-a"),
    )
    monkeypatch.setattr(deps, "get_document_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_entity_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_retriever", lambda r: object())
    monkeypatch.setattr(deps, "get_record_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_configured_graph_retriever", lambda r: object())
    monkeypatch.setattr(deps, "get_stats_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_category_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_configured_reranker", lambda r: None)
    monkeypatch.setattr(deps, "get_quick_model", lambda r: _JudgeModel())
    monkeypatch.setattr(deps, "get_aggregate_query_runner", lambda r: _sql_runner)

    registry = deps.get_tool_registry(req)
    assert "query_documents" in registry.names()
    assert "count_documents" in registry.names()
    gateway = ToolGateway(registry)

    res_a = gateway.invoke(
        "tenant-A",
        "query_documents",
        {"operation": "count", "doc_type": "invoice", "type_terms": ["Invoice"]},
    )
    assert res_a.ok and res_a.data["total_count"] == 4

    res_b = gateway.invoke(
        "tenant-B",
        "query_documents",
        {"operation": "count", "doc_type": "invoice", "type_terms": ["Invoice"]},
    )
    assert res_b.ok and res_b.data["total_count"] == 0  # tenant scoping enforced

    sem = gateway.invoke(
        "tenant-A",
        "query_documents",
        {
            "operation": "list",
            "type_terms": ["Invoice"],
            "semantic_criteria": "already paid by bank transfer",
            "limit": 10,
        },
    )
    assert sem.ok and sem.data["is_tier_b"] is True
    assert sem.data["total_count"] == 2 and sem.data["candidates_checked"] == 4
    assert len(sem.citations) == 2


def test_router_tier_b_semantic_shortcut_nonstream_verified_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Model:
        def complete(self, prompt: str) -> str:
            if "Candidates array:" in prompt:
                ids = re.findall(r'"document_id":\s*"([^"]+)"', prompt)
                keep = [i for i in ids if i in ("d1", "d3")]
                return json.dumps({"keep_ids": list(reversed(keep))})
            return json.dumps(
                {
                    "is_aggregate": True,
                    "operation": "list",
                    "doc_type": "invoice",
                    "type_terms": ["Invoice"],
                    "limit": 10,
                    "semantic_criteria": "already paid by bank transfer",
                }
            )

    model = _Model()
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: model)
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: _sql_runner)
    monkeypatch.setattr(chat_mod, "_try_aggregation", lambda q, r, t, **k: None)
    monkeypatch.setattr(
        chat_mod, "_level_events", lambda *a, **k: pytest.fail("level pipeline ran")
    )

    reg = build_registry()
    reg.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test", tenant_tokens={"tok-a": "tenant-A"}, _env_file=None
    )
    client = TestClient(create_app(settings=settings, registry=reg))

    resp = client.post(
        "/api/v1/chat",
        json={
            "question": "List all invoices already paid by bank transfer",
            "agent_mode": "auto",
        },
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["grounded"] is True
    assert (
        "Found 2 matching documents across all 4 candidate documents (all verified)"
        in data["answer"]
    )
    assert [c["document_id"] for c in data["citations"]] == ["d3", "d1"]
    assert [c["index"] for c in data["citations"]] == [1, 2]
    assert "[1]" in data["answer"] and "[2]" in data["answer"]
