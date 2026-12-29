"""Real-Postgres tests for POST /api/v1/me/history/searches/restore (#1262)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from doktok_api.dependencies import get_search_history_repository
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, Retriever, TenantRegistry
from doktok_contracts.schemas import SearchHit, Tenant, User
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
from fastapi.testclient import TestClient

DSN = (
    os.environ.get("DOKTOK_TEST_DATABASE_URL")
    or os.environ.get("DOKTOK_DATABASE_URL")
    or "postgresql://doktok:doktok@127.0.0.1:5529/doktok"  # pragma: allowlist secret
)
JWT_SECRET = "restore-history-test-secret-32bytes"  # pragma: allowlist secret
STATIC_TOKENS = {"op-static-token": "test-restore-a"}
TENANT_A = "test-restore-a"
RESTORE_URL = "/api/v1/me/history/searches/restore"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


class FakeRetriever:
    def search(
        self,
        tenant_id: str,
        query: str,
        limit: int = 10,
        *,
        filters: Any = None,
    ) -> list[SearchHit]:
        return [
            SearchHit(
                document_id="doc-restore",
                chunk_id="chunk-restore",
                original_filename="invoice.pdf",
                title="Invoice",
                page_start=1,
                page_end=1,
                snippet="invoice total 42",
                score=0.9,
            )
        ]


def _jwt(user_id: str) -> dict[str, str]:
    token = issue_access_token(
        tenant_id=TENANT_A, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


def _clean(database: Database) -> None:
    with database.connection() as conn:
        conn.execute("DELETE FROM user_search_history WHERE tenant_id = %s", (TENANT_A,))
        conn.execute("DELETE FROM users WHERE tenant_id = %s", (TENANT_A,))
        conn.execute("DELETE FROM tenants WHERE id = %s", (TENANT_A,))


@pytest.fixture
def client() -> Iterator[TestClient]:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"scratch postgres not reachable: {exc}")
    database = Database(DSN)
    migrate(database)
    _clean(database)

    registry_pg = PostgresTenantRegistry(database)
    registry_pg.create_tenant(Tenant(id=TENANT_A, name="Restore Tenant A"))
    for user_id, email in [("u-alice", "alice@restore.test"), ("u-bob", "bob@restore.test")]:
        registry_pg.create_user(User(id=user_id, tenant_id=TENANT_A, email=email, role="viewer"))

    repo = PostgresSearchHistoryRepository(database)
    registry = build_registry()
    registry.register(TenantRegistry, registry_pg)  # type: ignore[type-abstract]
    registry.register(Retriever, FakeRetriever())  # type: ignore[type-abstract]
    audit_repo = PostgresAuditLogRepository(database)
    registry.register(AuditLogRepository, audit_repo)  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens=STATIC_TOKENS,
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    app.dependency_overrides[get_search_history_repository] = lambda: repo
    with TestClient(app) as test_client:
        yield test_client
    _clean(database)
    database.close()


def test_restore_deleted_searches_with_filters_and_counts(client: TestClient) -> None:
    auth = _jwt("u-alice")
    assert (
        client.get(
            "/api/v1/search?q=invoice+total&category=invoice&record=true", headers=auth
        ).status_code
        == 200
    )
    assert client.get("/api/v1/search?q=lease+renewal&record=true", headers=auth).status_code == 200
    before = client.get("/api/v1/me/history", headers=auth).json()["searches"]
    assert len(before) == 2

    assert client.delete("/api/v1/me/history/searches", headers=auth).json() == {"deleted": 2}
    assert client.get("/api/v1/me/history", headers=auth).json()["searches"] == []

    payload = {
        "items": [
            {
                "query": s["query"],
                "filters": s["filters"],
                "result_count": s["result_count"],
                "created_at": s["created_at"],
            }
            for s in before
        ]
    }
    restored = client.post(RESTORE_URL, json=payload, headers=auth)
    assert restored.status_code == 200
    assert restored.json() == {"restored": 2}

    after = client.get("/api/v1/me/history?limit=50", headers=auth).json()["searches"]
    assert len(after) == 2
    expected = {(s["query"], str(s["filters"]), s["result_count"]) for s in before}
    actual = {(s["query"], str(s["filters"]), s["result_count"]) for s in after}
    assert actual == expected
    assert sorted(s["query"] for s in after) == ["invoice total", "lease renewal"]
    by_query = {s["query"]: s for s in after}
    assert by_query["invoice total"]["filters"] == {"category": "invoice"}
    assert by_query["invoice total"]["result_count"] == 1


def test_restore_is_scoped_to_caller_and_requires_user(client: TestClient) -> None:
    alice = _jwt("u-alice")
    bob = _jwt("u-bob")
    op = {"Authorization": "Bearer op-static-token"}

    assert client.post(RESTORE_URL, json={"items": [{"query": "anon"}]}).status_code == 401
    assert (
        client.post(RESTORE_URL, json={"items": [{"query": "op"}]}, headers=op).status_code == 403
    )

    payload = {
        "items": [{"query": "bob-restored", "filters": {"category": "legal"}, "user_id": "u-alice"}]
    }
    r = client.post(RESTORE_URL, json=payload, headers=bob)
    assert r.status_code == 200 and r.json() == {"restored": 1}
    assert client.get("/api/v1/me/history", headers=alice).json()["searches"] == []
    bob_items = client.get("/api/v1/me/history", headers=bob).json()["searches"]
    assert [(s["query"], s["filters"]) for s in bob_items] == [
        ("bob-restored", {"category": "legal"})
    ]


def test_restore_rejects_invalid_payloads(client: TestClient) -> None:
    auth = _jwt("u-alice")
    bad_payloads = [
        {"items": [{"query": f"q{i}"} for i in range(251)]},
        {"items": [{"query": "x" * 301}]},
        {"items": [{"query": "   "}]},
        {"items": [{"query": "ok", "result_count": -1}]},
        {"items": [{"query": "ok", "filters": "not-a-dict"}]},
        {"items": [{"query": "ok", "filters": {"blob": "x" * 4100}}]},
    ]
    for payload in bad_payloads:
        r = client.post(RESTORE_URL, json=payload, headers=auth)
        assert r.status_code == 422, (r.status_code, payload)
    assert client.get("/api/v1/me/history", headers=auth).json()["searches"] == []
