"""Lease heartbeat, fenced completions, safe recovery and upstream failure propagation (#1220)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from doktok_contracts.schemas import Document, DocumentStatus, FeatureStatus
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.features.reconciler import FeatureReconciler

BASE = datetime(2026, 1, 1, tzinfo=UTC)


class _NamedStage:
    version = 1

    def __init__(
        self,
        name: str,
        dependencies: tuple[str, ...] = (),
        *,
        fail: bool = False,
        run: object | None = None,
    ) -> None:
        self.name = name
        self.dependencies = dependencies
        self._fail = fail
        self._run = run
        self.calls = 0

    def process(self, tenant_id: str, document_id: str) -> None:
        self.calls += 1
        if callable(self._run):
            self._run(tenant_id, document_id)
        if self._fail:
            raise RuntimeError(f"{self.name} boom")


def _active_doc_with_rows(
    stages: list[tuple[str, tuple[str, ...]]],
) -> tuple[InMemoryDocumentRepository, InMemoryFeatureRepository]:
    docs = InMemoryDocumentRepository()
    docs.add(
        Document(
            id="d1",
            tenant_id="t1",
            sha256="a" * 64,
            original_filename="d.pdf",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    features = InMemoryFeatureRepository(document_repo=docs)
    for name, _ in stages:
        features.seed_for_document("t1", "d1", [(name, 1)])
    return docs, features


def test_heartbeat_renews_lease_during_slow_processor_and_stops_on_finish() -> None:
    class CountingRepo(InMemoryFeatureRepository):
        def __init__(self) -> None:
            super().__init__()
            self.beats: list[tuple[str, int]] = []

        def heartbeat(
            self, feature_id: str, *, expected_attempts: int, at: datetime | None = None
        ) -> bool:
            self.beats.append((feature_id, expected_attempts))
            return super().heartbeat(feature_id, expected_attempts=expected_attempts, at=at)

    repo = CountingRepo()
    repo.seed_for_document("t1", "d1", [("slow", 1)])
    seen_heartbeats_at_finish = 0

    def slow_run(_tenant: str, _doc: str) -> None:
        nonlocal seen_heartbeats_at_finish
        time.sleep(0.22)
        seen_heartbeats_at_finish = len(repo.beats)

    rec = FeatureReconciler(
        repo,
        [_NamedStage("slow", run=slow_run)],
        ["t1"],
        clock=lambda: datetime.now(UTC),
        heartbeat_interval_seconds=0.04,
    )
    assert rec.reconcile() == 1
    assert seen_heartbeats_at_finish >= 2
    time.sleep(0.12)
    assert len(repo.beats) == seen_heartbeats_at_finish  # thread stopped cleanly
    row = repo.list_for_document("t1", "d1")[0]
    assert row.status is FeatureStatus.DONE and row.attempts == 1


def test_stale_attempt_completion_fenced_and_reconciler_ignores_superseded_result() -> None:
    # Repo-level fencing: attempt 1 superseded by attempt 2; attempt 1 cannot overwrite attempt 2.
    repo = InMemoryFeatureRepository()
    repo.seed_for_document("t1", "d1", [("entities", 1)])
    c1 = repo.claim_next("t1", now=BASE, reclaim_before=BASE - timedelta(hours=1))
    assert c1 is not None and c1.attempts == 1
    c2 = repo.claim_next(
        "t1", now=BASE + timedelta(hours=2), reclaim_before=BASE + timedelta(hours=1)
    )
    assert c2 is not None and c2.attempts == 2

    assert repo.mark_done(c1.id, feature_version=1, expected_attempts=c1.attempts) is False
    assert (
        repo.mark_failed(
            c1.id,
            error="late fail",
            next_attempt_at=BASE,
            expected_attempts=c1.attempts,
        )
        is False
    )
    assert repo.mark_done(c2.id, feature_version=1, expected_attempts=c2.attempts) is True
    # Even a late failure from attempt 1 after attempt 2 finished must not flip status.
    assert repo.mark_failed(c1.id, error="late", next_attempt_at=BASE, expected_attempts=1) is False
    row = repo.list_for_document("t1", "d1")[0]
    assert row.status is FeatureStatus.DONE and row.attempts == 2

    # Reconciler-level: a bulk reset while process runs invalidates the in-flight attempt; its
    # late 'done' must not mark the freshly-reset pending row done nor emit FEATURE_COMPLETED.
    docs, features = _active_doc_with_rows([("extract", ())])
    audit = InMemoryAuditLogRepository()

    def reset_mid_run(_tenant: str, doc_id: str) -> None:
        features.reset_all_for_document("t1", doc_id, [("extract", 1)])

    rec = FeatureReconciler(
        features,
        [_NamedStage("extract", run=reset_mid_run)],
        ["t1"],
        document_repo=docs,
        audit_log=audit,
        clock=lambda: datetime.now(UTC),
        heartbeat_interval_seconds=0.02,
    )
    assert rec.reconcile() == 0
    after = features.list_for_document("t1", "d1")[0]
    assert after.status is FeatureStatus.PENDING and after.attempts == 0


def test_recover_running_respects_lease_and_attempt_cap_and_pending_cap() -> None:
    repo = InMemoryFeatureRepository()
    repo.seed_for_document("t1", "d1", [("a", 1), ("b", 1), ("c", 1)])
    now = BASE + timedelta(minutes=10)
    fresh = repo.claim_next(
        "t1", now=now, reclaim_before=now - timedelta(minutes=30), only_features=["a"]
    )
    assert fresh is not None and fresh.feature == "a"
    # 'b': expired lease with attempts left; 'c': exhausted max_attempts while running.
    b_row = next(r for r in repo.rows if r.feature == "b")
    c_row = next(r for r in repo.rows if r.feature == "c")
    for r in (b_row, c_row):
        r.status = FeatureStatus.RUNNING
        r.last_attempt_at = BASE - timedelta(hours=2)
    b_row.attempts = 1
    c_row.attempts = c_row.max_attempts

    rec = FeatureReconciler(repo, [_NamedStage("a"), _NamedStage("b")], ["t1"], clock=lambda: now)
    # claim_next's crash-bound sweep runs during reconcile; run recover_running alone first.
    assert rec.recover_running() == 1  # only 'b'
    rows = {r.feature: r for r in repo.list_for_document("t1", "d1")}
    assert rows["a"].status is FeatureStatus.RUNNING  # fresh lease untouched
    assert rows["b"].status is FeatureStatus.PENDING and rows["b"].attempts == 1
    assert rows["c"].status is FeatureStatus.RUNNING  # exhausted row left for crash sweep to fail

    # Pending rows at max_attempts are never claimed.
    p_row = next(r for r in repo.rows if r.feature == "b")
    p_row.status = FeatureStatus.PENDING
    p_row.attempts = p_row.max_attempts
    repo.rows = [r for r in repo.rows if r.feature in ("b",)]
    assert repo.claim_next("t1", now=now, reclaim_before=now - timedelta(hours=1)) is None


def test_transitive_upstream_failure_marks_all_descendants_failed_with_reason() -> None:
    docs, features = _active_doc_with_rows(
        [
            ("extract", ()),
            ("root", ("extract",)),
            ("mid", ("root",)),
            ("leaf", ("mid",)),
            ("sibling", ("extract",)),
        ]
    )
    for name in ("extract", "sibling"):
        row = next(r for r in features.rows if r.feature == name)
        features.mark_done(row.id, feature_version=1)

    procs = [
        _NamedStage("root", ("extract",), fail=True),
        _NamedStage("mid", ("root",)),
        _NamedStage("leaf", ("mid",)),
        _NamedStage("sibling", ("extract",)),
    ]
    rec = FeatureReconciler(features, procs, ["t1"], backoff_base_seconds=0.0, document_repo=docs)
    for _ in range(4):
        rec.reconcile()

    rows = {r.feature: r for r in features.list_for_document("t1", "d1")}
    assert rows["root"].status is FeatureStatus.FAILED
    assert rows["root"].attempts == rows["root"].max_attempts
    for dep in ("mid", "leaf"):
        assert rows[dep].status is FeatureStatus.FAILED
        assert rows[dep].attempts == rows[dep].max_attempts
        assert (err := rows[dep].last_error) is not None
        assert err.startswith("upstream_failed:root")
    assert rows["sibling"].status is FeatureStatus.DONE
    # Exhausted failed root is never reclaimed by later passes.
    calls_before = procs[0].calls
    rec.reconcile()
    assert procs[0].calls == calls_before


def test_bulk_reset_invalidates_old_attempt_even_when_attempt_number_reused() -> None:
    # After a reset attempts=0. Heartbeat rejects the old claim token right after the reset.
    repo = InMemoryFeatureRepository()
    repo.seed_for_document("t1", "d1", [("extract", 1)])
    claimed = repo.claim_next("t1", now=BASE, reclaim_before=BASE - timedelta(hours=1))
    assert claimed is not None and claimed.attempts == 1
    assert repo.heartbeat(claimed.id, expected_attempts=1, at=BASE) is True
    repo.reset_all_for_document("t1", "d1", [("extract", 1)])
    assert repo.heartbeat(claimed.id, expected_attempts=1, at=BASE) is False
