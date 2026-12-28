"""POST /api/v1/documents/{id}/reingest: re-queue a failed document (tmp filesystem)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import (
    AuditLogRepository,
    DocumentNoteRepository,
    DocumentRepository,
    FeatureRepository,
    IngestionJobRepository,
    KnowledgeGraphRepository,
)
from doktok_contracts.schemas import (
    Document,
    DocumentNote,
    DocumentStatus,
    FeatureStatus,
    IngestionJob,
    JobStatus,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import (
    InMemoryDocumentNoteRepository,
    InMemoryDocumentRepository,
)
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}
TENANT = "tenant-a"
AUTH = {"Authorization": "Bearer tok-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _client(
    files_root: Path,
    docs: InMemoryDocumentRepository,
    job_repo: InMemoryIngestionJobRepository,
    audit: InMemoryAuditLogRepository | None = None,
    kg: InMemoryKnowledgeGraphRepository | None = None,
    features: InMemoryFeatureRepository | None = None,
    notes: InMemoryDocumentNoteRepository | None = None,
) -> TestClient:
    registry = build_registry()
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(IngestionJobRepository, job_repo)  # type: ignore[type-abstract]
    registry.register(FeatureRepository, features or InMemoryFeatureRepository())  # type: ignore[type-abstract]
    registry.register(DocumentNoteRepository, notes or InMemoryDocumentNoteRepository())  # type: ignore[type-abstract]
    registry.register(
        AuditLogRepository,  # type: ignore[type-abstract]
        audit or InMemoryAuditLogRepository(),
    )
    registry.register(KnowledgeGraphRepository, kg or InMemoryKnowledgeGraphRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        tenant_tokens=TOKENS,
        files_root=str(files_root),
        staged_ingestion=True,
        _env_file=None,
    )  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _failed_doc(storage_path: str, status: DocumentStatus = DocumentStatus.FAILED) -> Document:
    return Document(
        id="d1",
        tenant_id=TENANT,
        sha256="a" * 64,
        original_filename="report.pdf",
        status=status,
        storage_path=storage_path,
        created_at=datetime.now(UTC),
    )


def test_reingest_preserves_row_in_place_and_resets_ledger(tmp_path: Path) -> None:
    failed_dir = tmp_path / TENANT / "docs.failed" / "guid1"
    failed_dir.mkdir(parents=True)
    (failed_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")

    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(failed_dir)))
    job_repo = InMemoryIngestionJobRepository()
    job_repo.add(
        IngestionJob(
            id="j1",
            tenant_id=TENANT,
            document_id="d1",
            source_path="/x",
            sha256="a" * 64,
            status=JobStatus.FAILED,
        )
    )
    features = InMemoryFeatureRepository()
    features.seed_for_document(TENANT, "d1", [("extract", 1), ("chunk_embed", 1)])
    for row in features.list_for_document(TENANT, "d1"):
        features.mark_done(row.id, feature_version=row.feature_version)

    resp = _client(tmp_path, docs, job_repo, features=features).post(
        "/api/v1/documents/d1/reingest", headers=AUTH
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["filename"] == "report.pdf" and body["document_id"] == "d1"

    doc = docs.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.PROCESSING
    staged = Path(str(doc.metadata["staged_source"]))
    assert staged.is_file() and staged.parent.parent.name == "in.process"
    assert staged.parent.parent.parent == tmp_path / TENANT
    assert doc.metadata.get("inplace_reextract") is True
    assert job_repo.get(TENANT, "j1") is not None  # job rows never deleted
    rows = features.list_for_document(TENANT, "d1")
    assert rows and all(r.status is FeatureStatus.PENDING for r in rows)


def test_reingest_active_preserves_notes_tags_and_title(tmp_path: Path) -> None:
    active_dir = tmp_path / TENANT / "docs.active" / "guid1"
    active_dir.mkdir(parents=True)
    (active_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    docs = InMemoryDocumentRepository()
    docs.add(
        _failed_doc(str(active_dir), status=DocumentStatus.ACTIVE).model_copy(
            update={"title": "Custom title", "title_source": "manual"}
        )
    )
    docs.tag_links["d1"] = {"tag-1"}
    notes = InMemoryDocumentNoteRepository()
    notes.add_note(
        DocumentNote(
            id="n1",
            tenant_id=TENANT,
            document_id="d1",
            author_id="u1",
            author_email="u@x.com",
            body="keep me",
            created_at=datetime.now(UTC),
        )
    )
    job_repo = InMemoryIngestionJobRepository()

    resp = _client(tmp_path, docs, job_repo, notes=notes).post(
        "/api/v1/documents/d1/reingest", headers=AUTH
    )
    assert resp.status_code == 200  # active docs can be re-ingested now
    doc = docs.get(TENANT, "d1")
    assert doc is not None and doc.id == "d1" and doc.status is DocumentStatus.PROCESSING
    assert doc.title == "Custom title" and doc.title_source == "manual"
    assert docs.tag_links["d1"] == {"tag-1"}
    assert notes.get_note(TENANT, "n1") is not None


def test_reingest_and_rotate_409_when_feature_running(tmp_path: Path) -> None:
    import fitz

    active_dir = tmp_path / TENANT / "docs.active" / "guid1"
    active_dir.mkdir(parents=True)
    pdf = fitz.open()
    pdf.new_page()
    pdf_bytes = pdf.tobytes()
    pdf.close()
    (active_dir / "report.pdf").write_bytes(pdf_bytes)
    docs = InMemoryDocumentRepository()
    docs.add(
        _failed_doc(str(active_dir), status=DocumentStatus.ACTIVE).model_copy(
            update={"detected_mime": "application/pdf"}
        )
    )
    features = InMemoryFeatureRepository()
    features.seed_for_document(TENANT, "d1", [("extract", 1), ("chunk_embed", 1)])
    extract_row = next(
        r for r in features.list_for_document(TENANT, "d1") if r.feature == "extract"
    )
    claimed = features.claim_next(TENANT, now=datetime.now(UTC), reclaim_before=datetime.now(UTC))
    assert claimed is not None and claimed.feature == "extract"
    assert extract_row.id == claimed.id

    client = _client(tmp_path, docs, InMemoryIngestionJobRepository(), features=features)
    assert client.post("/api/v1/documents/d1/reingest", headers=AUTH).status_code == 409
    assert client.post("/api/v1/documents/d1/rotate", headers=AUTH).status_code == 409
    doc = docs.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.ACTIVE


def test_reingest_and_rotate_return_404_for_missing_doc(tmp_path: Path) -> None:
    client = _client(tmp_path, InMemoryDocumentRepository(), InMemoryIngestionJobRepository())
    assert client.post("/api/v1/documents/missing/reingest", headers=AUTH).status_code == 404
    assert client.post("/api/v1/documents/missing/rotate", headers=AUTH).status_code == 404


def test_delete_does_not_purge_another_documents_job(tmp_path: Path) -> None:
    # Two documents share the same content hash (e.g. an active document plus a stale failed twin).
    # Deleting one must remove only its own job, never the other document's job (regression for the
    # delete-by-content-hash bug that left active documents with no ingestion job).
    d1_dir = tmp_path / TENANT / "docs.failed" / "guid1"
    d1_dir.mkdir(parents=True)
    (d1_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(d1_dir)))  # id "d1", sha "a"*64
    docs.add(
        Document(
            id="d2",
            tenant_id=TENANT,
            sha256="a" * 64,  # same content as d1
            original_filename="report.pdf",
            status=DocumentStatus.ACTIVE,
            storage_path=str(tmp_path),
            created_at=datetime.now(UTC),
        )
    )
    job_repo = InMemoryIngestionJobRepository()
    job_repo.add(
        IngestionJob(
            id="j1",
            tenant_id=TENANT,
            document_id="d1",
            source_path="/x",
            sha256="a" * 64,
            status=JobStatus.FAILED,
        )
    )
    job_repo.add(
        IngestionJob(
            id="j2",
            tenant_id=TENANT,
            document_id="d2",
            source_path="/y",
            sha256="a" * 64,
            status=JobStatus.ACTIVE,
        )
    )

    resp = _client(tmp_path, docs, job_repo).delete("/api/v1/documents/d1", headers=AUTH)
    assert resp.status_code == 200

    assert job_repo.get(TENANT, "j1") is None  # the deleted document's job is gone
    assert job_repo.get(TENANT, "j2") is not None  # the other document's job survives
    assert docs.get(TENANT, "d2") is not None  # and so does the other document


def test_reingest_enhanced_keeps_profile_and_stages_in_process(tmp_path: Path) -> None:
    active_dir = tmp_path / TENANT / "docs.active" / "guid1"
    active_dir.mkdir(parents=True)
    (active_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(active_dir), status=DocumentStatus.ACTIVE))

    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository()).post(
        "/api/v1/documents/d1/reingest?profile=enhanced", headers=AUTH
    )
    assert resp.status_code == 200 and resp.json()["profile"] == "enhanced"
    assert resp.json()["document_id"] == "d1"
    doc = docs.get(TENANT, "d1")
    assert doc is not None
    staged = Path(str(doc.metadata["staged_source"]))
    assert staged.is_file() and staged.parent.parent.name == "in.process"


def test_rotate_document_preserves_id_and_stages_rotated_pdf(tmp_path: Path) -> None:
    import fitz

    active_dir = tmp_path / TENANT / "docs.active" / "guid1"
    active_dir.mkdir(parents=True)
    doc = fitz.open()
    doc.new_page()
    (active_dir / "report.pdf").write_bytes(doc.tobytes())
    doc.close()

    docs = InMemoryDocumentRepository()
    record = _failed_doc(str(active_dir), status=DocumentStatus.ACTIVE).model_copy(
        update={"detected_mime": "application/pdf"}
    )
    docs.add(record)

    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository()).post(
        "/api/v1/documents/d1/rotate?degrees=90", headers=AUTH
    )
    assert resp.status_code == 200 and resp.json()["degrees"] == "90"
    assert resp.json()["document_id"] == "d1" and resp.json()["status"] == "queued"

    updated = docs.get(TENANT, "d1")
    assert updated is not None and updated.status is DocumentStatus.PROCESSING
    staged = Path(str(updated.metadata["staged_source"]))
    assert staged.is_file()
    with fitz.open(stream=staged.read_bytes(), filetype="pdf") as rotated:
        assert rotated[0].rotation == 90


def test_rotate_invalid_degrees_still_422(tmp_path: Path) -> None:
    active_dir = tmp_path / TENANT / "docs.active" / "guid1"
    active_dir.mkdir(parents=True)
    (active_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    docs = InMemoryDocumentRepository()
    docs.add(
        _failed_doc(str(active_dir), status=DocumentStatus.ACTIVE).model_copy(
            update={"detected_mime": "application/pdf"}
        )
    )
    client = _client(tmp_path, docs, InMemoryIngestionJobRepository())
    assert client.post("/api/v1/documents/d1/rotate?degrees=45", headers=AUTH).status_code == 422


def test_rotate_requires_token(tmp_path: Path) -> None:
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(tmp_path)))
    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository()).post(
        "/api/v1/documents/d1/rotate"
    )
    assert resp.status_code == 401


def test_reingest_requires_token(tmp_path: Path) -> None:
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(tmp_path)))
    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository()).post(
        "/api/v1/documents/d1/reingest"
    )
    assert resp.status_code == 401


def test_delete_removes_file_and_record(tmp_path: Path) -> None:
    failed_dir = tmp_path / TENANT / "docs.failed" / "guid1"
    failed_dir.mkdir(parents=True)
    (failed_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(failed_dir)))
    audit = InMemoryAuditLogRepository()

    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository(), audit).delete(
        "/api/v1/documents/d1", headers=AUTH
    )
    assert resp.status_code == 200 and resp.json()["status"] == "deleted"
    assert not failed_dir.exists()  # files removed
    assert docs.get(TENANT, "d1") is None  # record removed

    # The deletion is logged with the identity snapshot, so the row survives the document's removal.
    events = audit.list_events(TENANT, document_id="d1")
    assert [e.event_type for e in events] == ["document.deleted"]
    assert events[0].actor_kind == "user"
    assert events[0].doc_filename == "report.pdf"


def test_delete_purges_orphaned_kg_nodes(tmp_path: Path) -> None:
    from doktok_contracts.schemas import EntityType, KgEntity
    from doktok_core.knowledge_graph.resolve import canonical_entity_id

    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(tmp_path)))
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            KgEntity(
                id=canonical_entity_id(TENANT, EntityType.ORG.value, "ghost"),
                tenant_id=TENANT,
                entity_type=EntityType.ORG,
                normalized_value="ghost",
            )
        ]
    )
    assert kg.entity_count(TENANT) == 1

    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository(), kg=kg).delete(
        "/api/v1/documents/d1", headers=AUTH
    )
    assert resp.status_code == 200
    assert kg.entity_count(TENANT) == 0  # deletion swept the orphaned node


def test_delete_requires_token(tmp_path: Path) -> None:
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(tmp_path)))
    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository()).delete("/api/v1/documents/d1")
    assert resp.status_code == 401


def test_delete_is_idempotent_for_missing_document(tmp_path: Path) -> None:
    # A retried DELETE of an already-removed document succeeds (idempotent), not 404.
    docs = InMemoryDocumentRepository()
    resp = _client(tmp_path, docs, InMemoryIngestionJobRepository()).delete(
        "/api/v1/documents/gone", headers=AUTH
    )
    assert resp.status_code == 200 and resp.json()["status"] == "deleted"


def test_reingest_failed_extract_interrupted_reads_staged_source(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    staged = files_root / TENANT / "in.process" / "job123" / "source.pdf"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"%PDF-1.4 staged original bytes")

    doc = _failed_doc("", status=DocumentStatus.FAILED).model_copy(
        update={
            "storage_path": None,
            "original_filename": "0002763.pdf",
            "metadata": {"staged_source": str(staged), "error_code": "extract_interrupted"},
        }
    )
    docs = InMemoryDocumentRepository()
    docs.add(doc)
    job_repo = InMemoryIngestionJobRepository()

    resp = _client(files_root, docs, job_repo).post("/api/v1/documents/d1/reingest", headers=AUTH)
    assert resp.status_code == 200, resp.text
    updated = docs.get(TENANT, "d1")
    assert updated is not None and updated.status is DocumentStatus.PROCESSING
    queued = Path(str(updated.metadata["staged_source"]))
    assert queued.name == "0002763.pdf"
    assert queued.read_bytes() == b"%PDF-1.4 staged original bytes"
    assert "error_code" not in updated.metadata


def test_reingest_staged_source_outside_files_root_refused(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    files_root.mkdir()
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"secret outside")
    doc = _failed_doc("", status=DocumentStatus.FAILED).model_copy(
        update={"storage_path": None, "metadata": {"staged_source": str(outside)}}
    )
    docs = InMemoryDocumentRepository()
    docs.add(doc)

    resp = _client(files_root, docs, InMemoryIngestionJobRepository()).post(
        "/api/v1/documents/d1/reingest", headers=AUTH
    )
    assert resp.status_code == 404
    assert outside.exists() and docs.get(TENANT, "d1") is not None


def test_feature_retry_extract_on_failed_doc_reingests_and_other_features_409(
    tmp_path: Path,
) -> None:
    failed_dir = tmp_path / TENANT / "docs.failed" / "guid9"
    failed_dir.mkdir(parents=True)
    (failed_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(failed_dir), status=DocumentStatus.FAILED))
    features = InMemoryFeatureRepository(document_repo=docs)
    features.seed_for_document(TENANT, "d1", [("extract", 1), ("entities", 1)])
    for row in features.list_for_document(TENANT, "d1"):
        features.mark_failed(row.id, error="boom", next_attempt_at=datetime.now(UTC), terminal=True)

    client = _client(tmp_path, docs, InMemoryIngestionJobRepository(), features=features)
    other = client.post("/api/v1/documents/d1/features/entities/retry", headers=AUTH)
    assert other.status_code == 409
    assert "failed" in other.json()["detail"]
    # Non-extract retry did not flip any feature row.
    assert all(r.status is FeatureStatus.FAILED for r in features.list_for_document(TENANT, "d1"))

    extract = client.post("/api/v1/documents/d1/features/extract/retry", headers=AUTH)
    assert extract.status_code == 200, extract.text
    assert extract.json() == {"status": "queued"}
    doc = docs.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.PROCESSING
    assert all(
        r.status is FeatureStatus.PENDING and r.attempts == 0
        for r in features.list_for_document(TENANT, "d1")
    )


def test_feature_retry_running_feature_returns_409_not_404(tmp_path: Path) -> None:
    active_dir = tmp_path / TENANT / "docs.active" / "guid7"
    active_dir.mkdir(parents=True)
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(active_dir), status=DocumentStatus.ACTIVE))
    features = InMemoryFeatureRepository(document_repo=docs)
    features.seed_for_document(TENANT, "d1", [("entities", 1)])
    now = datetime.now(UTC)
    claimed = features.claim_next(TENANT, now=now, reclaim_before=now)
    assert claimed is not None and claimed.feature == "entities"

    client = _client(tmp_path, docs, InMemoryIngestionJobRepository(), features=features)
    resp = client.post("/api/v1/documents/d1/features/entities/retry", headers=AUTH)
    assert resp.status_code == 409
    assert "running" in resp.json()["detail"]


def test_reingest_rotate_and_failed_extract_retry_409_when_staged_ingestion_disabled(
    tmp_path: Path,
) -> None:
    active_dir = tmp_path / TENANT / "docs.active" / "guid-ns"
    active_dir.mkdir(parents=True)
    (active_dir / "report.pdf").write_bytes(b"%PDF-1.4 fake")
    docs = InMemoryDocumentRepository()
    docs.add(_failed_doc(str(active_dir), status=DocumentStatus.FAILED))
    features = InMemoryFeatureRepository(document_repo=docs)
    features.seed_for_document(TENANT, "d1", [("extract", 1)])

    registry = build_registry()
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(IngestionJobRepository, InMemoryIngestionJobRepository())  # type: ignore[type-abstract]
    registry.register(FeatureRepository, features)  # type: ignore[type-abstract]
    registry.register(
        AuditLogRepository,  # type: ignore[type-abstract]
        InMemoryAuditLogRepository(),
    )
    settings = Settings(
        env="test",
        tenant_tokens=TOKENS,
        files_root=str(tmp_path),
        staged_ingestion=False,
        _env_file=None,
    )  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    assert client.post("/api/v1/documents/d1/reingest", headers=AUTH).status_code == 409
    assert client.post("/api/v1/documents/d1/rotate?degrees=90", headers=AUTH).status_code == 409
    retry = client.post("/api/v1/documents/d1/features/extract/retry", headers=AUTH)
    assert retry.status_code == 409
    assert "staged" in retry.json()["detail"]

    doc = docs.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.FAILED
    rows = features.list_for_document(TENANT, "d1")
    assert rows[0].status is FeatureStatus.PENDING
