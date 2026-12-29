"""Real-Postgres integration tests for per-user audit actor filter and privacy guardrails (#1205).

Runs only against DOKTOK_TEST_DATABASE_URL (scratch Postgres). Verifies:
- parameterized `actor` filter, RBAC non-breaking defaults and non-admin prefix scoping;
- pagination + document_id composition with actor filter, length validation, SQL injection safety;
- chat message bodies and memory text NEVER appear in /audit, /stats, document activity,
  /me/history or /admin/users/{id}/history responses (nor in raw document_activity.detail).
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from doktok_api.dependencies import get_search_history_provider, get_search_history_repository
from doktok_api.main import create_app
from doktok_contracts.ports import (
    AuditLogRepository,
    ChatThreadRepository,
    DocumentNoteRepository,
    DocumentRepository,
    LongTermMemoryService,
    TenantRegistry,
)
from doktok_contracts.schemas import (
    AuditEventType,
    Citation,
    Document,
    DocumentStatus,
    Memory,
    Tenant,
    User,
)
from doktok_core.audit.logger import record_activity
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.sessions import issue_access_token
from doktok_storage_postgres import (
    Database,
    PostgresAuditLogRepository,
    PostgresChatThreadRepository,
    PostgresDocumentNoteRepository,
    PostgresDocumentRepository,
    PostgresSearchHistoryRepository,
    PostgresTenantRegistry,
    migrate,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql

DSN = (
    os.environ.get("DOKTOK_TEST_DATABASE_URL")
    or os.environ.get("DOKTOK_DATABASE_URL")
    or "postgresql://doktok:doktok@127.0.0.1:5518/doktok"  # pragma: allowlist secret
)
JWT_SECRET = "audit-privacy-pg-test-secret-32-bytes-minimum"  # pragma: allowlist secret
TENANT_A = "test-audpriv-a"
TENANT_B = "test-audpriv-b"

ALICE = "u-ap-alice"
BOB = "u-ap-bob"
ADMIN = "u-ap-admin"
VIEWER = "u-ap-viewer"
OUTSIDER = "u-ap-outsider"

CHAT_CANARY = "CHAT_BODY_CANARY_773311_SECRET"
CHAT_ASSISTANT_CANARY = "ASSISTANT_BODY_CANARY_994477_SECRET"
MEMORY_CANARY = "MEMORY_TEXT_CANARY_556622_SECRET"
NOTE_CANARY = "TENANT_SHARED_NOTE_CANARY_112233"

_TABLES = (
    "user_search_history",
    "document_activity",
    "document_notes",
    "chat_messages",
    "chat_threads",
    "documents",
    "api_tokens",
    "users",
    "tenants",
)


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
        for table in _TABLES:
            col = "id" if table == "tenants" else "tenant_id"
            conn.execute(
                sql.SQL("DELETE FROM {} WHERE {} LIKE 'test-audpriv%'").format(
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
    migrate(database)
    _clean(database)
    yield database
    _clean(database)
    database.close()


class _FakeMemoryService:
    def __init__(self) -> None:
        self.items: dict[str, Memory] = {
            "mem-alice-1": Memory(id="mem-alice-1", text=MEMORY_CANARY),
        }

    def delete_memory(self, tenant_id: str, user_id: str | None, memory_id: str) -> bool:
        return self.items.pop(memory_id, None) is not None

    def forget_all(self, tenant_id: str, user_id: str | None) -> int:
        n = len(self.items)
        self.items.clear()
        return n


class Env:
    def __init__(
        self,
        app: FastAPI,
        client: TestClient,
        db: Database,
        audit: PostgresAuditLogRepository,
        hist: PostgresSearchHistoryRepository,
    ) -> None:
        self.app = app
        self.client = client
        self.db = db
        self.audit = audit
        self.hist = hist


def _bearer(user_id: str, tenant_id: str = TENANT_A) -> dict[str, str]:
    token = issue_access_token(
        tenant_id=tenant_id, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def env(db: Database, tmp_path: Path) -> Iterator[Env]:
    tenant_registry = PostgresTenantRegistry(db)
    tenant_registry.create_tenant(Tenant(id=TENANT_A, name="Audit Privacy Tenant A"))
    tenant_registry.create_tenant(Tenant(id=TENANT_B, name="Audit Privacy Tenant B"))
    for uid, role in (
        (ALICE, "editor"),
        (BOB, "editor"),
        (VIEWER, "viewer"),
        (ADMIN, "admin"),
    ):
        tenant_registry.create_user(
            User(id=uid, tenant_id=TENANT_A, email=f"{uid}@ap.test", role=role)
        )
    tenant_registry.create_user(
        User(id=OUTSIDER, tenant_id=TENANT_B, email="outsider@ap.test", role="admin")
    )

    docs = PostgresDocumentRepository(db)
    doc_id = "ap-doc-1"
    docs.add(
        Document(
            id=doc_id,
            tenant_id=TENANT_A,
            sha256=hashlib.sha256(doc_id.encode()).hexdigest(),
            original_filename="invoice-ap.pdf",
            detected_mime="application/pdf",
            title="Alice Invoice AP",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    other_doc_id = "ap-doc-bob"
    docs.add(
        Document(
            id=other_doc_id,
            tenant_id=TENANT_A,
            sha256=hashlib.sha256(other_doc_id.encode()).hexdigest(),
            original_filename="contract-bob.pdf",
            detected_mime="application/pdf",
            title="Bob Contract AP",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )

    audit = PostgresAuditLogRepository(db)
    for actor, document_id in ((ALICE, doc_id), (ALICE, doc_id), (BOB, other_doc_id)):
        record_activity(
            audit,
            TENANT_A,
            AuditEventType.DOCUMENT_VIEWED,
            actor=actor,
            actor_kind="user",
            document_id=document_id,
        )
    record_activity(
        audit,
        TENANT_A,
        AuditEventType.AUTH_LOGIN_SUCCEEDED,
        actor=ALICE,
        actor_kind="user",
        details={"email": f"{ALICE}@ap.test"},
    )
    record_activity(
        audit,
        TENANT_B,
        AuditEventType.DOCUMENT_VIEWED,
        actor=OUTSIDER,
        actor_kind="user",
        document_id="ap-doc-tenant-b",
    )

    threads = PostgresChatThreadRepository(db)
    t_del = threads.create_thread(TENANT_A, "Alice delete me", user_id=ALICE)
    threads.append_message(TENANT_A, t_del.id, "user", CHAT_CANARY, user_id=ALICE)
    t_trunc = threads.create_thread(TENANT_A, "Alice truncate me", user_id=ALICE)
    m_trunc = threads.append_message(TENANT_A, t_trunc.id, "user", CHAT_CANARY, user_id=ALICE)
    # Kept thread with assistant answer + citation to ap-doc-1: exercises me/admin history and
    # document activity chat-citation merge with canary bodies present in chat_messages.
    t_keep = threads.create_thread(TENANT_A, "Alice research notes", user_id=ALICE)
    threads.append_message(TENANT_A, t_keep.id, "user", CHAT_CANARY, user_id=ALICE)
    threads.append_message(
        TENANT_A,
        t_keep.id,
        "assistant",
        CHAT_ASSISTANT_CANARY,
        user_id=ALICE,
        is_admin=True,
        citations=[
            Citation(
                index=1,
                document_id=doc_id,
                chunk_id="chunk-ap-1",
                page_start=1,
                page_end=1,
                snippet="Bounded public invoice snippet",
                cited=True,
            )
        ],
    )

    registry = build_registry()
    registry.register(TenantRegistry, tenant_registry)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, threads)  # type: ignore[type-abstract]
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    notes_repo = PostgresDocumentNoteRepository(db)
    registry.register(DocumentNoteRepository, notes_repo)  # type: ignore[type-abstract]
    registry.register(LongTermMemoryService, _FakeMemoryService())

    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"op-static-ap": TENANT_A},
        files_root=str(tmp_path),
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    hist = PostgresSearchHistoryRepository(db)
    app.dependency_overrides[get_search_history_repository] = lambda: hist
    app.dependency_overrides[get_search_history_provider] = lambda: lambda: hist

    with TestClient(app) as client:
        # User A executes private chat deletion + truncation and memory deletion via real endpoints.
        assert (
            client.delete(f"/api/v1/chat/threads/{t_del.id}", headers=_bearer(ALICE)).status_code
            == 204
        )
        assert (
            client.delete(
                f"/api/v1/chat/threads/{t_trunc.id}/messages/{m_trunc.id}/after",
                headers=_bearer(ALICE),
            ).status_code
            == 204
        )
        assert (
            client.delete("/api/v1/chat/memories/mem-alice-1", headers=_bearer(ALICE)).status_code
            == 204
        )
        # User A edits document metadata (bounded location/date diff only) and adds/deletes a note.
        r_meta = client.patch(
            f"/api/v1/documents/{doc_id}/metadata",
            json={"location": "Berlin"},
            headers=_bearer(ALICE),
        )
        assert r_meta.status_code == 200, r_meta.text
        r_note = client.post(
            f"/api/v1/documents/{doc_id}/notes",
            json={"body": NOTE_CANARY},
            headers=_bearer(BOB),
        )
        assert r_note.status_code == 201, r_note.text
        note_id = r_note.json()["id"]
        assert (
            client.delete(
                f"/api/v1/documents/{doc_id}/notes/{note_id}", headers=_bearer(BOB)
            ).status_code
            == 204
        )
        hist.record_search(TENANT_A, ALICE, "alice ordinary search", result_count=1)
        hist.record_search(TENANT_A, BOB, "bob ordinary search", result_count=2)

        yield Env(app, client, db, audit, hist)


def test_actor_filter_admin_scoping_pagination_and_composition(env: Env) -> None:
    c = env.client
    admin = _bearer(ADMIN)

    rows_a = c.get("/api/v1/audit", params={"actor": ALICE, "limit": 100}, headers=admin).json()
    assert rows_a and all(r["actor"] == ALICE for r in rows_a)
    types_a = {r["event_type"] for r in rows_a}
    assert "chat.thread_deleted" in types_a
    assert "chat.thread_truncated" in types_a
    assert "chat.memory_deleted" in types_a
    assert "auth.login_succeeded" in types_a

    rows_b = c.get("/api/v1/audit", params={"actor": BOB}, headers=admin).json()
    assert rows_b and all(r["actor"] == BOB for r in rows_b)
    assert {r["id"] for r in rows_a}.isdisjoint({r["id"] for r in rows_b})

    # Cross-tenant actor id never matches rows in another tenant.
    assert c.get("/api/v1/audit", params={"actor": OUTSIDER}, headers=admin).json() == []
    outsider_admin = _bearer(OUTSIDER, TENANT_B)
    outsider_rows = c.get(
        "/api/v1/audit", params={"actor": OUTSIDER}, headers=outsider_admin
    ).json()
    assert outsider_rows and all(r["actor"] == OUTSIDER for r in outsider_rows)

    # Pagination with actor filter: disjoint ordered pages covering the unpaginated set.
    unpag_ids = [r["id"] for r in rows_a]
    page1 = c.get(
        "/api/v1/audit", params={"actor": ALICE, "limit": 2, "offset": 0}, headers=admin
    ).json()
    page2 = c.get(
        "/api/v1/audit", params={"actor": ALICE, "limit": 2, "offset": 2}, headers=admin
    ).json()
    assert len(page1) == 2 and len(page2) >= 1
    assert [r["id"] for r in page1] == unpag_ids[:2]
    assert [r["id"] for r in page2] == unpag_ids[2:4]

    # Composes with existing document_id filter.
    doc_rows = c.get(
        "/api/v1/audit",
        params={"actor": BOB, "document_id": "ap-doc-bob"},
        headers=admin,
    ).json()
    assert doc_rows and all(
        r["actor"] == BOB and r["document_id"] == "ap-doc-bob" for r in doc_rows
    )
    assert (
        c.get(
            "/api/v1/audit",
            params={"actor": ALICE, "document_id": "ap-doc-bob"},
            headers=admin,
        ).json()
        == []
    )

    # Repository-level actor filter (direct PostgresAuditLogRepository.list_events).
    direct = env.audit.list_events(TENANT_A, actor=ALICE, limit=100)
    assert direct and all(e.actor == ALICE for e in direct)


def test_actor_filter_validation_and_parameterized_sql(env: Env) -> None:
    c = env.client
    admin = _bearer(ADMIN)
    assert c.get("/api/v1/audit?actor=", headers=admin).status_code == 422
    assert c.get("/api/v1/audit", params={"actor": "x" * 129}, headers=admin).status_code == 422
    assert c.get("/api/v1/audit", params={"actor": "x" * 128}, headers=admin).json() == []
    # SQL injection strings are bound as plain %s values, never interpolated into SQL text.
    injected = c.get("/api/v1/audit", params={"actor": "' OR 1=1 --"}, headers=admin)
    assert injected.status_code == 200 and injected.json() == []
    # Trailing-space / case-sensitive values do not over-match other users.
    assert c.get("/api/v1/audit", params={"actor": f"{ALICE} "}, headers=admin).json() == []


def test_rbac_nonbreaking_and_cross_user_private_activity_hidden_for_non_admins(env: Env) -> None:
    c = env.client
    # Current policy (#633 F-19): viewer, editor and admin may all list /api/v1/audit (200).
    # Non-admins are scoped to document./feature./entity. event prefixes; admin sees all types.
    for user_id in (VIEWER, BOB, ADMIN):
        assert c.get("/api/v1/audit", headers=_bearer(user_id)).status_code == 200

    for non_admin in (VIEWER, BOB):
        # Cross-user actor filter on /audit works only inside the existing visible prefixes:
        # never leaks the target user's chat/memory lifecycle, auth, or user-admin events.
        rows = c.get("/api/v1/audit", params={"actor": ALICE}, headers=_bearer(non_admin)).json()
        assert rows and all(r["actor"] == ALICE for r in rows)
        assert all(r["event_type"].startswith(("document.", "feature.", "entity.")) for r in rows)
        unfiltered = c.get("/api/v1/audit", headers=_bearer(non_admin)).json()
        assert all(
            r["event_type"].startswith(("document.", "feature.", "entity.")) for r in unfiltered
        )

    # /stats returns tenant aggregates only and is readable by viewer/editor/admin.
    for user_id in (VIEWER, BOB, ADMIN):
        r = c.get("/api/v1/stats", headers=_bearer(user_id))
        assert r.status_code == 200
        assert isinstance(r.json(), dict)


def test_chat_and_memory_canaries_never_leak_into_audit_history_or_activity(env: Env) -> None:
    c = env.client
    canaries = (CHAT_CANARY, CHAT_ASSISTANT_CANARY, MEMORY_CANARY)

    def assert_no_private_canaries(body: str) -> None:
        for canary in canaries:
            assert canary not in body, f"private canary {canary[:20]} leaked in response"

    admin = _bearer(ADMIN)
    alice = _bearer(ALICE)
    bob = _bearer(BOB)

    # Raw document_activity.detail rows in Postgres themselves must not hold chat/memory text.
    with env.db.connection() as conn:
        raw_details = conn.execute(
            "SELECT COALESCE(detail, '{}'::jsonb)::text FROM document_activity WHERE tenant_id=%s",
            (TENANT_A,),
        ).fetchall()
        detail_blob = "\n".join(r[0] for r in raw_details)
        assert_no_private_canaries(detail_blob)

        audit_rows = conn.execute(
            "SELECT event_type, detail::text FROM document_activity WHERE tenant_id=%s",
            (TENANT_A,),
        ).fetchall()
        for etype, detail_text in audit_rows:
            assert not etype.startswith("chat.") or NOTE_CANARY not in detail_text

    urls_for_admin = [
        "/api/v1/audit?limit=500",
        f"/api/v1/audit?actor={ALICE}&limit=500",
        "/api/v1/stats",
        "/api/v1/documents/ap-doc-1/activity?limit=200",
        "/api/v1/documents/ap-doc-1/activity?category=chat&limit=200",
        f"/api/v1/admin/users/{ALICE}/history?limit=100",
        f"/api/v1/admin/users/{BOB}/history?limit=100",
    ]
    for url in urls_for_admin:
        r = c.get(url, headers=admin)
        assert r.status_code == 200, url
        assert_no_private_canaries(r.text)

    for user_id, headers in ((ALICE, alice), (BOB, bob), (VIEWER, _bearer(VIEWER))):
        urls = [
            "/api/v1/audit?limit=500",
            f"/api/v1/audit?actor={ALICE}&limit=500",
            "/api/v1/stats",
            "/api/v1/documents/ap-doc-1/activity?limit=200",
            "/api/v1/me/history?limit=100",
        ]
        for url in urls:
            r = c.get(url, headers=headers)
            assert r.status_code == 200, f"{user_id} {url}"
            assert_no_private_canaries(r.text)
        # Admin per-user history is admin-only (AdminUser guard) for every non-admin role.
        assert c.get(f"/api/v1/admin/users/{ALICE}/history", headers=headers).status_code == 403
        assert c.get(f"/api/v1/admin/users/{BOB}/history", headers=headers).status_code == 403

    # Own history and admin per-user history show chat thread metadata (title, message_count) only.
    my_hist = c.get("/api/v1/me/history", headers=alice).json()
    assert len(my_hist["recent_threads"]) >= 1
    for t in my_hist["recent_threads"]:
        assert set(t.keys()) == {"id", "title", "updated_at", "message_count"}

    # Notes + metadata boundary: note_added detail is note_id only; metadata_updated carries field
    # diffs bounded to location<=200 chars / ISO date, not document content or note bodies.
    meta_events = [
        e
        for e in env.audit.list_events(TENANT_A, limit=500)
        if e.event_type == "document.metadata_updated"
    ]
    assert meta_events
    assert meta_events[0].metadata["changes"] == {"location": {"old": None, "new": "Berlin"}}
    note_added = [
        e
        for e in env.audit.list_events(TENANT_A, limit=500)
        if e.event_type == "document.note_added"
    ]
    assert note_added and set(note_added[0].metadata.keys()) == {"note_id"}
    # note_deleted snapshots a TENANT-SHARED note body by design (#736); bound_details() on the
    # document activity endpoint bounds it to 500 chars and never sees private chat/memory bodies.
    note_del = [
        e
        for e in env.audit.list_events(TENANT_A, limit=500)
        if e.event_type == "document.note_deleted"
    ]
    assert note_del and note_del[0].metadata.get("body") == NOTE_CANARY

    # Document activity endpoint bounds chat citation snippets and event details to <=500 chars.
    long_text = "L" * 900
    record_activity(
        env.audit,
        TENANT_A,
        AuditEventType.DOCUMENT_VIEWED,
        actor=ALICE,
        actor_kind="user",
        document_id="ap-doc-1",
        details={"long_note": long_text},
    )
    items = c.get("/api/v1/documents/ap-doc-1/activity?limit=200", headers=admin).json()["items"]
    long_items = [i for i in items if "long_note" in i["details"]]
    assert long_items and len(long_items[0]["details"]["long_note"]) == 500
