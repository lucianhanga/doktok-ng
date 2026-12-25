"""Worker scan-loop tests with an injected clock (no sleeps)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from doktok_contracts.schemas import JobStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.pipeline import IngestionServices
from doktok_core.security.policy import DefaultSecurityPolicy
from doktok_modalities_files import DirectTextExtractor, PyMuPdfTextExtractor
from doktok_storage_filesystem import LocalFileStorage, QuarantineService, Sha256HashService
from doktok_worker.worker import IngestionWorker


class FakeMimeDetector:
    def detect(self, path: str) -> str:  # noqa: ARG002
        return "text/plain"


def _services(
    tmp_path: Path, tenant: str, repo: InMemoryIngestionJobRepository
) -> tuple[IngestionServices, FilesystemLayout]:
    layout = FilesystemLayout(tmp_path, tenant)
    layout.ensure()
    services = IngestionServices(
        tenant_id=tenant,
        job_repo=repo,
        document_repo=InMemoryDocumentRepository(),
        file_storage=LocalFileStorage(),
        hash_service=Sha256HashService(),
        mime_detector=FakeMimeDetector(),
        security_policy=DefaultSecurityPolicy(max_file_mb=10),
        quarantine_service=QuarantineService(layout),
        text_extractor=DirectTextExtractor(),
        pdf_extractor=PyMuPdfTextExtractor(),
        layout=layout,
    )
    return services, layout


def _clock(values: list[float]) -> Callable[[], float]:
    it = iter(values)
    return lambda: next(it)


def test_file_ingested_only_after_it_is_stable(tmp_path: Path) -> None:
    repo = InMemoryIngestionJobRepository()
    services, layout = _services(tmp_path, "t1", repo)
    (layout.ingest / "doc.txt").write_bytes(b"content")

    worker = IngestionWorker([services], stability_seconds=3, clock=_clock([0.0, 5.0]))

    assert worker.run_once() == []  # t=0: observed, not yet stable
    second = worker.run_once()  # t=5: stable -> ingested
    assert len(second) == 1
    assert second[0].status is JobStatus.ACTIVE
    assert second[0].tenant_id == "t1"


def test_worker_scans_each_tenant(tmp_path: Path) -> None:
    repo = InMemoryIngestionJobRepository()
    s1, l1 = _services(tmp_path, "t1", repo)
    s2, l2 = _services(tmp_path, "t2", repo)
    (l1.ingest / "a.txt").write_bytes(b"alpha")
    (l2.ingest / "b.txt").write_bytes(b"beta")

    worker = IngestionWorker([s1, s2], stability_seconds=0, clock=_clock([0.0, 1.0]))
    worker.run_once()
    jobs = worker.run_once()

    tenants = {j.tenant_id for j in jobs}
    assert tenants == {"t1", "t2"}


def test_processes_multiple_files_in_parallel(tmp_path: Path) -> None:
    repo = InMemoryIngestionJobRepository()
    services, layout = _services(tmp_path, "t1", repo)
    for i in range(6):
        (layout.ingest / f"doc{i}.txt").write_bytes(f"content number {i}".encode())

    worker = IngestionWorker(
        [services], stability_seconds=0, concurrency=4, clock=_clock([0.0, 1.0])
    )
    assert worker.run_once() == []  # first pass: observe only
    jobs = worker.run_once()  # second pass: all stable -> processed concurrently

    assert len(jobs) == 6
    assert len({j.id for j in jobs}) == 6  # distinct jobs, none lost to races
    assert all(j.status is JobStatus.ACTIVE for j in jobs)


def test_dotfiles_are_ignored(tmp_path: Path) -> None:
    repo = InMemoryIngestionJobRepository()
    services, layout = _services(tmp_path, "t1", repo)
    (layout.ingest / ".DS_Store").write_bytes(b"junk")

    worker = IngestionWorker([services], stability_seconds=0, clock=_clock([0.0, 1.0]))
    worker.run_once()
    assert worker.run_once() == []


def test_reconcile_stream_drains_while_work_exists_then_stops() -> None:
    """The reconcile loop keeps draining while work remains and exits on the stop signal."""
    import threading

    stop = threading.Event()
    calls: list[int] = []

    class FakeReconciler:
        def reconcile(self) -> int:
            calls.append(1)
            if len(calls) >= 3:
                stop.set()
            return 1  # claimed work -> loop again immediately

    worker = IngestionWorker([], reconciler=FakeReconciler(), reconcile_interval=0.01)  # type: ignore[arg-type]
    worker._reconcile_loop(stop)
    assert len(calls) >= 3


def test_quiesce_pauses_ingest_and_reconcile(tmp_path: Path) -> None:
    """While quiesced (APP-C3): run_once starts no ingestion and reconcile() claims no work."""

    class FakeReconciler:
        def reconcile(self) -> int:
            return 7  # would claim work if allowed to run

    repo = InMemoryIngestionJobRepository()
    services, layout = _services(tmp_path, "t", repo)
    (layout.ingest / "doc.txt").write_text("hello")
    quiesced = {"on": True}
    worker = IngestionWorker(
        [services],
        stability_seconds=0,
        reconciler=FakeReconciler(),  # type: ignore[arg-type]
        is_quiesced=lambda: quiesced["on"],
        clock=_clock([0.0, 1.0, 2.0]),
    )

    # Quiesced: no ingestion starts and reconcile is gated to 0 even though work exists.
    assert worker.run_once() == [] and worker.run_once() == []
    assert worker.reconcile() == 0

    # Resume: reconcile runs and ingestion proceeds.
    quiesced["on"] = False
    assert worker.reconcile() == 7
    assert worker.run_once() == []  # first pass observes the file
    assert len(worker.run_once()) == 1  # second pass: stable -> ingested


def test_ingest_stream_scans_until_stopped() -> None:
    """The ingest loop scans repeatedly, independently of reconciliation, until stopped."""
    import threading

    stop = threading.Event()
    calls: list[int] = []

    worker = IngestionWorker([], poll_interval=0.01)

    def fake_run_once() -> list:  # type: ignore[type-arg]
        calls.append(1)
        if len(calls) >= 3:
            stop.set()
        return []

    worker.run_once = fake_run_once  # type: ignore[method-assign]
    worker._ingest_loop(stop)
    assert len(calls) >= 3


def test_lane_worker_respects_quiesce_and_drains_when_open() -> None:
    import threading
    from typing import cast

    from doktok_core.features.reconciler import FeatureReconciler

    calls: list[tuple[str, ...]] = []
    stop = threading.Event()

    class LaneRec:
        def lane_pools(self) -> list[tuple[str, tuple[str, ...], int]]:
            return [("extract", ("extract",), 1)]

        def drain_next(self, features: tuple[str, ...]) -> int:
            calls.append(tuple(features))
            if len(calls) >= 3:
                stop.set()
            return 1

    rec = cast(FeatureReconciler, LaneRec())
    state = {"q": True}
    worker = IngestionWorker(
        [], reconciler=rec, reconcile_interval=0.01, is_quiesced=lambda: state["q"]
    )
    worker._run_lane_worker(("extract",), stop, max_iterations=3)
    assert calls == [], "quiesced worker claimed lane work"

    state["q"] = False
    worker._run_lane_worker(("extract",), stop, max_iterations=3)
    assert len(calls) >= 3
