"""Backend reingest durability tests: canonical fallback + atomic staging before re-extract."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from doktok_api.routers.documents import _read_original, _stage_inplace_reextract
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository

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
    _repo, doc = _failed_doc(files_root, staged_exists=False)
    active_dir = files_root / "t1" / "docs.active" / doc.id
    active_dir.mkdir(parents=True)
    (active_dir / "original.pdf").write_bytes(PDF_BYTES)

    assert _read_original(doc, files_root) == PDF_BYTES


def test_inplace_stage_write_failure_preserves_doc_and_staged_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files_root = tmp_path / "files"
    repo, doc = _failed_doc(files_root, staged_exists=True)
    features = InMemoryFeatureRepository()

    def failing_replace(self: Path, target: Path) -> Path:
        raise OSError("simulated disk write / rename failure")

    monkeypatch.setattr(Path, "replace", failing_replace)

    with pytest.raises(OSError):
        _stage_inplace_reextract(doc, PDF_BYTES, files_root, repo, features)

    preserved = repo.get("t1", doc.id)
    assert preserved is not None and preserved.status is DocumentStatus.FAILED
    staged = Path(doc.metadata["staged_source"])
    assert staged.is_file() and staged.read_bytes() == PDF_BYTES
    in_process = files_root / "t1" / "in.process"
    remaining_jobs = [p.name for p in in_process.iterdir()]
    assert remaining_jobs == ["job-x"]


def test_inplace_stage_happy_path_keeps_row_id_and_sets_pending(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    repo, doc = _failed_doc(files_root, staged_exists=True)
    features = InMemoryFeatureRepository()

    _stage_inplace_reextract(doc, PDF_BYTES, files_root, repo, features)

    updated = repo.get("t1", doc.id)
    assert updated is not None and updated.id == "doc978"
    assert updated.status is DocumentStatus.PROCESSING
    target = Path(str(updated.metadata["staged_source"]))
    assert target.read_bytes() == PDF_BYTES
    assert target.name == "0003195.pdf"
