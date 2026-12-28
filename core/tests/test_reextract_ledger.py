"""Ledger invariants for missing processors and manual reset guards (#1219)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from doktok_contracts.schemas import Document, DocumentStatus, FeatureStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.features.reconciler import FeatureReconciler


class _Proc:
    version = 1

    def __init__(self, name: str, dependencies: tuple[str, ...] = ()) -> None:
        self.name = name
        self.dependencies = dependencies
        self.calls: list[str] = []

    def process(self, tenant_id: str, document_id: str) -> None:
        self.calls.append(document_id)


def _processing_doc(doc_repo: InMemoryDocumentRepository, doc_id: str = "d1") -> Document:
    doc = Document(
        id=doc_id,
        tenant_id="t1",
        sha256="a" * 64,
        original_filename="doc.pdf",
        status=DocumentStatus.PROCESSING,
        created_at=datetime.now(UTC),
        metadata={"staged_source": f"/in.process/{doc_id}/source.pdf"},
    )
    doc_repo.add(doc)
    return doc


def test_missing_extract_processor_fails_feature_and_document_never_marks_done() -> None:
    doc_repo = InMemoryDocumentRepository()
    _processing_doc(doc_repo)
    features = InMemoryFeatureRepository(document_repo=doc_repo)
    features.seed_for_document("t1", "d1", [("extract", 1), ("chunk_embed", 1)])

    clock_now = datetime(2026, 1, 1, tzinfo=UTC)
    chunk = _Proc("chunk_embed", ("extract",))
    # Only downstream processor registered: ExtractStage processor is missing.
    rec = FeatureReconciler(
        features,
        [chunk],
        ["t1"],
        document_repo=doc_repo,
        clock=lambda: clock_now,
    )
    rec.reconcile()
    # Advance clock far beyond every backoff window; terminal failure must never requeue.
    clock_now += timedelta(days=10)
    for _ in range(3):
        rec.reconcile()

    rows = {r.feature: r for r in features.list_for_document("t1", "d1")}
    assert rows["extract"].status is FeatureStatus.FAILED
    assert rows["extract"].attempts == rows["extract"].max_attempts
    assert "no_processor" in (rows["extract"].last_error or "")
    assert rows["chunk_embed"].status is not FeatureStatus.DONE
    assert chunk.calls == []

    doc = doc_repo.get("t1", "d1")
    assert doc is not None and doc.status is DocumentStatus.FAILED
    assert doc.metadata.get("error_code") == "no_processor"


def test_missing_non_extract_processor_marks_row_failed_non_retryable_not_done() -> None:
    features = InMemoryFeatureRepository(active={"t1": ["d1"]})
    features.seed_for_document("t1", "d1", [("orphan_feature", 1)])
    clock_now = datetime(2026, 1, 1, tzinfo=UTC)
    rec = FeatureReconciler(features, [], ["t1"], clock=lambda: clock_now)
    rec.reconcile()
    clock_now += timedelta(days=2)
    rec.reconcile()

    rows = {r.feature: r for r in features.list_for_document("t1", "d1")}
    assert rows["orphan_feature"].status is FeatureStatus.FAILED
    assert rows["orphan_feature"].attempts == rows["orphan_feature"].max_attempts
    assert "no_processor" in (rows["orphan_feature"].last_error or "")


def test_inmemory_reset_matches_pg_doc_status_guard() -> None:
    doc_repo = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository(document_repo=doc_repo)
    for doc_id, status in (
        ("failed-doc", DocumentStatus.FAILED),
        ("active-doc", DocumentStatus.ACTIVE),
    ):
        doc_repo.add(
            Document(
                id=doc_id,
                tenant_id="t1",
                sha256=("a" if doc_id == "failed-doc" else "b") * 64,
                original_filename="f.pdf",
                status=status,
                created_at=datetime.now(UTC),
            )
        )
        features.seed_for_document("t1", doc_id, [("entities", 1)])

    assert features.reset("t1", "failed-doc", "entities") is False
    assert features.reset("t1", "active-doc", "entities") is True


def test_document_fail_closes_raced_done_rows_and_mirrors_pg() -> None:
    doc_repo = InMemoryDocumentRepository()
    _processing_doc(doc_repo)
    features = InMemoryFeatureRepository(document_repo=doc_repo)
    features.seed_for_document("t1", "d1", [("extract", 1), ("chunk_embed", 1), ("entities", 1)])
    for name in ("extract", "chunk_embed"):
        row = features._find("t1", "d1", name)
        assert row is not None
        features.mark_done(row.id, feature_version=1)
    # Simulate a row that raced to 'done' while the document fails: fail() must close it too.
    features.mark_done(features._find("t1", "d1", "entities").id, feature_version=1)  # type: ignore[union-attr]

    assert doc_repo.fail("t1", "d1", error_code="no_processor", error_message="boom") is True
    rows = features.list_for_document("t1", "d1")
    assert all(r.status is FeatureStatus.FAILED for r in rows)
    assert all(r.attempts == r.max_attempts and r.next_attempt_at is None for r in rows)
