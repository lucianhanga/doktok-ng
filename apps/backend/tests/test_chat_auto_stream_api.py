from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.media import ChatChunk
from doktok_contracts.ports import AuditLogRepository, ChatThreadRepository
from doktok_contracts.schemas import SearchHit
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient


class _AutoFakeModel:
    def complete(self, prompt: str) -> str:
        if "titles for chat conversations" in prompt:
            return "Citizenship question"
        if "prepare document-search plans" in prompt:
            return json.dumps(
                {
                    "query": "When did Viviana become a German citizen?",
                    "search_queries": ["Einbürgerung Viviana", "citizenship Viviana"],
                    "terms_de": ["Einbürgerung"],
                    "terms_en": ["citizenship"],
                    "terms_ro": [],
                    "entities": ["Viviana"],
                    "category": None,
                    "date_from": None,
                    "date_to": None,
                }
            )
        return "[[MEMORY_ANSWER:no]]"

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        yield ChatChunk(
            kind="answer", text="She became a citizen on 14 May 2018 [1].\n[[SUFFICIENT:yes]]"
        )

    def get_last_usage(self) -> object:
        return None


class _AutoFakeRetriever:
    def search(
        self, tenant_id: str, query: str, limit: int = 10, filters: object = None
    ) -> list[SearchHit]:
        return [
            SearchHit(
                document_id="d1",
                chunk_id="c1",
                original_filename="cert.pdf",
                snippet="Viviana Cotirlea Einbürgerung 14. Mai 2018",
                text="Viviana Cotirlea Einbürgerung 14. Mai 2018",
                score=0.9,
            )
        ]


class _FakeReranker:
    def rerank(self, q: str, hits: list[SearchHit], top_k: int = 10) -> list[SearchHit]:
        return hits[:top_k]


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    fake = _AutoFakeModel()
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: fake)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: fake)
    monkeypatch.setattr(chat_mod, "get_retriever", lambda r: _AutoFakeRetriever())
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda r: _FakeReranker())
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda r: None)
    reg = build_registry()
    reg.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "t-a"}, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=reg))


def test_stream_agent_mode_auto_emits_spine_steps_and_clean_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(monkeypatch)
    headers = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", json={}, headers=headers).json()["id"]

    resp = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "when did viviana become a german citizen?",
            "thread_id": tid,
            "agent_mode": "auto",
            "memory_read": False,
            "memory_write": False,
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.text
    assert "Understand, correct & translate" in body
    assert "Try answer & self-check" in body
    assert "SUFFICIENT:yes" not in _token_payloads(body)
    assert "She became a citizen on 14 May 2018" in _token_payloads(body)
    assert "event: done" in body

    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=headers).json()
    assistant = [m for m in msgs if m["role"] == "assistant"][-1]
    labels = [s["label"] for s in assistant["steps"]]
    assert labels == [
        "Corpus name check",
        "Understand, correct & translate",
        "Check memory for a direct answer",
        "Build context from memory",
        "Gather Fast sources (index + KAG)",
        "Try answer & self-check",
    ]
    assert all(s.get("status") == "done" for s in assistant["steps"])


def _token_payloads(sse: str) -> str:
    out: list[str] = []
    for line in sse.splitlines():
        if line.startswith("data: "):
            data = json.loads(line[6:])
            if data.get("type") == "token":
                out.append(data.get("delta", ""))
    return "".join(out)


def _sse_json_events(body: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[6:]))
    return out


def _real_auto_test_client(
    monkeypatch: pytest.MonkeyPatch, mem_svc: object, answer_model: object
) -> TestClient:
    from doktok_core.tools.base import ToolRegistry

    understand = _AutoFakeModel()
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: understand)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: answer_model)
    monkeypatch.setattr(chat_mod, "get_retriever", lambda r: _AutoFakeRetriever())
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda r: _FakeReranker())
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda r: None)
    monkeypatch.setattr(chat_mod, "get_long_term_memory_service", lambda r: mem_svc)
    monkeypatch.setattr(chat_mod, "get_tool_registry", lambda r, **kw: ToolRegistry())
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))
    monkeypatch.setattr(chat_mod, "get_doc_gate_model", lambda r: None)
    reg = build_registry()
    reg.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "t-a"}, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=reg))


