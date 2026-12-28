import os
from datetime import UTC, datetime

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, DocumentRepository, FeatureRepository
from doktok_contracts.schemas import Document, DocumentFeature, DocumentStatus, FeatureStatus
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


class FakeFeatureRepository:
    def __init__(self) -> None:
        self.reset_calls: list[tuple[str, str, str]] = []
        self.feature_rows: list[DocumentFeature] | None = None

    def record_done(self, tenant_id, document_id, feature, feature_version) -> None: ...  # type: ignore[no-untyped-def]
    def ensure_for_active(self, tenant_id, features) -> int:  # type: ignore[no-untyped-def]
        return 0

    def seed_for_document(self, tenant_id, document_id, stages) -> int:  # type: ignore[no-untyped-def]
        return 0

    def claim_next(self, tenant_id, *, now, reclaim_before, dependencies=()):  # type: ignore[no-untyped-def]
        return None

    def mark_done(self, feature_id, *, feature_version) -> None: ...  # type: ignore[no-untyped-def]
    def mark_failed(self, feature_id, *, error, next_attempt_at) -> None: ...  # type: ignore[no-untyped-def]

    def list_for_document(self, tenant_id: str, document_id: str) -> list[DocumentFeature]:
        if self.feature_rows is not None:
            return self.feature_rows
        now = datetime.now(UTC)
        return [
            DocumentFeature(
                id="f1",
                tenant_id=tenant_id,
                document_id=document_id,
                feature="entities",
                status=FeatureStatus.FAILED,
                attempts=3,
                last_error="boom",
                created_at=now,
                updated_at=now,
            )
        ]

    def list_for_tenant(self, tenant_id: str, *, limit: int = 2000) -> list[DocumentFeature]:
        return self.list_for_document(tenant_id, "d1")

    def reset(self, tenant_id: str, document_id: str, feature: str) -> bool:
        self.reset_calls.append((tenant_id, document_id, feature))
        return feature == "entities"

    def requeue_running(self, tenant_id: str, *, reclaim_before: datetime | None = None) -> int:
        return 0


def _doc(doc_id: str, tenant: str) -> Document:
    return Document(
        id=doc_id,
        tenant_id=tenant,
        sha256=(doc_id + "a" * 64)[:64],
        original_filename=f"{doc_id}.txt",
        detected_mime="text/plain",
        title=doc_id,
        status=DocumentStatus.ACTIVE,
        storage_path=f"/docs/{doc_id}",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
    )


def _client(repo: FakeFeatureRepository) -> TestClient:
    return _client_with_docs(repo, _doc("d1", "tenant-a"))


def _client_with_docs(feat_repo: FakeFeatureRepository, *docs: Document) -> TestClient:
    doc_repo = InMemoryDocumentRepository()
    for doc in docs:
        doc_repo.add(doc)
    registry = build_registry()
    registry.register(FeatureRepository, feat_repo)
    registry.register(DocumentRepository, doc_repo)  # type: ignore[type-abstract]
    registry.register(
        AuditLogRepository,  # type: ignore[type-abstract]
        InMemoryAuditLogRepository(),
    )
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _auth() -> dict[str, str]:
    return {"Authorization": "Bearer tok-a"}


def test_features_requires_token() -> None:
    assert _client(FakeFeatureRepository()).get("/api/v1/documents/d1/features").status_code == 401


def test_lists_document_features() -> None:
    body = (
        _client(FakeFeatureRepository())
        .get("/api/v1/documents/d1/features", headers=_auth())
        .json()
    )
    assert body[0]["feature"] == "entities"
    assert body[0]["status"] == "failed"
    assert body[0]["last_error"] == "boom"


def test_retry_resets_the_feature() -> None:
    repo = FakeFeatureRepository()
    resp = _client(repo).post("/api/v1/documents/d1/features/entities/retry", headers=_auth())
    assert resp.status_code == 200
    assert resp.json() == {"status": "queued"}
    assert repo.reset_calls == [("tenant-a", "d1", "entities")]


def test_retry_unknown_feature_is_404() -> None:
    resp = _client(FakeFeatureRepository()).post(
        "/api/v1/documents/d1/features/missing/retry", headers=_auth()
    )
    assert resp.status_code == 404


