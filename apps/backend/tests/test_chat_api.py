import os
from collections.abc import Iterator
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import (
    AuditLogRepository,
    ChatModelProvider,
    ChatThreadRepository,
    LongTermMemoryService,
    RagAnswerer,
)
from doktok_contracts.schemas import ChatEvent, Citation, RagAnswer
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

_ANSWERER_HOLDER: dict[str, object] = {}


@pytest.fixture(autouse=True)
def _bridge_levels_to_fake_answerer(monkeypatch: pytest.MonkeyPatch) -> None:
    from doktok_api.routers import chat as chat_mod

    def bridge(tenant_id, question, *, history=(), limit=10, reasoning=None, **kwargs):  # type: ignore[no-untyped-def]
        answerer = _ANSWERER_HOLDER["ans"]
        yield from answerer.answer_thread_stream(  # type: ignore[attr-defined]
            tenant_id, list(history), question, limit, reasoning=reasoning
        )

    monkeypatch.setattr(chat_mod, "run_quick_stream", bridge)
    monkeypatch.setattr(chat_mod, "run_deep_stream", bridge)
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", bridge)
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))
    monkeypatch.setattr(chat_mod, "get_retriever", lambda r: object())
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda r: object())
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda r: object())


TOKENS = {"tok-a": "tenant-a", "tok-b": "tenant-b"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


class FakeRagAnswerer:
    def __init__(self) -> None:
        self.seen: tuple[str, str, int] | None = None
        self.seen_history: list[object] | None = None

    def answer(self, tenant_id: str, question: str, limit: int = 8) -> RagAnswer:
        self.seen = (tenant_id, question, limit)
        return RagAnswer(
            answer="The total is 42 [1].",
            citations=[Citation(index=1, document_id="d1", chunk_id="c1", snippet="...42...")],
            grounded=True,
        )

    def answer_thread(self, tenant_id, history, question, limit=8):  # type: ignore[no-untyped-def]
        self.seen_history = list(history)
        return self.answer(tenant_id, question, limit)

    def answer_thread_stream(self, tenant_id, history, question, limit=8, *, reasoning=None):  # type: ignore[no-untyped-def]
        self.seen_history = list(history)
        ans = self.answer(tenant_id, question, limit)
        yield ChatEvent(type="meta")
        yield ChatEvent(type="token", delta=ans.answer)
        yield ChatEvent(type="sources", citations=ans.citations)
        yield ChatEvent(type="done", grounded=ans.grounded)


class _SemanticChat:
    """Classifies nothing as aggregation, so chat deterministically falls through to RAG without
    touching a real model (some questions, e.g. 'what is the total?', trip the keyword gate)."""

    def complete(self, prompt: str) -> str:
        if "titles for chat conversations" in prompt:
            return "Spending total overview"
        return '{"is_aggregation": false}'


def _client(answerer: FakeRagAnswerer) -> TestClient:
    _ANSWERER_HOLDER["ans"] = answerer
    from doktok_core.chat.inmemory import InMemoryChatThreadRepository

    registry = build_registry()
    registry.register(RagAnswerer, answerer)  # type: ignore[type-abstract]
    registry.register(ChatModelProvider, _SemanticChat())  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def test_requires_token() -> None:
    resp = _client(FakeRagAnswerer()).post("/api/v1/chat", json={"question": "hi"})
    assert resp.status_code == 401


class _DummyEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0, 0.0] for _ in texts]


class _DummyLLM:
    def complete(self, prompt: str) -> str:
        return '{"memory": []}'