def test_simple_auto_escalation_calls_recall_once_across_stages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from doktok_contracts.schemas import ChatEvent, Citation, MemoryRecall

    class _EscalatingAnswerModel:
        def __init__(self) -> None:
            self.stream_prompts: list[str] = []

        def complete(self, prompt: str) -> str:
            if "SAVED MEMORY ALONE" in prompt:
                return "[[MEMORY_ANSWER:no]]"
            return "{}"

        def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
            self.stream_prompts.append(prompt)
            yield ChatChunk(kind="answer", text="weak draft")

        def get_last_usage(self) -> object:
            return None

    class _SpyMemSvc:
        def __init__(self) -> None:
            self.recall_calls = 0

        def recall(
            self, tid: str, uid: str | None, q: str, *, limit: int, min_score: float
        ) -> list[MemoryRecall]:
            self.recall_calls += 1
            return [MemoryRecall(id="mem-77", text="Viviana prefers formal letters", score=0.88)]

    def _fake_pai(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="Verified agentic answer about citizenship [1].")
        yield ChatEvent(
            type="sources",
            citations=[
                Citation(
                    index=1,
                    document_id="d1",
                    chunk_id="c1",
                    snippet="citizenship",
                    cited=True,
                )
            ],
        )
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", _fake_pai)
    mem_svc = _SpyMemSvc()
    ans_model = _EscalatingAnswerModel()
    client = _real_auto_test_client(monkeypatch, mem_svc, ans_model)
    headers = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", json={}, headers=headers).json()["id"]

    resp = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "when did viviana become a german citizen?",
            "thread_id": tid,
            "agent_mode": "auto",
            "memory_read": True,
            "memory_write": False,
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert mem_svc.recall_calls == 1
    events = _sse_json_events(resp.text)
    types = [e.get("type") for e in events]
    assert "done" in types
    done = [e for e in events if e.get("type") == "done"][-1]
    assert done["answer_origin"] == "agentic_verified"
    assert done["message_id"]

    mem_frames = [e for e in events if e.get("type") == "memory"]
    assert mem_frames
    expected_pairs = [("mem-77", "Viviana prefers formal letters")]
    for mf in mem_frames:
        assert [(m["id"], m["text"]) for m in mf["memories"]] == expected_pairs

    # Prompt memory block contains the exact recalled text and only that text set.
    mem_prompts = [p for p in ans_model.stream_prompts if "Viviana prefers formal" in p]
    assert mem_prompts  # memory block placed into RAG draft prompt(s) from same recalled set

    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=headers).json()
    assistant = [m for m in msgs if m["role"] == "assistant"][-1]
    assert [(m["id"], m["text"]) for m in assistant["memories"]] == expected_pairs
    assert assistant["id"] == done["message_id"]
    assert assistant["answer_origin"] == "agentic_verified"


