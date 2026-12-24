"""#911: ExtractStage terminal failure under reconciler leaves no done features."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from doktok_contracts.errors import RenderLimitExceededError
from doktok_contracts.schemas import Document, DocumentStatus, FeatureStatus
from doktok_core.extraction.service import ExtractionResult
from doktok_core.features.reconciler import FeatureReconciler
from doktok_core.ingestion.extract_stage import ExtractStage
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_storage_filesystem import LocalFileStorage
from doktok_storage_postgres import Database, PostgresDocumentRepository, PostgresFeatureRepository

TENANT = "test-a"


@pytest.mark.parametrize("mode", ["render_limit", "source_missing"])
def test_extract_terminal_failure_leaves_all_features_failed_not_done(
    db: Database, tmp_path: Path, mode: str
) -> None:
    files_root = str(tmp_path / "files")
    layout = FilesystemLayout(files_root, TENANT)
    layout.ensure()

    doc_id = f"self-fail-{mode}"
    staged = tmp_path / f"{doc_id}-source.pdf"
    if mode == "render_limit":
        staged.write_bytes(b"%PDF-1.4 staged content")
    # source_missing: staged file intentionally absent (and no docs.active artifact copy exists)

    docs = PostgresDocumentRepository(db)
    docs.add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "c" * 64)[:64],
            original_filename=f"{doc_id}.pdf",
            status=DocumentStatus.PROCESSING,
            created_at=datetime.now(UTC),
            metadata={"staged_source": str(staged)},
        )
    )
    feats = PostgresFeatureRepository(db)
    feats.seed_for_document(TENANT, doc_id, [("extract", 1)])

    def extractor(tenant_id: str, mime: str, path: str) -> tuple[ExtractionResult, bytes | None]:
        if mode == "source_missing":
            raise AssertionError("extractor must not run without a staged source file")
        raise RenderLimitExceededError("page exceeds render limit")

    stage = ExtractStage(docs, LocalFileStorage(), files_root, extractor)
    rec = FeatureReconciler(feats, [stage], [TENANT], document_repo=docs)
    rec.reconcile()

    doc = docs.get(TENANT, doc_id)
    assert doc is not None and doc.status is DocumentStatus.FAILED
    rows = feats.list_for_document(TENANT, doc_id)
    assert rows and all(r.status is FeatureStatus.FAILED for r in rows)
    assert feats.feature_counts_for_documents(TENANT, [doc_id]) == {doc_id: (0, 1)}
