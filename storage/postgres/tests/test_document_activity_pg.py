"""Real Postgres integration tests for the unified document activity API (#1096)."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, DocumentRepository, TenantRegistry
from doktok_contracts.schemas import (
    AuditEvent,
    AuditEventType,
    Document,
    DocumentStatus,
    Tenant,
    User,
)
from doktok_core.config import Settings
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from doktok_storage_postgres import (
    Database,
    PostgresAuditLogRepository,
    PostgresDocumentRepository,
)
from fastapi.testclient import TestClient
from psycopg.types.json import Json

TENANT = "test-act-1096"
OTHER_TENANT = "test-act-other"
DOC_ID = "act-doc-1"
JWT_SECRET = "pg-activity-test-secret-32-bytes"  # pragma: allowlist secret
BASE_TIME = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
OP_AUTH = {"Authorization": "Bearer tok-op"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _bearer(user_id: str) -> dict[str, str]:
    token = issue_access_token(
        tenant_id=TENANT, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


def _insert_thread_with_message(
    db: Database,
    *,
    thread_id: str,
    tenant_id: str,
    title: str,
    owner: str | None,
    message_id: str,
    role: str,
    citations: list[dict[str, Any]],
    created_at: datetime,
    agent_mode: str | None = "deep",
) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO chat_threads (id, tenant_id, title, user_id) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (thread_id, tenant_id, title, owner),
        )
        conn.execute(
            "INSERT INTO chat_messages "
            "(id, thread_id, tenant_id, role, content, citations, agent_mode, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                message_id,
                thread_id,
                tenant_id,
                role,
                "answer text",
                Json(citations),
                agent_mode,
                created_at,
            ),
        )


def _cit(
    doc_id: str, chunk: str, page: int | None, *, cited: bool = True, snippet: str = "snip"
) -> dict[str, Any]:
    return {
        "index": 1,
        "document_id": doc_id,
        "chunk_id": chunk,
        "title": "Citation title",
        "page_start": page,
        "page_end": (page + 1) if page is not None else None,
        "snippet": snippet,
        "cited": cited,
    }


def _seed(db: Database, storage_dir: Path) -> tuple[Document, TestClient]:
    (storage_dir / "report.pdf").write_bytes(b"%PDF-1.4 pg download test")
    doc = Document(
        id=DOC_ID,
        tenant_id=TENANT,
        sha256=hashlib.sha256(DOC_ID.encode()).hexdigest(),
        original_filename="report.pdf",
        detected_mime="application/pdf",
        title="Report",
        status=DocumentStatus.ACTIVE,
        storage_path=str(storage_dir),
        created_at=BASE_TIME,
    )
    other_doc = Document(
        id="act-doc-other",
        tenant_id=OTHER_TENANT,
        sha256=hashlib.sha256(b"other-doc").hexdigest(),
        original_filename="other.pdf",
        detected_mime="application/pdf",
        title="Other",
        status=DocumentStatus.ACTIVE,
        created_at=BASE_TIME,
    )
    docs = PostgresDocumentRepository(db)
    docs.add(doc)
    docs.add(other_doc)

    audit = PostgresAuditLogRepository(db)
    for event_id, etype, offset_s in (
        ("pg-audit-1", "document.received", 0),
        ("pg-audit-2", "document.viewed", 30),
        ("pg-audit-3", "document.renamed", 60),
    ):
        audit.record(
            AuditEvent(
                id=event_id,
                tenant_id=TENANT,
                event_type=etype,
                actor="u_a" if etype != "document.received" else "worker",
                actor_kind="user" if etype != "document.received" else "worker",
                document_id=DOC_ID,
                timestamp=BASE_TIME + timedelta(seconds=offset_s),
                phase="view" if etype == "document.viewed" else "intake",
                description=f"PG {etype}",
                metadata={"origin": "pg-test"},
            )
        )

    _insert_thread_with_message(
        db,
        thread_id="th_a",
        tenant_id=TENANT,
        title="A research",
        owner="u_a",
        message_id="msg-a",
        role="assistant",
        citations=[
            _cit(DOC_ID, "chunk-1", 3, snippet="s" * 650),
            _cit(DOC_ID, "chunk-2", 9),
            _cit(DOC_ID, "chunk-3", 12, cited=False),
        ],
        created_at=BASE_TIME + timedelta(seconds=20),
        agent_mode="deep",
    )
    _insert_thread_with_message(
        db,
        thread_id="th_b",
        tenant_id=TENANT,
        title="B secret",
        owner="u_b",
        message_id="msg-b",
        role="assistant",
        citations=[_cit(DOC_ID, "chunk-b", 5)],
        created_at=BASE_TIME + timedelta(seconds=40),
        agent_mode="quick",
    )
    _insert_thread_with_message(
        db,
        thread_id="th_legacy",
        tenant_id=TENANT,
        title="",
        owner=None,
        message_id="msg-legacy",
        role="assistant",
        citations=[_cit(DOC_ID, "chunk-leg", None)],
        created_at=BASE_TIME + timedelta(seconds=50),
        agent_mode=None,
    )
    _insert_thread_with_message(
        db,
        thread_id="th_admin",
        tenant_id=TENANT,
        title="Admin own",
        owner="u_admin",
        message_id="msg-admin",
        role="assistant",
        citations=[_cit(DOC_ID, "chunk-adm", 2)],
        created_at=BASE_TIME + timedelta(seconds=45),
        agent_mode="agentic",
    )
    # Noise: user-role message with citations, non-cited-only message, other doc, other tenant.
    _insert_thread_with_message(
        db,
        thread_id="th_a",
        tenant_id=TENANT,
        title="A research",
        owner="u_a",
        message_id="msg-user-role",
        role="user",
        citations=[_cit(DOC_ID, "chunk-u", 1)],
        created_at=BASE_TIME + timedelta(seconds=25),
    )
    _insert_thread_with_message(
        db,
        thread_id="th_a2",
        tenant_id=TENANT,
        title="Only consulted",
        owner="u_a",
        message_id="msg-consulted-only",
        role="assistant",
        citations=[_cit(DOC_ID, "chunk-nc", 1, cited=False)],
        created_at=BASE_TIME + timedelta(seconds=26),
    )
    _insert_thread_with_message(
        db,
        thread_id="th_other_doc",
        tenant_id=TENANT,
        title="Other doc thread",
        owner="u_a",
        message_id="msg-other-doc",
        role="assistant",
        citations=[_cit("some-other-document", "chunk-od", 1)],
        created_at=BASE_TIME + timedelta(seconds=27),
    )
    _insert_thread_with_message(
        db,
        thread_id="th_xt",
        tenant_id=OTHER_TENANT,
        title="Cross tenant thread",
        owner="u_a",
        message_id="msg-xt",
        role="assistant",
        citations=[_cit(DOC_ID, "chunk-xt", 1)],
        created_at=BASE_TIME + timedelta(seconds=55),
    )

    tenants = InMemoryTenantRegistry()
    tenants.create_tenant(Tenant(id=TENANT, name="Test Tenant"))
    for uid, role in (("u_a", "editor"), ("u_b", "editor"), ("u_admin", "admin")):
        tenants.create_user(User(id=uid, tenant_id=TENANT, email=f"{uid}@x.test", role=role))

    from doktok_core.registry import build_registry

    registry = build_registry()
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    registry.register(TenantRegistry, tenants)  # type: ignore[type-abstract]

    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-op": TENANT},
        files_root=str(storage_dir),
        _env_file=None,
    )  # type: ignore[call-arg]
    app = create_app(settings=settings, registry=registry)
    app.state.database = db
    return doc, TestClient(app)


def test_pg_merged_ordering_privacy_and_jsonb_citations(db: Database, tmp_path: Path) -> None:
    _doc, client = _seed(db, tmp_path)
    url = f"/api/v1/documents/{DOC_ID}/activity"

    op = client.get(url, headers=OP_AUTH).json()
    assert op["total"] == 7
    assert op["counts"] == {"all": 7, "processing": 1, "access": 1, "edits": 1, "chat": 4}
    ids = [i["id"] for i in op["items"]]
    assert ids == [
        "pg-audit-3",
        "chat-msg-legacy-act-doc-1",
        "chat-msg-admin-act-doc-1",
        "chat-msg-b-act-doc-1",
        "pg-audit-2",
        "chat-msg-a-act-doc-1",
        "pg-audit-1",
    ]
    timestamps = [i["timestamp"] for i in op["items"]]
    assert timestamps == sorted(timestamps, reverse=True)

    item_a = next(i for i in op["items"] if i["thread_id"] == "th_a")
    assert item_a["event_type"] == "chat.citation"
    assert item_a["category"] == "chat"
    assert item_a["severity"] == "info"
    assert item_a["actor"] == "u_a" and item_a["actor_kind"] == "user"
    assert item_a["phase"] == "chat"
    assert item_a["summary"] == "Cited in chat: A research"
    assert item_a["thread_title"] == "A research"
    assert item_a["agent_mode"] == "deep"
    assert item_a["page_start"] == 3
    assert item_a["details"]["page_end"] == 4
    assert item_a["details"]["cited"] is True
    assert item_a["details"]["chunk_id"] == "chunk-1"
    assert item_a["details"]["citation_count"] == 2
    assert len(item_a["details"]["snippet"]) == 500

    legacy = next(i for i in op["items"] if i["thread_id"] == "th_legacy")
    assert legacy["summary"] == "Cited in chat: Untitled conversation"
    assert legacy["agent_mode"] is None and legacy["page_start"] is None
    assert legacy["actor"] == "user"

    # Named non-admin u_a sees only their own thread citation.
    ua = client.get(url, headers=_bearer("u_a")).json()
    assert ua["counts"] == {"all": 4, "processing": 1, "access": 1, "edits": 1, "chat": 1}
    assert {i["thread_id"] for i in ua["items"] if i["thread_id"]} == {"th_a"}

    # Named admin sees own + legacy NULL-owner threads (not u_a / u_b threads).
    adm = client.get(url, headers=_bearer("u_admin")).json()
    assert {i["thread_id"] for i in adm["items"] if i["thread_id"]} == {"th_admin", "th_legacy"}
    assert adm["counts"]["chat"] == 2 and adm["counts"]["all"] == 5

    # Category filter + stable counts + pagination on real DB.
    edits = client.get(url, params={"category": "edits"}, headers=OP_AUTH).json()
    assert edits["total"] == 1 and edits["counts"] == op["counts"]
    assert edits["items"][0]["event_type"] == "document.renamed"

    page = client.get(url, params={"limit": 3, "offset": 3}, headers=OP_AUTH).json()
    assert page["total"] == 7 and len(page["items"]) == 3
    assert [i["id"] for i in page["items"]] == ids[3:6]

    assert client.get("/api/v1/documents/missing/activity", headers=OP_AUTH).status_code == 404
    assert (
        client.get("/api/v1/documents/act-doc-other/activity", headers=OP_AUTH).status_code == 404
    )


def test_pg_download_written_and_read_back(db: Database, tmp_path: Path) -> None:
    _doc, client = _seed(db, tmp_path)
    resp = client.get(
        f"/api/v1/documents/{DOC_ID}/file",
        params={"disposition": "attachment"},
        headers=OP_AUTH,
    )
    assert resp.status_code == 200
    assert resp.headers["content-disposition"].startswith("attachment")

    audit_repo = PostgresAuditLogRepository(db)
    rows = audit_repo.list_events(
        TENANT, document_id=DOC_ID, event_type_prefixes=("document.downloaded",)
    )
    assert len(rows) == 1
    assert rows[0].metadata["filename"] == "report.pdf"

    body = client.get(
        f"/api/v1/documents/{DOC_ID}/activity", params={"category": "access"}, headers=OP_AUTH
    ).json()
    assert body["total"] == 2
    assert {i["event_type"] for i in body["items"]} == {
        "document.viewed",
        AuditEventType.DOCUMENT_DOWNLOADED.value,
    }
