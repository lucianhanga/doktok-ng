import os
from datetime import UTC, datetime, timedelta

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import (
    CategoryRepository,
    ChunkRepository,
    DocumentRepository,
    EntityRepository,
    FeatureRepository,
    TagRepository,
)
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.categories import InMemoryCategoryRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.entities.inmemory import InMemoryEntityRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.indexing.inmemory import InMemoryChunkRepository
from doktok_core.registry import build_registry
from doktok_core.tags.inmemory import InMemoryTagRepository
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a", "tok-b": "tenant-b"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _doc(doc_id: str, tenant: str) -> Document:
    return Document(
        id=doc_id,
        tenant_id=tenant,
        sha256=(doc_id + "a" * 64)[:64],  # distinct per doc (active-sha dedup invariant)
        original_filename=f"{doc_id}.txt",
        detected_mime="text/plain",
        title=doc_id,
        status=DocumentStatus.ACTIVE,
        storage_path=f"/docs.active/{doc_id}",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
    )


def _client(*docs: Document) -> TestClient:
    repo = InMemoryDocumentRepository()
    for doc in docs:
        repo.add(doc)
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(CategoryRepository, InMemoryCategoryRepository())  # type: ignore[type-abstract]
    registry.register(FeatureRepository, InMemoryFeatureRepository())  # type: ignore[type-abstract]
    registry.register(EntityRepository, InMemoryEntityRepository())  # type: ignore[type-abstract]
    registry.register(ChunkRepository, InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_requires_token() -> None:
    client = _client(_doc("d1", "tenant-a"))
    assert client.get("/api/v1/documents").status_code == 401


def test_status_filter() -> None:
    active = _doc("a1", "tenant-a")
    failed = _doc("f1", "tenant-a")
    failed.status = DocumentStatus.FAILED
    client = _client(active, failed)
    body = client.get("/api/v1/documents", headers=_auth("tok-a")).json()
    assert {d["id"] for d in body["items"]} == {"a1", "f1"}
    assert body["total"] == 2
    failed_only = client.get("/api/v1/documents?status=failed", headers=_auth("tok-a")).json()
    assert [d["id"] for d in failed_only["items"]] == ["f1"]
    assert failed_only["total"] == 1


def test_lists_only_callers_tenant() -> None:
    client = _client(_doc("a-doc", "tenant-a"), _doc("b-doc", "tenant-b"))
    response = client.get("/api/v1/documents", headers=_auth("tok-a"))
    assert response.status_code == 200
    body = response.json()
    assert [row["id"] for row in body["items"]] == ["a-doc"]
    assert body["total"] == 1 and body["next_cursor"] is None


def test_keyset_pagination_pages_without_overlap() -> None:
    base = datetime(2024, 1, 1, tzinfo=UTC)
    docs = []
    for i in range(5):
        d = _doc(f"d{i}", "tenant-a")
        d.created_at = base + timedelta(minutes=i)  # distinct, ascending
        docs.append(d)
    client = _client(*docs)

    p1 = client.get("/api/v1/documents?limit=2", headers=_auth("tok-a")).json()
    assert [d["id"] for d in p1["items"]] == ["d4", "d3"]  # newest first
    assert p1["total"] == 5 and p1["next_cursor"]

    p2 = client.get(
        f"/api/v1/documents?limit=2&cursor={p1['next_cursor']}", headers=_auth("tok-a")
    ).json()
    assert [d["id"] for d in p2["items"]] == ["d2", "d1"]  # no overlap with page 1

    p3 = client.get(
        f"/api/v1/documents?limit=2&cursor={p2['next_cursor']}", headers=_auth("tok-a")
    ).json()
    assert [d["id"] for d in p3["items"]] == ["d0"]
    assert p3["next_cursor"] is None  # last page


def test_needs_attention_filter() -> None:
    repo = InMemoryDocumentRepository()
    repo.add(_doc("ok", "tenant-a"))
    repo.add(_doc("stuck", "tenant-a"))
    repo.attention_ids = {"stuck"}  # only this doc has a non-done feature
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(CategoryRepository, InMemoryCategoryRepository())  # type: ignore[type-abstract]
    registry.register(FeatureRepository, InMemoryFeatureRepository())  # type: ignore[type-abstract]
    registry.register(EntityRepository, InMemoryEntityRepository())  # type: ignore[type-abstract]
    registry.register(ChunkRepository, InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    body = client.get("/api/v1/documents?needs_attention=true", headers=_auth("tok-a")).json()
    assert [d["id"] for d in body["items"]] == ["stuck"]
    assert body["total"] == 1


def test_invalid_cursor_is_400() -> None:
    client = _client(_doc("d1", "tenant-a"))
    resp = client.get("/api/v1/documents?cursor=not-a-cursor", headers=_auth("tok-a"))
    assert resp.status_code == 400


def test_huge_integer_cursor_is_400_not_500() -> None:
    # F-26 (#638): an i: value beyond int64 parses fine in Python but overflows the Postgres
    # ::bigint cast downstream; the decode-time range check rejects it with the documented
    # 400, never an unhandled 500.
    import base64

    raw = b"v2|chunks|desc|i:99999999999999999999999999|d1"
    cursor = base64.urlsafe_b64encode(raw).decode()
    client = _client(_doc("d1", "tenant-a"))
    resp = client.get(
        f"/api/v1/documents?sort=chunks&dir=desc&cursor={cursor}", headers=_auth("tok-a")
    )
    assert resp.status_code == 400


def test_cannot_read_another_tenants_document() -> None:
    client = _client(_doc("a-doc", "tenant-a"), _doc("b-doc", "tenant-b"))
    assert client.get("/api/v1/documents/b-doc", headers=_auth("tok-a")).status_code == 404
    assert client.get("/api/v1/documents/a-doc", headers=_auth("tok-a")).status_code == 200


def test_stats_sidecar_present_and_defaults_zero() -> None:
    client = _client(_doc("d1", "tenant-a"))
    body = client.get("/api/v1/documents", headers=_auth("tok-a")).json()
    assert "d1" in body["stats"]
    s = body["stats"]["d1"]
    assert s["entity_count"] == 0
    assert s["chunk_count"] == 0
    assert s["category"] is None


def test_stats_sidecar_entity_count() -> None:
    doc = _doc("d1", "tenant-a")
    repo = InMemoryDocumentRepository()
    repo.add(doc)
    repo.entity_counts_by_doc["d1"] = 3
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(CategoryRepository, InMemoryCategoryRepository())  # type: ignore[type-abstract]
    registry.register(FeatureRepository, InMemoryFeatureRepository())  # type: ignore[type-abstract]
    entity_repo = InMemoryEntityRepository()
    registry.register(EntityRepository, entity_repo)  # type: ignore[type-abstract]
    registry.register(ChunkRepository, InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))
    body = client.get("/api/v1/documents", headers=_auth("tok-a")).json()
    # entity_counts_for_documents on InMemoryEntityRepository counts self.entities, not the seam
    assert body["stats"]["d1"]["entity_count"] == 0  # no entities seeded in entity_repo


def test_stats_sidecar_category() -> None:
    doc = _doc("d1", "tenant-a")
    repo = InMemoryDocumentRepository()
    repo.add(doc)
    cat_repo = InMemoryCategoryRepository()
    cat = cat_repo.create("tenant-a", "Finance", "finance")
    assert cat is not None
    cat_repo.set_document_categories("tenant-a", "d1", [cat.id])
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(CategoryRepository, cat_repo)  # type: ignore[type-abstract]
    registry.register(FeatureRepository, InMemoryFeatureRepository())  # type: ignore[type-abstract]
    registry.register(EntityRepository, InMemoryEntityRepository())  # type: ignore[type-abstract]
    registry.register(ChunkRepository, InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))
    body = client.get("/api/v1/documents", headers=_auth("tok-a")).json()
    assert body["stats"]["d1"]["category"] == "Finance"


