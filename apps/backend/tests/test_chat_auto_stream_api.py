from __future__ import annotations

import json
import os
from collections.abc import Iterator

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
