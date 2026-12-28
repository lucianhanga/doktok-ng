"""Job Retry after real pipeline failure/quarantine delegates to document re-extract (#1219)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from doktok_api.main import create_app
from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    DocumentRepository,
    FeatureRepository,
    IngestionJobRepository,
)
from doktok_contracts.schemas import DocumentStatus, FeatureStatus, JobStatus
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.pipeline import IngestionServices, process_file
from doktok_core.registry import build_registry
from doktok_core.security.policy import DefaultSecurityPolicy
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from doktok_modalities_files import DirectTextExtractor, PyMuPdfTextExtractor
from doktok_storage_filesystem import LocalFileStorage, QuarantineService, Sha256HashService
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}
AUTH = {"Authorization": "Bearer tok-a"}
TENANT = "tenant-a"


class _Mime:
    def __init__(self, mime: str) -> None:
        self._mime = mime

    def detect(self, path: str) -> str:
        return self._mime


def _services(
    tmp_path: Path,
    mime: str,
    docs: InMemoryDocumentRepository,
    jobs: InMemoryIngestionJobRepository,
    features: InMemoryFeatureRepository,
) -> tuple[IngestionServices, FilesystemLayout]:
    layout = FilesystemLayout(tmp_path, TENANT)
    layout.ensure()
    return (
        IngestionServices(
            tenant_id=TENANT,
            job_repo=jobs,
            document_repo=docs,
            file_storage=LocalFileStorage(),
            hash_service=Sha256HashService(),
            mime_detector=_Mime(mime),
            security_policy=DefaultSecurityPolicy(
                max_file_mb=10, dangerous_mimes=frozenset({"application/x-danger"})
            ),
            quarantine_service=QuarantineService(layout),
            text_extractor=DirectTextExtractor(),
            pdf_extractor=PyMuPdfTextExtractor(),
            layout=layout,
        ),
        layout,
    )


def _client(
    tmp_path: Path,
    docs: InMemoryDocumentRepository,
    jobs: InMemoryIngestionJobRepository,
    features: InMemoryFeatureRepository,
) -> TestClient:
    registry = build_registry()
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(IngestionJobRepository, jobs)  # type: ignore[type-abstract]
    registry.register(FeatureRepository, features)  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens=TOKENS,
        files_root=str(tmp_path),
        staged_ingestion=True,
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry))


def test_failed_unsupported_type_job_retry_reextracts_document_in_place(tmp_path: Path) -> None:
    docs = InMemoryDocumentRepository()
    jobs = InMemoryIngestionJobRepository()
    features = InMemoryFeatureRepository()
    services, layout = _services(tmp_path, "application/x-unknown", docs, jobs, features)

    src = layout.ingest / "broken.bin"
    src.write_bytes(b"\x00\x01\x02 unsupported payload")
    failed_job = process_file(services, str(src))

    assert failed_job.status is JobStatus.FAILED
    assert failed_job.error_code == "unsupported_type"
    assert failed_job.document_id is not None
    relocated = Path(failed_job.source_path)
    assert relocated.is_file() and layout.docs_failed in relocated.parents
    # Persisted job row has the updated source_path too (not the old in.process path).
    assert jobs.get(TENANT, failed_job.id).source_path == failed_job.source_path  # type: ignore[union-attr]
    failed_doc = docs.get(TENANT, failed_job.document_id)
    assert failed_doc is not None and failed_doc.status is DocumentStatus.FAILED
    assert Path(str(failed_doc.storage_path)) == relocated.parent

    # Simulate a legacy row whose persisted source_path still points into in.process (gone).
    legacy = failed_job.model_copy(
        update={"source_path": str(layout.in_process / failed_job.id / "missing.bin")}
    )
    jobs.update(legacy)

    features.seed_for_document(TENANT, failed_doc.id, [("extract", 1), ("chunk_embed", 1)])
    for row in features.list_for_document(TENANT, failed_doc.id):
        features.mark_done(row.id, feature_version=row.feature_version)

    client = _client(tmp_path, docs, jobs, features)
    resp = client.post(f"/api/v1/ingestion/jobs/{failed_job.id}/retry", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["id"] == failed_job.id

    requeued = docs.get(TENANT, failed_doc.id)
    assert requeued is not None and requeued.status is DocumentStatus.PROCESSING
    staged = Path(str(requeued.metadata["staged_source"]))
    assert staged.is_file() and staged.read_bytes() == b"\x00\x01\x02 unsupported payload"
    # Original failed artifact is left untouched; features all reset to pending atomically.
    assert relocated.is_file()
    rows = features.list_for_document(TENANT, failed_doc.id)
    assert rows and all(r.status is FeatureStatus.PENDING and r.attempts == 0 for r in rows)

    # Reconciler can now claim extract (and nothing downstream before extract is done).
    now = datetime.now(UTC)
    claimed = features.claim_next(TENANT, now=now, reclaim_before=now - timedelta(minutes=5))
    assert claimed is not None and claimed.feature == "extract"


def test_quarantine_job_updates_source_path_to_quarantined_file(tmp_path: Path) -> None:
    docs = InMemoryDocumentRepository()
    jobs = InMemoryIngestionJobRepository()
    features = InMemoryFeatureRepository()
    services, layout = _services(tmp_path, "application/x-danger", docs, jobs, features)

    src = layout.ingest / "danger.bin"
    src.write_bytes(b"MZ dangerous bytes")
    job = process_file(services, str(src))

    assert job.status is JobStatus.QUARANTINED
    assert Path(job.source_path).is_file()
    assert Path(job.source_path).parent == layout.quarantine_dir(job.id)
    assert jobs.get(TENANT, job.id).source_path == job.source_path  # type: ignore[union-attr]
