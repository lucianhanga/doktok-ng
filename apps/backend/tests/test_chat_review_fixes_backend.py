from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest
from doktok_api import dependencies as deps
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    ChatModelProvider,
    ChatThreadRepository,
    MemoryRepository,
)
from doktok_contracts.schemas import ChatEvent
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository, InMemoryMemoryRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from doktok_core.tools.base import ToolRegistry
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request


def _req(app: FastAPI) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/chat",
            "app": app,
            "headers": [(b"authorization", b"Bearer tok-a")],
        }
    )


def test_tool_registry_memory_search_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    reg = build_registry()
    app_settings = InMemoryAppSettingsRepository()
    reg.register(AppSettingsRepository, app_settings)  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    app = create_app(
        settings=Settings(env="test", tenant_tokens={"tok-a": "t"}, _env_file=None),  # type: ignore[call-arg]
        registry=reg,
    )
    monkeypatch.setattr(deps, "get_document_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_entity_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_retriever", lambda r: object())
    monkeypatch.setattr(deps, "get_record_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_stats_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_category_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_knowledge_graph_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_memory_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_embedding_provider", lambda r: object())

    assert "memory_search" not in deps.get_tool_registry(_req(app)).names()
    assert "memory_search" in deps.get_tool_registry(_req(app), enable_memory=True).names()


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(chat_mod, "schedule_turn_learning", lambda *a, **k: None)
    monkeypatch.setattr(chat_mod, "get_retriever", lambda r: object())
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda r: object())
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda r: object())
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)
    reg = build_registry()
    reg.register(ChatModelProvider, type("C", (), {"complete": lambda s, p: "ok"})())
    reg.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    reg.register(MemoryRepository, InMemoryMemoryRepository())  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "t"}, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=reg))


def test_router_agentic_memory_tool_gated_by_remember(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    flags: list[bool] = []

    def fake_reg(r: Any, *, enable_memory: bool = False, enable_web: bool = False) -> ToolRegistry:
        flags.append(enable_memory)
        return ToolRegistry()

    def fake_agentic(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="answer")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "get_tool_registry", fake_reg)
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", fake_agentic)
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))
    h = {"Authorization": "Bearer tok-a"}
    r1 = client.post(
        "/api/v1/chat", json={"question": "q agentic 1", "agent_mode": "agentic"}, headers=h
    )
    r2 = client.post(
        "/api/v1/chat",
        json={"question": "q agentic 2", "agent_mode": "agentic", "remember": True},
        headers=h,
    )
    assert r1.status_code == 200 and r2.status_code == 200
    assert flags == [False, True]


def test_deep_uses_configured_top_k(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    cast(FastAPI, client.app).state.settings.chat_deep_top_k = 14
    seen_limits: list[int] = []

    def fake_deep(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        seen_limits.append(k["limit"])
        yield ChatEvent(type="token", delta="ok")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_deep)
    resp = client.post(
        "/api/v1/chat",
        json={"question": "a deep content question?", "agent_mode": "deep"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 200 and seen_limits == [14]


def test_stream_pipeline_crash_emits_error_and_done(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="partial")
        raise RuntimeError("model connection reset")

    monkeypatch.setattr(chat_mod, "run_deep_stream", boom)
    resp = client.post(
        "/api/v1/chat/stream",
        json={"question": "deep question that crashes mid-stream", "agent_mode": "deep"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 200
    assert "event: error" in resp.text and "event: done" in resp.text
