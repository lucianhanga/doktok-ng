from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import AuditLogRepository, ChatModelProvider, ChatThreadRepository
from doktok_contracts.schemas import ChatEvent, Citation, RagAnswer, TraceStep
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer tok-a"}


class _FakeChat:
    def complete(self, prompt: str) -> str:
        if "titles for chat conversations" in prompt:
            return "New title"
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
def env(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, InMemoryChatThreadRepository, list[dict[str, Any]], list[str]]:
    reg = build_registry()
    threads = InMemoryChatThreadRepository()
    reg.register(ChatModelProvider, _FakeChat())  # type: ignore[type-abstract]
    reg.register(ChatThreadRepository, threads)  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=reg))

    pai_calls: list[dict[str, Any]] = []
    structured_calls: list[str] = []

    def fake_pai(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
        pai_calls.append(kwargs)
        t1 = TraceStep(kind="tool", label="tool search passport", status="done")
        t2 = TraceStep(kind="verification", label="Judge verified", verdict="pass")
        yield ChatEvent(type="meta")
        yield ChatEvent(type="step_start", trace_step=t1)
        yield ChatEvent(type="step", trace_step=t1, delta=t1.label)
        yield ChatEvent(type="step", trace_step=t2, delta=t2.label)
        yield ChatEvent(type="token", delta="Viviana passport 601709740516 [1]")
        yield ChatEvent(
            type="sources",
            citations=[Citation(index=1, document_id="d-right", chunk_id="c1", snippet="s")],
        )
        yield ChatEvent(type="done", grounded=True)

    def fake_structured(q: str, *a: Any, **k: Any) -> RagAnswer:
        structured_calls.append(q)
        return RagAnswer(answer="SQL extremum answer", grounded=True)

    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", fake_pai)
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))
    monkeypatch.setattr(
        chat_mod,
        "get_tool_registry",
        lambda r, **kw: type("Reg", (), {"names": lambda self: [], "get": lambda self, n: None})(),
    )
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: _FakeChat())
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: _FakeChat())
    monkeypatch.setattr(
        chat_mod,
        "get_retriever",
        lambda r: type("R", (), {"search": lambda self, *a, **k: []})(),
    )
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda r: None)
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda r: None)
    monkeypatch.setattr(chat_mod, "_try_structured", fake_structured)
    return client, threads, pai_calls, structured_calls


def _sse_events(text: str) -> list[dict[str, Any]]:
    out = []
    for line in text.splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[6:]))
    return out


@pytest.mark.parametrize(
    ("payload", "expected_question", "expect_heavy_budget"),
    [
        (
            {
                "question": "find me the last romanian passport of viviana cotirlea",
                "agent_mode": "agentic",
            },
            "find me the last romanian passport of viviana cotirlea",
            False,
        ),
        (
            {"question": "find passport", "agent_mode": "auto", "force_agentic": True},
            "find passport",
            True,
        ),
        (
            {"question": "  !  find passport  ", "agent_mode": "auto"},
            "find passport",
            True,
        ),
    ],
)
def test_agentic_and_force_bypass_structured_and_persist_agent_mode(
    env: tuple[Any, Any, Any, Any],
    payload: dict[str, Any],
    expected_question: str,
    expect_heavy_budget: bool,
) -> None:
    client, threads, pai_calls, structured_calls = env
    tid = client.post("/api/v1/chat/threads", json={}, headers=AUTH).json()["id"]
    resp = client.post(
        "/api/v1/chat/stream",
        json={**payload, "thread_id": tid},
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    assert structured_calls == []
    assert len(pai_calls) == 1
    b = pai_calls[0]["budget"]
    if expect_heavy_budget:
        assert b.max_tool_rounds == 6 and b.max_llm_calls == 18 and b.max_wall_seconds == 150.0
    else:
        assert b.max_tool_rounds == 4 and b.max_llm_calls == 12

    events = _sse_events(resp.text)
    done = [e for e in events if e["type"] == "done"]
    assert len(done) == 1 and done[0]["agent_mode"] == "agentic"
    meta = [e for e in events if e["type"] == "meta"]
    assert meta and meta[0]["agent_mode"] == "agentic"
    assert any(
        e["type"] == "step" and e.get("trace_step", {}).get("kind") == "verification"
        for e in events
    )

    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=AUTH).json()
    assert msgs[0]["content"] == expected_question
    assert msgs[1]["agent_mode"] == "agentic"
    assert msgs[1]["previous_answers"] == []
    assert threads.get_messages("tenant-a", tid)[1].agent_mode == "agentic"


@pytest.mark.parametrize("q", ["!", "   !   "])
def test_bang_only_returns_400(env: tuple[Any, Any, Any, Any], q: str) -> None:
    client = env[0]
    r = client.post("/api/v1/chat/stream", json={"question": q}, headers=AUTH)
    assert r.status_code == 400


def test_nonstream_force_agentic_bypasses_structured_and_persists_mode(
    env: tuple[Any, Any, Any, Any],
) -> None:
    client = env[0]
    tid = client.post("/api/v1/chat/threads", json={}, headers=AUTH).json()["id"]
    r = client.post(
        "/api/v1/chat",
        json={"question": "find passport", "force_agentic": True, "thread_id": tid},
        headers=AUTH,
    )
    assert r.status_code == 200 and r.json()["answer"].startswith("Viviana passport")
    assert env[3] == []
    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=AUTH).json()
    assert msgs[1]["agent_mode"] == "agentic"


