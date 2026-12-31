"""Router passes query_language hint to level pipelines so answers match spoken language (#1003)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import AuditLogRepository, ChatModelProvider, ChatThreadRepository
from doktok_contracts.schemas import ChatEvent
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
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


def test_quick_and_deep_receive_answer_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)
    seen: list[tuple[str, Any]] = []

    def fake_quick(*a: Any, **kw: Any) -> Iterator[ChatEvent]:
        seen.append(("quick", kw.get("answer_language")))
        yield ChatEvent(type="token", delta="Antwort [1]")
        yield ChatEvent(type="done", grounded=True)

    def fake_deep(*a: Any, **kw: Any) -> Iterator[ChatEvent]:
        seen.append(("deep", kw.get("answer_language")))
        yield ChatEvent(type="token", delta="Răspuns [1]")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_quick_stream", fake_quick)
    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_deep)

    registry = build_registry()

    class _M:
        def complete(self, prompt: str) -> str:
            return "t"

    registry.register(ChatModelProvider, _M())  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    r1 = client.post(
        "/api/v1/chat",
        json={"question": "Wann?", "agent_mode": "quick", "query_language": "de-DE"},
        headers=AUTH,
    )
    assert r1.status_code == 200 and seen[-1] == ("quick", "de")

    r2 = client.post(
        "/api/v1/chat/stream",
        json={"question": "Când?", "agent_mode": "deep", "query_language": "ro"},
        headers=AUTH,
    )
    assert r2.status_code == 200 and seen[-1] == ("deep", "ro")

    # Typed request without hint keeps legacy None (prompt unchanged)
    r3 = client.post(
        "/api/v1/chat",
        json={"question": "When?", "agent_mode": "quick"},
        headers=AUTH,
    )
    assert r3.status_code == 200
    assert seen[-1][0] == "quick"
    assert seen[-1][1] is None