def test_memory_management_endpoints() -> None:
    """CRUD + forget-all against a Mem0-backed service over an in-memory store (#997)."""
    from doktok_contracts.ports import (
        LongTermMemoryService,
    )
    from doktok_core.chat.inmemory import InMemoryChatThreadRepository
    from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
    from doktok_core.memory.service import Mem0LongTermMemoryService

    svc = Mem0LongTermMemoryService(
        store=InMemoryLongTermMemoryStore(),
        llm_factory=_DummyLLM,
        embedder=_DummyEmbedder(),
    )
    svc.add_explicit("tenant-a", "tenant-a", "Rent is 900 EUR")
    svc.add_explicit("tenant-a", "tenant-a", "Insured by Allianz")

    _ANSWERER_HOLDER["ans"] = FakeRagAnswerer()
    registry = build_registry()
    registry.register(RagAnswerer, FakeRagAnswerer())  # type: ignore[type-abstract]
    registry.register(ChatModelProvider, _SemanticChat())  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    registry.register(LongTermMemoryService, svc)  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))
    auth = {"Authorization": "Bearer tok-a"}

    listed = client.get("/api/v1/chat/memories", headers=auth)
    assert listed.status_code == 200
    ids = [m["id"] for m in listed.json()["items"]]
    assert len(ids) == 2

    assert client.delete(f"/api/v1/chat/memories/{ids[0]}", headers=auth).status_code == 204
    assert client.get("/api/v1/chat/memories", headers=auth).json()["total"] == 1

    assert client.delete("/api/v1/chat/memories", headers=auth).status_code == 204
    assert client.get("/api/v1/chat/memories", headers=auth).json()["items"] == []


