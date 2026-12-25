"""Regression tests for #978: source bytes are never lost during extract failure/races."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from doktok_contracts.errors import RenderLimitExceededError
from doktok_contracts.schemas import (
    Document,
    DocumentStatus,
    FeatureStatus,
)
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.extraction.service import ExtractionResult
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.ingestion.extract_stage import ExtractStage
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.pipeline import IngestionServices, fail_interrupted_processing
from doktok_storage_filesystem import LocalFileStorage

TENANT = "t1"
PDF_BYTES = b"%PDF-1.4 precious original bytes 0003195"


def _result() -> tuple[ExtractionResult, None]:
    return (
        ExtractionResult(
            content_md="Hello original",
            pages=["Hello original"],
            extraction_method="pdf_text",
            page_count=1,
        ),
        None,
    )


def _make_repo(
    tmp_path: Path, *, doc_age_min: float = 120
) -> tuple[InMemoryDocumentRepository, Path]:
    layout = FilesystemLayout(str(tmp_path / "files"), TENANT)
    layout.ensure()
    src = layout.in_process / "job-1" / "source.pdf"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(PDF_BYTES)
    repo = InMemoryDocumentRepository()
    repo.add(
        Document(
            id="d1",
            tenant_id=TENANT,
            sha256="a" * 64,
            original_filename="0003195.pdf",
            detected_mime="application/pdf",
            status=DocumentStatus.PROCESSING,
            metadata={"staged_source": str(src), "size_bytes": len(PDF_BYTES)},
            created_at=datetime.now(UTC) - timedelta(minutes=doc_age_min),
        )
    )
    return repo, src


def _services(
    tmp_path: Path, repo: InMemoryDocumentRepository, feature_repo: InMemoryFeatureRepository
) -> IngestionServices:
    layout = FilesystemLayout(str(tmp_path / "files"), TENANT)
    layout.ensure()
    return IngestionServices(
        tenant_id=TENANT,
        job_repo=InMemoryIngestionJobRepository(),
        document_repo=repo,
        feature_repo=feature_repo,
        file_storage=LocalFileStorage(),
        hash_service=None,  # type: ignore[arg-type]
        mime_detector=None,  # type: ignore[arg-type]
        security_policy=None,  # type: ignore[arg-type]
        quarantine_service=None,  # type: ignore[arg-type]
        text_extractor=None,  # type: ignore[arg-type]
        pdf_extractor=None,  # type: ignore[arg-type]
        layout=layout,
    )


def _seed_running_extract(fr: InMemoryFeatureRepository, doc_id: str) -> None:
    fr.seed_for_document(TENANT, doc_id, [("extract", 1)])
    row = fr.list_for_document(TENANT, doc_id)[0]
    row.status = FeatureStatus.RUNNING
    row.attempts = 1
    row.last_attempt_at = datetime.now(UTC) - timedelta(seconds=65)
    fr.rows = [row]


def test_fail_interrupted_never_reaps_running_extract_even_when_staged_missing(
    tmp_path: Path,
) -> None:
    repo, src = _make_repo(tmp_path)
    fr = InMemoryFeatureRepository()
    _seed_running_extract(fr, "d1")
    # Simulate staged path absent mid-run (the exact prod race condition window).
    src.unlink()
    services = _services(tmp_path, repo, fr)

    failed = fail_interrupted_processing(
        services, older_than=datetime.now(UTC) - timedelta(minutes=10)
    )
    assert failed == 0
    doc = repo.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.PROCESSING
    assert fr.list_for_document(TENANT, "d1")[0].status is FeatureStatus.RUNNING


def test_reap_after_extract_during_artifact_write_still_protects_source_and_activates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full prod sequence: write artifacts finishes copy -> sweep runs before activate -> safe."""
    repo, src = _make_repo(tmp_path)
    fr = InMemoryFeatureRepository()
    _seed_running_extract(fr, "d1")
    services = _services(tmp_path, repo, fr)

    orig_activate = repo.activate
    sweep_calls: list[int] = []

    def wrapped_activate(
        tenant_id: str, document_id: str, *, storage_path: str, metadata: dict[str, object]
    ) -> bool:
        # Artifact write has completed (source was copied to docs.active). Run stale sweep now.
        n = fail_interrupted_processing(
            services, older_than=datetime.now(UTC) - timedelta(minutes=10)
        )
        sweep_calls.append(n)
        return orig_activate(tenant_id, document_id, storage_path=storage_path, metadata=metadata)

    monkeypatch.setattr(repo, "activate", wrapped_activate)

    def extractor(t: str, m: str, p: str) -> tuple[ExtractionResult, bytes | None]:
        return _result()

    stage = ExtractStage(repo, LocalFileStorage(), str(tmp_path / "files"), extractor)
    stage.process(TENANT, "d1")

    assert sweep_calls == [0]  # sweep did NOT fail the running extract document
    doc = repo.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.ACTIVE and doc.storage_path
    assert Path(doc.storage_path, "original.pdf").read_bytes() == PDF_BYTES
    assert not src.exists()  # staged workdir cleaned ONLY after successful activation


def test_lost_activation_race_preserves_staged_source_for_reprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, src = _make_repo(tmp_path)

    def failing_activate(
        tenant_id: str, document_id: str, *, storage_path: str, metadata: dict[str, object]
    ) -> bool:
        # Concurrent status change -> activate WHERE status='processing' matches 0 rows.
        repo.fail(
            tenant_id,
            document_id,
            error_code="external_change",
            error_message="simulated concurrent status change",
        )
        return False

    monkeypatch.setattr(repo, "activate", failing_activate)
    stage = ExtractStage(
        repo,
        LocalFileStorage(),
        str(tmp_path / "files"),
        lambda t, m, p: _result(),
    )
    stage.process(TENANT, "d1")

    doc = repo.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.FAILED
    assert src.is_file() and src.read_bytes() == PDF_BYTES  # staged source NOT lost!
    # Uncommitted docs.active artifacts removed safely (copy preserved staged original).
    assert not (
        FilesystemLayout(str(tmp_path / "files"), TENANT).active_dir("d1") / "original.pdf"
    ).exists()


def test_extract_errors_leave_staged_source_on_disk(tmp_path: Path) -> None:
    for exc, expected_code in [
        (RuntimeError("transient OCR pool crash"), None),
        (RenderLimitExceededError("too many pixels"), "render_limit_exceeded"),
    ]:
        sub = tmp_path / exc.__class__.__name__
        repo, src = _make_repo(sub)

        def bad_extractor(
            t: str, m: str, p: str, _e: Exception = exc
        ) -> tuple[ExtractionResult, bytes | None]:
            raise _e

        stage = ExtractStage(repo, LocalFileStorage(), str(sub / "files"), bad_extractor)
        if expected_code is None:
            with pytest.raises(RuntimeError):
                stage.process(TENANT, "d1")
            doc = repo.get(TENANT, "d1")
            assert doc is not None and doc.status is DocumentStatus.PROCESSING
        else:
            stage.process(TENANT, "d1")
            doc = repo.get(TENANT, "d1")
            assert doc is not None and doc.metadata.get("error_code") == expected_code
        assert src.is_file() and src.read_bytes() == PDF_BYTES
