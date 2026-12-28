"""Security regressions for staged lease fencing and workdir/upload leftovers (#1135)."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from doktok_contracts.schemas import Document, DocumentStatus, IngestionJob, JobStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.extraction.service import ExtractionResult
from doktok_core.ingestion.extract_stage import ExtractStage
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.pipeline import (
    IngestionServices,
    recover_stale_jobs,
    sweep_orphaned_workdirs,
)
from doktok_storage_filesystem import LocalFileStorage

TENANT = "t1"


def _result(text: str) -> tuple[ExtractionResult, None]:
    return (
        ExtractionResult(
            content_md=text,
            pages=[text],
            extraction_method="pdf_text",
            page_count=1,
        ),
        None,
    )


def _doc(
    doc_id: str,
    src: Path,
    *,
    sha: str,
    status: DocumentStatus = DocumentStatus.PROCESSING,
) -> Document:
    return Document(
        id=doc_id,
        tenant_id=TENANT,
        sha256=sha,
        original_filename=f"{doc_id}.pdf",
        detected_mime="application/pdf",
        status=status,
        metadata={"staged_source": str(src)},
        created_at=datetime.now(UTC) - timedelta(hours=1),
    )


def _write_src(root: Path, job: str, name: str, data: bytes) -> Path:
    src = root / "in.process" / job / name
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(data)
    return src


def test_two_concurrent_extract_attempts_keep_winner_files(tmp_path: Path) -> None:
    """Reproduce a lease-reclaim overlap: attempt A is slow, winner B runs to completion mid-A.

    The loser must never delete or corrupt the winner's committed docs.active artifacts (#1135).
    """
    files_root = tmp_path / "files"
    layout = FilesystemLayout(files_root, TENANT)
    layout.ensure()
    src = _write_src(layout.base, "job-1", "source.pdf", b"%PDF-1.4 shared source")
    repo = InMemoryDocumentRepository()
    repo.add(_doc("d1", src, sha="a" * 64))

    winner_stage = ExtractStage(
        repo,
        LocalFileStorage(),
        str(files_root),
        lambda t, m, p: _result("winner content"),
    )
    ran_winner = False

    def loser_extractor(t: str, m: str, p: str) -> tuple[ExtractionResult, bytes | None]:
        nonlocal ran_winner
        if not ran_winner:
            ran_winner = True
            winner_stage.process(TENANT, "d1")  # winner commits + cleans staged workdir mid-loser
        return _result("loser content")

    loser_stage = ExtractStage(repo, LocalFileStorage(), str(files_root), loser_extractor)
    loser_stage.process(TENANT, "d1")

    doc = repo.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.ACTIVE
    assert doc.storage_path is not None
    active_dir = Path(doc.storage_path)
    assert (active_dir / "content.md").read_text(encoding="utf-8") == "winner content"
    assert (active_dir / "original.pdf").read_bytes() == b"%PDF-1.4 shared source"
    # No orphaned build/backup swap directories left behind in docs.active.
    leftovers = [
        p.name
        for p in layout.docs_active.iterdir()
        if p.name.startswith((".building-", ".backup-"))
    ]
    assert leftovers == []


def test_parallel_threads_extract_serialize_commits(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    layout = FilesystemLayout(files_root, TENANT)
    layout.ensure()
    src = _write_src(layout.base, "job-1", "source.pdf", b"%PDF-1.4 thread race source")
    repo = InMemoryDocumentRepository()
    repo.add(_doc("d1", src, sha="b" * 64))

    barrier = threading.Barrier(2, timeout=10)
    errors: list[BaseException] = []

    def make_extractor(
        label: str,
    ) -> Callable[[str, str, str], tuple[ExtractionResult, bytes | None]]:
        def extract(t: str, m: str, p: str) -> tuple[ExtractionResult, bytes | None]:
            barrier.wait()
            return _result(f"content {label}")

        return extract

    stages = [
        ExtractStage(repo, LocalFileStorage(), str(files_root), make_extractor(str(i)))
        for i in range(2)
    ]

    def run(stage: ExtractStage) -> None:
        try:
            stage.process(TENANT, "d1")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(s,)) for s in stages]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert errors == []
    doc = repo.get(TENANT, "d1")
    assert doc is not None and doc.status is DocumentStatus.ACTIVE and doc.storage_path
    active_dir = Path(doc.storage_path)
    text = (active_dir / "content.md").read_text(encoding="utf-8")
    assert text in ("content 0", "content 1")
    assert (active_dir / "original.pdf").read_bytes() == b"%PDF-1.4 thread race source"
    leftovers = [
        p.name
        for p in layout.docs_active.iterdir()
        if p.name.startswith((".building-", ".backup-"))
    ]
    assert leftovers == []


def test_failed_activation_restores_prior_active_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In-place re-extract keeps previous docs.active files; losing activation restores them."""
    files_root = tmp_path / "files"
    layout = FilesystemLayout(files_root, TENANT)
    layout.ensure()
    src = _write_src(layout.base, "job-1", "source.pdf", b"%PDF-1.4 new version")
    active_dir = layout.active_dir("d1")
    active_dir.mkdir(parents=True)
    (active_dir / "original.pdf").write_bytes(b"%PDF-1.4 prior committed original")
    (active_dir / "content.md").write_text("prior committed text", encoding="utf-8")

    repo = InMemoryDocumentRepository()
    doc = _doc("d1", src, sha="c" * 64)
    doc.metadata["inplace_reextract"] = True
    repo.add(doc)

    def losing_activate(
        tenant_id: str, document_id: str, *, storage_path: str, metadata: dict[str, object]
    ) -> bool:
        # Concurrent external change flips status before our UPDATE commits (activate False).
        repo.fail(tenant_id, document_id, error_code="external", error_message="race")
        return False

    monkeypatch.setattr(repo, "activate", losing_activate)

    stage = ExtractStage(
        repo, LocalFileStorage(), str(files_root), lambda t, m, p: _result("new content")
    )
    stage.process(TENANT, "d1")

    assert (active_dir / "original.pdf").read_bytes() == b"%PDF-1.4 prior committed original"
    assert (active_dir / "content.md").read_text(encoding="utf-8") == "prior committed text"
    assert src.is_file()  # staged source never deleted on failed activation


