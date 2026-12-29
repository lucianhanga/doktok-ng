"""Integration tests for user-scoped memory API + chat memory wiring (#997, ADR-0027)."""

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
    EmbeddingProvider,
    LongTermMemoryService,
    TenantRegistry,
)
from doktok_contracts.schemas import (
    ChatEvent,
    Citation,
    MemoryRecall,
    Tenant,
    User,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
from doktok_core.memory.service import Mem0LongTermMemoryService
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from fastapi.testclient import TestClient

JWT_SECRET = "test-only-jwt-secret-key-32-bytes-long"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


class _HashEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            v = [0.0] * 32
            for w in t.lower().split():
                v[sum(ord(c) for c in w) % 32] += 1.0
            out.append(v)
        return out


class _Chat:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return '{"memory": []}'


def _bearer(user_id: str) -> dict[str, str]:
    tok = issue_access_token(
        tenant_id="tenant-a", user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {tok}"}


def _client(msvc_override: Any = None) -> tuple[TestClient, InMemoryChatThreadRepository]:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(User(id="u1", tenant_id="tenant-a", email="a@x.com", role="viewer"))
    reg.create_user(User(id="u2", tenant_id="tenant-a", email="b@x.com", role="viewer"))
    reg.create_user(User(id="u_edit", tenant_id="tenant-a", email="e@x.com", role="editor"))
    store = InMemoryLongTermMemoryStore()
    msvc = Mem0LongTermMemoryService(
        store=store,
        llm_factory=_Chat,
        embedder=_HashEmbedder(),
    )
    threads = InMemoryChatThreadRepository()
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(LongTermMemoryService, msvc_override or msvc)
    registry.register(ChatThreadRepository, threads)  # type: ignore[type-abstract]
    registry.register(ChatModelProvider, _Chat())  # type: ignore[type-abstract]
    registry.register(EmbeddingProvider, _HashEmbedder())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={},
        _env_file=None,
    )  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry)), threads


def test_viewer_crud_history_and_user_isolation() -> None:
    client, _ = _client()
    h1 = _bearer("u1")
    h2 = _bearer("u2")

    r = client.post(
        "/api/v1/chat/memories",
        json={"text": "Prefers short answers", "category": "preference"},
        headers=h1,
    )
    assert r.status_code == 201, r.text
    m1 = r.json()

    # Viewer can also add with default category and list their own memories only.
    assert client.get("/api/v1/chat/memories", headers=h2).json()["items"] == []
    assert client.get("/api/v1/chat/memories", headers=h1).json()["total"] == 1

    # Search & category filter.
    assert len(client.get("/api/v1/chat/memories?q=short", headers=h1).json()["items"]) == 1
    assert client.get("/api/v1/chat/memories?q=nonexistent", headers=h1).json()["items"] == []
    assert client.get("/api/v1/chat/memories?category=profile", headers=h1).json()["items"] == []

    # Edit own memory -> history has ADD + UPDATE.
    u = client.put(
        f"/api/v1/chat/memories/{m1['id']}",
        json={"text": "Prefers detailed answers in German"},
        headers=h1,
    )
    assert u.status_code == 200 and u.json()["text"] == "Prefers detailed answers in German"
    hist = client.get(f"/api/v1/chat/memories/{m1['id']}/history", headers=h1)
    assert hist.status_code == 200
    assert [x["event"] for x in hist.json()] == ["ADD", "UPDATE"]

    # User 2 cannot see, edit, inspect history of, or delete User 1's memory.
    assert (
        client.put(
            f"/api/v1/chat/memories/{m1['id']}", json={"text": "hack"}, headers=h2
        ).status_code
        == 404
    )
    assert client.get(f"/api/v1/chat/memories/{m1['id']}/history", headers=h2).status_code == 404
    assert (
        client.delete(f"/api/v1/chat/memories/{m1['id']}", headers=h2).status_code == 404
    )  # cross-user delete: 404, no existence leak (#1255)
    assert client.get("/api/v1/chat/memories", headers=h1).json()["total"] == 1  # not deleted!

    # Status endpoint is static and returns engine info.
    st = client.get("/api/v1/chat/memories/status", headers=h1)
    assert st.status_code == 200 and st.json()["engine"] == "mem0"

    # Forget all only clears caller's scope.
    client.post("/api/v1/chat/memories", json={"text": "Second memory of u1"}, headers=h1)
    client.post("/api/v1/chat/memories", json={"text": "Memory of u2"}, headers=h2)
    assert client.delete("/api/v1/chat/memories", headers=h1).status_code == 204
    assert client.get("/api/v1/chat/memories", headers=h1).json()["items"] == []
    assert client.get("/api/v1/chat/memories", headers=h2).json()["total"] == 1


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events = []
    for line in text.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            if raw:
                events.append(json.loads(raw))
    return events


