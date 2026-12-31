"""Real-Postgres integration tests for per-user search & activity history (#1203).

Runs only against DOKTOK_TEST_DATABASE_URL (scratch Postgres). Covers fresh/existing migration,
search recording gates, retention cap, per-user isolation, RBAC roles on admin history, cross-tenant
rules, audit metadata (no query text), and chat-thread metadata privacy (no message bodies).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from doktok_api.dependencies import (
    get_search_history_provider,
    get_search_history_repository,
    history_principal,
)
from doktok_api.main import create_app
from doktok_api.routers.search import sanitize_search_filters
from doktok_contracts.ports import AuditLogRepository, Retriever, TenantRegistry
from doktok_contracts.schemas import (
    AuditEventType,
    SearchHit,
    Tenant,
    TenantContext,
    User,
)
from doktok_core.audit.logger import record_activity
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.sessions import issue_access_token
from doktok_storage_postgres import (
    Database,
    PostgresAuditLogRepository,
    PostgresSearchHistoryRepository,
    PostgresTenantRegistry,
    migrate,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

DSN = (
    os.environ.get("DOKTOK_TEST_DATABASE_URL")
    or os.environ.get("DOKTOK_DATABASE_URL")
    or "postgresql://doktok:doktok@127.0.0.1:5517/doktok"  # pragma: allowlist secret
)
JWT_SECRET = "user-history-pg-test-secret-32-bytes-long"  # pragma: allowlist secret
STATIC_TOKENS = {"op-static-token": "test-hist-a"}
TENANT_A = "test-hist-a"
TENANT_B = "test-hist-b"
MIGRATION_NAME = "0075_user_search_history.sql"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _clean(database: Database) -> None:
    with database.connection() as conn:
        for table in (
            "user_search_history",
            "document_activity",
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
                sql.SQL("DELETE FROM {} WHERE {} LIKE 'test-hist%'").format(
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


def test_migration_applies_fresh_from_scratch_and_on_existing_db() -> None:
    admin = Database(DSN, min_size=1, max_size=2)
    tmp_name = f"test_hist_mig_{uuid.uuid4().hex[:10]}"
    try:
        with admin.connection() as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(tmp_name)))
        tmp_dsn = make_conninfo(DSN, dbname=tmp_name)
        fresh = Database(tmp_dsn, min_size=1, max_size=2)
        try:
            applied = migrate(fresh)
            assert MIGRATION_NAME in applied
            # Second migrate() on an already-migrated DB is a clean no-op.
            assert migrate(fresh) == []
            # Re-applying 0075 DDL itself is idempotent (IF NOT EXISTS).
            migration_sql = (
                Path(__file__).resolve().parents[3] / "storage/postgres/migrations" / MIGRATION_NAME
            ).read_text(encoding="utf-8")
            with fresh.connection() as conn:
                conn.execute(migration_sql)
                indexes = conn.execute(
                    "SELECT indexname FROM pg_indexes WHERE tablename='user_search_history'"
                ).fetchall()
                index_names = {r[0] for r in indexes}
                assert "idx_user_search_history_principal_time" in index_names
                assert "idx_user_search_history_tenant_user" in index_names
                cols = conn.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name='user_search_history'"
                ).fetchall()
                assert {r[0] for r in cols} == {
                    "id",
                    "tenant_id",
                    "user_id",
                    "query",
                    "filters",
                    "result_count",
                    "created_at",
                }
        finally:
            fresh.close()
    finally:
        with admin.connection() as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(tmp_name))
            )
        admin.close()


class FakeRetriever:
    def __init__(self) -> None:
        self.hits: list[SearchHit] = [
            SearchHit(
                document_id="doc-1",
                chunk_id="chunk-1",
                original_filename="invoice.pdf",
                title="Invoice",
                page_start=1,
                page_end=1,
                snippet="invoice total 42",
                score=0.9,
            )
        ]
        self.calls: list[tuple[str, str, int]] = []

    def search(
        self,
        tenant_id: str,
        query: str,
        limit: int = 10,
        *,
        filters: Any = None,
    ) -> list[SearchHit]:
        self.calls.append((tenant_id, query, limit))
        return self.hits


def _jwt(user_id: str, tenant_id: str = TENANT_A) -> dict[str, str]:
    token = issue_access_token(
        tenant_id=tenant_id, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


class Env:
    def __init__(
        self,
        app: FastAPI,
        client: TestClient,
        db: Database,
        repo: PostgresSearchHistoryRepository,
        retriever: FakeRetriever,
    ) -> None:
        self.app = app
        self.client = client
        self.db = db
        self.repo = repo
        self.retriever = retriever


@pytest.fixture
def env(db: Database) -> Iterator[Env]:
    from doktok_storage_postgres import PostgresChatThreadRepository

    registry_pg = PostgresTenantRegistry(db)
    registry_pg.create_tenant(Tenant(id=TENANT_A, name="Hist Tenant A"))
    registry_pg.create_tenant(Tenant(id=TENANT_B, name="Hist Tenant B"))
    users = [
        User(id="u-alice", tenant_id=TENANT_A, email="alice@hista.test", role="viewer"),
        User(id="u-bob", tenant_id=TENANT_A, email="bob@hista.test", role="editor"),
        User(id="u-admin", tenant_id=TENANT_A, email="admin@hista.test", role="admin"),
        User(id="u-charlie", tenant_id=TENANT_B, email="charlie@histb.test", role="admin"),
    ]
    for u in users:
        registry_pg.create_user(u)

    audit_repo = PostgresAuditLogRepository(db)
    # Viewed document events for alice & bob in tenant A, plus one for charlie in tenant B.
    for actor, tenant_id, doc_id, title in [
        ("u-alice", TENANT_A, "doc-a1", "Alice Invoice"),
        ("u-alice", TENANT_A, "doc-a2", "Alice Contract"),
        ("u-bob", TENANT_A, "doc-b1", "Bob Secret Doc"),
        ("u-charlie", TENANT_B, "doc-c1", "Charlie Tenant B Doc"),
    ]:
        record_activity(
            audit_repo,
            tenant_id,
            AuditEventType.DOCUMENT_VIEWED,
            actor=actor,
            actor_kind="user",
            document_id=doc_id,
            doc_title=title,
        )

    threads_repo = PostgresChatThreadRepository(db)
    t_alice = threads_repo.create_thread(TENANT_A, "Alice thread title", user_id="u-alice")
    threads_repo.append_message(
        TENANT_A, t_alice.id, "user", "SECRET_MESSAGE_BODY_ALICE_9911", user_id="u-alice"
    )
    threads_repo.append_message(
        TENANT_A,
        t_alice.id,
        "assistant",
        "SECRET_ASSISTANT_BODY_8822",
        user_id="u-alice",
        is_admin=True,
    )
    threads_repo.create_thread(TENANT_A, "Bob thread title", user_id="u-bob")
    threads_repo.create_thread(TENANT_A, "Legacy unowned thread", user_id=None)

    retriever = FakeRetriever()
    repo = PostgresSearchHistoryRepository(db)
    registry = build_registry()
    registry.register(TenantRegistry, registry_pg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit_repo)  # type: ignore[type-abstract]
    registry.register(Retriever, retriever)  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens=STATIC_TOKENS,
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    app.dependency_overrides[get_search_history_repository] = lambda: repo
    app.dependency_overrides[get_search_history_provider] = lambda: lambda: repo
    with TestClient(app) as client:
        yield Env(app, client, db, repo, retriever)


def test_principal_key_rule() -> None:
    assert history_principal(TenantContext(tenant_id="t", user_id="u1")) == "u1"
    assert history_principal(TenantContext(tenant_id="t", user_id=None)) is None
    token_ctx = TenantContext(tenant_id="t", user_id=None)
    token_ctx.__dict__["token_id"] = "tok-9"
    assert history_principal(token_ctx) == "token:tok-9"


def test_search_recording_gates_and_validation(env: Env) -> None:
    a = _jwt("u-alice")
    # Default record=True for direct API calls with a user principal.
    r = env.client.get("/api/v1/search", params={"q": "invoice total"}, headers=a)
    assert r.status_code == 200
    assert len(r.json()) == 1
    items = env.client.get("/api/v1/me/history", headers=a).json()["searches"]
    assert len(items) == 1
    assert items[0]["query"] == "invoice total"
    assert items[0]["result_count"] == 1
    assert items[0]["filters"] == {}

    # record=false (autocomplete/typeahead) is NOT recorded.
    assert env.client.get("/api/v1/search?q=typeahead&record=false", headers=a).status_code == 200
    # incognito=true overrides default record=true.
    assert (
        env.client.get("/api/v1/search?q=secret+incognito&incognito=true", headers=a).status_code
        == 200
    )
    # Blank query is never recorded even though min_length=1 passes.
    assert env.client.get("/api/v1/search?q=%20%20", headers=a).status_code == 200
    # Queries over 300 chars still execute (endpoint allows up to 500) but are not stored.
    long_q = "x" * 301
    assert env.client.get("/api/v1/search", params={"q": long_q}, headers=a).status_code == 200
    # Exactly 300 chars IS recorded.
    exact_q = "y" * 300
    assert env.client.get("/api/v1/search", params={"q": exact_q}, headers=a).status_code == 200

    queries = [
        s["query"]
        for s in env.client.get("/api/v1/me/history?limit=50", headers=a).json()["searches"]
    ]
    assert "typeahead" not in queries
    assert "secret incognito" not in queries
    assert "   " not in queries
    assert long_q not in queries
    assert exact_q in queries
    assert len(queries) == 2

    # Known filter params recorded with sanitized keys/values.
    r = env.client.get(
        "/api/v1/search?q=filtered&category=invoice&date_from=2026-01-01&date_to=2026-03-31",
        headers=a,
    )
    assert r.status_code == 200
    top = env.client.get("/api/v1/me/history", headers=a).json()["searches"][0]
    assert top["filters"] == {
        "category": "invoice",
        "date_from": "2026-01-01",
        "date_to": "2026-03-31",
    }
    assert sanitize_search_filters(
        {"category": "invoice", "evil_key": "bad", "query": "other", "extra": 123}
    ) == {"category": "invoice"}


def test_search_failure_tolerance_and_operator_skip(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> PostgresSearchHistoryRepository:
        raise RuntimeError("db down")

    env.app.dependency_overrides[get_search_history_provider] = lambda: boom
    r = env.client.get("/api/v1/search?q=resilient", headers=_jwt("u-alice"))
    assert r.status_code == 200
    assert r.json()[0]["document_id"] == "doc-1"
    env.app.dependency_overrides[get_search_history_provider] = lambda: lambda: env.repo

    # Pure operator static token (no user_id): search works, no history row recorded.
    op = {"Authorization": "Bearer op-static-token"}
    assert env.client.get("/api/v1/search?q=op-query", headers=op).status_code == 200
    assert env.repo.count_searches(TENANT_A, TENANT_A) == 0
    assert env.repo.count_searches(TENANT_A, "op-static-token") == 0


def test_me_history_auth_isolation_pagination_and_delete(env: Env) -> None:
    a = _jwt("u-alice")
    b = _jwt("u-bob")
    assert env.client.get("/api/v1/me/history").status_code == 401
    # Non-user operator token rejected with 403 on /me/history.
    op = {"Authorization": "Bearer op-static-token"}
    assert env.client.get("/api/v1/me/history", headers=op).status_code == 403
    assert env.client.delete("/api/v1/me/history/searches", headers=op).status_code == 403

    for i in range(3):
        env.client.get(f"/api/v1/search?q=alice-q{i}", headers=a)
    env.client.get("/api/v1/search?q=bob-q0", headers=b)

    ha = env.client.get("/api/v1/me/history?limit=2&offset=0", headers=a).json()
    assert [s["query"] for s in ha["searches"]] == ["alice-q2", "alice-q1"]
    page2 = env.client.get("/api/v1/me/history?limit=2&offset=2", headers=a).json()
    assert [s["query"] for s in page2["searches"]] == ["alice-q0"]
    # Recent viewed documents from document_activity for actor=alice only.
    docs_a = {d["document_id"] for d in ha["recent_documents"]}
    assert docs_a == {"doc-a1", "doc-a2"}
    assert all("title" in d and "occurred_at" in d for d in ha["recent_documents"])
    # Recent threads metadata: alice's thread only (not bob's, not legacy unowned).
    assert [t["title"] for t in ha["recent_threads"]] == ["Alice thread title"]
    assert ha["recent_threads"][0]["message_count"] == 2
    assert "SECRET_" not in str(ha)

    hb = env.client.get("/api/v1/me/history", headers=b).json()
    assert [s["query"] for s in hb["searches"]] == ["bob-q0"]
    assert {d["document_id"] for d in hb["recent_documents"]} == {"doc-b1"}

    alice_entry_id = ha["searches"][0]["id"]
    # Bob cannot delete Alice's row -> 404, Alice's row remains.
    assert (
        env.client.delete(f"/api/v1/me/history/searches/{alice_entry_id}", headers=b).status_code
        == 404
    )
    # Owner deletes it -> deleted:1.
    r = env.client.delete(f"/api/v1/me/history/searches/{alice_entry_id}", headers=a)
    assert r.status_code == 200
    assert r.json() == {"deleted": 1}
    # Deleting a nonexistent row -> 404.
    assert (
        env.client.delete(f"/api/v1/me/history/searches/{alice_entry_id}", headers=a).status_code
        == 404
    )

    # Bob clear-all only clears Bob's rows.
    rb = env.client.delete("/api/v1/me/history/searches", headers=b)
    assert rb.status_code == 200
    assert rb.json() == {"deleted": 1}
    assert env.client.get("/api/v1/me/history", headers=b).json()["searches"] == []
    assert len(env.client.get("/api/v1/me/history", headers=a).json()["searches"]) == 2


def test_admin_history_roles_cross_tenant_and_audit_privacy(env: Env) -> None:
    alice = _jwt("u-alice")
    admin = _jwt("u-admin")
    bob = _jwt("u-bob")
    charlie_admin = _jwt("u-charlie", TENANT_B)

    private_q = "alice-confidential-salary-12345"
    env.client.get(f"/api/v1/search?q={private_q}", headers=alice)
    env.client.get("/api/v1/search?q=alice-second", headers=alice)
    env.client.get("/api/v1/search?q=bob-only-query", headers=bob)
    env.client.get("/api/v1/search?q=charlie-query", headers=charlie_admin)

    # Admin can read target user's searches, viewed docs, and thread metadata.
    r = env.client.get("/api/v1/admin/users/u-alice/history?limit=30&offset=0", headers=admin)
    assert r.status_code == 200
    data = r.json()
    assert {s["query"] for s in data["searches"]} == {private_q, "alice-second"}
    assert {d["document_id"] for d in data["recent_documents"]} == {"doc-a1", "doc-a2"}
    assert len(data["recent_threads"]) == 1
    thread = data["recent_threads"][0]
    assert set(thread.keys()) == {"id", "title", "updated_at", "message_count"}
    assert thread["message_count"] == 2
    assert "SECRET_MESSAGE_BODY_ALICE_9911" not in r.text
    assert "SECRET_ASSISTANT_BODY_8822" not in r.text
    assert "preview" not in thread

    # Non-admin roles (viewer, editor) are 403 on GET and DELETE admin history endpoints.
    for creds in (alice, bob):
        assert env.client.get("/api/v1/admin/users/u-bob/history", headers=creds).status_code == 403
        assert (
            env.client.delete(
                "/api/v1/admin/users/u-bob/history/searches", headers=creds
            ).status_code
            == 403
        )
        some_id = data["searches"][0]["id"]
        assert (
            env.client.delete(
                f"/api/v1/admin/users/u-alice/history/searches/{some_id}", headers=creds
            ).status_code
            == 403
        )
    assert env.client.get("/api/v1/admin/users/u-alice/history").status_code == 401

    # Cross-tenant rules mirror admin.py: target user must exist in the admin's own tenant.
    assert env.client.get("/api/v1/admin/users/u-charlie/history", headers=admin).status_code == 404
    assert (
        env.client.delete(
            "/api/v1/admin/users/u-charlie/history/searches", headers=admin
        ).status_code
        == 404
    )
    assert (
        env.client.get("/api/v1/admin/users/u-alice/history", headers=charlie_admin).status_code
        == 404
    )
    assert (
        env.client.delete(
            "/api/v1/admin/users/u-alice/history/searches", headers=charlie_admin
        ).status_code
        == 404
    )
    assert (
        env.client.get("/api/v1/admin/users/no-such-user/history", headers=admin).status_code == 404
    )

    # Admin deletes one entry of Alice; non-owner row is never touched and 404 on repeat delete.
    target_entry = next(s for s in data["searches"] if s["query"] == "alice-second")
    rd = env.client.delete(
        f"/api/v1/admin/users/u-alice/history/searches/{target_entry['id']}", headers=admin
    )
    assert rd.status_code == 200 and rd.json() == {"deleted": 1}
    assert (
        env.client.delete(
            f"/api/v1/admin/users/u-alice/history/searches/{target_entry['id']}", headers=admin
        ).status_code
        == 404
    )

    # Admin clear-all for Alice only, with audit metadata (no query text in details/description).
    rc = env.client.delete("/api/v1/admin/users/u-alice/history/searches", headers=admin)
    assert rc.status_code == 200 and rc.json() == {"deleted": 1}
    assert (
        env.client.get("/api/v1/admin/users/u-alice/history", headers=admin).json()["searches"]
        == []
    )
    # Bob and Charlie untouched.
    assert (
        len(env.client.get("/api/v1/admin/users/u-bob/history", headers=admin).json()["searches"])
        == 1
    )
    assert (
        len(
            env.client.get("/api/v1/admin/users/u-charlie/history", headers=charlie_admin).json()[
                "searches"
            ]
        )
        == 1
    )

    with env.db.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        rows = cur.execute(
            "SELECT actor, description, detail FROM document_activity "
            "WHERE tenant_id=%s AND event_type=%s ORDER BY occurred_at",
            (TENANT_A, AuditEventType.USER_HISTORY_CLEARED.value),
        ).fetchall()
    assert len(rows) == 2
    for row in rows:
        assert row["actor"] == "u-admin"
        assert row["detail"]["target_user_id"] == "u-alice"
        assert "query" not in row["detail"]
        assert private_q not in str(row["detail"]) + row["description"]
    counts = sorted(row["detail"]["deleted_count"] for row in rows)
    assert counts == [1, 1]


def test_retention_cap_and_explicit_prune(db: Database) -> None:
    repo = PostgresSearchHistoryRepository(db)
    # Direct small-cap prune check on pre-seeded rows.
    for i in range(12):
        repo.record_search(TENANT_A, "u-cap-small", f"small-{i}", cap=100)
    deleted = repo.prune(TENANT_A, "u-cap-small", cap=5)
    assert deleted == 7
    assert [r.query for r in repo.list_searches(TENANT_A, "u-cap-small", limit=50)] == [
        f"small-{i}" for i in range(11, 6, -1)
    ]

    # Default cap=200 enforced deterministically on insert, isolated per principal.
    for i in range(205):
        repo.record_search(TENANT_A, "u-cap", f"q-{i:03d}", cap=200)
    assert repo.count_searches(TENANT_A, "u-cap") == 200
    newest = repo.list_searches(TENANT_A, "u-cap", limit=5)
    assert [r.query for r in newest] == [f"q-{i:03d}" for i in range(204, 199, -1)]
    # User B's rows are not affected by pruning user A.
    repo.record_search(TENANT_A, "u-cap-other", "other-user-row")
    assert repo.count_searches(TENANT_A, "u-cap-other") == 1
