"""Per-user favorite document listing endpoints (#1371):

GET /api/v1/documents/favorites/ids and GET /api/v1/documents/favorites return the principal's
user_document_favorites rows (most recently favorited first) — the same store written by
POST /api/v1/documents/favorites:bulk.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    DocumentFavoriteRepository,
    DocumentRepository,
    TenantRegistry,
)
from doktok_contracts.schemas import Document, DocumentStatus, Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.favorites_inmemory import InMemoryDocumentFavoriteRepository
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

JWT_SECRET = "t1371-fav-list-secret-32-bytes-min!"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _doc(doc_id: str, tenant: str) -> Document:
    return Document(
        id=doc_id,
        tenant_id=tenant,
        sha256=(doc_id + "a" * 64)[:64],
        original_filename=f"{doc_id}.pdf",
        detected_mime="application/pdf",
        title=f"Title {doc_id}",
        status=DocumentStatus.ACTIVE,
        storage_path=f"/nonexistent/{doc_id}.pdf",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
    )


def _client(tmp_path: Path) -> TestClient:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="A"))
    reg.create_tenant(Tenant(id="tenant-b", name="B"))
    reg.create_user(User(id="u_alice", tenant_id="tenant-a", email="alice@x.com", role="editor"))
    reg.create_user(User(id="u_bob", tenant_id="tenant-a", email="bob@x.com", role="editor"))
    reg.create_user(User(id="u_carol", tenant_id="tenant-b", email="carol@x.com", role="editor"))
    docs = InMemoryDocumentRepository()
    for did in ("d1", "d2", "d3"):
        docs.add(_doc(did, "tenant-a"))
    docs.add(_doc("db1", "tenant-b"))

    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    fav_repo = InMemoryDocumentFavoriteRepository(
        {"d1": "tenant-a", "d2": "tenant-a", "d3": "tenant-a", "db1": "tenant-b"}
    )
    registry.register(DocumentFavoriteRepository, fav_repo)  # type: ignore[type-abstract]
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        auth_jwt_secret=JWT_SECRET,
        files_root=str(tmp_path),
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry))


def _bearer(user_id: str, tenant: str = "tenant-a") -> dict[str, str]:
    token = issue_access_token(
        tenant_id=tenant, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


ALICE = _bearer("u_alice")
BOB = _bearer("u_bob")
CAROL = _bearer("u_carol", "tenant-b")


def test_favorites_ids_and_items_reflect_bulk_writes_newest_first(tmp_path: Path) -> None:
    c = _client(tmp_path)
    assert c.get("/api/v1/documents/favorites/ids", headers=ALICE).json() == {"document_ids": []}
    empty = c.get("/api/v1/documents/favorites", headers=ALICE)
    assert empty.status_code == 200 and empty.json() == {"items": [], "total": 0}

    r1 = c.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": ["d1", "d2"], "favorite": True},
        headers=ALICE,
    )
    assert r1.status_code == 200 and r1.json()["updated"] == 2
    r2 = c.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": ["d3"], "favorite": True},
        headers=ALICE,
    )
    assert r2.status_code == 200

    ids = c.get("/api/v1/documents/favorites/ids", headers=ALICE)
    assert ids.status_code == 200
    assert ids.json()["document_ids"][0] == "d3"
    assert set(ids.json()["document_ids"]) == {"d1", "d2", "d3"}

    page = c.get("/api/v1/documents/favorites", headers=ALICE)
    assert page.status_code == 200
    body = page.json()
    assert body["total"] == 3
    assert [it["id"] for it in body["items"]] == ids.json()["document_ids"]
    assert {it["title"] for it in body["items"]} == {"Title d1", "Title d2", "Title d3"}

    page2 = c.get("/api/v1/documents/favorites?limit=1&offset=1", headers=ALICE)
    assert page2.json()["total"] == 3
    assert len(page2.json()["items"]) == 1
    assert page2.json()["items"][0]["id"] == body["items"][1]["id"]

    rem = c.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": ["d3"], "favorite": False},
        headers=ALICE,
    )
    assert rem.status_code == 200
    assert (
        "d3" not in c.get("/api/v1/documents/favorites/ids", headers=ALICE).json()["document_ids"]
    )
    assert "d3" not in [
        it["id"] for it in c.get("/api/v1/documents/favorites", headers=ALICE).json()["items"]
    ]


def test_favorites_are_isolated_per_principal_and_tenant(tmp_path: Path) -> None:
    c = _client(tmp_path)
    c.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": ["d1"], "favorite": True},
        headers=ALICE,
    )
    c.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": ["d2", "db1"], "favorite": True},
        headers=BOB,
    )

    assert c.get("/api/v1/documents/favorites/ids", headers=ALICE).json()["document_ids"] == ["d1"]
    assert set(c.get("/api/v1/documents/favorites/ids", headers=BOB).json()["document_ids"]) == {
        "d2"
    }
    # db1 belongs to tenant-b: never visible in BOB's favorite documents items either
    assert [
        it["id"] for it in c.get("/api/v1/documents/favorites", headers=BOB).json()["items"]
    ] == ["d2"]
    c.post(
        "/api/v1/documents/favorites:bulk",
        json={"document_ids": ["db1"], "favorite": True},
        headers=CAROL,
    )
    assert c.get("/api/v1/documents/favorites/ids", headers=CAROL).json()["document_ids"] == ["db1"]
    assert "db1" not in c.get("/api/v1/documents/favorites/ids", headers=BOB).json()["document_ids"]


def test_favorites_static_routes_not_captured_as_document_id(tmp_path: Path) -> None:
    c = _client(tmp_path)
    r_ids = c.get("/api/v1/documents/favorites/ids", headers=ALICE)
    assert r_ids.status_code == 200 and "document_ids" in r_ids.json()
    r_page = c.get("/api/v1/documents/favorites", headers=ALICE)
    assert r_page.status_code == 200 and "items" in r_page.json()