def _patch_level_pipeline(monkeypatch: pytest.MonkeyPatch, captured_recalls: list[str]) -> None:
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a: None)

    def fake_deep(tenant_id: str, question: str, **kw: Any) -> Iterator[ChatEvent]:
        recall = kw.get("recall_memories")
        if recall is not None:
            captured_recalls.extend(recall(question))
        yield ChatEvent(type="token", delta="Answer ")
        yield ChatEvent(type="token", delta="text")
        yield ChatEvent(
            type="sources",
            citations=[Citation(index=1, document_id="d1", chunk_id="c1", snippet="s")],
        )
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_deep)


class _StaticRecallSvc:
    def __init__(self) -> None:
        self.seen_queries: list[str] = []

    def recall(
        self, tid: str, uid: Any, q: str, *, limit: int, min_score: float
    ) -> list[MemoryRecall]:
        self.seen_queries.append(q)
        return [MemoryRecall(id="mem-r1", text="Prefers German answers", score=0.91)]


def test_stream_recalls_and_persists_memory_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StaticRecallSvc()
    client, threads = _client(msvc_override=stub)
    captured: list[str] = []
    _patch_level_pipeline(monkeypatch, captured)
    h1 = _bearer("u_edit")

    tid = client.post("/api/v1/chat/threads", headers=h1).json()["id"]
    r = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "Tell me something in German",
            "agent_mode": "deep",
            "thread_id": tid,
            "memory_read": True,
            "memory_write": False,
            "remember": True,
        },
        headers=h1,
    )
    assert r.status_code == 200, r.text
    evs = _parse_sse(r.text)
    mem_evs = [e for e in evs if e["type"] == "memory"]
    assert len(mem_evs) == 1
    assert [m["id"] for m in mem_evs[0]["memories"]] == ["mem-r1"]
    assert captured == ["Prefers German answers"]  # recall fed into pipeline prompt
    assert len(stub.seen_queries) == 1

    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=h1).json()
    assistant = [x for x in msgs if x["role"] == "assistant"][-1]
    assert [m["text"] for m in assistant["memories"]] == ["Prefers German answers"]


def test_explicit_remember_command_and_incognito(monkeypatch: pytest.MonkeyPatch) -> None:
    client, threads = _client()
    captured: list[str] = []
    _patch_level_pipeline(monkeypatch, captured)
    h1 = _bearer("u_edit")

    # Explicit 'Remember this:' saves immediately even with memory_write=False (non-incognito).
    r = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "Remember this: My shoe size is 44",
            "agent_mode": "quick",
            "memory_read": True,
            "memory_write": False,
            "remember": True,
        },
        headers=h1,
    )
    assert r.status_code == 200, r.text
    evs = _parse_sse(r.text)
    mem_ev = next(e for e in evs if e["type"] == "memory")
    assert [s["text"] for s in mem_ev["saved_memories"]] == ["My shoe size is 44"]
    listed = client.get("/api/v1/chat/memories", headers=h1).json()
    assert [m["text"] for m in listed["items"]] == ["My shoe size is 44"]

    # Incognito suppresses recall, explicit save, and thread persistence.
    tid = client.post("/api/v1/chat/threads", headers=h1).json()["id"]
    before_count = len(threads.get_messages("tenant-a", tid))
    r_inc = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "Remember this: Secret in incognito",
            "agent_mode": "quick",
            "remember": True,
            "incognito": True,
            "thread_id": tid,
        },
        headers=h1,
    )
    assert r_inc.status_code == 200
    inc_mem_ev = next(e for e in _parse_sse(r_inc.text) if e["type"] == "memory")
    assert inc_mem_ev["saved_memories"] == []
    assert inc_mem_ev["memories"] == []
    assert client.get("/api/v1/chat/memories", headers=h1).json()["total"] == 1
    assert len(threads.get_messages("tenant-a", tid)) == before_count