def test_cleanup_keeps_workdir_referenced_by_other_processing_doc(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    layout = FilesystemLayout(files_root, TENANT)
    layout.ensure()
    src_a = _write_src(layout.base, "job-shared", "a.pdf", b"%PDF-1.4 a")
    src_b = _write_src(layout.base, "job-shared", "b.pdf", b"%PDF-1.4 b")
    workdir = src_a.parent

    repo = InMemoryDocumentRepository()
    repo.add(_doc("d1", src_a, sha="a" * 64))
    repo.add(_doc("d2", src_b, sha="b" * 64))

    stage = ExtractStage(repo, LocalFileStorage(), str(files_root), lambda t, m, p: _result("ok"))
    stage.process(TENANT, "d1")
    d1_after = repo.get(TENANT, "d1")
    assert d1_after is not None and d1_after.status is DocumentStatus.ACTIVE
    # d2 is still processing and points into this workdir -> workdir and b.pdf must survive.
    assert workdir.is_dir() and src_b.is_file()

    stage.process(TENANT, "d2")
    d2_after = repo.get(TENANT, "d2")
    assert d2_after is not None and d2_after.status is DocumentStatus.ACTIVE
    assert not workdir.exists()  # once no processing doc references it, workdir is reclaimed


def _services(tmp_path: Path) -> IngestionServices:
    layout = FilesystemLayout(tmp_path / "files", TENANT)
    layout.ensure()
    return IngestionServices(
        tenant_id=TENANT,
        job_repo=InMemoryIngestionJobRepository(),
        document_repo=InMemoryDocumentRepository(),
        file_storage=LocalFileStorage(),
        hash_service=None,  # type: ignore[arg-type]
        mime_detector=None,  # type: ignore[arg-type]
        security_policy=None,  # type: ignore[arg-type]
        quarantine_service=None,  # type: ignore[arg-type]
        text_extractor=None,  # type: ignore[arg-type]
        pdf_extractor=None,  # type: ignore[arg-type]
        layout=layout,
    )


def _backdate(path: Path, seconds: float) -> None:
    ts = time.time() - seconds
    for entry in path.iterdir():
        os.utime(entry, (ts, ts))
    os.utime(path, (ts, ts))


def test_stale_job_reclaim_fenced_by_lease_refresh_and_status_change(tmp_path: Path) -> None:
    cutoff = datetime.now(UTC) - timedelta(minutes=10)

    # 1) started_at refreshed after the candidate snapshot -> not reclaimed.
    s1 = _services(tmp_path / "s1")
    src1 = _write_src(s1.layout.base, "job-fresh", "source.pdf", b"%PDF-1.4 fresh")
    job1 = IngestionJob(
        id="job-fresh",
        tenant_id=TENANT,
        source_path=str(src1),
        status=JobStatus.EXTRACTING,
        started_at=datetime.now(UTC) - timedelta(minutes=30),
        metadata={"original_ingest_path": str(s1.layout.ingest / "f.pdf")},
    )
    s1.job_repo.add(job1)

    class RefreshingJobRepo(InMemoryIngestionJobRepository):
        def list_in_flight(self, tenant_id: str, *, before: datetime) -> list[IngestionJob]:
            candidates = super().list_in_flight(tenant_id, before=before)
            stored = super().get(tenant_id, job1.id)
            assert stored is not None
            stored.started_at = datetime.now(UTC)  # worker heartbeat/lease renewal landed
            super().update(stored)
            return candidates

    s1.job_repo = RefreshingJobRepo()
    s1.job_repo.add(job1)
    assert recover_stale_jobs(s1, older_than=cutoff) == []
    assert src1.is_file() and not (s1.layout.ingest / "f.pdf").exists()
    j1_final = s1.job_repo.get(TENANT, job1.id)
    assert j1_final is not None and j1_final.status is JobStatus.EXTRACTING

    # 2) metadata lease heartbeat timestamp refreshed after snapshot -> not reclaimed.
    s2 = _services(tmp_path / "s2")
    src2 = _write_src(s2.layout.base, "job-hb", "source.pdf", b"%PDF-1.4 hb")
    job2 = IngestionJob(
        id="job-hb",
        tenant_id=TENANT,
        source_path=str(src2),
        status=JobStatus.HASHING,
        started_at=datetime.now(UTC) - timedelta(minutes=30),
        metadata={"original_ingest_path": str(s2.layout.ingest / "hb.pdf")},
    )
    s2.job_repo.add(job2)

    class HeartbeatJobRepo(InMemoryIngestionJobRepository):
        def list_in_flight(self, tenant_id: str, *, before: datetime) -> list[IngestionJob]:
            candidates = super().list_in_flight(tenant_id, before=before)
            stored = super().get(tenant_id, job2.id)
            assert stored is not None
            stored.metadata["heartbeat_at"] = datetime.now(UTC).isoformat()
            super().update(stored)
            return candidates

    s2.job_repo = HeartbeatJobRepo()
    s2.job_repo.add(job2)
    assert recover_stale_jobs(s2, older_than=cutoff) == []
    assert src2.is_file()

    # 3) status changed to ACTIVE (handed off/completed) after snapshot -> never rmtree workdir.
    s3 = _services(tmp_path / "s3")
    src3 = _write_src(s3.layout.base, "job-act", "source.pdf", b"%PDF-1.4 active")
    job3 = IngestionJob(
        id="job-act",
        tenant_id=TENANT,
        source_path=str(src3),
        status=JobStatus.EXTRACTING,
        started_at=datetime.now(UTC) - timedelta(minutes=30),
        metadata={"original_ingest_path": str(s3.layout.ingest / "act.pdf")},
    )

    class CompletingJobRepo(InMemoryIngestionJobRepository):
        def list_in_flight(self, tenant_id: str, *, before: datetime) -> list[IngestionJob]:
            candidates = super().list_in_flight(tenant_id, before=before)
            stored = super().get(tenant_id, job3.id)
            assert stored is not None
            stored.status = JobStatus.ACTIVE
            super().update(stored)
            return candidates

    s3.job_repo = CompletingJobRepo()
    s3.job_repo.add(job3)
    assert recover_stale_jobs(s3, older_than=cutoff) == []
    assert src3.is_file() and src3.parent.is_dir()


def test_stale_job_never_deletes_workdir_with_other_staged_source(tmp_path: Path) -> None:
    services = _services(tmp_path)
    job_id = "jobshared00000000000000000000000"
    workdir = services.layout.job_workdir(job_id)
    workdir.mkdir(parents=True)
    src = workdir / "renamed.pdf"
    src.write_bytes(b"%PDF-1.4 still referenced")
    # job.source_path points to a vanished file in the same workdir; a processing doc points at src.
    missing_job_src = workdir / "source.pdf"
    job = IngestionJob(
        id=job_id,
        tenant_id=TENANT,
        source_path=str(missing_job_src),
        status=JobStatus.EXTRACTING,
        started_at=datetime.now(UTC) - timedelta(minutes=60),
        metadata={"original_ingest_path": str(services.layout.ingest / "orig.pdf")},
    )
    services.job_repo.add(job)
    services.document_repo.add(_doc("doc-live", src, sha="d" * 64))

    recover_stale_jobs(services, older_than=datetime.now(UTC) - timedelta(minutes=10))

    assert workdir.is_dir() and src.read_bytes() == b"%PDF-1.4 still referenced"
    doc = services.document_repo.get(TENANT, "doc-live")
    assert doc is not None and doc.status is DocumentStatus.PROCESSING


def test_sweep_orphaned_workdirs_fences_leases_and_staged_sources(tmp_path: Path) -> None:
    services = _services(tmp_path)
    layout = services.layout
    cutoff = datetime.now(UTC) - timedelta(minutes=30)

    orphan = layout.job_workdir("orphan-leftover")
    orphan.mkdir(parents=True)
    (orphan / "left.tmp").write_bytes(b"partial")

    active = layout.job_workdir("live-job")
    active.mkdir(parents=True)
    (active / "source.pdf").write_bytes(b"%PDF")
    services.job_repo.add(
        IngestionJob(
            id="live-job",
            tenant_id=TENANT,
            source_path=str(active / "source.pdf"),
            status=JobStatus.EXTRACTING,
            started_at=datetime.now(UTC) - timedelta(minutes=60),
        )
    )

    referenced = layout.job_workdir("staged-ref-dir")
    staged = referenced / "staged.pdf"
    referenced.mkdir(parents=True)
    staged.write_bytes(b"%PDF")
    services.document_repo.add(_doc("doc-ref", staged, sha="e" * 64))

    failed_dir = layout.job_workdir("failed-reingest-dir")
    failed_staged = failed_dir / "failed-source.pdf"
    failed_dir.mkdir(parents=True)
    failed_staged.write_bytes(b"%PDF failed staged original")
    failed_doc = _doc("doc-failed", failed_staged, sha="f" * 64)
    failed_doc.status = DocumentStatus.FAILED
    services.document_repo.add(failed_doc)

    fresh = layout.job_workdir("fresh-dir")
    fresh.mkdir(parents=True)
    (fresh / "part").write_bytes(b"partial")

    for d in (orphan, active, referenced, failed_dir):
        _backdate(d, 3600)

    removed = sweep_orphaned_workdirs(services, older_than=cutoff)

    assert removed == 1
    assert not orphan.exists()
    assert active.is_dir() and referenced.is_dir() and fresh.is_dir()
    assert staged.is_file()
    assert failed_staged.is_file()  # failed docs can still re-ingest from staged_source


def test_recover_stale_jobs_reaps_old_upload_parts(tmp_path: Path) -> None:
    services = _services(tmp_path)
    ingest = services.layout.ingest
    old_part = ingest / f".upload-{'a' * 32}.part"
    fresh_part = ingest / f".upload-{'b' * 32}.part"
    old_part.write_bytes(b"partial old")
    fresh_part.write_bytes(b"partial fresh")
    ts = time.time() - 7200
    os.utime(old_part, (ts, ts))

    recover_stale_jobs(services, older_than=datetime.now(UTC) - timedelta(minutes=10))

    assert not old_part.exists()
    assert fresh_part.is_file()
