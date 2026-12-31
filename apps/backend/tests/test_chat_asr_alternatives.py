"""Router & ChatRequest plumbing for asr_alternatives and corpus_hints_provider (#1269)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from doktok_api import dependencies as deps_mod
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import AuditLogRepository, ChatModelProvider, ChatThreadRepository
from doktok_contracts.schemas import ChatEvent, ChatRequest
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.corpus_asr import CorpusHints
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_storage_postgres import corpus_lexicon as lex_mod
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer tok-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def test_chat_request_sanitizes_asr_alternatives() -> None:
    req = ChatRequest(
        question="Wo ist Hanga?",
        asr_alternatives=[
            "  Hanga\naus\rMünchen  ",
            "Hanga aus München",
            "x" * 350,
            "",
            "   ",
            "alt4",
            "alt5",
            "alt6",
            "alt7",
        ],
    )
    assert req.asr_alternatives is not None
    assert len(req.asr_alternatives) == 6
    assert req.asr_alternatives[0] == "Hanga aus München"
    assert req.asr_alternatives[1] == "x" * 300
    assert all("\n" not in a and "\r" not in a for a in req.asr_alternatives)

    assert ChatRequest(question="q", asr_alternatives=["", "  "]).asr_alternatives is None
    assert ChatRequest(question="q").asr_alternatives is None


@pytest.mark.parametrize(
    ("mode", "expected_kwarg_target"),
    [("quick", "quick"), ("deep", "deep"), ("auto", "auto")],
)
@pytest.mark.parametrize("path", ["/api/v1/chat", "/api/v1/chat/stream"])
def test_router_passes_clean_alternatives_and_provider(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    expected_kwarg_target: str,
    path: str,
) -> None:
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)
    captured: list[tuple[str, Any, Any]] = []

    def fake_quick(*a: Any, **kw: Any) -> Iterator[ChatEvent]:
        captured.append(("quick", kw.get("corpus_hints_provider"), kw.get("asr_alternatives")))
        yield ChatEvent(type="token", delta="ok [1]")
        yield ChatEvent(type="done", grounded=True)

    def fake_deep(*a: Any, **kw: Any) -> Iterator[ChatEvent]:
        captured.append(("deep", kw.get("corpus_hints_provider"), kw.get("asr_alternatives")))
        yield ChatEvent(type="token", delta="ok [1]")
        yield ChatEvent(type="done", grounded=True)

    def fake_auto(*a: Any, **kw: Any) -> Iterator[ChatEvent]:
        captured.append(("auto", kw.get("corpus_hints_provider"), kw.get("asr_alternatives")))
        yield ChatEvent(type="token", delta="ok [1]")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_quick_stream", fake_quick)
    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_deep)
    monkeypatch.setattr(chat_mod, "run_auto_cascade_stream", fake_auto)
    monkeypatch.setattr(chat_mod, "get_retriever", lambda req: object())
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda req: None)
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda req: None)

    sentinel_db = object()
    monkeypatch.setattr(deps_mod, "_get_database", lambda req: sentinel_db)
    lookup_calls: list[Any] = []

    def fake_lookup(db: Any, tenant_id: str, q: str, *, asr_alternatives: Any = ()) -> CorpusHints:
        lookup_calls.append((db, tenant_id, q, list(asr_alternatives)))
        return CorpusHints("hint-block", {"hangar": "Hanga"})

    monkeypatch.setattr(lex_mod, "lookup_corpus_hints_for_query", fake_lookup)

    registry = build_registry()

    class _M:
        def complete(self, prompt: str) -> str:
            return "t"

    registry.register(ChatModelProvider, _M())  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    r = client.post(
        path,
        json={
            "question": "Wo ist hangar?",
            "agent_mode": mode,
            "asr_alternatives": ["Hanga", "Hanga aus München", "bad\nalt"],
        },
        headers=AUTH,
    )
    assert r.status_code == 200, r.text
    kind, provider, alts = captured[-1]
    assert kind == expected_kwarg_target
    assert alts == ["Hanga", "Hanga aus München", "bad alt"]
    assert callable(provider)

    hints = provider("Wo ist hangar?", alts)
    assert hints is not None and hints.entity_fixes == {"hangar": "Hanga"}
    assert lookup_calls == [(sentinel_db, "tenant-a", "Wo ist hangar?", alts)]


def test_router_typed_request_omits_alternatives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)
    captured: list[Any] = []

    def fake_quick(*a: Any, **kw: Any) -> Iterator[ChatEvent]:
        captured.append(kw.get("asr_alternatives"))
        yield ChatEvent(type="token", delta="ok [1]")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_quick_stream", fake_quick)
    registry = build_registry()

    class _M:
        def complete(self, prompt: str) -> str:
            return "t"

    registry.register(ChatModelProvider, _M())  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    r = client.post(
        "/api/v1/chat",
        json={"question": "When?", "agent_mode": "quick"},
        headers=AUTH,
    )
    assert r.status_code == 200
    assert captured[-1] == []