def test_turn_saves_forget_and_unsuppress_endpoints_are_principal_scoped() -> None:
    from doktok_core.memory.service import MemoryStatusTracker, turn_key_for

    q = "Wann hat Viviana die deutsche Staatsbürgerschaft erhalten?"
    a = "Viviana erhielt die deutsche Staatsbürgerschaft am 14.03.2019."
    tk = turn_key_for(q, a)

    class _LearnLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, prompt: str) -> str:
            self.calls += 1
            return '{"memory": [{"text": "Viviana wurde am 14.03.2019 eingebürgert"}]}'

    llm = _LearnLLM()
    tracker = MemoryStatusTracker()
    msvc = Mem0LongTermMemoryService(
        store=InMemoryLongTermMemoryStore(),
        llm_factory=lambda: llm,
        embedder=_HashEmbedder(),
        tracker=tracker,
    )
    learned = msvc.learn_from_turn("tenant-a", "u1", q, a, thread_id="t1")
    assert len(learned) == 1

    client, _ = _client(msvc_override=msvc)
    h1 = _bearer("u1")
    h2 = _bearer("u2")
    body = {"question": q, "answer": a}

    r1 = client.post("/api/v1/chat/memories/turn-saves", json=body, headers=h1)
    assert r1.status_code == 200 and [x["id"] for x in r1.json()] == [learned[0].id]
    # Another user cannot see or forget u1's turn memories
    assert client.post("/api/v1/chat/memories/turn-saves", json=body, headers=h2).json() == []
    assert client.post("/api/v1/chat/memories/forget-turn", json=body, headers=h2).json() == []
    assert client.post("/api/v1/chat/memories/turn-saves", json=body, headers=h1).status_code == 200

    # forget-turn suppresses future background learn AND deletes current saved items
    rf = client.post("/api/v1/chat/memories/forget-turn", json=body, headers=h1)
    assert rf.status_code == 200 and len(rf.json()) == 1
    assert client.post("/api/v1/chat/memories/turn-saves", json=body, headers=h1).json() == []
    calls_before = llm.calls
    assert msvc.learn_from_turn("tenant-a", "u1", q, a, thread_id="t1") == []
    assert llm.calls == calls_before
    assert tracker.is_turn_suppressed("tenant-a", tk)

    # unsuppress-turn lifts the suppression
    ru = client.post("/api/v1/chat/memories/unsuppress-turn", json=body, headers=h1)
    assert ru.status_code == 200 and not tracker.is_turn_suppressed("tenant-a", tk)


def test_memories_pagination_and_server_filter_beyond_200() -> None:
    store = InMemoryLongTermMemoryStore()
    msvc = Mem0LongTermMemoryService(store=store, llm_factory=_Chat, embedder=_HashEmbedder())
    client, _ = _client(msvc_override=msvc)
    h1 = _bearer("u1")
    for i in range(230):
        msvc.add_explicit(
            "tenant-a", "u1", f"Fact number {i:03d} about city{i}", category="general"
        )
    msvc.add_explicit("tenant-a", "u1", "Oldest unique needle zebra-quokka", category="profile")

    p1 = client.get("/api/v1/chat/memories?limit=100&offset=0", headers=h1).json()
    assert p1["total"] == 231
    assert len(p1["items"]) == 100
    assert p1["limit"] == 100 and p1["offset"] == 0

    p3 = client.get("/api/v1/chat/memories?limit=100&offset=200", headers=h1).json()
    assert p3["total"] == 231
    assert len(p3["items"]) == 31

    found = client.get("/api/v1/chat/memories?q=zebra-quokka", headers=h1).json()
    assert found["total"] == 1
    assert found["items"][0]["text"] == "Oldest unique needle zebra-quokka"

    prof = client.get("/api/v1/chat/memories?category=profile&limit=10", headers=h1).json()
    assert prof["total"] == 1 and len(prof["items"]) == 1