@pytest.mark.parametrize(
    "case",
    [
        "verified_rag",
        "memory_only",
        "ungrounded_fallback",
        "refusal",
        "short_answer",
        "toggle_off",
        "structured",
        "failed_error",
    ],
)
def test_stream_learning_eligibility_scenarios(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    from doktok_contracts.schemas import ChatEvent, Citation, RagAnswer
    from doktok_core.chat.pipeline_common import REFUSAL
    from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore

    store = InMemoryLongTermMemoryStore()

    class _SvcWithStore:
        def memory_store(self) -> InMemoryLongTermMemoryStore:
            return store

        def recall(self, *a: Any, **k: Any) -> list[Any]:
            return []

    scheduled: list[tuple[str, str | None, dict[str, Any]]] = []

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
        scheduled.append((q, thread_id, kwargs))
        cb = kwargs.get("status_writer")
        if callable(cb):
            cb("pending")
        return "pending"

    monkeypatch.setattr(chat_mod, "schedule_turn_learning", fake_sched)
    monkeypatch.setattr(chat_mod, "get_long_term_memory_service", lambda r: _SvcWithStore())
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)

    cit = Citation(index=1, document_id="doc-1", chunk_id="ch-1", snippet="evidence", cited=True)

    def make_events() -> list[ChatEvent]:
        if case == "verified_rag":
            return [
                ChatEvent(type="token", delta="A verified grounded answer [1]"),
                ChatEvent(type="sources", citations=[cit]),
                ChatEvent(type="done", grounded=True, answer_origin="document_rag"),
            ]
        if case == "memory_only":
            return [
                ChatEvent(type="token", delta="Answer recalled directly from memory"),
                ChatEvent(type="done", grounded=True, answer_origin="memory_only"),
            ]
        if case == "ungrounded_fallback":
            return [
                ChatEvent(type="token", delta="Unverified fallback draft text [1]"),
                ChatEvent(type="sources", citations=[cit]),
                ChatEvent(type="done", grounded=False, answer_origin="unverified_fallback"),
            ]
        if case == "refusal":
            return [
                ChatEvent(type="token", delta=REFUSAL),
                ChatEvent(type="sources", citations=[cit]),
                ChatEvent(type="done", grounded=True, answer_origin="document_rag"),
            ]
        if case == "short_answer":
            return [
                ChatEvent(type="token", delta="ok [1]"),
                ChatEvent(type="sources", citations=[cit]),
                ChatEvent(type="done", grounded=True, answer_origin="document_rag"),
            ]
        if case == "toggle_off":
            return make_events_for("verified_rag")
        if case == "failed_error":
            return [
                ChatEvent(type="token", delta="Partial answer that must not persist"),
                ChatEvent(type="error", message="provider failed mid-turn"),
            ]
        return []

    def make_events_for(c: str) -> list[ChatEvent]:
        cit_l = Citation(index=1, document_id="doc-1", chunk_id="ch-1", snippet="evidence")
        return [
            ChatEvent(type="token", delta="A verified grounded answer [1]"),
            ChatEvent(type="sources", citations=[cit_l]),
            ChatEvent(type="done", grounded=True, answer_origin="document_rag"),
        ]

    monkeypatch.setattr(chat_mod, "_level_events", lambda *a, **k: iter(make_events()))
    if case == "structured":
        monkeypatch.setattr(
            chat_mod,
            "_try_structured",
            lambda *a, **k: RagAnswer(
                answer="Found exactly 7 invoices.", citations=[], grounded=True
            ),
        )

    client = _client(monkeypatch)
    headers = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", json={}, headers=headers).json()["id"]
    body: dict[str, Any] = {
        "question": "Please answer this question about my documents?",
        "thread_id": tid,
        "agent_mode": "deep",
        "remember": True,
        "memory_write": case != "toggle_off",
    }
    resp = client.post("/api/v1/chat/stream", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    events = _sse_json_events(resp.text)
    done = [e for e in events if e.get("type") == "done"][-1]

    if case == "verified_rag":
        assert len(scheduled) == 1
        kw = scheduled[0][2]
        assert kw["source_message_id"] == done["message_id"]
        assert kw["source_message_id"] and len(kw["turn_key"]) == 24
        assert kw["learning_origin"] == "document_rag"
        assert done["learning_status"] == "pending"
        msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=headers).json()
        assistant = [m for m in msgs if m["role"] == "assistant"][-1]
        assert assistant["learning_status"] == "pending"
        assert assistant["grounded"] is True and assistant["answer_origin"] == "document_rag"
    elif case == "toggle_off":
        assert scheduled == [] and done["learning_status"] == "disabled"
        assert done["message_id"]
    elif case == "structured":
        assert scheduled == [] and done["answer_origin"] == "structured"
        assert done["learning_status"] == "skipped"
    elif case == "failed_error":
        assert scheduled == [] and done["grounded"] is False
        msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=headers).json()
        assert [m for m in msgs if m["role"] == "assistant"] == []
    else:
        assert scheduled == [] and done["learning_status"] == "skipped"
        assert done["message_id"]