def test_reprocess_all_resets_feature_for_every_tenant_doc() -> None:
    repo = FakeFeatureRepository()
    d1 = _doc("doc-1", "tenant-a")
    d2 = _doc("doc-2", "tenant-a")
    resp = _client_with_docs(repo, d1, d2).post(
        "/api/v1/documents/features/entities/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "queued"
    assert body["count"] == 2
    assert sorted(repo.reset_calls) == [
        ("tenant-a", "doc-1", "entities"),
        ("tenant-a", "doc-2", "entities"),
    ]


def test_reprocess_all_unknown_feature_is_404() -> None:
    resp = _client_with_docs(FakeFeatureRepository()).post(
        "/api/v1/documents/features/no-such-feature/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 404


def test_reprocess_all_counts_only_successes() -> None:
    """reset() returns False for any feature other than 'entities'; count must be 0."""
    repo = FakeFeatureRepository()
    d1 = _doc("doc-1", "tenant-a")
    # "thumbnail" is a valid catalog feature; FakeFeatureRepository.reset returns False for it
    resp = _client_with_docs(repo, d1).post(
        "/api/v1/documents/features/thumbnail/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    assert resp.json()["count"] == 0
    # reset was still called — the feature just had no existing row to reset
    assert repo.reset_calls == [("tenant-a", "doc-1", "thumbnail")]


def test_reprocess_all_tenant_isolation() -> None:
    """Documents owned by a different tenant are never touched."""
    repo = FakeFeatureRepository()
    own = _doc("own-doc", "tenant-a")
    other = _doc("other-doc", "tenant-b")
    resp = _client_with_docs(repo, own, other).post(
        "/api/v1/documents/features/entities/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    touched_tenants = {call[0] for call in repo.reset_calls}
    touched_docs = {call[1] for call in repo.reset_calls}
    assert touched_tenants == {"tenant-a"}
    assert "other-doc" not in touched_docs


# --- POST /api/v1/documents/features/group/{group}/reprocess-all ---


def test_reprocess_group_unknown_is_404() -> None:
    resp = _client_with_docs(FakeFeatureRepository()).post(
        "/api/v1/documents/features/group/no_such_group/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 404


def test_reprocess_group_entities_resets_all_four_features_for_every_doc() -> None:
    """The entities group reprocess_set includes entities, ner, entity_graph, relations."""
    repo = FakeFeatureRepository()
    d1 = _doc("doc-1", "tenant-a")
    d2 = _doc("doc-2", "tenant-a")
    resp = _client_with_docs(repo, d1, d2).post(
        "/api/v1/documents/features/group/entities/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    # Verify all four features were reset for each document.
    reset_by_doc: dict[str, set[str]] = {}
    for tenant_id, doc_id, feat in repo.reset_calls:
        assert tenant_id == "tenant-a"
        reset_by_doc.setdefault(doc_id, set()).add(feat)
    assert reset_by_doc.get("doc-1") == {"entities", "ner", "entity_graph", "relations"}
    assert reset_by_doc.get("doc-2") == {"entities", "ner", "entity_graph", "relations"}


def test_reprocess_group_entities_response_shape() -> None:
    """Response includes status, count, and the full reprocess_set feature list."""
    repo = FakeFeatureRepository()
    d1 = _doc("doc-1", "tenant-a")
    d2 = _doc("doc-2", "tenant-a")
    body = (
        _client_with_docs(repo, d1, d2)
        .post("/api/v1/documents/features/group/entities/reprocess-all", headers=_auth())
        .json()
    )
    assert body["status"] == "queued"
    # FakeFeatureRepository.reset returns True only for "entities"; each doc has at least one
    # successful reset, so count == 2.
    assert body["count"] == 2
    assert set(body["features"]) == {"entities", "ner", "entity_graph", "relations"}


def test_reprocess_group_knowledge_graph_resets_only_graph_features() -> None:
    """Healthy upstreams are untouched: KG group resets only entity_graph and relations (#1220)."""
    repo = FakeFeatureRepository()
    now = datetime.now(UTC)
    repo.feature_rows = [
        DocumentFeature(
            id=f"f-{name}",
            tenant_id="tenant-a",
            document_id="doc-1",
            feature=name,
            status=FeatureStatus.DONE,
            created_at=now,
            updated_at=now,
        )
        for name in ("extract", "entities", "ner")
    ]
    d1 = _doc("doc-1", "tenant-a")
    resp = _client_with_docs(repo, d1).post(
        "/api/v1/documents/features/group/knowledge_graph/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    reset_features = {feat for _, _, feat in repo.reset_calls}
    assert reset_features == {"entity_graph", "relations"}
    # Neither entities nor ner should have been touched.
    assert "entities" not in reset_features
    assert "ner" not in reset_features


def test_reprocess_group_knowledge_graph_response_shape() -> None:
    repo = FakeFeatureRepository()
    d1 = _doc("doc-1", "tenant-a")
    body = (
        _client_with_docs(repo, d1)
        .post("/api/v1/documents/features/group/knowledge_graph/reprocess-all", headers=_auth())
        .json()
    )
    assert body["status"] == "queued"
    # FakeFeatureRepository.reset returns False for entity_graph and relations, so count is 0.
    assert body["count"] == 0
    assert set(body["features"]) == {"entity_graph", "relations"}


def test_reprocess_group_requires_token() -> None:
    resp = _client_with_docs(FakeFeatureRepository()).post(
        "/api/v1/documents/features/group/entities/reprocess-all"
    )
    assert resp.status_code == 401


def test_reprocess_group_tenant_isolation() -> None:
    """Documents from a different tenant are never touched."""
    repo = FakeFeatureRepository()
    own = _doc("own-doc", "tenant-a")
    other = _doc("other-doc", "tenant-b")
    resp = _client_with_docs(repo, own, other).post(
        "/api/v1/documents/features/group/entities/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    touched_tenants = {call[0] for call in repo.reset_calls}
    touched_docs = {call[1] for call in repo.reset_calls}
    assert touched_tenants == {"tenant-a"}
    assert "other-doc" not in touched_docs


def test_reprocess_all_skips_failed_documents() -> None:
    repo = FakeFeatureRepository()
    d1 = _doc("doc-active", "tenant-a")
    d2 = _doc("doc-failed", "tenant-a").model_copy(update={"status": DocumentStatus.FAILED})
    resp = _client_with_docs(repo, d1, d2).post(
        "/api/v1/documents/features/entities/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    assert resp.json()["count"] == 1
    assert repo.reset_calls == [("tenant-a", "doc-active", "entities")]


def test_group_reprocess_all_skips_failed_documents() -> None:
    repo = FakeFeatureRepository()
    d1 = _doc("doc-active", "tenant-a")
    d2 = _doc("doc-failed", "tenant-a").model_copy(update={"status": DocumentStatus.FAILED})
    resp = _client_with_docs(repo, d1, d2).post(
        "/api/v1/documents/features/group/entities/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    assert resp.json()["count"] == 1
    touched = {call[1] for call in repo.reset_calls}
    assert touched == {"doc-active"}


def test_kg_group_reprocess_resets_failed_ner_upstream_and_reports_blocked() -> None:
    from doktok_core.features.inmemory import InMemoryFeatureRepository

    docs = InMemoryDocumentRepository()
    docs.add(_doc("doc-kg", "tenant-a"))
    feats = InMemoryFeatureRepository(document_repo=docs)
    feats.seed_for_document(
        "tenant-a",
        "doc-kg",
        [("extract", 1), ("entities", 1), ("ner", 1), ("entity_graph", 1), ("relations", 1)],
    )
    for name in ("extract", "entities"):
        row = next(r for r in feats.rows if r.feature == name)
        feats.mark_done(row.id, feature_version=1)
    ner = next(r for r in feats.rows if r.feature == "ner")
    ner.status = FeatureStatus.FAILED
    ner.attempts = ner.max_attempts
    ner.last_error = "ner boom"
    for name in ("entity_graph", "relations"):
        r = next(r for r in feats.rows if r.feature == name)
        r.status = FeatureStatus.FAILED
        r.attempts = r.max_attempts
        r.last_error = "upstream_failed:ner"

    doc_repo = docs
    registry = build_registry()
    registry.register(DocumentRepository, doc_repo)  # type: ignore[type-abstract]
    registry.register(FeatureRepository, feats)  # type: ignore[type-abstract]
    registry.register(
        AuditLogRepository,  # type: ignore[type-abstract]
        InMemoryAuditLogRepository(),
    )
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    resp = client.post(
        "/api/v1/documents/features/group/knowledge_graph/reprocess-all", headers=_auth()
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1 and body["blocked"] == 0
    rows = {r.feature: r for r in feats.list_for_document("tenant-a", "doc-kg")}
    assert rows["ner"].status is FeatureStatus.PENDING and rows["ner"].attempts == 0
    assert rows["entities"].status is FeatureStatus.DONE  # healthy upstream untouched
    assert rows["entity_graph"].status is FeatureStatus.PENDING
    assert rows["relations"].status is FeatureStatus.PENDING

    # Now break extract (outside reprocess_set and not resettable): group reprocess reports blocked.
    for r in feats.rows:
        feats.reset("tenant-a", "doc-kg", r.feature)  # back to pending first
    extract_row = next(r for r in feats.rows if r.feature == "extract")
    extract_row.status = FeatureStatus.FAILED
    extract_row.attempts = extract_row.max_attempts
    blocked_resp = client.post(
        "/api/v1/documents/features/group/knowledge_graph/reprocess-all", headers=_auth()
    )
    assert blocked_resp.status_code == 200
    assert blocked_resp.json()["blocked"] == 1
