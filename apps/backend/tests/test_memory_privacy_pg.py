"""Real-Postgres memory isolation, lifecycle & admin privacy purge tests (#1255).

Uses DOKTOK_TEST_DATABASE_URL (scratch Postgres only) with deterministic local hash embeddings
and a fake LLM (offline, no Ollama). Covers every /chat/memories endpoint, token-only principal
separation, chat recall/learn principal consistency, deactivate/reactivate semantics, and
content-free admin purge + audit/canary checks.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from typing import Any, cast

import psycopg
import pytest
from doktok_api.dependencies import memory_principal
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import (
    AuditLogRepository,
    ChatThreadRepository,
    EmbeddingProvider,
    LongTermMemoryService,
    TenantRegistry,
)
from doktok_contracts.schemas import (
    ApiToken,
    AuditEventType,
    ChatEvent,
    Citation,
    MemoryRecall,
    Tenant,
    TenantContext,
    User,
)
from doktok_core.config import Settings
from doktok_core.memory.service import Mem0LongTermMemoryService, principal_key
from doktok_core.registry import build_registry
from doktok_core.security.auth import hash_token
from doktok_core.security.sessions import issue_access_token
from doktok_storage_postgres import (
    Database,
    PostgresAuditLogRepository,
    PostgresChatThreadRepository,
    PostgresLongTermMemoryStore,
    PostgresTenantRegistry,
)
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from psycopg import sql

DSN = (
    os.environ.get("DOKTOK_TEST_DATABASE_URL")
    or os.environ.get("DOKTOK_DATABASE_URL")
    or "postgresql://doktok:doktok@127.0.0.1:5519/doktok"  # pragma: allowlist secret
)
JWT_SECRET = "memory-privacy-pg-test-secret-32-bytes-long"  # pragma: allowlist secret
STATIC_TOKENS = {"op-static-token-mempriv": "test-mempriv-a"}
TENANT_A = "test-mempriv-a"
TENANT_B = "test-mempriv-b"
ALICE = "u-mempriv-alice"
BOB = "u-mempriv-bob"
ADMIN = "u-mempriv-admin"
CAROL_B = "u-mempriv-carol-b"

CANARY_ALICE = "CANARY_ALICE_MEMORY_7f3a91_private_text"
CANARY_ALICE_2 = "CANARY_ALICE_SECOND_2b88e1_private_text"
CANARY_BOB = "CANARY_BOB_MEMORY_55c1d0_private_text"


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


class _FakeLLM:
    def complete(self, prompt: str) -> str:
        return '{"memory": []}'


def _one_val(conn: Any, query: str, params: tuple[Any, ...]) -> Any:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def _clean(database: Database) -> None:
    with database.connection() as conn:
        for table in (
            "mem0_memories",
            "mem0_memory_history",
            "mem0_session_messages",
            "chat_turn_feedback",
            "chat_turn_memory_forgets",
            "document_activity",
            "user_search_history",
            "chat_messages",
            "chat_threads",
            "user_preferences",
            "invitations",
            "api_tokens",
            "users",
            "tenants",
        ):
            col = "id" if table == "tenants" else "tenant_id"
            conn.execute(
                sql.SQL("DELETE FROM {} WHERE {} LIKE 'test-mempriv-%'").format(
                    sql.Identifier(table), sql.Identifier(col)
                )
            )


@pytest.fixture
def db() -> Iterator[Database]:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"scratch postgres not reachable: {exc}")
    database = Database(DSN)
    _clean(database)
    yield database
    _clean(database)
    database.close()


def _jwt(user_id: str, tenant_id: str = TENANT_A) -> dict[str, str]:
    tok = issue_access_token(
        tenant_id=tenant_id, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {tok}"}


def _bearer(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


def _mint_api_token(
    registry_pg: PostgresTenantRegistry,
    token_id: str,
    *,
    user_id: str | None = None,
    tenant_id: str = TENANT_A,
    role: str = "editor",
) -> str:
    raw = f"plain-{token_id}-{uuid.uuid4().hex}"
    registry_pg.create_api_token(
        ApiToken(
            id=token_id,
            tenant_id=tenant_id,
            user_id=user_id,
            token_sha256=hash_token(raw),
            token_prefix=raw[:8],
            name=token_id,
            role=role,
        )
    )
    return raw


class Env:
    def __init__(
        self,
        app: FastAPI,
        client: TestClient,
        db: Database,
        registry_pg: PostgresTenantRegistry,
        msvc: Mem0LongTermMemoryService,
        audit_repo: PostgresAuditLogRepository,
    ) -> None:
        self.app = app
        self.client = client
        self.db = db
        self.registry_pg = registry_pg
        self.msvc = msvc
        self.audit_repo = audit_repo


@pytest.fixture
def env(db: Database) -> Iterator[Env]:
    registry_pg = PostgresTenantRegistry(db)
    registry_pg.create_tenant(Tenant(id=TENANT_A, name="Mem Tenant A"))
    registry_pg.create_tenant(Tenant(id=TENANT_B, name="Mem Tenant B"))
    for u in [
        User(id=ALICE, tenant_id=TENANT_A, email="alice@mempriv.test", role="viewer"),
        User(id=BOB, tenant_id=TENANT_A, email="bob@mempriv.test", role="editor"),
        User(id=ADMIN, tenant_id=TENANT_A, email="admin@mempriv.test", role="admin"),
        User(id=CAROL_B, tenant_id=TENANT_B, email="carol@mempriv.test", role="admin"),
    ]:
        registry_pg.create_user(u)

    msvc = Mem0LongTermMemoryService(
        store=PostgresLongTermMemoryStore(db),
        llm_factory=_FakeLLM,
        embedder=_HashEmbedder(),
    )
    audit_repo = PostgresAuditLogRepository(db)
    registry = build_registry()
    registry.register(TenantRegistry, registry_pg)  # type: ignore[type-abstract]
    registry.register(LongTermMemoryService, msvc)  # type: ignore[type-abstract]
    registry.register(EmbeddingProvider, _HashEmbedder())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit_repo)  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, PostgresChatThreadRepository(db))  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        database_url=DSN,
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens=STATIC_TOKENS,
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    with TestClient(app) as client:
        yield Env(app, client, db, registry_pg, msvc, audit_repo)


def _add(client: TestClient, text: str, headers: dict[str, str]) -> dict[str, Any]:
    r = client.post("/api/v1/chat/memories", json={"text": text}, headers=headers)
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


def test_memory_principal_rule() -> None:
    assert memory_principal(TenantContext(tenant_id="t", user_id="u1")) == "u1"
    assert (
        memory_principal(TenantContext(tenant_id="t", user_id="u1", token_id="tok-bound", via="db"))
        == "u1"
    )
    assert (
        memory_principal(TenantContext(tenant_id="t", user_id=None, token_id="tok-1", via="db"))
        == "token:tok-1"
    )
    assert (
        memory_principal(TenantContext(tenant_id="t", user_id=None, token_id=None, via="static"))
        == "t"
    )
    assert (
        memory_principal(TenantContext(tenant_id="t", user_id=None, token_id="st", via="static"))
        == "t"
    )


def test_cross_user_endpoints_return_404_and_admin_cannot_read(env: Env) -> None:
    c = env.client
    ha = _jwt(ALICE)
    hb = _jwt(BOB)
    hadm = _jwt(ADMIN)

    m = _add(c, CANARY_ALICE, ha)
    _add(c, CANARY_BOB, hb)
    mid = m["id"]

    # DB row scope_user_id is principal_key(tenant_id, principal)
    with env.db.connection() as conn:
        scope = _one_val(
            conn,
            "SELECT scope_user_id FROM mem0_memories WHERE id=%s AND tenant_id=%s",
            (mid, TENANT_A),
        )
    assert scope == principal_key(TENANT_A, ALICE)

    # Bob list & search never see Alice's memory text.
    for url in ("/api/v1/chat/memories", f"/api/v1/chat/memories?q={CANARY_ALICE}"):
        r = c.get(url, headers=hb)
        assert r.status_code == 200 and CANARY_ALICE not in r.text
    assert c.get("/api/v1/chat/memories", headers=ha).json()["total"] == 1

    # Cross-user get / update / history / delete all 404 and never leak text.
    for resp in (
        c.get(f"/api/v1/chat/memories/{mid}", headers=hb),
        c.put(f"/api/v1/chat/memories/{mid}", json={"text": "hijack"}, headers=hb),
        c.get(f"/api/v1/chat/memories/{mid}/history", headers=hb),
        c.delete(f"/api/v1/chat/memories/{mid}", headers=hb),
    ):
        assert resp.status_code == 404
        assert CANARY_ALICE not in resp.text

    # Owner get/update still works; unknown id on owner delete is 404.
    assert c.get(f"/api/v1/chat/memories/{mid}", headers=ha).json()["text"] == CANARY_ALICE
    assert c.delete("/api/v1/chat/memories/nonexistent-id", headers=ha).status_code == 404

    # Admin has no read access to Alice's memory via normal endpoints either.
    for resp in (
        c.get(f"/api/v1/chat/memories/{mid}", headers=hadm),
        c.put(f"/api/v1/chat/memories/{mid}", json={"text": "admin edit"}, headers=hadm),
        c.get(f"/api/v1/chat/memories/{mid}/history", headers=hadm),
        c.delete(f"/api/v1/chat/memories/{mid}", headers=hadm),
    ):
        assert resp.status_code == 404
        assert CANARY_ALICE not in resp.text
    admin_list = c.get("/api/v1/chat/memories", headers=hadm)
    assert admin_list.json()["items"] == [] and CANARY_ALICE not in admin_list.text

    # Turn-level endpoints scoped to caller principal.
    q, a = "What is my favourite colour for notebooks?", "Your favourite notebook colour is teal."
    msvc_learned = env.msvc.add_explicit(TENANT_A, ALICE, CANARY_ALICE_2)
    assert msvc_learned.id != mid
    turn_body = {"question": q, "answer": a}
    # Seed a turn memory for Alice directly with matching turn_key filter via service.
    from doktok_core.memory.service import turn_key_for

    tk = turn_key_for(q, a)
    store = PostgresLongTermMemoryStore(env.db)
    store.vector_update(TENANT_A, msvc_learned.id, payload={"data": CANARY_ALICE_2, "turn_key": tk})
    assert c.post("/api/v1/chat/memories/turn-saves", json=turn_body, headers=hb).json() == []
    assert c.post("/api/v1/chat/memories/forget-turn", json=turn_body, headers=hb).json() == []
    assert [
        x["id"]
        for x in c.post("/api/v1/chat/memories/turn-saves", json=turn_body, headers=ha).json()
    ] == [msvc_learned.id]


def test_token_only_principal_separation_and_user_bound_share(env: Env) -> None:
    c = env.client
    raw_t1 = _mint_api_token(env.registry_pg, "tok-mempriv-t1")
    raw_t2 = _mint_api_token(env.registry_pg, "tok-mempriv-t2")
    raw_bound = _mint_api_token(env.registry_pg, "tok-mempriv-bound", user_id=ALICE, role="viewer")
    t1, t2 = _bearer(raw_t1), _bearer(raw_t2)

    m1 = _add(c, "Token one machine fact", t1)
    # Token 2 and Alice do not see token 1's pool; token 1 does not see Alice's pool.
    assert c.get("/api/v1/chat/memories", headers=t2).json()["items"] == []
    assert c.get("/api/v1/chat/memories", headers=_jwt(ALICE)).json()["items"] == []
    assert c.get(f"/api/v1/chat/memories/{m1['id']}", headers=t2).status_code == 404
    assert (
        c.put(f"/api/v1/chat/memories/{m1['id']}", json={"text": "x"}, headers=t2).status_code
        == 404
    )
    assert c.delete(f"/api/v1/chat/memories/{m1['id']}", headers=t2).status_code == 404

    # Token status trackers are separated per token principal too.
    st1 = c.get("/api/v1/chat/memories/status", headers=t1).json()
    st2 = c.get("/api/v1/chat/memories/status", headers=t2).json()
    assert st1["total_saved"] >= 1 and st2["total_saved"] == 0

    # User-bound API token shares the owning user's personal memory pool.
    bound_items = c.get("/api/v1/chat/memories", headers=_bearer(raw_bound)).json()["items"]
    assert bound_items == []
    m_alice = _add(c, "Alice pool item via user token", _bearer(raw_bound))
    assert (
        c.get("/api/v1/chat/memories", headers=_jwt(ALICE)).json()["items"][0]["id"]
        == (m_alice["id"])
    )


def test_chat_recall_learn_and_tool_use_same_principal(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = env.client
    raw_t1 = _mint_api_token(env.registry_pg, "tok-mempriv-chat1")
    raw_t2 = _mint_api_token(env.registry_pg, "tok-mempriv-chat2")
    t1, t2 = _bearer(raw_t1), _bearer(raw_t2)
    principal_t1 = memory_principal(
        TenantContext(tenant_id=TENANT_A, user_id=None, token_id="tok-mempriv-chat1", via="db")
    )
    assert principal_t1 == "token:tok-mempriv-chat1"

    learned_calls: list[tuple[str | None, str | None]] = []

    def fake_schedule(
        svc: Any,
        tracker: Any,
        tenant_id: str,
        user_id: str | None,
        question: str,
        answer: str,
        thread_id: str | None,
        **kwargs: Any,
    ) -> str:
        learned_calls.append((user_id, thread_id))
        return "pending"

    def fake_deep(tenant_id: str, question: str, **kw: Any) -> Iterator[ChatEvent]:
        recall = kw.get("recall_memories")
        if recall is not None:
            recall(question)
        yield ChatEvent(type="token", delta="Answer about preferences in detail [1].")
        yield ChatEvent(
            type="sources",
            citations=[
                Citation(
                    index=1, document_id="doc-mempriv-pref", chunk_id="c1", snippet="preference"
                )
            ],
        )
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_try_structured", lambda *a, **k: None)
    monkeypatch.setattr(chat_mod, "run_deep_stream", fake_deep)
    monkeypatch.setattr(chat_mod, "schedule_turn_learning", fake_schedule)

    # Token 1 explicit "Remember this" saves into token:<id> pool, NOT legacy shared tenant pool.
    r = c.post(
        "/api/v1/chat/stream",
        json={
            "question": "Remember this: TokenOneDurableFact99",
            "agent_mode": "deep",
            "memory_read": True,
            "memory_write": True,
            "remember": True,
        },
        headers=t1,
    )
    assert r.status_code == 200, r.text
    texts_t1 = [m["text"] for m in c.get("/api/v1/chat/memories", headers=t1).json()["items"]]
    assert texts_t1 == ["TokenOneDurableFact99"]
    assert c.get("/api/v1/chat/memories", headers=t2).json()["items"] == []
    assert env.msvc.list_memories(TENANT_A, None) == []  # legacy shared tenant pool untouched
    with env.db.connection() as conn:
        scope = _one_val(
            conn, "SELECT scope_user_id FROM mem0_memories WHERE tenant_id=%s", (TENANT_A,)
        )
    assert scope == principal_key(TENANT_A, principal_t1)

    # Non-explicit turn in a persisted thread with cited grounded answer schedules learning.
    tok_thread = c.post("/api/v1/chat/threads", json={}, headers=t1).json()["id"]
    r2 = c.post(
        "/api/v1/chat/stream",
        json={
            "question": "I generally prefer concise bullet answers please",
            "agent_mode": "deep",
            "thread_id": tok_thread,
            "memory_read": True,
            "memory_write": True,
            "remember": True,
        },
        headers=t1,
    )
    assert r2.status_code == 200, r2.text
    assert learned_calls and learned_calls[-1][0] == principal_t1

    # Learning on a thread cannot target another user's thread: Bob (editor) 404s on Alice's.
    from doktok_storage_postgres import PostgresChatThreadRepository

    alice_tid = (
        PostgresChatThreadRepository(env.db)
        .create_thread(TENANT_A, "Alice thread", user_id=ALICE)
        .id
    )
    learned_before = len(learned_calls)
    r3 = c.post(
        "/api/v1/chat/stream",
        json={"question": "Remember this: injected into Alice thread", "thread_id": alice_tid},
        headers=_jwt(BOB),
    )
    assert r3.status_code == 404
    assert len(learned_calls) == learned_before
    assert (
        "injected into Alice thread" not in c.get("/api/v1/chat/memories", headers=_jwt(ALICE)).text
    )

    # Tool registry memory_search tool uses the same memory_principal too.
    from doktok_api.dependencies import get_tool_registry
    from doktok_core.tools.library import MemorySearchArgs

    seen_users: list[str | None] = []

    class _SpySvc:
        def recall(
            self, tid: str, uid: str | None, q: str, *, limit: int, min_score: float
        ) -> list[MemoryRecall]:
            seen_users.append(uid)
            return []

    env.app.state.registry.register(LongTermMemoryService, cast(Any, _SpySvc()))
    try:
        req = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/api/v1/chat/stream",
                "headers": [(b"authorization", t1["Authorization"].encode())],
                "app": env.app,
            }
        )
        tool = get_tool_registry(req, enable_memory=True).get("memory_search")
        assert tool is not None
        tool.run(TENANT_A, MemorySearchArgs(query="what do I prefer?", limit=3))
    finally:
        env.app.state.registry.register(LongTermMemoryService, env.msvc)
    assert seen_users == [principal_t1]


def test_deactivate_blocks_jwt_and_user_token_and_reactivate_restores(env: Env) -> None:
    c = env.client
    ha = _jwt(ALICE)
    raw_bound = _mint_api_token(env.registry_pg, "tok-mempriv-life", user_id=ALICE, role="viewer")
    hb_tok = _bearer(raw_bound)
    _add(c, CANARY_ALICE, ha)
    assert len(c.get("/api/v1/chat/memories", headers=hb_tok).json()["items"]) == 1

    r_deact = c.post(f"/api/v1/admin/users/{ALICE}/deactivate", headers=_jwt(ADMIN))
    assert r_deact.status_code == 200, r_deact.text

    for cred in (ha, hb_tok):
        assert c.get("/api/v1/chat/memories", headers=cred).status_code == 401
        assert (
            c.post(
                "/api/v1/chat/memories", json={"text": "while deactivated"}, headers=cred
            ).status_code
            == 401
        )

    # Memories are preserved in Postgres while deactivated.
    with env.db.connection() as conn:
        n = _one_val(
            conn,
            "SELECT count(*) FROM mem0_memories WHERE tenant_id=%s AND scope_user_id=%s",
            (TENANT_A, principal_key(TENANT_A, ALICE)),
        )
    assert n == 1

    r_react = c.post(f"/api/v1/admin/users/{ALICE}/reactivate", headers=_jwt(ADMIN))
    assert r_react.status_code == 200
    for cred in (ha, hb_tok):
        listed = c.get("/api/v1/chat/memories", headers=cred)
        assert listed.status_code == 200 and listed.json()["total"] == 1
        assert listed.json()["items"][0]["text"] == CANARY_ALICE


def test_self_clear_clears_only_caller_pool(env: Env) -> None:
    c = env.client
    ha = _jwt(ALICE)
    hb = _jwt(BOB)
    _add(c, "Alice fact A1", ha)
    _add(c, "Alice fact A2", ha)
    _add(c, "Bob fact B1", hb)
    assert c.delete("/api/v1/chat/memories", headers=ha).status_code == 204
    assert c.get("/api/v1/chat/memories", headers=ha).json()["total"] == 0
    assert c.get("/api/v1/chat/memories", headers=hb).json()["total"] == 1
    evs = [
        e
        for e in env.audit_repo.list_events(TENANT_A, limit=50)
        if e.event_type == AuditEventType.CHAT_MEMORY_DELETED.value
        and e.metadata.get("scope") == "self_clear"
    ]
    assert len(evs) == 1 and evs[0].metadata["deleted_count"] == 2


def test_admin_purge_count_only_isolation_audit_and_canary_privacy(env: Env) -> None:
    c = env.client
    ha, hb, hadm = _jwt(ALICE), _jwt(BOB), _jwt(ADMIN)
    raw_t = _mint_api_token(env.registry_pg, "tok-mempriv-keep")
    ht = _bearer(raw_t)

    m1 = _add(c, CANARY_ALICE, ha)
    m2 = _add(c, CANARY_ALICE_2, ha)
    # Generate a real revision history row on m1 (stores old/new text in mem0_memory_history).
    assert (
        c.put(
            f"/api/v1/chat/memories/{m1['id']}", json={"text": CANARY_ALICE + " edited"}, headers=ha
        ).status_code
        == 200
    )
    _add(c, CANARY_BOB, hb)
    _add(c, "Token memory that must survive purge", ht)

    # Non-admin (viewer and editor) -> 403.
    assert c.delete(f"/api/v1/admin/users/{ALICE}/memories", headers=ha).status_code == 403
    assert c.delete(f"/api/v1/admin/users/{ALICE}/memories", headers=hb).status_code == 403
    # Cross-tenant admin targeting Alice (not in their tenant) -> 404; unknown user -> 404.
    assert (
        c.delete(
            f"/api/v1/admin/users/{ALICE}/memories", headers=_jwt(CAROL_B, TENANT_B)
        ).status_code
        == 404
    )
    assert (
        c.delete("/api/v1/admin/users/u-does-not-exist/memories", headers=hadm).status_code == 404
    )

    # Admin purge succeeds and returns ONLY the count, never memory text.
    r = c.delete(f"/api/v1/admin/users/{ALICE}/memories", headers=hadm)
    assert r.status_code == 200 and r.json() == {"deleted": 2}
    assert CANARY_ALICE not in r.text and CANARY_ALICE_2 not in r.text

    # Alice's rows, revision history and session messages gone; Bob & token rows intact.
    with env.db.connection() as conn:
        assert (
            _one_val(
                conn,
                "SELECT count(*) FROM mem0_memories WHERE tenant_id=%s AND scope_user_id=%s",
                (TENANT_A, principal_key(TENANT_A, ALICE)),
            )
            == 0
        )
        for mid in (m1["id"], m2["id"]):
            assert (
                _one_val(
                    conn,
                    "SELECT count(*) FROM mem0_memory_history WHERE tenant_id=%s AND memory_id=%s",
                    (TENANT_A, mid),
                )
                == 0
            )
        assert (
            _one_val(
                conn,
                "SELECT count(*) FROM mem0_session_messages "
                "WHERE tenant_id=%s AND session_scope LIKE %s",
                (TENANT_A, f"%{principal_key(TENANT_A, ALICE)}%"),
            )
            == 0
        )
    assert c.get("/api/v1/chat/memories", headers=hb).json()["total"] == 1
    assert c.get("/api/v1/chat/memories", headers=ht).json()["total"] == 1

    # Audit event written with actor/target/count only and NO memory text.
    purge_evs = [
        e
        for e in env.audit_repo.list_events(TENANT_A, limit=100)
        if e.metadata.get("scope") == "memory_purge"
    ]
    assert len(purge_evs) == 1
    ev = purge_evs[0]
    assert ev.actor == ADMIN
    assert ev.record_id == ALICE and ev.record_kind == "user"
    assert ev.metadata["target_user_id"] == ALICE and ev.metadata["deleted_count"] == 2
    assert CANARY_ALICE not in ev.model_dump_json() and CANARY_ALICE_2 not in ev.model_dump_json()
    with env.db.connection() as conn:
        rows = conn.execute(
            "SELECT description, detail::text FROM document_activity WHERE tenant_id=%s",
            (TENANT_A,),
        ).fetchall()
    assert all(CANARY_ALICE not in str(r) and CANARY_ALICE_2 not in str(r) for r in rows)

    # /audit and admin user history responses never expose seeded memory canary text.
    for url in ("/api/v1/audit?limit=500", f"/api/v1/admin/users/{ALICE}/history"):
        resp = c.get(url, headers=hadm)
        assert resp.status_code == 200
        assert CANARY_ALICE not in resp.text and CANARY_ALICE_2 not in resp.text


# ---- Wave 1 Group 3: durable feedback, restore, restart/multi-worker and principal isolation ----


def _assert_pg_55439() -> None:
    assert ":55439/" in os.environ["DOKTOK_TEST_DATABASE_URL"]


def _seed_pg_turn_auto(
    store: PostgresLongTermMemoryStore,
    scope: str,
    mid: str,
    tid: str,
    row_id: str,
    text: str,
    category: str = "preference",
) -> None:
    from doktok_core.memory.service import message_turn_key

    vec = _HashEmbedder().embed([text])[0]
    store.vector_insert(
        TENANT_A,
        scope,
        [vec],
        [row_id],
        [
            {
                "data": text,
                "category": category,
                "origin": "auto",
                "turn_key": message_turn_key(scope, mid),
                "source_message_id": mid,
                "thread_id": tid,
                "superseded": False,
                "created_at": "2026-12-12T10:00:00+00:00",
            }
        ],
    )


def test_pg_durable_suppression_survives_restart_and_multiworker(env: Env) -> None:
    from doktok_core.memory.service import (
        MemoryStatusTracker,
        message_turn_key,
        schedule_turn_learning,
    )

    _assert_pg_55439()
    threads_repo = PostgresChatThreadRepository(env.db)
    th = threads_repo.create_thread(TENANT_A, "Alice thread", user_id=ALICE)
    m = threads_repo.append_message(
        TENANT_A, th.id, "assistant", "Grounded detailed answer [1]", user_id=ALICE
    )
    store1 = PostgresLongTermMemoryStore(env.db)
    scope_a = principal_key(TENANT_A, ALICE)
    _seed_pg_turn_auto(store1, scope_a, m.id, th.id, f"pg-a1-{uuid.uuid4().hex[:6]}", CANARY_ALICE)
    _seed_pg_turn_auto(
        store1, scope_a, m.id, th.id, f"pg-a2-{uuid.uuid4().hex[:6]}", CANARY_ALICE_2
    )

    r = env.client.post(
        "/api/v1/chat/memories/forget-turn", json={"message_id": m.id}, headers=_jwt(ALICE)
    )
    assert r.status_code == 200 and len(r.json()) == 2
    with env.db.connection() as conn:
        row = conn.execute(
            "SELECT rating, suppressed FROM chat_turn_feedback "
            "WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s",
            (TENANT_A, scope_a, m.id),
        ).fetchone()
        journal_cnt = _one_val(
            conn,
            "SELECT count(*) FROM chat_turn_memory_forgets "
            "WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s",
            (TENANT_A, scope_a, m.id),
        )
    assert row is not None and row[0] == "bad" and row[1] is True
    assert journal_cnt >= 1

    # Simulate backend restart + a second worker process with fresh RAM tracker and store instance.
    env.app.state._principal_memory_trackers = {}
    store2 = PostgresLongTermMemoryStore(env.db)

    class _CountingLLM:
        def __init__(self, on_extract: Any = None) -> None:
            self.calls = 0
            self.on_extract = on_extract

        def complete(self, prompt: str) -> str:
            self.calls += 1
            if self.on_extract is not None:
                self.on_extract()
            return '{"memory": [{"text": "Should never persist while suppressed durable fact"}]}'

    llm1 = _CountingLLM()
    tracker2 = MemoryStatusTracker()
    svc2 = Mem0LongTermMemoryService(
        store=store2, llm_factory=lambda: llm1, embedder=_HashEmbedder(), tracker=tracker2
    )
    tk = message_turn_key(scope_a, m.id)
    out = svc2.learn_from_turn(
        TENANT_A,
        ALICE,
        "What standing preference should I use?",
        "Use concise bullet answers.",
        source_message_id=m.id,
        turn_key=tk,
    )
    assert out == [] and llm1.calls == 0  # DB pre-extraction suppression blocks model call

    st_sched: list[str] = []
    st_result = schedule_turn_learning(
        svc2,
        tracker2,
        TENANT_A,
        ALICE,
        "What standing preference should I use?",
        "Use concise bullet answers.",
        th.id,
        source_message_id=m.id,
        turn_key=tk,
        status_writer=st_sched.append,
    )
    assert st_result == "suppressed" and st_sched == ["suppressed"] and llm1.calls == 0

    # Mid-run race: another worker flips DB suppression while this worker's extraction runs.
    store1.set_turn_suppression(TENANT_A, scope_a, m.id, False, thread_id=th.id)

    def _other_worker_not_good() -> None:
        store2.set_turn_suppression(TENANT_A, scope_a, m.id, True, thread_id=th.id)

    llm3 = _CountingLLM(on_extract=_other_worker_not_good)
    svc3 = Mem0LongTermMemoryService(
        store=PostgresLongTermMemoryStore(env.db),
        llm_factory=lambda: llm3,
        embedder=_HashEmbedder(),
        tracker=MemoryStatusTracker(),
    )
    out3 = svc3.learn_from_turn(
        TENANT_A,
        ALICE,
        "What standing preference should I use?",
        "Use concise bullet answers.",
        source_message_id=m.id,
        turn_key=tk,
    )
    assert out3 == [] and llm3.calls == 1
    live_left = store1.turn_items_by_message(TENANT_A, scope_a, m.id)
    assert live_left == []


def test_pg_principal_isolation_feedback_restore_and_identical_qa(env: Env) -> None:
    _assert_pg_55439()
    threads_repo = PostgresChatThreadRepository(env.db)
    th_a = threads_repo.create_thread(TENANT_A, "A", user_id=ALICE)
    th_b = threads_repo.create_thread(TENANT_A, "B", user_id=BOB)
    m_a = threads_repo.append_message(
        TENANT_A, th_a.id, "assistant", "Identical answer text [1]", user_id=ALICE
    )
    m_b = threads_repo.append_message(
        TENANT_A, th_b.id, "assistant", "Identical answer text [1]", user_id=BOB
    )
    threads_repo.set_message_learning_status(TENANT_A, m_a.id, "completed", user_id=ALICE)
    threads_repo.set_message_learning_status(TENANT_A, m_b.id, "completed", user_id=BOB)

    store = PostgresLongTermMemoryStore(env.db)
    scope_a, scope_b = principal_key(TENANT_A, ALICE), principal_key(TENANT_A, BOB)
    a_row = f"a-auto-{uuid.uuid4().hex[:6]}"
    b_row = f"b-auto-{uuid.uuid4().hex[:6]}"
    _seed_pg_turn_auto(store, scope_a, m_a.id, th_a.id, a_row, "Alice unique auto preference text")
    _seed_pg_turn_auto(store, scope_b, m_b.id, th_b.id, b_row, "Bob unique auto preference text")

    ha, hb = _jwt(ALICE), _jwt(BOB)
    # Bob cannot read/rate/forget/restore A's message; restore/unsuppress lift nothing of A's.
    assert (
        env.client.post(
            "/api/v1/chat/memories/turn-saves", json={"message_id": m_a.id}, headers=hb
        ).json()
        == []
    )
    assert (
        env.client.post(
            "/api/v1/chat/memories/turn-status", json={"message_id": m_a.id}, headers=hb
        ).status_code
        == 404
    )
    assert (
        env.client.post(
            "/api/v1/chat/memories/turn-rating",
            json={"message_id": m_a.id, "rating": "bad"},
            headers=hb,
        ).status_code
        == 404
    )
    assert (
        env.client.post(
            "/api/v1/chat/memories/forget-turn", json={"message_id": m_a.id}, headers=hb
        ).status_code
        == 404
    )

    # A forgets own message (passing also B's non-linked data cannot touch B).
    rf = env.client.post(
        "/api/v1/chat/memories/forget-turn",
        json={"message_id": m_a.id, "explicit_memory_ids": [b_row]},
        headers=ha,
    )
    assert rf.status_code == 200 and [m["id"] for m in rf.json()] == [a_row]
    assert store.is_message_turn_suppressed(TENANT_A, scope_a, m_a.id) is True
    assert store.vector_get(TENANT_A, b_row) is not None

    before_b_items = len(store.vector_list(TENANT_A, scope_b, top_k=50))
    assert (
        env.client.post(
            "/api/v1/chat/memories/restore-turn", json={"message_id": m_a.id}, headers=hb
        ).json()
        == []
    )
    assert env.client.post(
        "/api/v1/chat/memories/unsuppress-turn", json={"message_id": m_a.id}, headers=hb
    ).json() == {"ok": True}
    # User B un-suppressing own different message leaves A's suppression untouched.
    store.set_turn_suppression(TENANT_A, scope_b, m_b.id, True, thread_id=th_b.id)
    assert (
        env.client.post(
            "/api/v1/chat/memories/unsuppress-turn", json={"message_id": m_b.id}, headers=hb
        ).status_code
        == 200
    )
    assert store.is_message_turn_suppressed(TENANT_A, scope_a, m_a.id) is True
    assert store.is_message_turn_suppressed(TENANT_A, scope_b, m_b.id) is False
    assert len(store.vector_list(TENANT_A, scope_b, top_k=50)) == before_b_items

    # A's turn-saves never show B's items and vice versa on own messages.
    assert [
        x["id"]
        for x in env.client.post(
            "/api/v1/chat/memories/turn-saves", json={"message_id": m_b.id}, headers=hb
        ).json()
    ] == [b_row]
    assert (
        env.client.post(
            "/api/v1/chat/memories/turn-saves", json={"message_id": m_a.id}, headers=ha
        ).json()
        == []
    )

    # Cross-principal restore text-free audit rows check on document_activity.
    with env.db.connection() as conn:
        rows = conn.execute(
            "SELECT detail, description FROM document_activity "
            "WHERE tenant_id=%s AND event_type='chat.memory_deleted'",
            (TENANT_A,),
        ).fetchall()
    blob = json.dumps([[r[0], r[1]] for r in rows], default=str)
    assert "Alice unique auto preference text" not in blob
    assert "Bob unique auto preference text" not in blob
    assert "chat_not_good" in blob

    # Audit cleanup also remove feedback/journal in _clean runs after test.


def test_pg_forget_all_and_admin_purge_wipe_feedback_and_journal_rows(env: Env) -> None:
    _assert_pg_55439()
    threads_repo = PostgresChatThreadRepository(env.db)
    th_a = threads_repo.create_thread(TENANT_A, "A", user_id=ALICE)
    m_a = threads_repo.append_message(TENANT_A, th_a.id, "assistant", "Answer for A", user_id=ALICE)
    th_b = threads_repo.create_thread(TENANT_A, "B", user_id=BOB)
    m_b = threads_repo.append_message(TENANT_A, th_b.id, "assistant", "Answer for B", user_id=BOB)
    scope_a, scope_b = principal_key(TENANT_A, ALICE), principal_key(TENANT_A, BOB)
    store = PostgresLongTermMemoryStore(env.db)

    def _counts() -> tuple[tuple[int, int], tuple[int, int]]:
        with env.db.connection() as conn:
            a_fb = _one_val(
                conn,
                "SELECT count(*) FROM chat_turn_feedback WHERE tenant_id=%s AND scope_user_id=%s",
                (TENANT_A, scope_a),
            )
            a_j = _one_val(
                conn,
                "SELECT count(*) FROM chat_turn_memory_forgets "
                "WHERE tenant_id=%s AND scope_user_id=%s",
                (TENANT_A, scope_a),
            )
            b_fb = _one_val(
                conn,
                "SELECT count(*) FROM chat_turn_feedback WHERE tenant_id=%s AND scope_user_id=%s",
                (TENANT_A, scope_b),
            )
            b_j = _one_val(
                conn,
                "SELECT count(*) FROM chat_turn_memory_forgets "
                "WHERE tenant_id=%s AND scope_user_id=%s",
                (TENANT_A, scope_b),
            )
        return (a_fb, a_j), (b_fb, b_j)

    ha, hb = _jwt(ALICE), _jwt(BOB)
    for _ in range(2):
        assert (
            env.client.post(
                "/api/v1/chat/memories/forget-turn", json={"message_id": m_a.id}, headers=ha
            ).status_code
            == 200
        )
    assert (
        env.client.post(
            "/api/v1/chat/memories/forget-turn", json={"message_id": m_b.id}, headers=hb
        ).status_code
        == 200
    )
    a_before, b_before = _counts()
    assert a_before[0] >= 1 and a_before[1] >= 1 and b_before[0] >= 1

    # Self forget-all wipes only caller's feedback + journal pools.
    assert env.client.delete("/api/v1/chat/memories", headers=ha).status_code == 204
    a_after, b_after = _counts()
    assert a_after == (0, 0) and b_after == b_before
    assert store.is_message_turn_suppressed(TENANT_A, scope_a, m_a.id) is False

    # Re-create Alice feedback/journal and wipe via admin purge endpoint.
    assert (
        env.client.post(
            "/api/v1/chat/memories/forget-turn", json={"message_id": m_a.id}, headers=ha
        ).status_code
        == 200
    )
    a_mid, _ = _counts()
    assert a_mid[0] >= 1 and a_mid[1] >= 1
    rp = env.client.delete(f"/api/v1/admin/users/{ALICE}/memories", headers=_jwt(ADMIN))
    assert rp.status_code == 200
    a_final, b_final = _counts()
    assert a_final == (0, 0) and b_final == b_before


def test_pg_concurrent_double_restore_turn_endpoints_idempotent(env: Env) -> None:
    from concurrent.futures import ThreadPoolExecutor

    _assert_pg_55439()
    threads_repo = PostgresChatThreadRepository(env.db)
    th = threads_repo.create_thread(TENANT_A, "Concurrent restore", user_id=ALICE)
    m = threads_repo.append_message(
        TENANT_A, th.id, "assistant", "Concurrent test answer", user_id=ALICE
    )
    scope_a = principal_key(TENANT_A, ALICE)
    store = PostgresLongTermMemoryStore(env.db)
    _seed_pg_turn_auto(
        store, scope_a, m.id, th.id, f"cr-auto-{uuid.uuid4().hex[:6]}", "Concurrent auto fact text"
    )
    from doktok_core.memory.service import message_turn_key

    exp_c = env.msvc.add_explicit(
        TENANT_A, ALICE, "Concurrent explicit fact text", category="explicit"
    )
    store.link_turn_explicit_items(
        TENANT_A, scope_a, [exp_c.id], m.id, message_turn_key(scope_a, m.id)
    )

    ha = _jwt(ALICE)
    rf = env.client.post(
        "/api/v1/chat/memories/forget-turn",
        json={"message_id": m.id, "explicit_memory_ids": [exp_c.id]},
        headers=ha,
    )
    assert rf.status_code == 200 and len(rf.json()) == 2

    def _restore_once(_i: int) -> tuple[int, list[str]]:
        resp = env.client.post(
            "/api/v1/chat/memories/restore-turn",
            json={"message_id": m.id, "previous_rating": "good"},
            headers=ha,
        )
        data = resp.json()
        return resp.status_code, sorted(str(m["id"]) for m in data)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_restore_once, range(8)))

    assert all(status == 200 for status, _ids in results)
    id_sets = {tuple(ids) for _s, ids in results}
    assert len(id_sets) == 1
    restored_ids = list(next(iter(id_sets)))
    assert len(restored_ids) == 2
    assert store.is_message_turn_suppressed(TENANT_A, scope_a, m.id) is False

    with env.db.connection() as conn:
        live_cnt = _one_val(
            conn,
            "SELECT count(*) FROM mem0_memories WHERE tenant_id=%s AND scope_user_id=%s",
            (TENANT_A, scope_a),
        )
        add_hist = conn.execute(
            "SELECT memory_id, count(*) FROM mem0_memory_history "
            "WHERE tenant_id=%s AND memory_id = ANY(%s::text[]) AND event='ADD' "
            "GROUP BY memory_id",
            (TENANT_A, restored_ids),
        ).fetchall()
        fb_row = conn.execute(
            "SELECT rating, suppressed FROM chat_turn_feedback "
            "WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s",
            (TENANT_A, scope_a, m.id),
        ).fetchone()
    assert fb_row is not None
    rating, suppressed = fb_row
    assert live_cnt == 2  # restored once each, zero duplicates despite 8 concurrent calls
    assert len(add_hist) == 2 and all(cnt == 1 for _mid, cnt in add_hist)
    assert rating == "good" and suppressed is False

    # Sequential double-click Undo also returns same IDs and adds nothing.
    seq2 = env.client.post(
        "/api/v1/chat/memories/restore-turn",
        json={"message_id": m.id, "previous_rating": "good"},
        headers=ha,
    )
    assert seq2.status_code == 200 and sorted(x["id"] for x in seq2.json()) == restored_ids