def test_sort_by_status() -> None:
    active = _doc("a1", "tenant-a")
    failed = _doc("f1", "tenant-a")
    failed.status = DocumentStatus.FAILED
    failed.sha256 = ("f1" + "b" * 64)[:64]
    client = _client(active, failed)
    body = client.get("/api/v1/documents?sort=status&dir=asc", headers=_auth("tok-a")).json()
    # "active" < "failed" alphabetically
    assert body["items"][0]["status"] == "active"
    assert body["items"][1]["status"] == "failed"


def test_sort_by_entities_and_cursor_round_trip() -> None:
    base = datetime(2024, 1, 1, tzinfo=UTC)
    docs = []
    repo = InMemoryDocumentRepository()
    for i in range(4):
        d = _doc(f"e{i}", "tenant-a")
        d.created_at = base + timedelta(minutes=i)
        repo.entity_counts_by_doc[d.id] = i  # e0=0, e1=1, e2=2, e3=3
        docs.append(d)
        repo.add(d)
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(CategoryRepository, InMemoryCategoryRepository())  # type: ignore[type-abstract]
    registry.register(FeatureRepository, InMemoryFeatureRepository())  # type: ignore[type-abstract]
    registry.register(EntityRepository, InMemoryEntityRepository())  # type: ignore[type-abstract]
    registry.register(ChunkRepository, InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    p1 = client.get(
        "/api/v1/documents?sort=entities&dir=desc&limit=2", headers=_auth("tok-a")
    ).json()
    assert p1["total"] == 4
    assert p1["items"][0]["id"] == "e3"
    assert p1["items"][1]["id"] == "e2"
    assert p1["next_cursor"] is not None

    p2 = client.get(
        f"/api/v1/documents?sort=entities&dir=desc&limit=2&cursor={p1['next_cursor']}",
        headers=_auth("tok-a"),
    ).json()
    assert [d["id"] for d in p2["items"]] == ["e1", "e0"]
    assert p2["next_cursor"] is None


def test_sort_by_chunks_and_cursor_round_trip() -> None:
    base = datetime(2024, 1, 1, tzinfo=UTC)
    repo = InMemoryDocumentRepository()
    for i in range(3):
        d = _doc(f"c{i}", "tenant-a")
        d.created_at = base + timedelta(minutes=i)
        repo.chunk_counts_by_doc[d.id] = i  # c0=0, c1=1, c2=2
        repo.add(d)
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(CategoryRepository, InMemoryCategoryRepository())  # type: ignore[type-abstract]
    registry.register(FeatureRepository, InMemoryFeatureRepository())  # type: ignore[type-abstract]
    registry.register(EntityRepository, InMemoryEntityRepository())  # type: ignore[type-abstract]
    registry.register(ChunkRepository, InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    p1 = client.get("/api/v1/documents?sort=chunks&dir=desc&limit=2", headers=_auth("tok-a")).json()
    assert p1["items"][0]["id"] == "c2"
    assert p1["items"][1]["id"] == "c1"
    assert p1["next_cursor"] is not None

    p2 = client.get(
        f"/api/v1/documents?sort=chunks&dir=desc&limit=2&cursor={p1['next_cursor']}",
        headers=_auth("tok-a"),
    ).json()
    assert [d["id"] for d in p2["items"]] == ["c0"]
    assert p2["next_cursor"] is None


# ---------------------------------------------------------------------------
# F-39 (#651): free-text query params are length-bounded
# ---------------------------------------------------------------------------


def test_title_and_category_params_are_length_bounded() -> None:
    # F-39: unbounded title/category feed ILIKE scans; >500 chars is a client error, not DB work.
    client = _client(_doc("d1", "tenant-a"))
    assert (
        client.get(f"/api/v1/documents?title={'x' * 501}", headers=_auth("tok-a")).status_code
        == 422
    )
    assert (
        client.get(
            f"/api/v1/documents/ids?category={'x' * 501}", headers=_auth("tok-a")
        ).status_code
        == 422
    )
    # The boundary value still passes.
    assert (
        client.get(f"/api/v1/documents?title={'x' * 500}", headers=_auth("tok-a")).status_code
        == 200
    )
