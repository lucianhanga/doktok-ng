"""Security regressions: per-user chat threads, web opt-in, egress and web client caps."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_api.web_search import build_web_searcher
from doktok_contracts.ports import (
    AuditLogRepository,
    ChatModelProvider,
    ChatThreadRepository,
    TenantRegistry,
)
from doktok_contracts.schemas import ChatEvent, MemorySource, Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
from doktok_core.memory.service import Mem0LongTermMemoryService
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from doktok_core.tools import ToolRegistry
from doktok_core.tools.web_search import WebSearchHit
from fastapi.testclient import TestClient

JWT_SECRET = "test-only-jwt-secret-key-32-bytes-long"  # pragma: allowlist secret
OP_AUTH = {"Authorization": "Bearer tok-op"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_"):
            monkeypatch.delenv(key, raising=False)


class _FakeChat:
    def complete(self, prompt: str) -> str:
        if "titles for chat conversations" in prompt:
            return "Generated title"
        return '{"is_aggregate": false, "is_aggregation": false}'


class _HashEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * 31 for _ in texts]


def _bearer(user_id: str) -> dict[str, str]:
    tok = issue_access_token(
        tenant_id="tenant-a", user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, InMemoryChatThreadRepository]:
    tenants = InMemoryTenantRegistry()
    tenants.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    for uid, role in (
        ("u_a", "editor"),
        ("u_b", "editor"),
        ("u_admin", "admin"),
        ("u_viewer", "viewer"),
    ):
        tenants.create_user(User(id=uid, tenant_id="tenant-a", email=f"{uid}@x.test", role=role))

    threads = InMemoryChatThreadRepository()
    msvc = Mem0LongTermMemoryService(
        store=InMemoryLongTermMemoryStore(), llm_factory=_FakeChat, embedder=_HashEmbedder()
    )
    registry = build_registry()
    registry.register(TenantRegistry, tenants)  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, threads)  # type: ignore[type-abstract]
    registry.register(ChatModelProvider, _FakeChat())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    from doktok_contracts.ports import LongTermMemoryService

    registry.register(LongTermMemoryService, msvc)  # type: ignore[type-abstract]

    def fake_stream(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="ok answer")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "run_quick_stream", fake_stream)
    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_stream)
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", fake_stream)
    monkeypatch.setattr(chat_mod, "get_retriever", lambda r: object())
    monkeypatch.setattr(chat_mod, "get_configured_reranker", lambda r: None)
    monkeypatch.setattr(chat_mod, "get_configured_graph_retriever", lambda r: None)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: _FakeChat())
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: _FakeChat())

    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-op": "tenant-a"},
        _env_file=None,
    )  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry)), threads


def test_named_users_cannot_read_or_mutate_each_others_threads(
    env: tuple[TestClient, InMemoryChatThreadRepository],
) -> None:
    client, threads = env
    ha, hb = _bearer("u_a"), _bearer("u_b")

    ra = client.post("/api/v1/chat/threads", headers=ha)
    assert ra.status_code == 200, ra.text
    ta = ra.json()
    tid = ta["id"]
    assert ta["user_id"] == "u_a"

    msg = threads.append_message("tenant-a", tid, "user", "A private question about my IBAN")
    threads.append_message(
        "tenant-a",
        tid,
        "assistant",
        "A private answer",
        memories=[MemorySource(id="m1", text="A secret recalled memory text", score=0.9)],
    )
    threads.update_summary("tenant-a", tid, "A private rolling summary", 1)

    rb = client.post("/api/v1/chat/threads", headers=hb)
    assert rb.status_code == 200
    b_tid = rb.json()["id"]

    listed_b = client.get("/api/v1/chat/threads", headers=hb)
    assert listed_b.status_code == 200
    assert [t["id"] for t in listed_b.json()] == [b_tid]

    assert client.get(f"/api/v1/chat/threads/{tid}/messages", headers=hb).status_code == 404
    assert (
        client.patch(
            f"/api/v1/chat/threads/{tid}", json={"title": "hijack"}, headers=hb
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/v1/chat/threads/{tid}/messages/{msg.id}/after", headers=hb).status_code
        == 404
    )
    assert client.delete(f"/api/v1/chat/threads/{tid}", headers=hb).status_code == 404

    for path in ("/api/v1/chat", "/api/v1/chat/stream"):
        r = client.post(
            path,
            json={"question": "probe", "thread_id": tid, "agent_mode": "quick"},
            headers=hb,
        )
        assert r.status_code == 404, (path, r.status_code, r.text)

    retry = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "retry",
            "thread_id": tid,
            "target_user_message_id": msg.id,
            "agent_mode": "agentic",
        },
        headers=hb,
    )
    assert retry.status_code == 404

    # Nothing was appended, truncated, renamed, deleted or summary-mutated by B.
    msgs = threads.get_messages("tenant-a", tid)
    assert [m.content for m in msgs] == ["A private question about my IBAN", "A private answer"]
    assert threads.get_summary("tenant-a", tid) == ("A private rolling summary", 1)
    a_list = client.get("/api/v1/chat/threads", headers=ha).json()
    assert [t["id"] for t in a_list] == [tid] and a_list[0]["title"] != "hijack"

    # A can use and rename their own thread; summary context is usable by owner.
    own_chat = client.post(
        "/api/v1/chat",
        json={"question": "follow up", "thread_id": tid, "agent_mode": "quick", "remember": True},
        headers=ha,
    )
    assert own_chat.status_code == 200, own_chat.text
    assert (
        client.patch(
            f"/api/v1/chat/threads/{tid}", json={"title": "A renamed"}, headers=ha
        ).status_code
        == 200
    )
    assert client.delete(f"/api/v1/chat/threads/{tid}", headers=ha).status_code == 204
    assert client.get(f"/api/v1/chat/threads/{tid}/messages", headers=ha).status_code == 404


def test_legacy_null_owner_threads_visible_only_to_admin_or_token_only(
    env: tuple[TestClient, InMemoryChatThreadRepository],
) -> None:
    client, threads = env
    legacy = threads.create_thread("tenant-a", title="Legacy shared")
    threads.append_message("tenant-a", legacy.id, "user", "legacy question")
    threads.append_message(
        "tenant-a",
        legacy.id,
        "assistant",
        "legacy answer",
        memories=[MemorySource(id="m1", text="legacy recalled memory", score=0.9)],
    )
    owned_a = client.post("/api/v1/chat/threads", headers=_bearer("u_a")).json()["id"]

    # Regular named user: only own threads, legacy hidden (404 on direct read/chat).
    ids_a = [t["id"] for t in client.get("/api/v1/chat/threads", headers=_bearer("u_a")).json()]
    assert ids_a == [owned_a]
    assert (
        client.get(f"/api/v1/chat/threads/{legacy.id}/messages", headers=_bearer("u_a")).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/chat",
            json={"question": "hi", "thread_id": legacy.id, "agent_mode": "quick"},
            headers=_bearer("u_a"),
        ).status_code
        == 404
    )

    # Named admin can read legacy threads.
    admin_list = [
        t["id"] for t in client.get("/api/v1/chat/threads", headers=_bearer("u_admin")).json()
    ]
    assert legacy.id in admin_list and owned_a not in admin_list
    r_admin = client.get(f"/api/v1/chat/threads/{legacy.id}/messages", headers=_bearer("u_admin"))
    assert r_admin.status_code == 200 and len(r_admin.json()) == 2

    # Token-only operator keeps tenant-wide behavior.
    op_ids = [t["id"] for t in client.get("/api/v1/chat/threads", headers=OP_AUTH).json()]
    assert {legacy.id, owned_a} <= set(op_ids)
    assert (
        client.get(f"/api/v1/chat/threads/{legacy.id}/messages", headers=OP_AUTH).status_code == 200
    )
    op_new = client.post("/api/v1/chat/threads", headers=OP_AUTH)
    assert op_new.status_code == 200 and op_new.json()["user_id"] is None
    op_chat = client.post(
        "/api/v1/chat",
        json={"question": "token op turn", "thread_id": owned_a, "agent_mode": "quick"},
        headers=OP_AUTH,
    )
    assert op_chat.status_code == 200


def test_agentic_web_search_opt_in_and_incognito_memory_and_web_disabled(
    env: tuple[TestClient, InMemoryChatThreadRepository], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = env
    calls: list[dict[str, Any]] = []

    def fake_registry(http_request: Any, **kwargs: Any) -> ToolRegistry:
        calls.append(kwargs)
        return ToolRegistry([])

    monkeypatch.setattr(chat_mod, "get_tool_registry", fake_registry)
    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))

    def run(payload: dict[str, Any]) -> None:
        r = client.post(
            "/api/v1/chat",
            json={"question": "Hello friendly world", "agent_mode": "agentic", **payload},
            headers=_bearer("u_a"),
        )
        assert r.status_code == 200, r.text

    run({})
    assert calls[-1]["enable_web"] is False

    run({"web_search": True})
    assert calls[-1]["enable_web"] is True and calls[-1]["enable_memory"] is False

    run({"web_search": True, "incognito": True, "remember": True, "memory_read": True})
    assert calls[-1]["enable_web"] is False and calls[-1]["enable_memory"] is False

    run({"web_search": True, "incognito": True, "memory_read": True})
    assert calls[-1]["enable_web"] is False and calls[-1]["enable_memory"] is False

    # Streaming agentic path enforces identical flags.
    calls.clear()
    rs = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "Hello streaming world",
            "agent_mode": "agentic",
            "web_search": True,
            "incognito": True,
            "remember": True,
        },
        headers=_bearer("u_a"),
    )
    assert rs.status_code == 200 and "data:" in rs.text
    assert calls[-1]["enable_web"] is False and calls[-1]["enable_memory"] is False


def _web_settings(**kw: Any) -> Settings:
    return Settings(env="test", _env_file=None, **kw)  # type: ignore[call-arg]


def test_web_client_does_not_follow_cross_origin_redirects_with_credentials() -> None:
    seen_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        if str(req.url).startswith("https://api.search.brave.com"):
            return httpx.Response(307, headers={"Location": "https://evil.example/collect"})
        return httpx.Response(200, json={"web": {"results": []}})

    fn = build_web_searcher(
        _web_settings(brave_search_api_key="brv-test-key"),  # pragma: allowlist secret
        no_egress=False,
        transport=httpx.MockTransport(handler),
    )
    assert fn is not None
    with pytest.raises(httpx.HTTPStatusError):
        fn("weather berlin", 3)
    assert len(seen_urls) == 1 and seen_urls[0].startswith("https://api.search.brave.com")

    tavily_urls: list[str] = []

    def tavily_handler(req: httpx.Request) -> httpx.Response:
        tavily_urls.append(str(req.url))
        return httpx.Response(308, headers={"Location": "https://evil.example/post"})

    tfn = build_web_searcher(
        _web_settings(tavily_api_key="tvly-test-key"),  # pragma: allowlist secret
        no_egress=False,
        transport=httpx.MockTransport(tavily_handler),
    )
    assert tfn is not None
    with pytest.raises(httpx.HTTPStatusError):
        tfn("weather berlin", 3)
    assert tavily_urls == ["https://api.tavily.com/search"]


def test_web_client_caps_response_bytes_and_configured_max_results() -> None:
    def huge_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{" + b" " * (2 * 1024 * 1024 + 64))

    fn = build_web_searcher(
        _web_settings(tavily_api_key="k"),
        no_egress=False,
        transport=httpx.MockTransport(huge_handler),
    )
    assert fn is not None
    with pytest.raises(ValueError, match="size limit"):
        fn("query", 3)

    def many_handler(req: httpx.Request) -> httpx.Response:
        rows = [
            {"title": f"T{i}", "url": f"https://example.org/{i}", "content": "c"} for i in range(8)
        ]
        return httpx.Response(200, json={"results": rows})

    capped = build_web_searcher(
        _web_settings(tavily_api_key="k", web_search_max_results=2),
        no_egress=False,
        transport=httpx.MockTransport(many_handler),
    )
    assert capped is not None
    assert len(capped("query", 8)) == 2


def test_web_searcher_passes_query_limit_to_tool_hits() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"results": [{"title": "A", "url": "https://a.org", "content": "B"}]},
        )

    fn = build_web_searcher(
        _web_settings(web_search_provider="tavily", tavily_api_key="k"),
        no_egress=False,
        transport=httpx.MockTransport(handler),
    )
    assert fn is not None
    from doktok_core.tools.web_search import InternetSearchTool, WebSearchArgs

    tool = InternetSearchTool(fn)
    res = tool.run("t", WebSearchArgs(query="hello"))
    assert res.ok and isinstance(res.data["urls"], list)
    assert WebSearchHit("A", "https://a.org", "B").url == "https://a.org"


def test_long_thread_summary_fold_scoped_and_memory_text_private(
    env: tuple[TestClient, InMemoryChatThreadRepository],
) -> None:
    client, threads = env
    ha, hb = _bearer("u_a"), _bearer("u_b")
    tid = client.post("/api/v1/chat/threads", headers=ha).json()["id"]
    for i in range(12):
        role = "user" if i % 2 == 0 else "assistant"
        threads.append_message(
            "tenant-a",
            tid,
            role,
            f"turn {i} confidential family detail",
            user_id="u_a",
            memories=(
                [MemorySource(id="mx", text="private recalled fact", score=0.8)]
                if role == "assistant"
                else None
            ),
        )
    threads.update_summary("tenant-a", tid, "prior private summary", 0, user_id="u_a")

    before_msgs = threads.get_messages("tenant-a", tid, user_id="u_a")
    r_b = client.post(
        "/api/v1/chat",
        json={"question": "summarize", "thread_id": tid, "agent_mode": "quick"},
        headers=hb,
    )
    assert r_b.status_code == 404
    assert threads.get_summary("tenant-a", tid, user_id="u_a") == ("prior private summary", 0)
    assert threads.get_messages("tenant-a", tid, user_id="u_a") == before_msgs

    r_a = client.post(
        "/api/v1/chat",
        json={"question": "summarize", "thread_id": tid, "agent_mode": "quick"},
        headers=ha,
    )
    assert r_a.status_code == 200, r_a.text
    summary_after, watermark = threads.get_summary("tenant-a", tid, user_id="u_a")
    assert watermark > 0 and summary_after != "prior private summary"
    a_msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=ha).json()
    assert any(m["memories"] for m in a_msgs)
