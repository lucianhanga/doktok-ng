from __future__ import annotations

import os

import pytest
from doktok_api import dependencies as deps
from doktok_api.main import create_app
from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    ChatModelProvider,
)
from doktok_contracts.schemas import AiPurposeSettings, TenantAiSettings
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.rag.reranker import LlmReranker, RrfPassthroughReranker
from doktok_core.registry import build_registry
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from doktok_provider_reranker import CohereReranker
from fastapi import FastAPI
from starlette.requests import Request

TOKENS = {"tok-a": "tenant-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") or key == "COHERE_API_KEY":
            monkeypatch.delenv(key, raising=False)


def _app(
    monkeypatch: pytest.MonkeyPatch,
    *,
    no_egress: bool = False,
    cohere_key: str | None = None,
    rerank_provider: str = "qwen-reranker",
) -> tuple[FastAPI, InMemoryAppSettingsRepository]:
    reg = build_registry()
    app_settings = InMemoryAppSettingsRepository()
    reg.register(AppSettingsRepository, app_settings)  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens=TOKENS,
        no_egress=no_egress,
        cohere_api_key=cohere_key,
        _env_file=None,
    )
    app = create_app(settings=settings, registry=reg)
    app_settings.set_tenant_ai_settings(
        "tenant-a",
        TenantAiSettings(
            rerank=AiPurposeSettings(provider=rerank_provider, model="m", num_ctx=8192)
        ),
    )
    return app, app_settings


def _req(app: FastAPI) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/chat",
        "app": app,
        "headers": [(b"authorization", b"Bearer tok-a")],
    }
    return Request(scope)


def test_reranker_cohere_when_key_and_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _app(monkeypatch, no_egress=False, cohere_key="sk-cohere-test")
    r = deps.get_configured_reranker(_req(app))
    assert isinstance(r, CohereReranker)


def test_reranker_rrf_passthrough_when_no_key_or_no_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    app1, _ = _app(monkeypatch, no_egress=True, cohere_key="sk-cohere-test")
    assert isinstance(deps.get_configured_reranker(_req(app1)), RrfPassthroughReranker)
    app2, _ = _app(monkeypatch, no_egress=False, cohere_key=None)
    assert isinstance(deps.get_configured_reranker(_req(app2)), RrfPassthroughReranker)


def test_reranker_llm_only_when_explicitly_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _app(monkeypatch, no_egress=True, cohere_key="sk-cohere-test", rerank_provider="llm")
    assert isinstance(deps.get_configured_reranker(_req(app)), LlmReranker)


def test_get_quick_model_uses_quick_and_respects_registry_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, app_settings = _app(monkeypatch)
    app_settings.set_tenant_ai_settings(
        "tenant-a",
        TenantAiSettings(
            quick=AiPurposeSettings(provider="ollama", model="quick-fast-model", num_ctx=8192),
            keg=AiPurposeSettings(provider="ollama", model="keg-rel-model", num_ctx=8192),
        ),
    )
    model = deps.get_quick_model(_req(app))
    assert getattr(model, "_model", None) == "quick-fast-model"

    sentinel = object()
    app.state.registry.register(ChatModelProvider, sentinel)
    assert deps.get_quick_model(_req(app)) is sentinel


def test_get_tool_registry_registers_agentic_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _app(monkeypatch, no_egress=True)
    req = _req(app)
    monkeypatch.setattr(deps, "get_document_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_entity_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_retriever", lambda r: object())
    monkeypatch.setattr(deps, "get_record_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_stats_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_category_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_knowledge_graph_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_memory_repository", lambda r: object())
    monkeypatch.setattr(deps, "get_embedding_provider", lambda r: object())
    reg = deps.get_tool_registry(req)
    names = reg.names()
    assert "read_document_pages" in names and "retrieve_passages" in names
    assert "memory_search" not in names
    assert "memory_search" in deps.get_tool_registry(req, enable_memory=True).names()
    assert isinstance(deps.get_configured_graph_retriever(req), object)
    assert app.state.settings.cohere_rerank_model
