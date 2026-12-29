"""Document re-extract duplicate guard and error-reset regression tests."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from doktok_contracts.errors import DuplicateActiveDocumentError
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.extraction.service import ExtractionResult
from doktok_core.ingestion.extract_stage import ExtractStage
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_storage_filesystem import LocalFileStorage


def test_extract_stage_inplace_duplicate_fails_without_deleting(tmp_path: Path) -> None:
    files_root = str(tmp_path / "files")
    layout = FilesystemLayout(files_root, "t1")
    layout.ensure()
    src = layout.in_process / "job1" / "source.pdf"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"%PDF-1.4 duplicate")

    now = datetime.now(UTC)
    other = Document(
        id="d3",
        tenant_id="t1",
        sha256="d" * 64,
        original_filename="d3.pdf",
        status=DocumentStatus.ACTIVE,
        created_at=now,
    )
    repo2 = InMemoryDocumentRepository()
    repo2.add(other)
    d2 = Document(
        id="d2",
        tenant_id="t1",
        sha256="c" * 64,
        original_filename="d.pdf",
        status=DocumentStatus.ACTIVE,
        created_at=now,
    )
    repo2.add(d2)
    assert repo2.prepare_reextract(
        "t1",
        "d2",
        sha256="d" * 64,
        detected_mime="application/pdf",
        staged_source=str(src),
        size_bytes=17,
    )

    def extractor(t: str, m: str, p: str) -> tuple[ExtractionResult, bytes | None]:
        return ExtractionResult(
            content_md="body", pages=["body"], extraction_method="pdf_text", page_count=1
        ), None

    ExtractStage(repo2, LocalFileStorage(), files_root, extractor).process("t1", "d2")
    doc = repo2.get("t1", "d2")
    assert doc is not None and doc.status is DocumentStatus.FAILED
    assert doc.metadata.get("error_code") == "duplicate_active_sha"


def test_inmemory_prepare_reextract_clears_errors_and_preserves_custom_metadata() -> None:
    assert issubclass(DuplicateActiveDocumentError, Exception)
    repo = InMemoryDocumentRepository()
    doc = Document(
        id="d1",
        tenant_id="t1",
        sha256="a" * 64,
        original_filename="d.pdf",
        title="Keep title",
        status=DocumentStatus.FAILED,
        metadata={"custom": 42, "error_code": "boom", "staged_source": "/old"},
        created_at=datetime.now(UTC),
    )
    repo.add(doc)
    assert repo.prepare_reextract(
        "t1", "d1", sha256="b" * 64, detected_mime=None, staged_source="/new", size_bytes=10
    )
    updated = repo.get("t1", "d1")
    assert updated is not None and updated.status is DocumentStatus.PROCESSING
    assert updated.title == "Keep title" and updated.metadata["custom"] == 42
    assert "error_code" not in updated.metadata and updated.metadata["staged_source"] == "/new"
