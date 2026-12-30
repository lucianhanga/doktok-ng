from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import (
    AuditLogRepository,
    DocumentFavoriteRepository,
    DocumentRepository,
)
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_storage_postgres import (
    Database,
    PostgresDocumentFavoriteRepository,
    PostgresDocumentRepository,
    migrate,
)
from fastapi.testclient import TestClient

PG_DSN = os.environ.get("DOKTOK_TEST_DATABASE_URL") or os.environ.get("DOKTOK_DATABASE_URL") or ""
TENANT_A = "test-fav-api-a"
TENANT_B = "test-fav-api-b"
AUTH_A = {"Authorization": "Bearer tok-fav-api-a"}
AUTH_B = {"Authorization": "Bearer tok-fav-api-b"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def pg_client(tmp_path: Path) -> Iterator[tuple[TestClient, PostgresDocumentRepository]]:
    if not PG_DSN:
        pytest.skip("DOKTOK_TEST_DATABASE_URL not set")
    try:
        with psycopg.connect(PG_DSN, connect_timeout=2):
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"test Postgres not reachable: {exc}")
    db = Database(PG_DSN)
    migrate(db)
    doc_repo = PostgresDocumentRepository(db)
    fav_repo = PostgresDocumentFavoriteRepository(db)
    registry = build_registry()
    registry.register(DocumentRepository, doc_repo)  # type: ignore[type-abstract]
    registry.register(DocumentFavoriteRepository, fav_repo)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens={"tok-fav-api-a": TENANT_A, "tok-fav-api-b": TENANT_B},
        files_root=str(tmp_path),
        _env_file=None,
    )
    app = create_app(settings=settings, registry=registry)
    app.state.database = db
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield client, doc_repo
    finally:
        with db.connection() as conn:
            conn.execute(
                "DELETE FROM user_document_favorites WHERE tenant_id IN (%s, %s)",
                (TENANT_A, TENANT_B),
            )
            conn.execute("DELETE FROM documents WHERE tenant_id IN (%s, %s)", (TENANT_A, TENANT_B))
        db.close()


def _add_doc(doc_repo: PostgresDocumentRepository, tenant_id: str, title: str) -> str:
    did = uuid.uuid4().hex
    doc_repo.add(
        Document(
            id=did,
            tenant_id=tenant_id,
            sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
            original_filename=f"{title}.pdf",
            title=title,
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    return did


def test_bulk_favorites_and_list_sidecar_scoped_per_caller(
    pg_client: tuple[TestClient, PostgresDocumentRepository],
) -> None:
    client, doc_repo = pg_client
    d1 = _add_doc(doc_repo, TENANT_A, "Alpha doc")
    d2 = _add_doc(doc_repo, TENANT_A, "Beta doc")

    r = client.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": [d1, d2], "favorite": True},
        headers=AUTH_A,
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated"] == 2

    listed = client.get("/api/v1/documents", headers=AUTH_A).json()
    assert sorted(listed["favorites"]) == sorted([d1, d2])

    # Other tenant does not see caller A's favorites and cannot favorite A's ids
    listed_b = client.get("/api/v1/documents", headers=AUTH_B).json()
    assert listed_b["favorites"] == []
    cross = client.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": [d1], "favorite": True},
        headers=AUTH_B,
    )
    assert cross.status_code == 200 and cross.json()["updated"] == 0

    # Unfavorite d1
    unfav = client.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": [d1], "favorite": False},
        headers=AUTH_A,
    )
    assert unfav.status_code == 200 and unfav.json()["updated"] == 1
    listed2 = client.get("/api/v1/documents", headers=AUTH_A).json()
    assert listed2["favorites"] == [d2]


def test_favorites_list_endpoints_return_items_in_favorites_order(
    pg_client: tuple[TestClient, PostgresDocumentRepository],
) -> None:
    client, doc_repo = pg_client
    d1 = _add_doc(doc_repo, TENANT_A, "Fav first")
    d2 = _add_doc(doc_repo, TENANT_A, "Fav second")
    assert (
        client.post(
            "/api/v1/documents/favorites:bulk",
            json={"document_ids": [d1], "favorite": True},
            headers=AUTH_A,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/documents/favorites:bulk",
            json={"document_ids": [d2], "favorite": True},
            headers=AUTH_A,
        ).status_code
        == 200
    )

    ids = client.get("/api/v1/documents/favorites/ids", headers=AUTH_A).json()["document_ids"]
    assert ids == [d2, d1]

    page = client.get("/api/v1/documents/favorites", headers=AUTH_A)
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["total"] == 2
    assert [it["id"] for it in body["items"]] == [d2, d1]

    other = client.get("/api/v1/documents/favorites/ids", headers=AUTH_B).json()["document_ids"]
    assert other == []