def test_retry_updates_assistant_in_place_and_preserves_order_and_versions(
    env: tuple[Any, Any, Any, Any],
) -> None:
    client, threads, pai_calls, structured_calls = env
    tid = threads.create_thread("tenant-a", title="Custom").id
    threads.update_title("tenant-a", tid, "Keep my title")
    u1 = threads.append_message("tenant-a", tid, "user", "Find Viviana passport")
    a1 = threads.append_message(
        "tenant-a", tid, "assistant", "Wrong Magdalena answer", agent_mode="auto"
    )
    c1 = threads.append_message("tenant-a", tid, "user", "this is the german one")
    c2 = threads.append_message("tenant-a", tid, "user", "I want Viviana, not Magdalena")
    a2 = threads.append_message(
        "tenant-a", tid, "assistant", "Later answer to keep", agent_mode="deep"
    )

    for _ in range(2):
        r = client.post(
            "/api/v1/chat/stream",
            json={
                "question": "ignored retry prompt",
                "thread_id": tid,
                "agent_mode": "agentic",
                "target_user_message_id": u1.id,
            },
            headers=AUTH,
        )
        assert r.status_code == 200, r.text
        done = [e for e in _sse_events(r.text) if e["type"] == "done"]
        assert done[-1]["agent_mode"] == "agentic"
        assert structured_calls == []
        ctx = pai_calls[-1]["extra_context"]
        assert "this is the german one" not in ctx and "I want Viviana, not Magdalena" not in ctx
        assert pai_calls[-1]["budget"].max_tool_rounds == 6

    msgs = threads.get_messages("tenant-a", tid)
    assert [m.id for m in msgs] == [u1.id, a1.id, c1.id, c2.id, a2.id]
    updated = msgs[1]
    assert updated.content == "Viviana passport 601709740516 [1]"
    assert updated.agent_mode == "agentic"
    assert updated.created_at == a1.created_at
    assert [v.content for v in updated.previous_answers] == [
        "Wrong Magdalena answer",
        "Viviana passport 601709740516 [1]",
    ]
    assert updated.previous_answers[0].agent_mode == "auto"
    assert msgs[4].content == "Later answer to keep"
    assert threads.list_threads("tenant-a")[0].title == "Keep my title"


def test_retry_validation_and_failed_stream_keeps_old_answer(
    env: tuple[Any, Any, Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = env[0]
    tid = client.post("/api/v1/chat/threads", json={}, headers=AUTH).json()["id"]
    u = client.post(
        "/api/v1/chat", json={"question": "original question", "thread_id": tid}, headers=AUTH
    )
    assert u.status_code == 200
    msgs0 = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=AUTH).json()
    user_id = msgs0[0]["id"]
    assistant_before = msgs0[1]

    assert (
        client.post(
            "/api/v1/chat/stream",
            json={"question": "x", "target_user_message_id": user_id},
            headers=AUTH,
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/chat/stream",
            json={
                "question": "x",
                "thread_id": tid,
                "target_user_message_id": user_id,
                "incognito": True,
            },
            headers=AUTH,
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/chat/stream",
            json={"question": "x", "thread_id": tid, "target_user_message_id": "missing"},
            headers=AUTH,
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/chat/stream",
            json={"question": "x", "thread_id": tid, "target_user_message_id": msgs0[1]["id"]},
            headers=AUTH,
        ).status_code
        == 404
    )

    def failing_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="partial broken text")
        raise RuntimeError("model exploded")

    monkeypatch.setattr(chat_mod, "_level_events", failing_level)
    r = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "retry",
            "thread_id": tid,
            "target_user_message_id": user_id,
        },
        headers=AUTH,
    )
    assert r.status_code == 200
    events = _sse_events(r.text)
    assert any(e["type"] == "error" for e in events)
    assert [e for e in events if e["type"] == "done"][-1]["agent_mode"] in (
        "agentic",
        "deep",
        "auto",
    )
    after = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=AUTH).json()
    assert after[1]["content"] == assistant_before["content"]
    assert after[1]["previous_answers"] == []
    assert len(after) == 2


def test_auto_rejection_passes_exclusions_and_feedback_to_cascade_and_skips_sql(
    env: tuple[Any, Any, Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = env[0]
    tid = client.post("/api/v1/chat/threads", json={}, headers=AUTH).json()["id"]
    threads: InMemoryChatThreadRepository = env[1]
    threads.append_message("tenant-a", tid, "user", "Find Viviana passport")
    threads.append_message(
        "tenant-a",
        tid,
        "assistant",
        "Wrong passport",
        citations=[Citation(index=1, document_id="doc-wrong", chunk_id="c9", snippet="x")],
    )
    captured: list[dict[str, Any]] = []

    def fake_cascade(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        captured.append(k)
        yield ChatEvent(type="token", delta="new answer")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_auto_cascade_stream", fake_cascade)
    r = client.post(
        "/api/v1/chat/stream",
        json={"question": "this is the german one", "thread_id": tid, "agent_mode": "auto"},
        headers=AUTH,
    )
    assert r.status_code == 200
    assert env[3] == []  # structured shortcut bypassed on rejection
    assert captured and "doc-wrong" in captured[0]["exclude_document_ids"]
    assert "this is the german one" in captured[0]["feedback_notes"]
    done = [e for e in _sse_events(r.text) if e["type"] == "done"][-1]
    assert done["agent_mode"] == "auto"
