"""Backend reingest durability tests (#978): write-before-purge + docs.active fallback."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from doktok_api.routers.documents import _purge_and_requeue, _read_original
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository

PDF_BYTES = b"%PDF-1.4 bytes to reingest safely"


def _failed_doc(
    files_root: Path, *, staged_exists: bool = True
) -> tuple[InMemoryDocumentRepository, Document]:
    staged = files_root / "t1" / "in.process" / "job-x" / "source.pdf"
    if staged_exists:
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(PDF_BYTES)
    doc = Document(
        id="doc978",
        tenant_id="t1",
        sha256="b" * 64,
        original_filename="0003195.pdf",
        detected_mime="application/pdf",
        status=DocumentStatus.FAILED,
        storage_path=None,
        metadata={"staged_source": str(staged), "error_code": "source_missing"},
        created_at=datetime.now(UTC),
    )
    repo = InMemoryDocumentRepository()
    repo.add(doc)
    return repo, doc


def test_read_original_falls_back_to_docs_active_artifacts(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    repo, doc = _failed_doc(files_root, staged_exists=False)
    # Simulate an attempt that wrote canonical artifacts before failing activation.
    active_dir = files_root / "t1" / "docs.active" / doc.id
    active_dir.mkdir(parents=True)
    (active_dir / "original.pdf").write_bytes(PDF_BYTES)

    assert _read_original(doc, files_root) == PDF_BYTES


def test_purge_and_requeue_write_failure_preserves_doc_and_staged_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files_root = tmp_path / "files"
    repo, doc = _failed_doc(files_root, staged_exists=True)
    jobs = InMemoryIngestionJobRepository()

    def failing_replace(self: Path, target: Path) -> Path:
        raise OSError("simulated disk write / rename failure")

    monkeypatch.setattr(Path, "replace", failing_replace)

    with pytest.raises(OSError):
        _purge_and_requeue(doc, PDF_BYTES, files_root, "t1", repo, jobs)

    # Original DB row still present and staged source still intact on disk.
    assert repo.get("t1", doc.id) is not None
    staged = Path(doc.metadata["staged_source"])
    assert staged.is_file() and staged.read_bytes() == PDF_BYTES
    # No partial target or leftover temp dotfiles in ingest/.
    ingest_dir = files_root / "t1" / "ingest"
    entries = list(ingest_dir.iterdir()) if ingest_dir.exists() else []
    assert entries == []


def test_purge_and_requeue_happy_path_writes_ingest_and_purges_old(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    repo, doc = _failed_doc(files_root, staged_exists=True)
    jobs = InMemoryIngestionJobRepository()

    name = _purge_and_requeue(doc, PDF_BYTES, files_root, "t1", repo, jobs)
    assert name == "0003195.pdf"
    assert (files_root / "t1" / "ingest" / name).read_bytes() == PDF_BYTES
    assert repo.get("t1", doc.id) is None
    assert not Path(doc.metadata["staged_source"]).exists()