def test_stream_manual_retry_cleans_prior_auto_items_and_suppression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from doktok_contracts.schemas import ChatEvent, Citation
    from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
    from doktok_core.memory.service import message_turn_key, principal_key

    store = InMemoryLongTermMemoryStore()

    class _SvcWithStore:
        def memory_store(self) -> InMemoryLongTermMemoryStore:
            return store

        def recall(self, *a: Any, **k: Any) -> list[Any]:
            return []

    scheduled: list[dict[str, Any]] = []
    monkeypatch.setattr(chat_mod, "get_long_term_memory_service", lambda r: _SvcWithStore())

    def fake_sched(*args: Any, **kwargs: Any) -> str:
        scheduled.append(kwargs)
        return "pending"

    monkeypatch.setattr(chat_mod, "schedule_turn_learning", fake_sched)

    phase = {"retry": False}
    cit = Citation(index=1, document_id="doc-r", chunk_id="c-r", snippet="ev", cited=True)

    def fake_events(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(
            type="token",
            delta="Replacement cited answer [1]" if phase["retry"] else "Initial cited answer [1]",
        )
        yield ChatEvent(type="sources", citations=[cit])
        yield ChatEvent(type="done", grounded=True, answer_origin="document_rag")

    monkeypatch.setattr(chat_mod, "_level_events", fake_events)
    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)

    client = _client(monkeypatch)
    headers = {"Authorization": "Bearer tok-a"}
    tid = client.post("/api/v1/chat/threads", json={}, headers=headers).json()["id"]
    r1 = client.post(
        "/api/v1/chat/stream",
        json={"question": "First question about invoices?", "thread_id": tid, "remember": True},
        headers=headers,
    )
    assert r1.status_code == 200
    done1 = [e for e in _sse_json_events(r1.text) if e.get("type") == "done"][-1]
    assistant_id = done1["message_id"]
    assert assistant_id and scheduled and scheduled[0]["source_message_id"] == assistant_id

    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=headers).json()
    user_msg_id = [m for m in msgs if m["role"] == "user"][0]["id"]

    # Seed prior auto items and an explicit item + suppression for that message in store.
    scope = principal_key("t-a", "t-a")
    tk = message_turn_key(scope, assistant_id)
    store.vector_insert(
        "t-a",
        scope,
        [[1.0, 0.0], [0.0, 1.0]],
        ["prior-auto-1", "prior-exp-1"],
        [
            {
                "data": "prior auto learned fact",
                "origin": "auto",
                "source_message_id": assistant_id,
                "turn_key": tk,
            },
            {
                "data": "explicit saved fact",
                "origin": "explicit",
                "category": "explicit",
                "source_message_id": assistant_id,
            },
        ],
    )
    store.set_turn_suppression("t-a", scope, assistant_id, True, thread_id=tid)

    phase["retry"] = True
    r2 = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "ignored on retry",
            "thread_id": tid,
            "target_user_message_id": user_msg_id,
            "remember": True,
        },
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    done2 = [e for e in _sse_json_events(r2.text) if e.get("type") == "done"][-1]
    assert done2["message_id"] == assistant_id and done2["learning_status"] == "pending"
    assert store.vector_get("t-a", "prior-auto-1") is None
    assert store.vector_get("t-a", "prior-exp-1") is not None
    assert store.is_message_turn_suppressed("t-a", scope, assistant_id) is False
    assert scheduled[-1]["source_message_id"] == assistant_id
