from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import (
    AuditLogRepository,
    ChatModelProvider,
    ChatThreadRepository,
    MemoryRepository,
)
from doktok_contracts.schemas import (
    ChatEvent,
    Citation,
    RagAnswer,
    TraceStep,
    TurnMetrics,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import (
    InMemoryChatThreadRepository,
    InMemoryMemoryRepository,
)
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer tok-a"}


class _FakeRetriever:
    def search(self, tenant_id: str, query: str, limit: int = 10) -> list[Any]:
        return []


class _FakeChat:
    def complete(self, prompt: str) -> str:
        if "titles for chat conversations" in prompt:
            return "Thread title"
        return "ok"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(chat_mod, "get_retriever", lambda r: _FakeRetriever())
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda r: object())
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda r: object())
    reg = build_registry()
    reg.register(ChatModelProvider, _FakeChat())  # type: ignore[type-abstract]
    threads = InMemoryChatThreadRepository()
    reg.register(ChatThreadRepository, threads)  # type: ignore[type-abstract]
    reg.register(MemoryRepository, InMemoryMemoryRepository())  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=reg))


def _fake_stream(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
    s = TraceStep(kind="retrieve", label="Searching", id="s1", status="running")
    yield ChatEvent(type="step_start", trace_step=s, delta=s.label)
    yield ChatEvent(type="step_progress", step_id="s1", delta="partial draft")
    d = TraceStep(kind="retrieve", label="Searching", id="s1", status="done", duration_ms=12)
    yield ChatEvent(type="step", trace_step=d, delta=d.label)
    yield ChatEvent(type="reasoning", delta="thought")
    yield ChatEvent(type="token", delta="Hello ")
    yield ChatEvent(type="token", delta="world [1]")
    yield ChatEvent(
        type="sources",
        citations=[Citation(index=1, document_id="d1", chunk_id="c1", snippet="hi")],
    )
    yield ChatEvent(type="metrics", metrics=TurnMetrics(prompt_tokens=10, answer_tokens=5))
    yield ChatEvent(type="done", grounded=False)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("quick", "quick"),
        ("deep", "deep"),
        ("classic", "deep"),
        ("agentic", "agentic"),
        ("agent", "agentic"),
        ("multi", "agentic"),
        ("unknown", "deep"),
        ("", "deep"),
    ],
)
def test_normalize_chat_mode(raw: str, expected: str) -> None:
    assert chat_mod.normalize_chat_mode(raw) == expected


@pytest.mark.parametrize(
    "agent_mode,expected_level",
    [
        ("quick", "quick"),
        ("deep", "deep"),
        ("classic", "deep"),
        ("agentic", "agentic"),
        ("agent", "agentic"),
        ("multi", "agentic"),
    ],
)
def test_stream_dispatches_to_level_pipeline(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    agent_mode: str,
    expected_level: str,
) -> None:
    called: list[str] = []

    def fake_quick(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        called.append("quick")
        yield from _fake_stream()

    def fake_deep(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        called.append("deep")
        yield from _fake_stream()

    def fake_agentic(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        called.append("agentic")
        yield from _fake_stream()

    monkeypatch.setattr(chat_mod, "run_quick_stream", fake_quick)
    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_deep)
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", fake_agentic)
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))
    monkeypatch.setattr(
        chat_mod,
        "get_tool_registry",
        lambda r, **kw: __import__(
            "doktok_core.tools.base", fromlist=["ToolRegistry"]
        ).ToolRegistry(),
    )
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)

    resp = client.post(
        "/api/v1/chat/stream",
        json={"question": "tell me something interesting", "agent_mode": agent_mode},
        headers=AUTH,
    )
    assert resp.status_code == 200
    assert called == [expected_level]
    assert "event: step_start" in resp.text and "event: step_progress" in resp.text
    # done.grounded=False from pipeline must pass straight through to SSE.
    done_events = [line for line in resp.text.splitlines() if line.startswith("data:")]
    parsed = [json.loads(line[5:].strip()) for line in done_events]
    done_payloads = [p for p in parsed if p.get("type") == "done"]
    assert done_payloads and done_payloads[-1]["grounded"] is False


