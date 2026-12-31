"""Real Postgres atomicity + concurrency tests for in-place re-extract ledger reset (#1219)."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
from doktok_contracts.schemas import Document, DocumentStatus, FeatureStatus
from doktok_core.features.catalog import FEATURE_CATALOG, FEATURE_DEPENDENCIES
from doktok_storage_postgres import Database, PostgresDocumentRepository, PostgresFeatureRepository

TENANT = "test-atomic-reextract"
STAGES = [("extract", 1), *[(s.name, s.version) for s in FEATURE_CATALOG]]


def _active_doc(docs: PostgresDocumentRepository, doc_id: str) -> None:
    docs.add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "c" * 64)[:64],
            original_filename=f"{doc_id}.pdf",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )


def test_bulk_reextract_reset_is_atomic_and_claimable_only_via_extract(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    _active_doc(docs, "ar1")
    feats.seed_for_document(TENANT, "ar1", STAGES)
    now = datetime.now(UTC)
    # Mark chunk_embed dependencies done and claim chunk_embed (running); leave others done/pending.
    feats.record_done(TENANT, "ar1", "extract", 1)
    feats.record_done(TENANT, "ar1", "doc_metadata", 2)
    claimed_chunk = feats.claim_next(
        TENANT,
        now=now,
        reclaim_before=now - timedelta(minutes=5),
        dependencies=FEATURE_DEPENDENCIES,
        only_features=["chunk_embed"],
    )
    assert claimed_chunk is not None and claimed_chunk.status is FeatureStatus.RUNNING

    assert (
        docs.prepare_reextract_with_features(
            TENANT,
            "ar1",
            sha256="d" * 64,
            detected_mime="application/pdf",
            staged_source=f"/in.process/{TENANT}/new/source.pdf",
            size_bytes=123,
            stages=STAGES,
        )
        is True
    )
    doc = docs.get(TENANT, "ar1")
    assert doc is not None and doc.status is DocumentStatus.PROCESSING
    rows = feats.list_for_document(TENANT, "ar1")
    assert len(rows) == len(STAGES)
    assert all(r.status is FeatureStatus.PENDING and r.attempts == 0 for r in rows)
    assert all(r.last_error is None and r.completed_at is None for r in rows)

    # Immediately after reset, claim_next can only claim extract - never chunk_embed on old content.
    next_claim = feats.claim_next(
        TENANT,
        now=now,
        reclaim_before=now - timedelta(minutes=5),
        dependencies=FEATURE_DEPENDENCIES,
    )
    assert next_claim is not None and next_claim.feature == "extract"


def test_reextract_prep_rolls_back_doc_and_features_when_reset_fails_mid_tx(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    _active_doc(docs, "ar2")
    feats.seed_for_document(TENANT, "ar2", [("extract", 1), ("chunk_embed", 1), ("entities", 1)])
    feats.record_done(TENANT, "ar2", "extract", 1)
    feats.record_done(TENANT, "ar2", "chunk_embed", 1)
    before_doc = docs.get(TENANT, "ar2")
    before_rows = {r.feature: r for r in feats.list_for_document(TENANT, "ar2")}

    with db.connection() as conn:
        conn.execute(
            "CREATE OR REPLACE FUNCTION test_abort_reextract() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'injected mid-reset abort'; END; $$ LANGUAGE plpgsql"
        )
        conn.execute(
            f"CREATE TRIGGER test_abort_reextract BEFORE UPDATE ON document_features "
            f"FOR EACH ROW WHEN (OLD.tenant_id = '{TENANT}' AND OLD.feature = 'chunk_embed') "
            "EXECUTE FUNCTION test_abort_reextract()"
        )
    try:
        with pytest.raises(Exception, match="injected mid-reset abort"):
            docs.prepare_reextract_with_features(
                TENANT,
                "ar2",
                sha256="e" * 64,
                detected_mime=None,
                staged_source="/in.process/should-roll-back/source.pdf",
                size_bytes=10,
                stages=STAGES,
            )
    finally:
        with db.connection() as conn:
            conn.execute("DROP TRIGGER IF EXISTS test_abort_reextract ON document_features")
            conn.execute("DROP FUNCTION IF EXISTS test_abort_reextract()")

    after_doc = docs.get(TENANT, "ar2")
    assert after_doc is not None and before_doc is not None
    assert after_doc.status is before_doc.status is DocumentStatus.ACTIVE
    assert after_doc.metadata == before_doc.metadata
    after_rows = {r.feature: r for r in feats.list_for_document(TENANT, "ar2")}
    assert set(after_rows) == set(before_rows)
    for name, row in after_rows.items():
        assert row.status is before_rows[name].status


def test_concurrent_claim_during_reextract_never_sees_dependents_pending_with_extract_done(
    db: Database,
) -> None:
    """After the first bulk reset commits, extract is never left 'done' from the previous batch.

    A concurrent claimer asking ONLY for downstream features must never claim any of them once
    extract is reset to pending - proving downstream reset + doc flip + extract reset all commit
    together and no downstream row is ever claimable on stale extract='done' (#1219)."""
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    _active_doc(docs, "ar3")
    feats.seed_for_document(TENANT, "ar3", STAGES)
    feats.record_done(TENANT, "ar3", "extract", 1)

    downstream = [spec.name for spec in FEATURE_CATALOG]
    assert docs.prepare_reextract_with_features(
        TENANT,
        "ar3",
        sha256="f" * 64,
        detected_mime=None,
        staged_source=f"/in.process/{TENANT}/bulk/source.pdf",
        size_bytes=42,
        stages=STAGES,
    )
    assert all(r.status is FeatureStatus.PENDING for r in feats.list_for_document(TENANT, "ar3"))

    stop = threading.Event()
    stolen_downstream: list[str] = []

    def hammer_downstream_claims() -> None:
        now = datetime.now(UTC)
        while not stop.is_set():
            row = feats.claim_next(
                TENANT,
                now=now,
                reclaim_before=now - timedelta(minutes=5),
                dependencies=FEATURE_DEPENDENCIES,
                only_features=downstream,
            )
            if row is not None:
                stolen_downstream.append(row.feature)

    t = threading.Thread(target=hammer_downstream_claims)
    t.start()
    try:
        for _ in range(20):
            assert docs.prepare_reextract_with_features(
                TENANT,
                "ar3",
                sha256="f" * 64,
                detected_mime=None,
                staged_source=f"/in.process/{TENANT}/bulk/source.pdf",
                size_bytes=42,
                stages=STAGES,
            )
            current = feats.list_for_document(TENANT, "ar3")
            assert all(r.status is FeatureStatus.PENDING for r in current)
    finally:
        stop.set()
        t.join(timeout=10)
    assert stolen_downstream == []
