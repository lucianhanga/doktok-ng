"""FeatureReconciler unit tests with the in-memory ledger (ADR-0009)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from doktok_contracts.media import LlmUsage
from doktok_contracts.schemas import DocumentFeature, FeatureStatus
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.features.reconciler import FeatureReconciler

BASE = datetime(2026, 1, 1, tzinfo=UTC)


class FakeProcessor:
    name = "demo"
    version = 1

    def __init__(self, *, fail_times: int = 0) -> None:
        self.calls: list[str] = []
        self._fail_times = fail_times

    def process(self, tenant_id: str, document_id: str) -> None:  # noqa: ARG002
        self.calls.append(document_id)
        if len(self.calls) <= self._fail_times:
            raise RuntimeError("boom")


def _advancing_clock(step_hours: int = 1) -> Callable[[], datetime]:
    counter = itertools.count()
    return lambda: BASE + timedelta(hours=step_hours * next(counter))


def test_backfills_active_document_missing_a_feature() -> None:
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    proc = FakeProcessor()
    processed = FeatureReconciler(repo, [proc], ["t1"], clock=lambda: BASE).reconcile()

    assert processed == 1
    assert proc.calls == ["d1"]
    rows = {r.feature: r for r in repo.list_for_document("t1", "d1")}
    assert rows["demo"].status is FeatureStatus.DONE
    # The 'extract' marker (the 'text' badge) self-heals: an active document always gets a done
    # extract row even though it has no reconciler processor.
    assert rows["extract"].status is FeatureStatus.DONE


class _Stage:
    """A processor with declared prerequisites, for stage-dependency tests."""

    version = 1

    def __init__(
        self, name: str, *, dependencies: tuple[str, ...] = (), fail_times: int = 0
    ) -> None:
        self.name = name
        self.dependencies = dependencies
        self.calls: list[str] = []
        self._fail_times = fail_times

    def process(self, tenant_id: str, document_id: str) -> None:  # noqa: ARG002
        self.calls.append(document_id)
        if len(self.calls) <= self._fail_times:
            raise RuntimeError("boom")


def test_dependent_stage_fails_upstream_failed_once_prerequisite_exhausts() -> None:
    # While the upstream is still retrying (attempts < max_attempts), dependents stay pending;
    # once upstream exhausts max_attempts (#1220), dependents become visibly failed with
    # upstream_failed:<feature> instead of starving as perpetual pending.
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    child = _Stage("child", dependencies=("root",))
    root = _Stage("root", fail_times=1)
    rec = FeatureReconciler(
        repo, [child, root], ["t1"], backoff_base_seconds=3600.0, clock=lambda: BASE
    )
    rec.reconcile()
    mid = {r.feature: r.status for r in repo.list_for_document("t1", "d1")}
    assert mid["root"] is FeatureStatus.FAILED and mid["child"] is FeatureStatus.PENDING

    rec_exhaust = FeatureReconciler(
        repo,
        [child, _Stage("root", fail_times=99)],
        ["t1"],
        backoff_base_seconds=0.0,
        clock=_advancing_clock(),
    )
    for _ in range(5):
        rec_exhaust.reconcile()

    rows = {r.feature: r for r in repo.list_for_document("t1", "d1")}
    assert child.calls == []  # child never ran - its prerequisite never succeeded
    assert rows["root"].status is FeatureStatus.FAILED
    assert rows["root"].attempts == rows["root"].max_attempts
    assert rows["child"].status is FeatureStatus.FAILED
    assert rows["child"].last_error is not None
    assert "upstream_failed:root" in rows["child"].last_error


def test_dependent_stage_runs_once_its_prerequisite_is_done() -> None:
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    child = _Stage("child", dependencies=("root",))
    root = _Stage("root")
    # One pass drains both: root is claimed first (child gated), then child becomes claimable.
    FeatureReconciler(repo, [child, root], ["t1"], clock=lambda: BASE).reconcile()

    assert root.calls == ["d1"] and child.calls == ["d1"]
    rows = {r.feature: r.status for r in repo.list_for_document("t1", "d1")}
    assert rows["root"] is FeatureStatus.DONE and rows["child"] is FeatureStatus.DONE


def test_ensure_for_active_self_heals_a_missing_extract_marker() -> None:
    # A document activated by a path that skipped the inline 'extract' write has every processor
    # feature but no extract row, so the 'text' badge is missing. ensure_for_active backfills it.
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    repo.rows.append(
        DocumentFeature(
            id="x",
            tenant_id="t1",
            document_id="d1",
            feature="demo",
            feature_version=1,
            status=FeatureStatus.DONE,
            created_at=BASE,
            updated_at=BASE,
        )
    )

    repo.ensure_for_active("t1", [("demo", 1)])

    rows = {r.feature: r for r in repo.list_for_document("t1", "d1")}
    assert rows["extract"].status is FeatureStatus.DONE
    assert rows["extract"].completed_at is not None
    # Idempotent: a second pass does not duplicate the marker.
    repo.ensure_for_active("t1", [("demo", 1)])
    extracts = [r for r in repo.list_for_document("t1", "d1") if r.feature == "extract"]
    assert len(extracts) == 1


def test_recover_running_requeues_only_expired_orphaned_rows() -> None:
    # A prior worker claimed the row and was killed mid-run; startup with a fresh lease must NOT
    # touch it, whereas an expired lease (older than lease_seconds) is requeued immediately (#1220).
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    repo.ensure_for_active("t1", [("demo", 1)])
    claimed = repo.claim_next("t1", now=BASE, reclaim_before=BASE - timedelta(hours=1))
    assert claimed is not None and claimed.status is FeatureStatus.RUNNING

    rec = FeatureReconciler(repo, [FakeProcessor()], ["t1"], clock=lambda: BASE)
    assert rec.recover_running() == 0  # fresh lease could belong to a live worker
    assert repo.list_for_document("t1", "d1")[0].status is FeatureStatus.RUNNING

    later = BASE + timedelta(seconds=1801)
    rec_later = FeatureReconciler(repo, [FakeProcessor()], ["t1"], clock=lambda: later)
    assert rec_later.recover_running() == 1  # expired lease recovered without waiting longer
    assert repo.list_for_document("t1", "d1")[0].status is FeatureStatus.PENDING

    assert rec_later.reconcile() == 1
    assert repo.list_for_document("t1", "d1")[0].status is FeatureStatus.DONE


def test_retries_then_gives_up_recording_the_error() -> None:
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    proc = FakeProcessor(fail_times=99)  # always fails
    rec = FeatureReconciler(repo, [proc], ["t1"], backoff_base_seconds=1, clock=_advancing_clock())
    for _ in range(6):  # more passes than max_attempts
        rec.reconcile()

    row = repo.list_for_document("t1", "d1")[0]
    assert row.status is FeatureStatus.FAILED
    assert row.attempts == row.max_attempts == 3  # stopped after max attempts
    assert len(proc.calls) == 3
    assert row.last_error and "boom" in row.last_error


class _UsageProcessor:
    """A processor that reports token usage (like the enrichment/embedding features)."""

    name = "demo"
    version = 1
    model = "qwen3.6:27b"

    def __init__(self, usage: LlmUsage | None) -> None:
        self._usage = usage

    def process(self, tenant_id: str, document_id: str) -> None:  # noqa: ARG002
        pass

    def get_last_usage(self) -> LlmUsage | None:
        return self._usage


def test_metrics_persist_duration_and_tokens_and_land_in_activity() -> None:
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    audit = InMemoryAuditLogRepository()
    usage = LlmUsage(prompt_tokens=400, answer_tokens=100, estimated=True)
    proc = _UsageProcessor(usage)
    FeatureReconciler(repo, [proc], ["t1"], clock=lambda: BASE, audit_log=audit).reconcile()

    row = next(r for r in repo.list_for_document("t1", "d1") if r.feature == "demo")
    assert row.status is FeatureStatus.DONE
    assert row.metrics.duration_ms >= 0  # measured wall-clock (monotonic; >=0)
    assert row.metrics.prompt_tokens == 400
    assert row.metrics.answer_tokens == 100
    assert row.metrics.total_tokens == 500
    assert row.metrics.model == "qwen3.6:27b"
    assert row.metrics.estimated is True

    completed = next(
        e for e in audit.list_events("t1", document_id="d1") if e.event_type.endswith("completed")
    )
    assert "duration_ms" in completed.metadata
    assert completed.metadata["total_tokens"] == 500
    assert completed.metadata["model"] == "qwen3.6:27b"


def test_metrics_duration_only_when_processor_reports_no_usage() -> None:
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    proc = _UsageProcessor(None)  # exposes get_last_usage but returns None (e.g. usage unavailable)
    FeatureReconciler(repo, [proc], ["t1"], clock=lambda: BASE).reconcile()

    row = next(r for r in repo.list_for_document("t1", "d1") if r.feature == "demo")
    assert row.metrics.total_tokens == 0
    assert row.metrics.model == ""


def test_version_bump_reprocesses_done_document() -> None:
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    repo.record_done("t1", "d1", "demo", 1)  # already done at v1

    class V2(FakeProcessor):
        version = 2

    proc = V2()
    processed = FeatureReconciler(repo, [proc], ["t1"], clock=lambda: BASE).reconcile()

    assert processed == 1
    assert proc.calls == ["d1"]
    row = repo.list_for_document("t1", "d1")[0]
    assert row.status is FeatureStatus.DONE and row.feature_version == 2


def test_reclaims_a_stuck_running_row() -> None:
    repo = InMemoryFeatureRepository()
    # A row left 'running' by a worker that died long ago (crash mid-processing).
    repo.rows.append(
        DocumentFeature(
            id="f1",
            tenant_id="t1",
            document_id="d1",
            feature="demo",
            status=FeatureStatus.RUNNING,
            attempts=1,
            last_attempt_at=BASE - timedelta(hours=2),
            created_at=BASE - timedelta(hours=2),
            updated_at=BASE - timedelta(hours=2),
        )
    )
    proc = FakeProcessor()
    processed = FeatureReconciler(
        repo, [proc], ["t1"], lease_seconds=900, clock=lambda: BASE
    ).reconcile()

    assert processed == 1
    assert proc.calls == ["d1"]
    assert repo.list_for_document("t1", "d1")[0].status is FeatureStatus.DONE


def test_concurrent_drain_processes_every_row_exactly_once() -> None:
    """With concurrency>1, distinct rows are claimed per worker and all are processed once."""
    import threading

    rows = [
        DocumentFeature(
            id=f"f{i}",
            tenant_id="t1",
            document_id=f"d{i}",
            feature="demo",
            created_at=BASE,
            updated_at=BASE,
        )
        for i in range(12)
    ]
    lock = threading.Lock()
    cursor = iter(rows)
    done: list[str] = []

    class ThreadSafeRepo:
        def ensure_for_active(self, tenant_id, registered):  # type: ignore[no-untyped-def]
            return 0

        def claim_next(self, tenant_id, *, now, reclaim_before, dependencies=(), **_lanes):  # type: ignore[no-untyped-def]
            with lock:
                return next(cursor, None)

        def mark_done(
            self,
            feature_id: str,
            *,
            feature_version: int,
            metrics: object = None,
            expected_attempts: int | None = None,
        ) -> bool:
            with lock:
                done.append(feature_id)
            return True

        def mark_failed(
            self,
            feature_id: str,
            *,
            error: str,
            next_attempt_at: object,
            expected_attempts: int | None = None,
            dependencies: object = (),
        ) -> bool:
            return True

    proc = FakeProcessor()
    processed = FeatureReconciler(
        ThreadSafeRepo(),  # type: ignore[arg-type]
        [proc],
        ["t1"],
        concurrency=4,
        clock=lambda: BASE,
    ).reconcile()

    assert processed == 12
    assert len(done) == 12 and set(done) == {f"f{i}" for i in range(12)}  # each row once
    assert len(proc.calls) == 12 and set(proc.calls) == {f"d{i}" for i in range(12)}


def test_set_processors_swaps_the_active_processor() -> None:
    # Live AI-settings reload (M13 #371): set_processors replaces the processor set used by later
    # passes (e.g. rebuilt enrichment clients) without recreating the reconciler.
    repo = InMemoryFeatureRepository(active={"t1": ["d1"]})
    old = FakeProcessor()
    rec = FeatureReconciler(repo, [old], ["t1"], clock=lambda: BASE)
    new = FakeProcessor()
    rec.set_processors([new])

    processed = rec.reconcile()

    assert processed == 1
    assert old.calls == []  # the replaced processor is no longer used
    assert new.calls == ["d1"]  # the swapped-in processor handled the feature


def test_lane_pools_group_llm_features_into_shared_budget_pool() -> None:
    procs = []
    for name in ("extract", "thumbnail", "relations", "entities", "ner"):
        p = FakeProcessor()
        p.name = name
        procs.append(p)
    rec = FeatureReconciler(
        InMemoryFeatureRepository(active={"t1": []}),
        procs,
        ["t1"],
        lane_limits={"extract": 2, "thumbnail": 1, "relations": 10, "entities": 10, "ner": 10},
        lane_groups={"relations": "llm", "entities": "llm", "ner": "llm"},
        lane_group_limits={"llm": 3},
    )
    pools = {name: (feats, count) for name, feats, count in rec.lane_pools()}
    assert pools["extract"] == (("extract",), 2)
    assert pools["thumbnail"] == (("thumbnail",), 1)
    assert pools["group:llm"] == (("entities", "ner", "relations"), 3)
    assert "relations" not in pools


def test_lane_threads_finish_fast_lane_while_other_lane_is_blocked() -> None:
    import threading
    import time
    import uuid as _uuid
    from datetime import UTC
    from datetime import datetime as _dt

    from doktok_contracts.schemas import DocumentFeature, FeatureStatus

    repo = InMemoryFeatureRepository(active={"t1": ["d1", "d2", "d3", "d4", "r1"]})
    now = _dt.now(UTC)
    for feat, doc in [
        ("extract", "d1"),
        ("extract", "d2"),
        ("extract", "d3"),
        ("extract", "d4"),
        ("relations", "r1"),
    ]:
        repo.rows.append(
            DocumentFeature(
                id=_uuid.uuid4().hex,
                tenant_id="t1",
                document_id=doc,
                feature=feat,
                created_at=now,
                updated_at=now,
                status=FeatureStatus.PENDING,
            )
        )

    started_slow = threading.Event()
    release_slow = threading.Event()
    extract_done: list[str] = []
    lock = threading.Lock()

    class SlowRelations:
        name = "relations"
        version = 1

        def process(self, tenant_id: str, document_id: str) -> None:
            started_slow.set()
            release_slow.wait(timeout=8)

    class FastExtract:
        name = "extract"
        version = 1

        def process(self, tenant_id: str, document_id: str) -> None:
            with lock:
                extract_done.append(document_id)

    rec = FeatureReconciler(
        repo,
        [SlowRelations(), FastExtract()],
        ["t1"],
        lane_limits={"relations": 1, "extract": 2},
        poll_interval_seconds=0.02,
    )
    stop = threading.Event()
    try:
        threads = rec.start_lane_threads(stop)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(extract_done) < 4:
            time.sleep(0.02)
        assert started_slow.is_set(), "slow relations lane never started"
        assert sorted(extract_done) == ["d1", "d2", "d3", "d4"], (
            f"fast extract lane starved behind slow relations lane: {extract_done}"
        )
        # And the slow row was claimed exactly once (lane cap respected).
        running_rel = [
            r for r in repo.rows if r.feature == "relations" and r.status == FeatureStatus.RUNNING
        ]
        assert len(running_rel) == 1
    finally:
        release_slow.set()
        stop.set()
        for th in threads if "threads" in locals() else []:
            th.join(timeout=3)
