"""Unit tests for the unified document activity API + download logging (#1096)."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from doktok_api.document_activity import (
    ChatCitationSource,
    bound_details,
    get_chat_citation_source,
)
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, DocumentRepository, TenantRegistry
from doktok_contracts.schemas import (
    AuditEvent,
    AuditEventType,
    Document,
    DocumentActivityItem,
    DocumentStatus,
    Tenant,
    User,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from fastapi.testclient import TestClient

JWT_SECRET = "activity-test-secret-key-32-bytes-long"  # pragma: allowlist secret
OP_AUTH = {"Authorization": "Bearer tok-op"}
BASE_TIME = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _bearer(user_id: str, tenant_id: str = "tenant-a") -> dict[str, str]:
    token = issue_access_token(
        tenant_id=tenant_id, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


def _doc(doc_id: str = "d1", tenant_id: str = "tenant-a", **overrides: Any) -> Document:
    kwargs: dict[str, Any] = {
        "id": doc_id,
        "tenant_id": tenant_id,
        "sha256": hashlib.sha256(doc_id.encode()).hexdigest(),
        "original_filename": "report.pdf",
        "detected_mime": "application/pdf",
        "title": "report",
        "status": DocumentStatus.ACTIVE,
        "storage_path": None,
        "created_at": BASE_TIME,
    }
    kwargs.update(overrides)
    return Document(**kwargs)


def _event(
    event_id: str,
    event_type: str,
    *,
    document_id: str | None = "d1",
    tenant_id: str = "tenant-a",
    timestamp: datetime = BASE_TIME,
    description: str = "",
    metadata: dict[str, Any] | None = None,
    severity: str = "info",
    phase: str = "enrich",
    actor: str = "worker",
    actor_kind: str = "worker",
) -> AuditEvent:
    return AuditEvent(
        id=event_id,
        tenant_id=tenant_id,
        event_type=event_type,
        actor=actor,
        actor_kind=actor_kind,
        document_id=document_id,
        timestamp=timestamp,
        metadata=metadata or {},
        severity=severity,
        phase=phase,
        description=description,
    )


def _chat_item(
    item_id: str,
    *,
    thread_id: str,
    thread_title: str | None = "Thread title",
    agent_mode: str | None = "deep",
    page_start: int | None = 4,
    timestamp: datetime = BASE_TIME,
    snippet: str = "excerpt",
) -> DocumentActivityItem:
    return DocumentActivityItem(
        id=item_id,
        category="chat",
        event_type="chat.citation",
        severity="info",
        actor="user",
        actor_kind="user",
        timestamp=timestamp,
        summary=f"Cited in chat: {thread_title or 'Untitled conversation'}",
        phase="chat",
        details={"snippet": snippet[:500], "cited": True},
        thread_id=thread_id,
        thread_title=thread_title,
        agent_mode=agent_mode,
        page_start=page_start,
    )


class _FakeChatSource(ChatCitationSource):
    def __init__(self) -> None:
        self.rows: list[tuple[str | None, str, DocumentActivityItem]] = []

    def add(
        self, item: DocumentActivityItem, *, owner: str | None, document_id: str = "d1"
    ) -> None:
        self.rows.append((owner, document_id, item))

    def list_for_document(
        self,
        tenant_id: str,
        document_id: str,
        *,
        user_id: str | None,
        is_admin: bool,
        limit: int = 1000,
    ) -> list[DocumentActivityItem]:
        from doktok_api.document_activity import thread_visible_to_caller

        matched = [
            item
            for owner, doc_id, item in self.rows
            if doc_id == document_id and thread_visible_to_caller(owner, user_id, is_admin=is_admin)
        ]
        return matched[:limit]


def _client(
    tmp_path: Path, *, main_doc: Document | None = None, extra_docs: list[Document] | None = None
) -> tuple[TestClient, InMemoryAuditLogRepository, _FakeChatSource]:
    tenants = InMemoryTenantRegistry()
    tenants.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    tenants.create_tenant(Tenant(id="tenant-b", name="Tenant B"))
    for uid, role in (("u_a", "editor"), ("u_b", "editor"), ("u_admin", "admin")):
        tenants.create_user(User(id=uid, tenant_id="tenant-a", email=f"{uid}@x.test", role=role))

    docs = InMemoryDocumentRepository()
    docs.add(main_doc or _doc())
    docs.add(_doc("d-b", tenant_id="tenant-b"))
    for extra in extra_docs or []:
        docs.add(extra)

    audit = InMemoryAuditLogRepository()
    chat_source = _FakeChatSource()

    registry = build_registry()
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    registry.register(TenantRegistry, tenants)  # type: ignore[type-abstract]

    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-op": "tenant-a"},
        files_root=str(tmp_path),
        _env_file=None,
    )  # type: ignore[call-arg]
    app = create_app(settings=settings, registry=registry)
    app.dependency_overrides[get_chat_citation_source] = lambda: chat_source
    return TestClient(app), audit, chat_source


def test_response_contract_keys_and_types(tmp_path: Path) -> None:
    client, audit, chat = _client(tmp_path)
    audit.record(
        _event("e1", "feature.completed", description="Feature done", metadata={"feature": "ner"})
    )
    audit.record(_event("e2", "document.viewed", actor="u_a", actor_kind="user", phase="view"))
    chat.add(
        _chat_item("chat-m1-d1", thread_id="t1", thread_title="Invoices", page_start=2),
        owner="u_a",
    )

    resp = client.get("/api/v1/documents/d1/activity", headers={"Authorization": "Bearer tok-op"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"items", "total", "counts", "limit", "offset"}
    assert isinstance(body["total"], int) and body["total"] == 3
    assert body["limit"] == 50 and body["offset"] == 0
    assert body["counts"] == {"all": 3, "processing": 1, "access": 1, "edits": 0, "chat": 1}

    expected_keys = {
        "id",
        "category",
        "event_type",
        "severity",
        "actor",
        "actor_kind",
        "timestamp",
        "summary",
        "phase",
        "details",
        "thread_id",
        "thread_title",
        "agent_mode",
        "page_start",
    }
    for item in body["items"]:
        assert set(item) == expected_keys
        assert isinstance(item["id"], str)
        assert item["category"] in {"processing", "access", "edits", "chat"}
        assert item["severity"] in {"info", "warning", "error"}
        assert isinstance(item["summary"], str) and item["summary"]
        assert isinstance(item["phase"], str)
        assert isinstance(item["details"], dict)

    non_chat = [i for i in body["items"] if i["category"] != "chat"]
    assert all(i["thread_id"] is None for i in non_chat)
    chat_rows = [i for i in body["items"] if i["event_type"] == "chat.citation"]
    assert len(chat_rows) == 1
    assert chat_rows[0]["thread_id"] == "t1"
    assert chat_rows[0]["thread_title"] == "Invoices"
    assert chat_rows[0]["agent_mode"] == "deep"
    assert chat_rows[0]["page_start"] == 2


def test_category_mapping_and_stable_counts(tmp_path: Path) -> None:
    client, audit, chat = _client(tmp_path)
    mapping = [
        ("document.received", "processing"),
        ("document.activated", "processing"),
        ("feature.completed", "processing"),
        ("feature.failed", "processing"),
        ("feature.retried", "processing"),
        ("document.viewed", "access"),
        ("document.downloaded", "access"),
        ("document.opened", "access"),
        ("document.view_extra", "access"),
        ("document.access_log", "access"),
        ("document.renamed", "edits"),
        ("document.metadata_updated", "edits"),
        ("document.note_added", "edits"),
        ("document.note_deleted", "edits"),
        ("document.tagged", "edits"),
        ("document.untagged", "edits"),
        ("document.rotated", "edits"),
        ("document.reingested", "edits"),
        ("entity.merged", "edits"),
        ("entity.united", "edits"),
        ("document.kg_link_added", "edits"),
        ("chat.thread_deleted", "chat"),
        ("document.cited", "chat"),
    ]
    for idx, (etype, _cat) in enumerate(mapping):
        audit.record(_event(f"e{idx:02d}", etype, timestamp=BASE_TIME + timedelta(seconds=idx)))
    chat.add(_chat_item("chat-x-d1", thread_id="t1"), owner=None)

    url = "/api/v1/documents/d1/activity"
    all_body = client.get(url, headers=OP_AUTH).json()
    expected_counts = {
        "all": len(mapping) + 1,
        "processing": 5,
        "access": 5,
        "edits": 11,
        "chat": 3,
    }
    assert all_body["counts"] == expected_counts
    assert all_body["total"] == expected_counts["all"]

    for cat in ("processing", "access", "edits", "chat"):
        body = client.get(url, params={"category": cat}, headers=OP_AUTH).json()
        assert body["counts"] == expected_counts
        assert body["total"] == expected_counts[cat]
        assert len(body["items"]) == expected_counts[cat]
        assert all(item["category"] == cat for item in body["items"])

    for idx, (etype, cat) in enumerate(mapping):
        # Verify specific mapping lookup is reflected in the all feed.
        item = next(i for i in all_body["items"] if i["event_type"] == etype)
        assert item["category"] == cat, etype
        assert item["id"] == f"e{idx:02d}"


def test_limit_offset_pagination_and_validation(tmp_path: Path) -> None:
    client, audit, _chat = _client(tmp_path)
    for n in range(12):
        audit.record(
            _event(f"ev-{n:02d}", "document.received", timestamp=BASE_TIME + timedelta(seconds=n))
        )

    url = "/api/v1/documents/d1/activity"
    page = client.get(url, params={"limit": 5, "offset": 5}, headers=OP_AUTH).json()
    assert page["total"] == 12 and page["limit"] == 5 and page["offset"] == 5
    assert [i["id"] for i in page["items"]] == [
        "ev-06",
        "ev-05",
        "ev-04",
        "ev-03",
        "ev-02",
    ]

    tail = client.get(url, params={"limit": 5, "offset": 10}, headers=OP_AUTH).json()
    assert tail["total"] == 12 and [i["id"] for i in tail["items"]] == ["ev-01", "ev-00"]

    assert client.get(url, params={"limit": 0}, headers=OP_AUTH).status_code == 422
    assert client.get(url, params={"limit": 201}, headers=OP_AUTH).status_code == 422
    assert client.get(url, params={"offset": -1}, headers=OP_AUTH).status_code == 422
    assert client.get(url, params={"category": "bogus"}, headers=OP_AUTH).status_code == 422
    assert client.get(url, headers=OP_AUTH).status_code == 200
    assert (
        client.get(url, headers=OP_AUTH).json()["items"]
        and len(client.get(url, headers=OP_AUTH).json()["items"]) == 12
    )


def test_404_unknown_and_cross_tenant_document(tmp_path: Path) -> None:
    client, _audit, chat = _client(tmp_path)
    chat.add(_chat_item("chat-b-d-b", thread_id="t-b"), owner=None, document_id="d-b")

    assert client.get("/api/v1/documents/missing/activity", headers=OP_AUTH).status_code == 404
    assert client.get("/api/v1/documents/d-b/activity", headers=OP_AUTH).status_code == 404
    assert client.get("/api/v1/documents/d1/activity").status_code == 401


def test_details_bounded_and_snippets_capped(tmp_path: Path) -> None:
    client, audit, _chat = _client(tmp_path)
    audit.record(
        _event(
            "meta-1",
            "document.renamed",
            metadata={
                "snippet": "s" * 1200,
                "nested": {"body": "b" * 900},
                "title": "new title",
                "page_start": 7,
            },
        )
    )
    bounded = bound_details({"body": "z" * 1000, "items": ["q" * 600] * 80})
    assert len(bounded["body"]) == 500
    assert len(bounded["items"]) == 50 and len(bounded["items"][0]) == 500

    body = client.get("/api/v1/documents/d1/activity", headers=OP_AUTH).json()
    item = body["items"][0]
    assert len(item["details"]["snippet"]) == 500
    assert len(item["details"]["nested"]["body"]) == 500
    assert item["details"]["title"] == "new title"
    assert item["page_start"] == 7


def test_chat_privacy_scoping_named_admin_token_and_users(tmp_path: Path) -> None:
    client, _audit, chat = _client(tmp_path)
    chat.add(
        _chat_item("chat-ma-d1", thread_id="t_a", thread_title="A thread"),
        owner="u_a",
    )
    chat.add(
        _chat_item("chat-mb-d1", thread_id="t_b", thread_title="B thread"),
        owner="u_b",
    )
    chat.add(
        _chat_item("chat-ml-d1", thread_id="t_legacy", thread_title="Legacy"),
        owner=None,
    )
    chat.add(
        _chat_item("chat-mad-d1", thread_id="t_adm", thread_title="Admin thread"),
        owner="u_admin",
    )

    url = "/api/v1/documents/d1/activity"

    # Named non-admin u_a: only own thread citations; B's and legacy hidden.
    body_a = client.get(url, params={"category": "chat"}, headers=_bearer("u_a")).json()
    assert {i["thread_id"] for i in body_a["items"]} == {"t_a"}
    assert body_a["total"] == 1
    assert body_a["counts"]["chat"] == 1

    # Named admin: own + legacy NULL-owner threads; other named users' threads stay private.
    body_admin = client.get(url, params={"category": "chat"}, headers=_bearer("u_admin")).json()
    assert {i["thread_id"] for i in body_admin["items"]} == {"t_adm", "t_legacy"}

    # Token-only caller (user_id None): sees all tenant threads including legacy.
    body_op = client.get(url, params={"category": "chat"}, headers=OP_AUTH).json()
    assert {i["thread_id"] for i in body_op["items"]} == {"t_a", "t_b", "t_legacy", "t_adm"}
    assert body_op["counts"]["chat"] == 4
    assert all(i["thread_id"] is not None for i in body_op["items"])


def test_file_download_logs_download_and_dedups(tmp_path: Path) -> None:
    (tmp_path / "report.pdf").write_bytes(b"%PDF-1.4 hello download")
    client, audit, _chat = _client(tmp_path, main_doc=_doc(storage_path=str(tmp_path)))
    headers = OP_AUTH

    inline = client.get("/api/v1/documents/d1/file", headers=headers)
    assert inline.status_code == 200
    assert inline.headers["content-disposition"].startswith("inline")
    assert audit.list_events("tenant-a", document_id="d1") == []

    for _ in range(2):
        r = client.get(
            "/api/v1/documents/d1/file", params={"disposition": "attachment"}, headers=headers
        )
        assert r.status_code == 200
        assert r.headers["content-disposition"].startswith("attachment")

    events = audit.list_events("tenant-a", document_id="d1")
    assert len(events) == 1
    assert events[0].event_type == AuditEventType.DOCUMENT_DOWNLOADED.value
    assert events[0].actor_kind == "user"
    assert events[0].metadata["filename"] == "report.pdf"

    body = client.get(
        "/api/v1/documents/d1/activity", params={"category": "access"}, headers=headers
    ).json()
    assert body["total"] == 1
    assert body["items"][0]["event_type"] == "document.downloaded"
    assert body["items"][0]["category"] == "access"


def test_forced_inline_unsafe_mime_not_logged_as_download(tmp_path: Path) -> None:
    (tmp_path / "evil.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    html_doc = _doc(
        "d-html",
        storage_path=str(tmp_path),
        original_filename="evil.html",
        detected_mime="text/html",
    )
    client, audit, _chat = _client(tmp_path, extra_docs=[html_doc])
    headers = OP_AUTH

    forced = client.get("/api/v1/documents/d-html/file", headers=headers)
    assert forced.status_code == 200
    assert forced.headers["content-disposition"].startswith("attachment")
    assert forced.headers["content-security-policy"] == "sandbox"
    assert audit.list_events("tenant-a", document_id="d-html") == []

    forced_att = client.get(
        "/api/v1/documents/d-html/file", params={"disposition": "attachment"}, headers=headers
    )
    assert forced_att.status_code == 200
    assert len(audit.list_events("tenant-a", document_id="d-html")) == 1
