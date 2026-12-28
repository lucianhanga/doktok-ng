"""In-flight endpoint: processing documents with their per-stage ledger states (#848)."""

import os
from datetime import UTC, datetime

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import DocumentRepository, FeatureRepository
from doktok_contracts.schemas import Document, DocumentFeature, DocumentStatus, FeatureStatus
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}
AUTH = {"Authorization": "Bearer tok-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _client(
    doc_repo: InMemoryDocumentRepository, feature_repo: InMemoryFeatureRepository
) -> TestClient:
    registry = build_registry()
    registry.register(FeatureRepository, feature_repo)  # type: ignore[type-abstract]
    registry.register(DocumentRepository, doc_repo)  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _doc(doc_repo: InMemoryDocumentRepository, doc_id: str, status: DocumentStatus) -> None:
    doc_repo.add(
        Document(
            id=doc_id,
            tenant_id="tenant-a",
            sha256=(doc_id + "x" * 64)[:64],
            original_filename=f"{doc_id}.pdf",
            title=None,
            status=status,
            created_at=datetime.now(UTC),
        )
    )


def test_inflight_returns_processing_documents_with_stage_states() -> None:
    docs = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository()
    _doc(docs, "d-proc", DocumentStatus.PROCESSING)
    _doc(docs, "d-active", DocumentStatus.ACTIVE)
    features.seed_for_document("tenant-a", "d-proc", [("extract", 1), ("entities", 1)])
    features.seed_for_document("tenant-a", "d-active", [("extract", 1)])
    features.record_done("tenant-a", "d-active", "extract", 1)  # ledger complete -> not in flight

    body = _client(docs, features).get("/api/v1/features/inflight", headers=AUTH).json()
    assert len(body) == 1  # only the still-processing document
    entry = body[0]
    assert entry["document_id"] == "d-proc"
    assert entry["filename"] == "d-proc.pdf"
    states = {f["feature"]: f["status"] for f in entry["features"]}
    assert states == {"extract": "pending", "entities": "pending"}


def test_inflight_keeps_active_documents_while_features_still_run() -> None:
    # Extract ACTIVATES the document (processing -> active), but enrichment stages still run after
    # that - the row must stay in the list until the whole ledger is done (user report 2026-10-25).
    docs = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository()
    _doc(docs, "d-enriching", DocumentStatus.ACTIVE)
    _doc(docs, "d-done", DocumentStatus.ACTIVE)
    features.seed_for_document("tenant-a", "d-enriching", [("extract", 1), ("relations", 1)])
    features.seed_for_document("tenant-a", "d-done", [("extract", 1)])
    features.record_done("tenant-a", "d-enriching", "extract", 1)
    features.record_done("tenant-a", "d-done", "extract", 1)

    body = _client(docs, features).get("/api/v1/features/inflight", headers=AUTH).json()
    ids = [d["document_id"] for d in body]
    assert "d-enriching" in ids  # still enriching -> stays
    assert "d-done" not in ids  # ledger complete -> leaves the list


def _set_feature(
    features: InMemoryFeatureRepository,
    doc_id: str,
    name: str,
    status: FeatureStatus,
    attempts: int,
) -> None:
    row = next(row for row in features.rows if row.document_id == doc_id and row.feature == name)
    row.status = status
    row.attempts = attempts
    row.max_attempts = 3


def test_inflight_excludes_permanently_blocked_document_until_retry() -> None:
    docs = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository()
    _doc(docs, "d-blocked", DocumentStatus.ACTIVE)
    features.seed_for_document(
        "tenant-a",
        "d-blocked",
        [("extract", 1), ("entities", 1), ("ner", 1), ("entity_graph", 1), ("relations", 1)],
    )
    features.record_done("tenant-a", "d-blocked", "extract", 1)
    features.record_done("tenant-a", "d-blocked", "entities", 1)
    _set_feature(features, "d-blocked", "ner", FeatureStatus.FAILED, 3)

    body = _client(docs, features).get("/api/v1/features/inflight", headers=AUTH).json()
    assert body == []

    # A manual retry makes the prerequisite actionable again, so the document returns.
    _set_feature(features, "d-blocked", "ner", FeatureStatus.PENDING, 0)
    body = _client(docs, features).get("/api/v1/features/inflight", headers=AUTH).json()
    assert [doc["document_id"] for doc in body] == ["d-blocked"]


def test_inflight_keeps_document_with_retryable_failed_prerequisite() -> None:
    docs = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository()
    _doc(docs, "d-retry", DocumentStatus.ACTIVE)
    features.seed_for_document(
        "tenant-a", "d-retry", [("extract", 1), ("entities", 1), ("ner", 1), ("entity_graph", 1)]
    )
    features.record_done("tenant-a", "d-retry", "extract", 1)
    features.record_done("tenant-a", "d-retry", "entities", 1)
    _set_feature(features, "d-retry", "ner", FeatureStatus.FAILED, 1)

    body = _client(docs, features).get("/api/v1/features/inflight", headers=AUTH).json()
    assert [doc["document_id"] for doc in body] == ["d-retry"]


