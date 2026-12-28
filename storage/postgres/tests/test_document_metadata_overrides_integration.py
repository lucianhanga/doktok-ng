"""Postgres integration tests for manual Location / Document Date overrides (#1095): migration
0070 columns, set_metadata manual guards + auto_* shadow tracking, atomic set_metadata_overrides."""

from __future__ import annotations

from datetime import UTC, date, datetime

from doktok_contracts.schemas import Document, DocumentStatus
from doktok_storage_postgres import Database, PostgresDocumentRepository

TENANT_A = "test-meta-a"
TENANT_B = "test-meta-b"


def _doc(doc_id: str, tenant: str) -> Document:
    return Document(
        id=doc_id,
        tenant_id=tenant,
        sha256=(doc_id + "0" * 64)[:64],
        original_filename=f"{doc_id}.pdf",
        detected_mime="application/pdf",
        title=doc_id,
        status=DocumentStatus.ACTIVE,
        storage_path=f"/docs.active/{doc_id}",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
        document_date=date(2024, 3, 1),
        location="Berlin",
    )


def test_metadata_overrides_survive_set_metadata_and_roundtrip_columns(db: Database) -> None:
    repo = PostgresDocumentRepository(db)
    repo.add(_doc("meta-doc-1", TENANT_A))
    repo.add(_doc("meta-doc-2", TENANT_B))

    initial = repo.get(TENANT_A, "meta-doc-1")
    assert initial is not None
    assert initial.document_date_source == "auto" and initial.location_source == "auto"

    repo.set_metadata(
        TENANT_A,
        "meta-doc-1",
        title="Initial title",
        document_date=date(2024, 3, 1),
        location="Berlin",
        summary="s0",
    )
    initial = repo.get(TENANT_A, "meta-doc-1")
    assert initial is not None
    assert initial.auto_document_date == date(2024, 3, 1) and initial.auto_location == "Berlin"

    repo.set_metadata_overrides(
        TENANT_A,
        "meta-doc-1",
        document_date=date(2022, 12, 24),
        location="Nuremberg",
        document_date_source="manual",
        location_source="manual",
    )
    repo.set_metadata(
        TENANT_A,
        "meta-doc-1",
        title="New auto title",
        document_date=date(2026, 1, 2),
        location="Leipzig",
        summary="s1",
    )

    doc = repo.get(TENANT_A, "meta-doc-1")
    assert doc is not None
    assert doc.title == "New auto title"
    assert doc.document_date == date(2022, 12, 24) and doc.document_date_source == "manual"
    assert doc.location == "Nuremberg" and doc.location_source == "manual"
    assert doc.auto_document_date == date(2026, 1, 2) and doc.auto_location == "Leipzig"
    assert doc.summary == "s1"

    # list_documents / get_many share _row_to_document and _DOC_COLUMNS.
    listed, _, _ = repo.list_documents(TENANT_A)
    assert [d.id for d in listed] == ["meta-doc-1"]
    assert listed[0].location == "Nuremberg" and listed[0].location_source == "manual"
    assert repo.get_many(TENANT_A, ["meta-doc-1"])[0].location == "Nuremberg"

    # Simulate reset-to-auto after reprocessing.
    repo.set_metadata_overrides(
        TENANT_A,
        "meta-doc-1",
        document_date=doc.auto_document_date,
        location=doc.auto_location,
        document_date_source="auto",
        location_source="auto",
    )
    reset = repo.get(TENANT_A, "meta-doc-1")
    assert reset is not None
    assert reset.document_date == date(2026, 1, 2) and reset.document_date_source == "auto"
    assert reset.location == "Leipzig" and reset.location_source == "auto"

    # Tenant isolation: cross-tenant override is a no-op.
    repo.set_metadata_overrides(
        TENANT_A,
        "meta-doc-2",
        document_date=None,
        location="Hacked",
        document_date_source="manual",
        location_source="manual",
    )
    other = repo.get(TENANT_B, "meta-doc-2")
    assert other is not None and other.location == "Berlin" and other.location_source == "auto"


def test_explicit_null_manual_values_are_protected(db: Database) -> None:
    repo = PostgresDocumentRepository(db)
    repo.add(_doc("meta-null-1", TENANT_A))
    repo.set_metadata_overrides(
        TENANT_A,
        "meta-null-1",
        document_date=None,
        location=None,
        document_date_source="manual",
        location_source="manual",
    )
    repo.set_metadata(
        TENANT_A,
        "meta-null-1",
        title=None,
        document_date=date(2025, 5, 5),
        location="Auto City",
        summary=None,
    )
    doc = repo.get(TENANT_A, "meta-null-1")
    assert doc is not None
    assert doc.document_date is None and doc.location is None
    assert doc.auto_document_date == date(2025, 5, 5) and doc.auto_location == "Auto City"