def test_agentic_falls_back_to_deep_without_tool_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: None)

    def fake_deep(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        called.append("deep")
        yield from _fake_stream()

    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_deep)
    monkeypatch.setattr(
        chat_mod, "run_agentic_pai_stream", lambda *a, **k: pytest.fail("agentic ran")
    )
    resp = client.post(
        "/api/v1/chat",
        json={"question": "a content question without tools", "agent_mode": "agentic"},
        headers=AUTH,
    )
    assert resp.status_code == 200 and called == ["deep"]
    assert resp.json()["answer"] == "Hello world [1]"
    assert resp.json()["grounded"] is False


def test_quick_folds_overflow_into_rolling_summary(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quick threads now fold older turns into the rolling summary (#997).

    Previously Quick only read the existing summary and took history[-8:], silently dropping
    turns 1..N-8 once a Quick thread grew past ~4 exchanges.
    """
    from doktok_core.chat.summary import prepare_context as orig_prepare

    last_result: list[Any] = []
    calls = {"prepare": 0}

    def spy_prepare(*a: Any, **k: Any) -> Any:
        calls["prepare"] += 1
        res = orig_prepare(*a, **k)
        last_result[:] = res
        return res

    monkeypatch.setattr("doktok_api.routers.chat.prepare_context", spy_prepare)
    monkeypatch.setattr(chat_mod, "run_quick_stream", lambda *a, **k: _fake_stream())
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)
    h = AUTH
    tid = client.post("/api/v1/chat/threads", headers=h).json()["id"]
    for i in range(6):
        r = client.post(
            "/api/v1/chat",
            json={
                "question": f"fact number {i} about topic alpha",
                "thread_id": tid,
                "agent_mode": "quick",
            },
            headers=h,
        )
        assert r.status_code == 200
    # 6 user+assistant rounds = 12 messages (> 8 keep_recent): overflow must be folded into summary.
    assert calls["prepare"] >= 4
    assert last_result[0].role == "system"
    assert "Summary of earlier conversation:" in last_result[0].content
    assert len(last_result) == 9  # 1 summary turn + keep_recent 8 messages


def _grounded_cited_stream(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
    for ev in _fake_stream():
        if ev.type == "done":
            yield ChatEvent(type="done", grounded=True, answer_origin="document_rag")
        else:
            yield ev


def test_memory_recall_and_background_consolidation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    recalls: list[dict[str, Any]] = []
    scheduled: list[tuple[str, str, str | None, dict[str, Any]]] = []

    class _FakeMemSvc:
        def recall(self, tid: str, uid: Any, q: str, *, limit: int, min_score: float) -> list[Any]:
            from doktok_contracts.schemas import MemoryRecall

            recalls.append({"limit": limit, "min_score": min_score})
            return [MemoryRecall(id="r1", text="User likes tea", score=0.9)]

    def fake_sched(
        service: Any,
        tracker: Any,
        tid: str,
        uid: Any,
        q: str,
        ans: str,
        thread_id: str | None,
        **kwargs: Any,
    ) -> str:
        scheduled.append((tid, q, thread_id, kwargs))
        if kwargs.get("status_writer") is not None:
            kwargs["status_writer"]("pending")
        return "pending"

    monkeypatch.setattr(chat_mod, "get_long_term_memory_service", lambda r: _FakeMemSvc())
    monkeypatch.setattr(chat_mod, "schedule_turn_learning", fake_sched)

    def fake_quick(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        recall = k.get("recall_memories")
        if recall is not None:
            assert recall("tea preference?") == ["User likes tea"]
        yield from _grounded_cited_stream()

    monkeypatch.setattr(chat_mod, "run_quick_stream", fake_quick)
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)

    # Memory write toggle off / Incognito: no auto-learning scheduled.
    r0 = client.post(
        "/api/v1/chat",
        json={"question": "question without memory here?", "agent_mode": "quick"},
        headers=AUTH,
    )
    assert r0.status_code == 200
    assert recalls == [] and scheduled == []

    tid = client.post("/api/v1/chat/threads", headers=AUTH).json()["id"]
    r_inc = client.post(
        "/api/v1/chat",
        json={
            "question": "incognito tea preference question?",
            "agent_mode": "quick",
            "remember": True,
            "incognito": True,
        },
        headers=AUTH,
    )
    assert r_inc.status_code == 200 and scheduled == []

    r1 = client.post(
        "/api/v1/chat",
        json={
            "question": "remember my tea preference?",
            "agent_mode": "quick",
            "remember": True,
            "thread_id": tid,
        },
        headers=AUTH,
    )
    assert r1.status_code == 200
    assert recalls and "min_score" in recalls[0] and "limit" in recalls[0]
    assert len(scheduled) == 1
    assert scheduled[0][:3] == ("tenant-a", "remember my tea preference?", tid)
    assert scheduled[0][3]["source_message_id"]
    assert r1.json()["message_id"] == scheduled[0][3]["source_message_id"]
    assert r1.json()["learning_status"] == "pending"
    assert r1.json()["answer_origin"] == "document_rag"

    # Stateless (no thread_id) turns never auto-learn even when cited and grounded.
    r_stateless = client.post(
        "/api/v1/chat",
        json={
            "question": "another tea preference question?",
            "agent_mode": "quick",
            "remember": True,
        },
        headers=AUTH,
    )
    assert r_stateless.status_code == 200
    assert r_stateless.json()["message_id"] is None
    assert len(scheduled) == 1


def test_persists_completed_steps_once_and_memory_after_stream(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduled: list[str] = []
    monkeypatch.setattr(chat_mod, "run_deep_stream", lambda *a, **k: _grounded_cited_stream())
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)
    monkeypatch.setattr(
        chat_mod,
        "schedule_turn_learning",
        lambda *a, **k: scheduled.append(a[5]),
    )
    tid = client.post("/api/v1/chat/threads", headers=AUTH).json()["id"]
    resp = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "a deep question?",
            "agent_mode": "deep",
            "thread_id": tid,
            "remember": True,
        },
        headers=AUTH,
    )
    assert resp.status_code == 200
    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=AUTH).json()
    assistant = [m for m in msgs if m["role"] == "assistant"][-1]
    assert assistant["content"] == "Hello world [1]"
    assert len(assistant["steps"]) == 1 and assistant["steps"][0]["id"] == "s1"
    assert assistant["reasoning"] == "thought" and assistant["metrics"]["prompt_tokens"] == 10
    assert scheduled == ["Hello world [1]"]
    assert assistant["learning_status"] == "pending"


def test_structured_shortcut_skips_level_pipeline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    structured = RagAnswer(answer="Exact count 7", citations=[], grounded=True)
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: structured)
    monkeypatch.setattr(
        chat_mod, "run_quick_stream", lambda *a, **k: pytest.fail("quick pipeline ran")
    )
    resp = client.post(
        "/api/v1/chat",
        json={"question": "how many documents do I have?", "agent_mode": "quick"},
        headers=AUTH,
    )
    assert resp.status_code == 200 and resp.json()["answer"] == "Exact count 7"


def test_agentic_enables_web_tool_and_remember_memory_flag(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_kw: list[dict[str, Any]] = []
    reg = type(
        "Reg",
        (),
        {
            "names": lambda self: [],
            "get": lambda self, n: None,
            "specs": lambda self: [],
        },
    )()

    def fake_get_reg(r: Any, *, enable_memory: bool = False, enable_web: bool = False) -> Any:
        seen_kw.append({"memory": enable_memory, "web": enable_web})
        return reg

    captured: list[Any] = []

    def fake_pai(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        captured.append(k)
        yield ChatEvent(type="token", delta="ok")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "get_tool_registry", fake_get_reg)
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", fake_pai)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: object())

    r = client.post(
        "/api/v1/chat",
        # Explicit web_search opt-in (#1136): default is now off.
        json={
            "question": "agentic with web search?",
            "agent_mode": "agentic",
            "web_search": True,
        },
        headers=AUTH,
    )
    assert r.status_code == 200 and r.json()["answer"] == "ok"
    assert seen_kw == [{"memory": False, "web": True}]
    assert captured and captured[0]["tools"] == []
