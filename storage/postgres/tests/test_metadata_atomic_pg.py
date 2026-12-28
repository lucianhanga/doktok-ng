"""Real-Postgres tests for #1222 atomic partial/reset ``PATCH /metadata`` overrides.

Covers single-statement ``UPDATE ... CASE ... RETURNING`` semantics: partial updates never revert
concurrently committed fields, resets read fresh ``auto_*`` columns inside SQL (not a stale Python
snapshot), explicit null sets a manual None, invalid combinations / missing rows write no audit,
and two concurrent threads patching disjoint fields from the same base snapshot both survive.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from doktok_api.routers.documents import MetadataUpdate, update_document_metadata
from doktok_contracts.schemas import (
    AuditEvent,
    AuditEventType,
    Document,
    DocumentStatus,
    TenantContext,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_storage_postgres import Database, PostgresDocumentRepository
from fastapi import HTTPException

TENANT_A = "test-meta-atomic-a"
TENANT_B = "test-meta-atomic-b"


def _doc(doc_id: str, tenant: str = TENANT_A) -> Document:
    import hashlib

    return Document(
        id=doc_id,
        tenant_id=tenant,
        sha256=hashlib.sha256(doc_id.encode()).hexdigest(),
        original_filename=f"{doc_id}.pdf",
        detected_mime="application/pdf",
        title=doc_id,
        status=DocumentStatus.ACTIVE,
        storage_path=f"/docs.active/{doc_id}",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
        document_date=date(2024, 3, 1),
        location="Berlin",
        auto_document_date=date(2024, 3, 1),
        auto_location="Berlin",
    )


def _metadata_audit_events(
    audit: InMemoryAuditLogRepository, tenant: str = TENANT_A
) -> list[AuditEvent]:
    return [
        e
        for e in audit.list_events(tenant, limit=50)
        if e.event_type == AuditEventType.DOCUMENT_METADATA_UPDATED.value
    ]


def test_router_location_patch_does_not_revert_concurrently_committed_date(db: Database) -> None:
    repo = PostgresDocumentRepository(db)
    audit = InMemoryAuditLogRepository()
    repo.add(_doc("pg-atomic-1"))

    real_get = repo.get
    intervened = False

    def _get_then_external_auto(tenant_id: str, document_id: str) -> Document | None:
        nonlocal intervened
        snap = real_get(tenant_id, document_id)
        if not intervened:
            intervened = True
            # Auto metadata run commits AFTER the router snapshot read but BEFORE the UPDATE.
            repo.set_metadata(
                tenant_id,
                document_id,
                title=None,
                document_date=date(2026, 6, 1),
                location="Leipzig",
                summary="s",
            )
        return snap

    repo.get = _get_then_external_auto  # type: ignore[method-assign]
    result = update_document_metadata(
        "pg-atomic-1",
        MetadataUpdate(location="Munich"),
        TenantContext(tenant_id=TENANT_A),
        repo,
        audit,
    )
    assert result.location == "Munich" and result.location_source == "manual"
    assert result.document_date == date(2026, 6, 1)
    assert result.document_date_source == "auto"

    stored = real_get(TENANT_A, "pg-atomic-1")
    assert stored is not None
    assert stored.location == "Munich" and stored.document_date == date(2026, 6, 1)

    events = _metadata_audit_events(audit)
    assert len(events) == 1
    details = events[0].metadata
    assert details["fields"] == ["location"]
    assert details["changes"] == {"location": {"old": "Berlin", "new": "Munich"}}


def test_interleaved_stale_snapshot_partial_updates_both_survive(db: Database) -> None:
    repo = PostgresDocumentRepository(db)
    audit = InMemoryAuditLogRepository()
    repo.add(_doc("pg-atomic-2"))
    tenant = TenantContext(tenant_id=TENANT_A)

    update_document_metadata(
        "pg-atomic-2",
        MetadataUpdate(document_date=date(2021, 5, 6)),
        tenant,
        repo,
        audit,
    )
    # Second writer holds a stale snapshot (Berlin, 2024-03-01) and explicitly passes the stale date
    # too: update_date=False must make the single UPDATE statement ignore date parameters entirely.
    second = repo.set_metadata_overrides(
        TENANT_A,
        "pg-atomic-2",
        document_date=date(2024, 3, 1),
        location="Bonn",
        document_date_source="auto",
        location_source="manual",
        update_date=False,
        update_location=True,
    )
    assert second is not None
    assert second.location == "Bonn" and second.location_source == "manual"
    assert second.document_date == date(2021, 5, 6) and second.document_date_source == "manual"
    assert repo.get(TENANT_A, "pg-atomic-2") == second


def test_two_threads_patching_disjoint_fields_concurrently_both_survive(db: Database) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    repo = PostgresDocumentRepository(db)
    ids = [f"pg-thread-{i}" for i in range(12)]
    for doc_id in ids:
        repo.add(_doc(doc_id))
    barrier = threading.Barrier(2)

    def _patch_date(doc_id: str) -> None:
        repo.get(TENANT_A, doc_id)
        barrier.wait(timeout=10)
        repo.set_metadata_overrides(
            TENANT_A,
            doc_id,
            document_date=date(2022, 2, 22),
            location=None,
            document_date_source="manual",
            location_source="manual",
            update_date=True,
            update_location=False,
        )

    def _patch_location(doc_id: str) -> None:
        repo.get(TENANT_A, doc_id)
        barrier.wait(timeout=10)
        repo.set_metadata_overrides(
            TENANT_A,
            doc_id,
            document_date=None,
            location="Hamburg",
            document_date_source="manual",
            location_source="manual",
            update_date=False,
            update_location=True,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        for doc_id in ids:
            futures = [pool.submit(_patch_date, doc_id), pool.submit(_patch_location, doc_id)]
            for f in futures:
                f.result(timeout=15)

    for doc_id in ids:
        doc = repo.get(TENANT_A, doc_id)
        assert doc is not None
        assert doc.document_date == date(2022, 2, 22) and doc.document_date_source == "manual"
        assert doc.location == "Hamburg" and doc.location_source == "manual"


def test_reset_location_reads_fresh_auto_location_committed_after_snapshot(db: Database) -> None:
    repo = PostgresDocumentRepository(db)
    audit = InMemoryAuditLogRepository()
    repo.add(_doc("pg-reset-1"))
    real_get = repo.get
    done = False

    def _get_then_change_auto_location(tenant_id: str, document_id: str) -> Document | None:
        nonlocal done
        snap = real_get(tenant_id, document_id)
        if not done:
            done = True
            # Also lock date manual so the reset_location-only PATCH must leave it untouched.
            repo.set_metadata_overrides(
                tenant_id,
                document_id,
                document_date=date(2019, 9, 9),
                location="ManualLoc",
                document_date_source="manual",
                location_source="manual",
            )
            repo.set_metadata(
                tenant_id,
                document_id,
                title=None,
                document_date=date(2026, 11, 12),
                location="BrandNewAutoCity",
                summary="s",
            )
        return snap

    repo.get = _get_then_change_auto_location  # type: ignore[method-assign]
    result = update_document_metadata(
        "pg-reset-1",
        MetadataUpdate(reset_location=True),
        TenantContext(tenant_id=TENANT_A),
        repo,
        audit,
    )
    assert result.location == "BrandNewAutoCity" and result.location_source == "auto"
    assert result.document_date == date(2019, 9, 9) and result.document_date_source == "manual"
    events = _metadata_audit_events(audit)
    assert len(events) == 1
    details = events[0].metadata
    assert details["reset"] == ["location"]
    assert details["changes"] == {"location": {"old": "Berlin", "new": "BrandNewAutoCity"}}


def test_explicit_null_reset_fallback_and_inmemory_parity(db: Database) -> None:
    repo = PostgresDocumentRepository(db)
    audit = InMemoryAuditLogRepository()
    tenant = TenantContext(tenant_id=TENANT_A)
    doc = _doc("pg-null-1")
    repo.add(doc)

    nulled = update_document_metadata(
        "pg-null-1",
        MetadataUpdate(location=None),
        tenant,
        repo,
        audit,
    )
    assert nulled.location is None and nulled.location_source == "manual"
    assert nulled.document_date == date(2024, 3, 1)

    # When auto_location is NULL, reset falls back to COALESCE(auto_location, location)
    # (the current location).
    with db.connection() as conn:
        conn.execute("UPDATE documents SET auto_location=NULL WHERE id=%s", ("pg-null-1",))
    repo.set_metadata_overrides(
        TENANT_A,
        "pg-null-1",
        document_date=None,
        location="KeptManual",
        document_date_source="manual",
        location_source="manual",
        update_date=False,
        update_location=True,
    )
    reset = repo.set_metadata_overrides(
        TENANT_A,
        "pg-null-1",
        document_date=None,
        location=None,
        document_date_source="manual",
        location_source="manual",
        update_date=False,
        update_location=False,
        reset_location=True,
    )
    assert reset is not None
    assert reset.location == "KeptManual" and reset.location_source == "auto"

    # Cross-tenant and missing ids return None (repo) / 404 without audit (router).
    other = _doc("pg-null-b", TENANT_B)
    repo.add(other)
    missing_result = repo.set_metadata_overrides(
        TENANT_A,
        "pg-null-b",
        document_date=None,
        location="Hacked",
        document_date_source="manual",
        location_source="manual",
    )
    assert missing_result is None
    audit_before = len(_metadata_audit_events(audit))
    with pytest.raises(HTTPException) as exc_info:
        update_document_metadata(
            "pg-null-b",
            MetadataUpdate(location="Hacked"),
            tenant,
            repo,
            audit,
        )
    assert exc_info.value.status_code == 404
    assert len(_metadata_audit_events(audit)) == audit_before


def test_422_combination_and_noop_write_no_audit_and_leave_row_untouched(db: Database) -> None:
    repo = PostgresDocumentRepository(db)
    audit = InMemoryAuditLogRepository()
    repo.add(_doc("pg-422-1"))
    tenant = TenantContext(tenant_id=TENANT_A)

    with pytest.raises(HTTPException) as exc_info:
        update_document_metadata(
            "pg-422-1",
            MetadataUpdate(location="X", reset_location=True),
            tenant,
            repo,
            audit,
        )
    assert exc_info.value.status_code == 422

    with pytest.raises(HTTPException) as exc_info:
        update_document_metadata(
            "pg-422-1",
            MetadataUpdate(document_date=date(2020, 1, 1), reset_document_date=True),
            tenant,
            repo,
            audit,
        )
    assert exc_info.value.status_code == 422

    noop = update_document_metadata("pg-422-1", MetadataUpdate(), tenant, repo, audit)
    assert noop.location == "Berlin" and noop.document_date == date(2024, 3, 1)
    assert _metadata_audit_events(audit) == []