def test_retrieve_endpoint_is_read_only_and_echoes_query() -> None:
    # The Retrieval Explorer never errors the UI: with no tool repos wired it returns the query and
    # an empty evidence list (best-effort), proving the route + response shape (ADR-0022).
    resp = _client(FakeRagAnswerer()).post(
        "/api/v1/chat/retrieve",
        json={"question": "what is the rent?"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["query"] == "what is the rent?"
    assert body["citations"] == []


def test_agent_mode_falls_back_to_classic_when_model_lacks_tool_calling() -> None:
    # The configured model (_SemanticChat) can't tool-call, so agent_mode="agent" (agentic level)
    # must degrade to the Deep pipeline rather than erroring.
    answerer = FakeRagAnswerer()
    resp = _client(answerer).post(
        "/api/v1/chat",
        json={"question": "what is the total?", "agent_mode": "agent"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 200
    assert resp.json()["answer"] == "The total is 42 [1]."
    assert answerer.seen is not None  # the classic answerer was used


def test_thread_persists_turns_and_loads_history() -> None:
    answerer = FakeRagAnswerer()
    client = _client(answerer)
    h = {"Authorization": "Bearer tok-a"}

    thread_id = client.post("/api/v1/chat/threads", headers=h).json()["id"]
    first = client.post(
        "/api/v1/chat", json={"question": "what is the total?", "thread_id": thread_id}, headers=h
    )
    assert first.status_code == 200

    # Both the user question and the assistant answer were persisted to the thread.
    messages = client.get(f"/api/v1/chat/threads/{thread_id}/messages", headers=h).json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "what is the total?"
    assert messages[1]["content"] == "The total is 42 [1]."

    # A follow-up loads the prior history server-side (not from the request body).
    client.post(
        "/api/v1/chat", json={"question": "and in March?", "thread_id": thread_id}, headers=h
    )
    assert answerer.seen_history is not None and len(answerer.seen_history) == 2

    # The thread is listed with its short LLM-generated auto title (from the first question).
    threads = client.get("/api/v1/chat/threads", headers=h).json()
    assert threads[0]["id"] == thread_id and threads[0]["title"] == "Spending total overview"


def test_chat_with_unknown_thread_is_404() -> None:
    resp = _client(FakeRagAnswerer()).post(
        "/api/v1/chat",
        json={"question": "hi", "thread_id": "does-not-exist"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 404


def test_rename_thread_sets_manual_title_and_stops_autoseed() -> None:
    client = _client(FakeRagAnswerer())
    h = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", headers=h).json()["id"]

    renamed = client.patch(f"/api/v1/chat/threads/{tid}", json={"title": "Tax stuff"}, headers=h)
    assert renamed.status_code == 200
    body = renamed.json()
    assert body["title"] == "Tax stuff"
    assert body["title_source"] == "manual"

    # A subsequent message must NOT overwrite the manual title with the auto-seed.
    client.post(
        "/api/v1/chat", json={"question": "first question here", "thread_id": tid}, headers=h
    )
    threads = client.get("/api/v1/chat/threads", headers=h).json()
    assert threads[0]["title"] == "Tax stuff"


def test_truncate_deletes_a_message_and_everything_after() -> None:
    client = _client(FakeRagAnswerer())
    h = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", headers=h).json()["id"]
    client.post("/api/v1/chat", json={"question": "first", "thread_id": tid}, headers=h)
    client.post("/api/v1/chat", json={"question": "second", "thread_id": tid}, headers=h)

    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=h).json()
    assert [m["content"] for m in msgs] == [
        "first",
        "The total is 42 [1].",
        "second",
        "The total is 42 [1].",
    ]
    second_user = msgs[2]  # the "second" user turn

    # Truncate from the second question -> it and its answer are removed; the first turn remains.
    resp = client.delete(
        f"/api/v1/chat/threads/{tid}/messages/{second_user['id']}/after", headers=h
    )
    assert resp.status_code == 204
    after = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=h).json()
    assert [m["content"] for m in after] == ["first", "The total is 42 [1]."]


def test_rename_validation_and_tenant_isolation() -> None:
    client = _client(FakeRagAnswerer())
    a = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", headers=a).json()["id"]
    # Blank title -> 422.
    assert (
        client.patch(f"/api/v1/chat/threads/{tid}", json={"title": "   "}, headers=a).status_code
        == 422
    )
    # Another tenant cannot rename it -> 404 (no existence leak).
    cross = client.patch(
        f"/api/v1/chat/threads/{tid}",
        json={"title": "hijack"},
        headers={"Authorization": "Bearer tok-b"},
    )
    assert cross.status_code == 404


def test_threads_are_tenant_isolated() -> None:
    client = _client(FakeRagAnswerer())
    a_thread = client.post(
        "/api/v1/chat/threads", headers={"Authorization": "Bearer tok-a"}
    ).json()["id"]
    # Tenant-b cannot see or read tenant-a's thread.
    b_headers = {"Authorization": "Bearer tok-b"}
    assert client.get("/api/v1/chat/threads", headers=b_headers).json() == []
    cross = client.get(f"/api/v1/chat/threads/{a_thread}/messages", headers=b_headers)
    assert cross.status_code == 404


def test_returns_grounded_answer_for_caller_tenant() -> None:
    answerer = FakeRagAnswerer()
    resp = _client(answerer).post(
        "/api/v1/chat",
        json={"question": "what is the total?", "limit": 5},
        headers={"Authorization": "Bearer tok-a"},
    )
    body = resp.json()
    assert resp.status_code == 200
    assert body["grounded"] is True
    assert body["answer"] == "The total is 42 [1]."
    assert body["citations"][0]["document_id"] == "d1"
    assert answerer.seen == ("tenant-a", "what is the total?", 10)  # chat_deep_top_k default


def test_passes_conversation_history_for_followups() -> None:
    answerer = FakeRagAnswerer()
    resp = _client(answerer).post(
        "/api/v1/chat",
        json={
            "question": "what about March?",
            "history": [
                {"role": "user", "content": "how much at Block House?"},
                {"role": "assistant", "content": "EUR 120 [1]."},
            ],
        },
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 200
    assert answerer.seen_history is not None and len(answerer.seen_history) == 2


def test_stream_endpoint_emits_sse_events() -> None:
    resp = _client(FakeRagAnswerer()).post(
        "/api/v1/chat/stream",
        json={"question": "what is the total?"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    body = resp.text
    assert "event: token" in body and "The total is 42" in body
    assert "event: sources" in body and "event: done" in body


def test_rejects_empty_question() -> None:
    resp = _client(FakeRagAnswerer()).post(
        "/api/v1/chat", json={"question": ""}, headers={"Authorization": "Bearer tok-a"}
    )
    assert resp.status_code == 422  # min_length=1


def test_rejects_oversized_question() -> None:
    resp = _client(FakeRagAnswerer()).post(
        "/api/v1/chat",
        json={"question": "x" * 5000},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert resp.status_code == 422  # max_length=4000


def test_response_carries_request_id_header() -> None:
    resp = _client(FakeRagAnswerer()).post(
        "/api/v1/chat",
        json={"question": "hi"},
        headers={"Authorization": "Bearer tok-a", "X-Request-ID": "abc123"},
    )
    assert resp.headers.get("X-Request-ID") == "abc123"


# --- M6.3 #158: an aggregation question is answered deterministically from records, not RAG ---


class FakeChatModel:
    def complete(self, prompt: str) -> str:
        if "titles for chat conversations" in prompt:
            return "Block House spending"
        return (
            '{"is_aggregation": true, "operation": "sum", "merchant": "Block House", '
            '"direction": "debit", "currency": "EUR", "date_from": null, "date_to": null}'
        )


class FakeRecordRepository:
    def aggregate(self, tenant_id: str, intent: object) -> object:  # noqa: ARG002
        from doktok_contracts.schemas import AggregationBucket, AggregationResult, ExtractedRecord

        return AggregationResult(
            operation="sum",
            count=2,
            by_currency=[AggregationBucket(currency="EUR", total_minor=8500, count=2)],
            samples=[
                ExtractedRecord(
                    id="r1",
                    tenant_id=tenant_id,
                    document_id="d1",
                    raw_text="BLOCK HOUSE 42.50",
                    amount_minor=4250,
                    currency="EUR",
                    direction="debit",
                )
            ],
        )

    def replace_for_document(self, tenant_id: str, document_id: str, records: object) -> None: ...  # noqa: ARG002


def test_aggregation_question_answered_from_records_not_rag() -> None:
    from doktok_contracts.ports import (
        DocumentRepository,
        RecordRepository,
    )
    from doktok_core.documents.inmemory import InMemoryDocumentRepository

    answerer = FakeRagAnswerer()
    registry = build_registry()
    registry.register(RagAnswerer, answerer)  # type: ignore[type-abstract]
    registry.register(ChatModelProvider, FakeChatModel())  # type: ignore[type-abstract]
    registry.register(RecordRepository, FakeRecordRepository())
    registry.register(DocumentRepository, InMemoryDocumentRepository())  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    resp = client.post(
        "/api/v1/chat",
        json={"question": "how much did I spend at Block House?"},
        headers={"Authorization": "Bearer tok-a"},
    )
    body = resp.json()
    assert resp.status_code == 200
    assert "85.00" in body["answer"] and "EUR" in body["answer"]  # deterministic total
    assert body["citations"][0]["document_id"] == "d1"
    assert answerer.seen is None  # RAG was bypassed


def test_stream_forwards_step_start_and_persists_only_completed_steps() -> None:
    from doktok_contracts.schemas import TraceStep

    class LifecycleAnswerer(FakeRagAnswerer):
        def answer_thread_stream(self, tenant_id, history, question, limit=8, *, reasoning=None):  # type: ignore[no-untyped-def]
            s = TraceStep(kind="compose", label="Composing", id="c1", status="running")
            yield ChatEvent(type="step_start", trace_step=s, delta=s.label)
            yield ChatEvent(type="reasoning", delta="thinking")
            d = TraceStep(kind="compose", label="Composing", id="c1", status="done", duration_ms=25)
            yield ChatEvent(type="step", trace_step=d, delta=d.label)
            yield ChatEvent(type="token", delta="Answer text")
            yield ChatEvent(type="done", grounded=True)

    client = _client(LifecycleAnswerer())
    h = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", headers=h).json()["id"]
    resp = client.post(
        "/api/v1/chat/stream",
        json={"question": "a plain lifecycle question", "thread_id": tid, "agent_mode": "classic"},
        headers=h,
    )
    assert resp.status_code == 200
    assert "event: step_start" in resp.text and "event: step\n" in resp.text
    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=h).json()
    assistant = [m for m in msgs if m["role"] == "assistant"][0]
    assert len(assistant["steps"]) == 1
    assert assistant["steps"][0]["id"] == "c1"
    assert assistant["steps"][0]["status"] == "done"
    assert assistant["steps"][0]["duration_ms"] == 25
    assert assistant["reasoning"] == "thinking"


def test_agent_stream_persists_reasoning_and_metrics_without_step_duplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from doktok_api.routers import chat as chat_mod
    from doktok_contracts.schemas import TraceStep, TurnMetrics
    from doktok_core.tools.base import ToolRegistry

    def fake_agent_stream(*args: object, **kwargs: object) -> Iterator[ChatEvent]:
        s = TraceStep(kind="decide", label="Choosing tool", id="a1", status="running")
        yield ChatEvent(type="step_start", trace_step=s, delta=s.label)
        yield ChatEvent(type="reasoning", delta="agent thought")
        d = TraceStep(
            kind="decide",
            label="Choosing tool",
            id="a1",
            status="done",
            duration_ms=12,
            input_tokens=30,
            output_tokens=7,
        )
        yield ChatEvent(type="step", trace_step=d, delta=d.label)
        yield ChatEvent(type="token", delta="Agent answer")
        yield ChatEvent(
            type="metrics", metrics=TurnMetrics(prompt_tokens=30, answer_tokens=7, total_ms=40)
        )
        yield ChatEvent(type="sources", citations=[])
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda http_request: (object(), None))
    monkeypatch.setattr(chat_mod, "get_tool_registry", lambda http_request, **kw: ToolRegistry())
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", fake_agent_stream)
    client = _client(FakeRagAnswerer())
    h = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", headers=h).json()["id"]
    resp = client.post(
        "/api/v1/chat/stream",
        json={"question": "agent question", "thread_id": tid, "agent_mode": "agent"},
        headers=h,
    )
    assert resp.status_code == 200
    assert "event: step_start" in resp.text
    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=h).json()
    assistant = [m for m in msgs if m["role"] == "assistant"][0]
    assert len(assistant["steps"]) == 1
    assert assistant["steps"][0]["input_tokens"] == 30
    assert assistant["reasoning"] == "agent thought"
    assert assistant["metrics"] is not None and assistant["metrics"]["prompt_tokens"] == 30


def _build_mem_svc_client(
    monkeypatch: pytest.MonkeyPatch,
    mem_svc: object,
    events: list[ChatEvent] | None = None,
    structured: RagAnswer | None = None,
) -> TestClient:
    from doktok_api.routers import chat as chat_mod

    monkeypatch.setattr(chat_mod, "run_quick_stream", lambda *a, **k: iter(events or []))
    monkeypatch.setattr(chat_mod, "run_deep_stream", lambda *a, **k: iter(events or []))
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", lambda *a, **k: iter(events or []))
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: structured)
    registry = build_registry()
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    registry.register(ChatModelProvider, _SemanticChat())  # type: ignore[type-abstract]
    registry.register(LongTermMemoryService, mem_svc)
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


@pytest.mark.parametrize("learning_on", [True, False])
def test_non_stream_explicit_remember_saves_once_and_links_message(
    monkeypatch: pytest.MonkeyPatch, learning_on: bool
) -> None:
    from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
    from doktok_core.memory.service import Mem0LongTermMemoryService

    store = InMemoryLongTermMemoryStore()

    class _CountLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, prompt: str) -> str:
            self.calls += 1
            return '{"memory": [{"text": "Auto extracted should never run"}]}'

    llm = _CountLLM()
    svc = Mem0LongTermMemoryService(store=store, llm_factory=lambda: llm, embedder=_DummyEmbedder())
    auth = {"Authorization": "Bearer tok-a"}
    events = [
        ChatEvent(type="token", delta="Saved as requested."),
        ChatEvent(type="done", grounded=True, answer_origin="document_rag"),
    ]
    client = _build_mem_svc_client(monkeypatch, svc, events=events)
    tid = client.post("/api/v1/chat/threads", json={}, headers=auth).json()["id"]

    resp = client.post(
        "/api/v1/chat",
        json={
            "question": "Remember this: I drink my coffee black every morning",
            "thread_id": tid,
            "agent_mode": "quick",
            "remember": True,
            "memory_write": learning_on,
        },
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    mid = body["message_id"]
    expected_ls = "skipped" if learning_on else "disabled"
    assert mid and body["learning_status"] == expected_ls
    assert body["saved_memories"] and body["saved_memories"][0]["text"] == (
        "I drink my coffee black every morning"
    )
    assert llm.calls == 0  # explicit save never schedules extraction LLM

    items, total = svc.list_memories_page("tenant-a", "tenant-a", limit=10)
    assert total == 1 and len(items) == 1
    store_hit = store.vector_get("tenant-a", items[0].id)
    assert store_hit is not None
    assert store_hit.payload["origin"] == "explicit"
    assert store_hit.payload["superseded"] is False
    assert store_hit.payload["source_message_id"] == mid
    assert len(str(store_hit.payload.get("turn_key") or "")) == 24
    adds = [r for r in store.history_get("tenant-a", items[0].id) if r["event"] == "ADD"]
    assert len(adds) == 1


@pytest.mark.parametrize("case", ["cited_ok", "question_short", "ungrounded", "incognito_remember"])
def test_non_stream_learning_gate_and_incognito(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    from doktok_api.routers import chat as chat_mod
    from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
    from doktok_core.memory.service import Mem0LongTermMemoryService

    store = InMemoryLongTermMemoryStore()

    class _CountLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, prompt: str) -> str:
            self.calls += 1
            return '{"memory": [{"text": "learned background fact"}]}'

    llm = _CountLLM()
    svc = Mem0LongTermMemoryService(store=store, llm_factory=lambda: llm, embedder=_DummyEmbedder())
    scheduled: list[dict[str, Any]] = []

    def fake_sched(*args: Any, **kwargs: Any) -> str:
        scheduled.append(kwargs)
        return "pending"

    monkeypatch.setattr(chat_mod, "schedule_turn_learning", fake_sched)
    cit = Citation(index=1, document_id="d1", chunk_id="c1", snippet="s", cited=True)
    if case == "ungrounded":
        events = [
            ChatEvent(type="token", delta="Ungrounded draft answer with enough chars"),
            ChatEvent(type="sources", citations=[cit]),
            ChatEvent(type="done", grounded=False),
        ]
        q = "Tell me a verified fact about the documents"
        extra: dict[str, Any] = {"remember": True}
    elif case == "question_short":
        events = [
            ChatEvent(type="token", delta="A grounded answer citing doc [1]"),
            ChatEvent(type="sources", citations=[cit]),
            ChatEvent(type="done", grounded=True),
        ]
        q = "short?"
        extra = {"remember": True}
    elif case == "incognito_remember":
        events = []
        q = "Remember this: my secret incognito password preference"
        extra = {"remember": True, "incognito": True}
    else:
        events = [
            ChatEvent(type="token", delta="A verified cited answer from docs [1]"),
            ChatEvent(type="sources", citations=[cit]),
            ChatEvent(type="done", grounded=True, answer_origin="document_rag"),
        ]
        q = "Tell me a verified fact about the documents"
        extra = {"remember": True}

    client = _build_mem_svc_client(monkeypatch, svc, events=events)
    auth = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", json={}, headers=auth).json()["id"]
    resp = client.post(
        "/api/v1/chat",
        json={
            "question": q,
            "thread_id": tid,
            "agent_mode": "quick",
            **extra,
        },
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    if case == "cited_ok":
        assert len(scheduled) == 1
        assert scheduled[0]["source_message_id"] == body["message_id"]
        assert body["learning_status"] == "pending"
        assert body["answer_origin"] == "document_rag"
    elif case in ("ungrounded", "question_short"):
        assert scheduled == []
        assert body["learning_status"] == "skipped" and body["message_id"]
    elif case == "incognito_remember":
        assert scheduled == [] and body["message_id"] is None
        assert svc.list_memories("tenant-a", "tenant-a") == []
        msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=auth).json()
        assert msgs == []


def test_non_stream_structured_shortcut_origin_and_skipped_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
    from doktok_core.memory.service import Mem0LongTermMemoryService

    svc = Mem0LongTermMemoryService(
        store=InMemoryLongTermMemoryStore(),
        llm_factory=_DummyLLM,
        embedder=_DummyEmbedder(),
    )
    scheduled: list[dict[str, Any]] = []
    from doktok_api.routers import chat as chat_mod

    def fake_sched(*args: Any, **kwargs: Any) -> str:
        scheduled.append(kwargs)
        return "pending"

    monkeypatch.setattr(chat_mod, "schedule_turn_learning", fake_sched)
    client = _build_mem_svc_client(
        monkeypatch,
        svc,
        structured=RagAnswer(answer="Total spend is 1200 EUR.", citations=[], grounded=True),
    )
    auth = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", json={}, headers=auth).json()["id"]
    resp = client.post(
        "/api/v1/chat",
        json={
            "question": "how much did I spend in total?",
            "thread_id": tid,
            "agent_mode": "deep",
            "remember": True,
        },
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["answer_origin"] == "structured"
    assert body["learning_status"] == "skipped"
    assert body["message_id"]
    assert scheduled == []