def test_inflight_requires_a_token() -> None:
    resp = _client(InMemoryDocumentRepository(), InMemoryFeatureRepository()).get(
        "/api/v1/features/inflight"
    )
    assert resp.status_code == 401


def test_inflight_exposes_individual_processing_start_not_queue_created_at() -> None:
    docs = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository()
    for d in ("d-a", "d-b", "d-queued"):
        _doc(docs, d, DocumentStatus.PROCESSING)
        features.seed_for_document("tenant-a", d, [("extract", 1)])
    by_doc = {row.document_id: row for row in features.rows}
    by_doc["d-a"].status = FeatureStatus.RUNNING
    by_doc["d-a"].last_attempt_at = datetime(2026, 6, 10, 10, 1, tzinfo=UTC)
    by_doc["d-b"].status = FeatureStatus.RUNNING
    by_doc["d-b"].last_attempt_at = datetime(2026, 6, 10, 10, 2, 30, tzinfo=UTC)

    body = _client(docs, features).get("/api/v1/features/inflight", headers=AUTH).json()
    entries = {e["document_id"]: e for e in body}
    assert entries["d-a"]["processing_started_at"].startswith("2026-06-10T10:01:00")
    assert entries["d-b"]["processing_started_at"].startswith("2026-06-10T10:02:30")
    assert entries["d-a"]["processing_started_at"] != entries["d-b"]["processing_started_at"]
    # Never attempted a feature yet: queued only -> no processing start (not doc created_at).
    assert entries["d-queued"]["processing_started_at"] is None


def test_partial_group_reprocess_timer_ignores_prior_run_done_stages() -> None:
    from datetime import timedelta

    docs = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository()
    _doc(docs, "d-grp", DocumentStatus.ACTIVE)
    features.seed_for_document("tenant-a", "d-grp", [("extract", 1), ("ner", 1), ("relations", 1)])
    rows = {r.feature: r for r in features.rows}
    old_t = datetime(2026, 6, 10, 8, 0, tzinfo=UTC)
    # Prior run: extract done and relations already done hours ago; ner failed earlier.
    for name in ("extract", "relations"):
        rows[name].status = FeatureStatus.DONE
        rows[name].last_attempt_at = old_t
        rows[name].run_started_at = old_t  # prior-run batch stamp (untouched by later reset)
        rows[name].completed_at = old_t + timedelta(seconds=30)
    rows["ner"].status = FeatureStatus.FAILED
    rows["ner"].last_attempt_at = old_t + timedelta(hours=1)

    # Group retry resets only ner and relations; extract stays prior-run DONE.
    assert features.reset("tenant-a", "d-grp", "ner") is True
    assert features.reset("tenant-a", "d-grp", "relations") is True

    client = _client(docs, features)
    entry = {
        e["document_id"]: e for e in client.get("/api/v1/features/inflight", headers=AUTH).json()
    }["d-grp"]
    assert entry["processing_started_at"] is None  # queued for retry, not running yet

    claim_t = datetime.now(UTC) + timedelta(seconds=1)
    rows["ner"].status = FeatureStatus.RUNNING
    rows["ner"].last_attempt_at = claim_t
    entry = {
        e["document_id"]: e for e in client.get("/api/v1/features/inflight", headers=AUTH).json()
    }["d-grp"]
    assert (
        entry["processing_started_at"].startswith("2026")
        and "08:00" not in entry["processing_started_at"]
    )

    # Once ner finishes and relations starts 30s later, run start must NOT jump forward.
    rows["ner"].status = FeatureStatus.DONE
    rows["ner"].completed_at = claim_t + timedelta(seconds=20)
    rows["relations"].status = FeatureStatus.RUNNING
    rows["relations"].last_attempt_at = claim_t + timedelta(seconds=30)
    entry = {
        e["document_id"]: e for e in client.get("/api/v1/features/inflight", headers=AUTH).json()
    }["d-grp"]
    from datetime import datetime as dt

    assert dt.fromisoformat(entry["processing_started_at"]).timestamp() == claim_t.timestamp()


def test_inflight_uses_batched_lookups_not_n_plus_one(monkeypatch: pytest.MonkeyPatch) -> None:
    docs = InMemoryDocumentRepository()
    features = InMemoryFeatureRepository()
    for i in range(6):
        did = f"d{i}"
        _doc(docs, did, DocumentStatus.ACTIVE)
        features.seed_for_document("tenant-a", did, [("extract", 1)])

    single_get_calls = []
    single_rows_calls = []
    orig_get = docs.get
    orig_rows = features.list_for_document

    def spy_get(tenant_id: str, document_id: str) -> Document | None:
        single_get_calls.append(document_id)
        return orig_get(tenant_id, document_id)

    def spy_rows(tenant_id: str, document_id: str) -> list[DocumentFeature]:
        single_rows_calls.append(document_id)
        return orig_rows(tenant_id, document_id)

    monkeypatch.setattr(docs, "get", spy_get)
    monkeypatch.setattr(features, "list_for_document", spy_rows)
    client = _client(docs, features)
    body = client.get("/api/v1/features/inflight", headers=AUTH)
    assert body.status_code == 200
    assert len(body.json()) >= 1
    assert single_get_calls == []
    assert single_rows_calls == []
