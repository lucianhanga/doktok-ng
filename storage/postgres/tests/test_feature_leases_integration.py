"""Real Postgres tests for #1220 leases, fenced completions, recovery and upstream propagation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, DocumentRepository, FeatureRepository
from doktok_contracts.schemas import (
    Document,
    DocumentStatus,
    FeatureStatus,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.features.catalog import FEATURE_DEPENDENCIES
from doktok_core.features.reconciler import FeatureReconciler
from doktok_core.registry import build_registry
from doktok_storage_postgres import Database, PostgresDocumentRepository, PostgresFeatureRepository
from fastapi.testclient import TestClient

TENANT = "test-leases-1220"


class _FakeStage:
    version = 1

    def __init__(
        self,
        name: str,
        dependencies: tuple[str, ...] = (),
        order: list[str] | None = None,
        fail: bool = False,
    ) -> None:
        self.name = name
        self.dependencies = dependencies
        self.order = order
        self.fail = fail

    def process(self, tenant_id: str, document_id: str) -> None:
        if self.order is not None:
            self.order.append(self.name)
        if self.fail:
            raise RuntimeError("ner exhausted repro failure")


def _active_doc(docs: PostgresDocumentRepository, doc_id: str) -> None:
    docs.add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "b" * 64)[:64],
            original_filename=f"{doc_id}.txt",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )


def _row(feats: PostgresFeatureRepository, doc_id: str, name: str):  # type: ignore[no-untyped-def]
    row = next(r for r in feats.list_for_document(TENANT, doc_id) if r.feature == name)
    return row


def test_fenced_completions_and_heartbeat_on_pg(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    _active_doc(docs, "lease1")
    feats.seed_for_document(TENANT, "lease1", [("ner", 1)])

    t0 = datetime.now(UTC)
    c1 = feats.claim_next(TENANT, now=t0, reclaim_before=t0 - timedelta(hours=1))
    assert c1 is not None and c1.attempts == 1

    hb_at = t0 + timedelta(minutes=2)
    assert feats.heartbeat(c1.id, expected_attempts=1, at=hb_at) is True
    assert feats.heartbeat(c1.id, expected_attempts=99, at=hb_at) is False
    assert _row(feats, "lease1", "ner").last_attempt_at == hb_at

    # Simulate a slow attempt 1 whose lease expired and got reclaimed as attempt 2.
    c2 = feats.claim_next(
        TENANT, now=t0 + timedelta(hours=1), reclaim_before=t0 + timedelta(minutes=30)
    )
    assert c2 is not None and c2.attempts == 2

    # Late completion of attempt 1 is fenced out and never overwrites attempt 2.
    assert feats.mark_done(c1.id, feature_version=1, expected_attempts=1) is False
    assert (
        feats.mark_failed(
            c1.id,
            error="late attempt 1 failed",
            next_attempt_at=t0,
            expected_attempts=1,
        )
        is False
    )
    assert feats.mark_done(c2.id, feature_version=1, expected_attempts=2) is True
    assert (
        feats.mark_failed(c1.id, error="even later", next_attempt_at=t0, expected_attempts=1)
        is False
    )
    after = _row(feats, "lease1", "ner")
    assert after.status is FeatureStatus.DONE and after.attempts == 2

    # Reset while attempt running (separate tenant so only that row exists): bulk reset flips row
    # to pending attempts=0 -> late mark_done from the pre-reset claim is fenced out.
    tenant_b = TENANT + "-reset"
    _active_doc(docs, "lease2")
    with db.connection() as conn:
        conn.execute("UPDATE documents SET tenant_id=%s WHERE id='lease2'", (tenant_b,))
    feats.seed_for_document(tenant_b, "lease2", [("ner", 1)])
    got = feats.claim_next(tenant_b, now=t0, reclaim_before=t0 - timedelta(hours=1))
    assert got is not None and got.feature == "ner"
    # prepare_reextract_with_features is the bulk reset that resets even running rows.
    assert docs.prepare_reextract_with_features(
        tenant_b,
        "lease2",
        sha256="c" * 64,
        detected_mime=None,
        staged_source="/in.process/b/source.pdf",
        size_bytes=10,
        stages=[("ner", 1)],
    )
    assert feats.mark_done(got.id, feature_version=1, expected_attempts=got.attempts) is False
    assert feats.heartbeat(got.id, expected_attempts=got.attempts, at=t0) is False
    row_after = next(r for r in feats.list_for_document(tenant_b, "lease2") if r.feature == "ner")
    assert row_after.status is FeatureStatus.PENDING


def test_recover_running_expired_only_and_pending_attempt_cap_on_pg(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    _active_doc(docs, "rec1")
    feats.seed_for_document(TENANT, "rec1", [("a", 1), ("b", 1), ("c", 1)])
    now = datetime.now(UTC)
    cutoff = now - timedelta(minutes=30)

    claimed_a = feats.claim_next(TENANT, now=now, reclaim_before=cutoff, only_features=["a"])
    assert claimed_a is not None

    with db.connection() as conn:
        conn.execute(
            "UPDATE document_features SET status='running', attempts=1, last_attempt_at=%s "
            "WHERE tenant_id=%s AND feature='b'",
            (now - timedelta(hours=2), TENANT),
        )
        conn.execute(
            "UPDATE document_features SET status='running', attempts=max_attempts, "
            "last_attempt_at=%s WHERE tenant_id=%s AND feature='c'",
            (now - timedelta(hours=2), TENANT),
        )
        # Pending row that already exhausted attempts must never be claimed.
        conn.execute(
            "UPDATE document_features SET status='pending', attempts=max_attempts "
            "WHERE tenant_id=%s AND feature='a'",
            (TENANT,),
        )

    assert feats.requeue_running(TENANT, reclaim_before=cutoff) == 1  # only expired 'b'
    rows = {r.feature: r for r in feats.list_for_document(TENANT, "rec1")}
    assert rows["a"].status is FeatureStatus.PENDING  # requeue_running left it as-is
    assert rows["b"].status is FeatureStatus.PENDING and rows["b"].attempts == 1
    assert rows["c"].status is FeatureStatus.RUNNING  # attempts exhausted -> not requeued

    # Pending 'a' at max_attempts is never claimed; 'b' (attempts=1 < max) is claimable.
    got_b = feats.claim_next(TENANT, now=now, reclaim_before=cutoff, only_features=["a", "c"])
    assert got_b is None
    assert feats.claim_next(TENANT, now=now, reclaim_before=cutoff, only_features=["b"]) is not None


def test_terminal_upstream_failure_and_crash_sweep_propagate_to_dependents(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    _active_doc(docs, "up1")
    feats.seed_for_document(
        TENANT, "up1", [("extract", 1), ("ner", 1), ("entity_graph", 1), ("relations", 1)]
    )
    feats.record_done(TENANT, "up1", "extract", 1)
    now = datetime.now(UTC)

    # Non-terminal failure (attempt 1 of 3) leaves dependents pending, still waiting on retry.
    c1 = feats.claim_next(
        TENANT, now=now, reclaim_before=now - timedelta(hours=1), dependencies=FEATURE_DEPENDENCIES
    )
    assert c1 is not None and c1.feature == "ner"
    assert (
        feats.mark_failed(
            c1.id,
            error="transient",
            next_attempt_at=now + timedelta(hours=1),
            expected_attempts=c1.attempts,
            dependencies=FEATURE_DEPENDENCIES,
        )
        is True
    )
    assert _row(feats, "up1", "entity_graph").status is FeatureStatus.PENDING

    # Exhaust remaining attempts.
    with db.connection() as conn:
        conn.execute(
            "UPDATE document_features SET attempts=max_attempts - 1, next_attempt_at=NULL "
            "WHERE tenant_id=%s AND feature='ner'",
            (TENANT,),
        )
    c3 = feats.claim_next(
        TENANT, now=now, reclaim_before=now - timedelta(hours=1), dependencies=FEATURE_DEPENDENCIES
    )
    assert c3 is not None and c3.feature == "ner" and c3.attempts == 3
    assert (
        feats.mark_failed(
            c3.id,
            error="fatal",
            next_attempt_at=now + timedelta(hours=1),
            expected_attempts=3,
            dependencies=FEATURE_DEPENDENCIES,
        )
        is True
    )
    rows = {r.feature: r for r in feats.list_for_document(TENANT, "up1")}
    assert rows["ner"].status is FeatureStatus.FAILED and rows["ner"].attempts == 3
    for name in ("entity_graph", "relations"):
        assert rows[name].status is FeatureStatus.FAILED
        assert rows[name].attempts == rows[name].max_attempts
        assert (err := rows[name].last_error) is not None
        assert err.startswith("upstream_failed:ner")

    # Crash-bound sweep path (running row attempts exhausted with expired lease) also propagates.
    _active_doc(docs, "up2")
    feats.seed_for_document(
        TENANT, "up2", [("extract", 1), ("ner", 1), ("entity_graph", 1), ("relations", 1)]
    )
    feats.record_done(TENANT, "up2", "extract", 1)
    with db.connection() as conn:
        conn.execute(
            "UPDATE document_features SET status='running', attempts=max_attempts, "
            "last_attempt_at=%s "
            "WHERE tenant_id=%s AND feature='ner'",
            (now - timedelta(hours=3), TENANT),
        )
    feats.claim_next(
        TENANT,
        now=now,
        reclaim_before=now - timedelta(hours=1),
        dependencies=FEATURE_DEPENDENCIES,
        only_features=["chunk_embed_nonexistent"],
    )
    rows2 = {r.feature: r for r in feats.list_for_document(TENANT, "up2")}
    assert rows2["ner"].status is FeatureStatus.FAILED
    assert rows2["entity_graph"].status is FeatureStatus.FAILED
    assert rows2["entity_graph"].last_error is not None
    assert "upstream_failed:ner" in rows2["entity_graph"].last_error


def test_kg_group_reprocess_unblocks_exhausted_ner_and_runs_chain_to_done_on_pg(
    db: Database,
) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    doc_id = "kg-repro"
    _active_doc(docs, doc_id)
    feats.seed_for_document(
        TENANT,
        doc_id,
        [("extract", 1), ("entities", 1), ("ner", 1), ("entity_graph", 1), ("relations", 1)],
    )
    feats.record_done(TENANT, doc_id, "extract", 1)
    feats.record_done(TENANT, doc_id, "entities", 1)

    fail_order: list[str] = []
    procs_fail = [
        _FakeStage("ner", ("extract",), order=fail_order, fail=True),
        _FakeStage("entity_graph", ("entities", "ner"), order=fail_order),
        _FakeStage("relations", ("entities", "ner", "entity_graph"), order=fail_order),
    ]
    rec1 = FeatureReconciler(
        feats, procs_fail, [TENANT], backoff_base_seconds=0.0, document_repo=docs
    )
    rec1.reconcile()

    rows = {r.feature: r for r in feats.list_for_document(TENANT, doc_id)}
    assert rows["ner"].status is FeatureStatus.FAILED and rows["ner"].attempts == 3
    assert rows["entity_graph"].status is FeatureStatus.FAILED
    assert rows["entity_graph"].last_error is not None
    assert rows["entity_graph"].last_error.startswith("upstream_failed:ner")
    # Even after passes, dependents never ran and never became claimable.
    for _ in range(3):
        rec1.reconcile()
    assert fail_order == ["ner", "ner", "ner"]

    registry = build_registry()
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(FeatureRepository, feats)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens={"tok-kg": TENANT},
        staged_ingestion=True,
        _env_file=None,
    )
    client = TestClient(create_app(settings=settings, registry=registry))
    resp = client.post(
        "/api/v1/documents/features/group/knowledge_graph/reprocess-all",
        headers={"Authorization": "Bearer tok-kg"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "queued"
    assert body["count"] == 1
    assert body["blocked"] == 0
    assert set(body["features"]) == {"entity_graph", "relations"}

    after_reset = {r.feature: r for r in feats.list_for_document(TENANT, doc_id)}
    assert after_reset["ner"].status is FeatureStatus.PENDING and after_reset["ner"].attempts == 0
    assert after_reset["entity_graph"].status is FeatureStatus.PENDING
    assert after_reset["entity_graph"].attempts == 0
    assert after_reset["entity_graph"].last_error is None
    # Healthy upstream 'entities' was NOT unnecessarily re-run.
    assert after_reset["entities"].status is FeatureStatus.DONE

    order: list[str] = []
    procs_ok = [
        _FakeStage("ner", ("extract",), order=order),
        _FakeStage("entity_graph", ("entities", "ner"), order=order),
        _FakeStage("relations", ("entities", "ner", "entity_graph"), order=order),
    ]
    rec2 = FeatureReconciler(feats, procs_ok, [TENANT], document_repo=docs)
    for _ in range(3):
        rec2.reconcile()
    assert order == ["ner", "entity_graph", "relations"]
    final = {r.feature: r for r in feats.list_for_document(TENANT, doc_id)}
    for name in ("ner", "entity_graph", "relations"):
        assert final[name].status is FeatureStatus.DONE and final[name].attempts == 1
