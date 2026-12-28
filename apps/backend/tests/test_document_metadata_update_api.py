"""Document metadata override API (#1095): PATCH /documents/{id}/metadata edits or resets Location
and Document Date with manual override protection against doc_metadata reprocessing. Editor-gated
(router write guard), tenant-scoped, audited."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    DocumentRepository,
    TenantRegistry,
)
from doktok_contracts.schemas import AuditEventType, Document, DocumentStatus, Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

JWT_SECRET = "t1095-metadata-secret-32-bytes-min!"  # pragma: allowlist secret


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
        original_filename=f"{doc_id}.txt",
        detected_mime="text/plain",
        title=f"auto-{doc_id}",
        status=DocumentStatus.ACTIVE,
        storage_path=f"/docs.active/{doc_id}",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
        document_date=date(2024, 1, 10),
        location="Berlin",
        auto_document_date=date(2024, 1, 10),
        auto_location="Berlin",
    )


def _client(
    tmp_path: Path,
) -> tuple[TestClient, InMemoryDocumentRepository, InMemoryAuditLogRepository]:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="A"))
    reg.create_tenant(Tenant(id="tenant-b", name="B"))
    reg.create_user(User(id="u_editor", tenant_id="tenant-a", email="e@x.com", role="editor"))
    reg.create_user(User(id="u_admin", tenant_id="tenant-a", email="a@x.com", role="admin"))
    reg.create_user(User(id="u_viewer", tenant_id="tenant-a", email="v@x.com", role="viewer"))
    docs = InMemoryDocumentRepository()
    docs.add(_doc("doc-1", "tenant-a"))
    docs.add(_doc("doc-b", "tenant-b"))
    audit = InMemoryAuditLogRepository()
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        auth_jwt_secret=JWT_SECRET,
        files_root=str(tmp_path),
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry)), docs, audit


def _bearer(user_id: str, tenant: str = "tenant-a") -> dict[str, str]:
    token = issue_access_token(
        tenant_id=tenant, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


EDITOR = _bearer("u_editor")
ADMIN = _bearer("u_admin")
VIEWER = _bearer("u_viewer")


def test_edit_sets_manual_values_and_sources(tmp_path: Path) -> None:
    client, docs, _ = _client(tmp_path)
    resp = client.patch(
        "/api/v1/documents/doc-1/metadata",
        json={"location": "  Hamburg ", "document_date": "2023-05-01"},
        headers=EDITOR,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["location"] == "Hamburg"
    assert body["document_date"] == "2023-05-01"
    assert body["location_source"] == "manual"
    assert body["document_date_source"] == "manual"
    stored = docs.get("tenant-a", "doc-1")
    assert stored is not None
    assert stored.location == "Hamburg" and stored.document_date == date(2023, 5, 1)


def test_omitted_fields_untouched(tmp_path: Path) -> None:
    client, docs, _ = _client(tmp_path)
    resp = client.patch(
        "/api/v1/documents/doc-1/metadata", json={"location": "Paris"}, headers=EDITOR
    )
    assert resp.status_code == 200, resp.text
    doc = docs.get("tenant-a", "doc-1")
    assert doc is not None
    assert doc.location == "Paris" and doc.location_source == "manual"
    assert doc.document_date == date(2024, 1, 10) and doc.document_date_source == "auto"


def test_explicit_null_and_blank_location_set_manual_none(tmp_path: Path) -> None:
    client, docs, _ = _client(tmp_path)
    resp = client.patch(
        "/api/v1/documents/doc-1/metadata",
        json={"location": "   ", "document_date": None},
        headers=EDITOR,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["location"] is None
    assert resp.json()["document_date"] is None
    doc = docs.get("tenant-a", "doc-1")
    assert doc is not None
    assert doc.location is None and doc.location_source == "manual"
    assert doc.document_date is None and doc.document_date_source == "manual"

    resp2 = client.patch(
        "/api/v1/documents/doc-1/metadata", json={"location": None}, headers=EDITOR
    )
    assert resp2.status_code == 200 and resp2.json()["location"] is None


def test_manual_overrides_survive_reprocess_and_reset_restores_latest_auto(tmp_path: Path) -> None:
    client, docs, _ = _client(tmp_path)
    resp = client.patch(
        "/api/v1/documents/doc-1/metadata",
        json={"location": "Munich", "document_date": "2022-11-30"},
        headers=EDITOR,
    )
    assert resp.status_code == 200

    # Reprocessing runs set_metadata: manual fields survive, auto_* shadows and summary update.
    docs.set_metadata(
        "tenant-a",
        "doc-1",
        title="Extracted title",
        document_date=date(2025, 7, 4),
        location="Cologne",
        summary="new summary",
    )
    mid = docs.get("tenant-a", "doc-1")
    assert mid is not None
    assert mid.location == "Munich" and mid.location_source == "manual"
    assert mid.document_date == date(2022, 11, 30) and mid.document_date_source == "manual"
    assert mid.auto_location == "Cologne" and mid.auto_document_date == date(2025, 7, 4)
    assert mid.summary == "new summary"

    reset = client.patch(
        "/api/v1/documents/doc-1/metadata",
        json={"reset_location": True, "reset_document_date": True},
        headers=EDITOR,
    )
    assert reset.status_code == 200, reset.text
    body = reset.json()
    assert body["location"] == "Cologne" and body["location_source"] == "auto"
    assert body["document_date"] == "2025-07-04" and body["document_date_source"] == "auto"

    # Once auto again, a subsequent set_metadata updates date/location directly.
    docs.set_metadata(
        "tenant-a",
        "doc-1",
        title=None,
        document_date=date(2026, 2, 2),
        location="Bonn",
        summary="s",
    )
    after = docs.get("tenant-a", "doc-1")
    assert (
        after is not None and after.location == "Bonn" and after.document_date == date(2026, 2, 2)
    )


def test_reset_without_shadow_falls_back_to_current_value(tmp_path: Path) -> None:
    client, docs, _ = _client(tmp_path)
    doc = _doc("doc-legacy", "tenant-a")
    doc.document_date = date(2021, 3, 3)
    doc.location = "Legacy"
    doc.document_date_source = "manual"
    doc.location_source = "manual"
    doc.auto_document_date = None
    doc.auto_location = None
    docs.add(doc)

    resp = client.patch(
        "/api/v1/documents/doc-legacy/metadata",
        json={"reset_location": True, "reset_document_date": True},
        headers=ADMIN,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["location"] == "Legacy" and body["location_source"] == "auto"
    assert body["document_date"] == "2021-03-03" and body["document_date_source"] == "auto"


def test_invalid_combinations_and_bad_values_return_422(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path)
    bad_payloads = [
        {"location": "X", "reset_location": True},
        {"location": None, "reset_location": True},
        {"document_date": "2024-01-01", "reset_document_date": True},
        {"document_date": None, "reset_document_date": True},
        {"location": "x" * 201},
        {"document_date": "not-a-date"},
    ]
    for payload in bad_payloads:
        resp = client.patch("/api/v1/documents/doc-1/metadata", json=payload, headers=EDITOR)
        assert resp.status_code == 422, (payload, resp.status_code)


def test_requires_editor_role_and_is_tenant_scoped(tmp_path: Path) -> None:
    client, docs, _ = _client(tmp_path)
    assert (
        client.patch(
            "/api/v1/documents/doc-1/metadata",
            json={"location": "X", "reset_document_date": True},
            headers=VIEWER,
        ).status_code
        == 403
    )
    # 404 for both unknown and other-tenant documents (no cross-tenant writes).
    assert (
        client.patch(
            "/api/v1/documents/missing/metadata", json={"location": "X"}, headers=EDITOR
        ).status_code
        == 404
    )
    assert (
        client.patch(
            "/api/v1/documents/doc-b/metadata", json={"location": "X"}, headers=EDITOR
        ).status_code
        == 404
    )
    untouched = docs.get("tenant-b", "doc-b")
    assert untouched is not None and untouched.location == "Berlin"


def test_audit_event_records_changes_and_resets(tmp_path: Path) -> None:
    client, _, audit = _client(tmp_path)
    client.patch(
        "/api/v1/documents/doc-1/metadata",
        json={"location": "Dresden", "document_date": "2020-06-15"},
        headers=EDITOR,
    )
    client.patch(
        "/api/v1/documents/doc-1/metadata",
        json={"reset_location": True},
        headers=EDITOR,
    )
    events = [
        e
        for e in audit.list_events("tenant-a", limit=10)
        if e.event_type == AuditEventType.DOCUMENT_METADATA_UPDATED.value
    ]
    assert len(events) == 2
    # list_events returns newest first: events[0] is the reset, events[1] the initial edit.
    assert events[1].metadata == {
        "fields": ["document_date", "location"],
        "changes": {
            "document_date": {"old": "2024-01-10", "new": "2020-06-15"},
            "location": {"old": "Berlin", "new": "Dresden"},
        },
        "reset": [],
    }
    assert events[1].phase == "user" and events[1].severity == "info"
    assert events[1].actor == "u_editor" and events[1].actor_kind == "user"
    assert events[0].metadata == {
        "fields": ["location"],
        "changes": {"location": {"old": "Dresden", "new": "Berlin"}},
        "reset": ["location"],
    }
