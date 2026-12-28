"""Document list: sorting (acquired/created/title), token filtering (AND/OR), and the ids endpoint.

Exercises the in-memory repository (the contract oracle) through the API so the semantics the
Postgres adapter must match are pinned down without a database.
"""

import os
from datetime import UTC, date, datetime
from pathlib import Path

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
from doktok_contracts.schemas import Document, DocumentChunk, DocumentStatus
from doktok_core.categories import InMemoryCategoryRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.entities.inmemory import InMemoryEntityRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.indexing.inmemory import InMemoryChunkRepository
from doktok_core.registry import build_registry
from doktok_core.tags.inmemory import InMemoryTagRepository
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


def _doc(
    doc_id: str,
    *,
    title: str | None = None,
    document_date: date | None = None,
    created_at: datetime | None = None,
    unidentifiable: bool | None = None,
    status: DocumentStatus = DocumentStatus.ACTIVE,
) -> Document:
    return Document(
        id=doc_id,
        tenant_id="tenant-a",
        sha256=(doc_id + "a" * 64)[:64],
        original_filename=f"{doc_id}.txt",
        title=title,
        document_date=document_date,
        status=status,
        storage_path=f"/docs.active/{doc_id}",
        created_at=created_at or datetime.now(UTC),
        unidentifiable=unidentifiable,
    )


def _client(
    repo: InMemoryDocumentRepository,
    features: InMemoryFeatureRepository | None = None,
    entities: InMemoryEntityRepository | None = None,
    chunks: InMemoryChunkRepository | None = None,
    categories: InMemoryCategoryRepository | None = None,
) -> TestClient:
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(CategoryRepository, categories or InMemoryCategoryRepository())  # type: ignore[type-abstract]
    registry.register(
        FeatureRepository,  # type: ignore[type-abstract]
        features or InMemoryFeatureRepository(),
    )
    registry.register(EntityRepository, entities or InMemoryEntityRepository())  # type: ignore[type-abstract]
    registry.register(ChunkRepository, chunks or InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _repo(*docs: Document) -> InMemoryDocumentRepository:
    repo = InMemoryDocumentRepository()
    for d in docs:
        repo.add(d)
    return repo


def test_unidentifiable_filter() -> None:
    flagged = _doc("u", title="Unidentifiable Document", unidentifiable=True)
    fine = _doc("a", title="Invoice", unidentifiable=False)
    unassessed = _doc("n", title="Old doc", unidentifiable=None)
    client = _client(_repo(flagged, fine, unassessed))

    only = client.get("/api/v1/documents?unidentifiable=true", headers=AUTH).json()
    assert [d["id"] for d in only["items"]] == ["u"]  # only the flagged one

    exclude = client.get("/api/v1/documents?unidentifiable=false", headers=AUTH).json()
    # excludes only the confirmed-unidentifiable; the unassessed (NULL) doc is still shown.
    assert {d["id"] for d in exclude["items"]} == {"a", "n"}

    no_filter = client.get("/api/v1/documents", headers=AUTH).json()
    assert {d["id"] for d in no_filter["items"]} == {"u", "a", "n"}
    # The flag is surfaced on the document payload for the badge.
    assert next(d for d in no_filter["items"] if d["id"] == "u")["unidentifiable"] is True


def test_title_filter_is_case_insensitive_substring() -> None:
    client = _client(
        _repo(
            _doc("a", title="Jahresrechnung M-Strom 2021"),
            _doc("b", title="Stromvertrag Anhang"),
            _doc("c", title="Invoice 2022"),
            _doc("n", title=None),
        )
    )

    # Substring, case-insensitive: matches both 'M-Strom' and 'Stromvertrag'.
    hits = client.get("/api/v1/documents?title=strom", headers=AUTH).json()
    assert {d["id"] for d in hits["items"]} == {"a", "b"} and hits["total"] == 2

    one = client.get("/api/v1/documents?title=invoice", headers=AUTH).json()
    assert [d["id"] for d in one["items"]] == ["c"]

    # No filter returns everything (including the null-title doc).
    allp = client.get("/api/v1/documents", headers=AUTH).json()
    assert {d["id"] for d in allp["items"]} == {"a", "b", "c", "n"}


def test_sort_by_created_date_desc_nulls_last() -> None:
    a = _doc("a", document_date=date(2024, 1, 10))
    b = _doc("b", document_date=date(2024, 3, 1))
    c = _doc("c", document_date=None)  # no document date -> sorts last in both directions
    client = _client(_repo(a, b, c))
    body = client.get("/api/v1/documents?sort=created&dir=desc", headers=AUTH).json()
    assert [d["id"] for d in body["items"]] == ["b", "a", "c"]
    asc = client.get("/api/v1/documents?sort=created&dir=asc", headers=AUTH).json()
    assert [d["id"] for d in asc["items"]] == ["a", "b", "c"]  # null still last


def test_sort_by_title_paginates_with_cursor() -> None:
    docs = [_doc(f"d{i}", title=t) for i, t in enumerate(["Zeta", "Alpha", "Mango"])]
    client = _client(_repo(*docs))
    p1 = client.get("/api/v1/documents?sort=title&dir=asc&limit=2", headers=AUTH).json()
    assert [d["title"] for d in p1["items"]] == ["Alpha", "Mango"]
    assert p1["next_cursor"]
    p2 = client.get(
        f"/api/v1/documents?sort=title&dir=asc&limit=2&cursor={p1['next_cursor']}", headers=AUTH
    ).json()
    assert [d["title"] for d in p2["items"]] == ["Zeta"]
    assert p2["next_cursor"] is None


def test_cursor_rejected_when_sort_changes() -> None:
    docs = [_doc(f"d{i}", title=t) for i, t in enumerate(["b", "a", "c"])]
    client = _client(_repo(*docs))
    p1 = client.get("/api/v1/documents?sort=title&limit=1", headers=AUTH).json()
    # Replaying a title cursor against an acquired sort must 400, not silently mis-page.
    resp = client.get(f"/api/v1/documents?sort=acquired&cursor={p1['next_cursor']}", headers=AUTH)
    assert resp.status_code == 400


def test_token_filter_all_and_any() -> None:
    repo = _repo(_doc("d1"), _doc("d2"), _doc("d3"))
    repo.tokens_by_doc = {
        "d1": {("ORG", "Acme"), ("PERSON", "Bob")},
        "d2": {("ORG", "Acme")},
        "d3": {("PERSON", "Bob")},
    }
    client = _client(repo)

    # AND (default): only documents carrying *both* tokens.
    both = client.get("/api/v1/documents?token=Acme&token=Bob", headers=AUTH).json()
    assert {d["id"] for d in both["items"]} == {"d1"} and both["total"] == 1

    # OR: any of the tokens.
    either = client.get(
        "/api/v1/documents?token=Acme&token=Bob&token_match=any", headers=AUTH
    ).json()
    assert {d["id"] for d in either["items"]} == {"d1", "d2", "d3"}

    # Constrained to an entity type: "Bob" only as a PERSON.
    typed = client.get("/api/v1/documents?token=Bob&token_type=PERSON", headers=AUTH).json()
    assert {d["id"] for d in typed["items"]} == {"d1", "d3"}


def test_ids_endpoint_returns_all_matching_ids() -> None:
    repo = _repo(_doc("d1"), _doc("d2"), _doc("d3"))
    repo.tokens_by_doc = {"d1": {("ORG", "Acme")}, "d2": {("ORG", "Acme")}}
    body = _client(repo).get("/api/v1/documents/ids?token=Acme", headers=AUTH).json()
    assert sorted(body["ids"]) == ["d1", "d2"]
    assert body["total"] == 2 and body["truncated"] is False


def test_ids_requires_token_auth() -> None:
    assert _client(_repo(_doc("d1"))).get("/api/v1/documents/ids").status_code == 401


def test_too_many_tokens_is_400() -> None:
    client = _client(_repo(_doc("d1")))
    qs = "&".join(f"token=t{i}" for i in range(21))
    assert client.get(f"/api/v1/documents?{qs}", headers=AUTH).status_code == 400


def test_list_includes_processing_summary_sidecar() -> None:
    from datetime import timedelta

    from doktok_contracts.schemas import DocumentFeature, FeatureStatus

    doc = _doc("d1", title="Scan")
    doc.metadata = {
        "extraction_method": "ocr",
        "page_count": 2,
        "normalized_from": "application/x-docx",
    }
    features = InMemoryFeatureRepository()
    now = datetime.now(UTC)
    for i, status in enumerate([FeatureStatus.DONE, FeatureStatus.DONE, FeatureStatus.FAILED]):
        features.rows.append(
            DocumentFeature(
                id=f"f{i}",
                tenant_id="tenant-a",
                document_id="d1",
                feature=f"feat{i}",
                status=status,
                created_at=now + timedelta(seconds=i),
                updated_at=now,
            )
        )
    body = _client(_repo(doc), features).get("/api/v1/documents", headers=AUTH).json()

    # The shared Document shape is unchanged; the summary lives in the envelope sidecar map.
    assert "processing" not in body["items"][0]
    summary = body["processing"]["d1"]
    assert summary["extraction_method"] == "ocr"
    assert summary["ocr_outcome"] == "done"
    assert summary["page_count"] == 2
    assert summary["normalized_from_mime"] == "application/x-docx"
    assert summary["status"] == "active"
    assert summary["features_done"] == 2
    assert summary["features_failed"] == 1


def test_list_includes_stats_sidecar_with_entity_chunk_and_category() -> None:
    """DocumentListPage.stats carries entity_count, chunk_count, and category per document."""
    from doktok_contracts.schemas import DocumentEntity, EntityType

    doc_a = _doc("a1", title="Invoice")
    doc_b = _doc("b1", title="Contract")

    # Two entities on a1, none on b1.
    entity_repo = InMemoryEntityRepository()
    for i in range(2):
        entity_repo.add_entities(
            [
                DocumentEntity(
                    id=f"e{i}",
                    tenant_id="tenant-a",
                    document_id="a1",
                    version_id="v1",
                    entity_text=f"Acme {i}",
                    entity_type=EntityType.ORG,
                    normalized_value=f"acme {i}",
                    frequency=1,
                )
            ]
        )

    # Three chunks on a1, one on b1.
    chunk_repo = InMemoryChunkRepository()
    for i in range(3):
        chunk_repo.add_chunks(
            [
                DocumentChunk(
                    id=f"c{i}",
                    tenant_id="tenant-a",
                    document_id="a1",
                    version_id="v1",
                    text=f"chunk {i}",
                )
            ],
            [[0.1]],
        )
    chunk_repo.add_chunks(
        [
            DocumentChunk(
                id="cb0",
                tenant_id="tenant-a",
                document_id="b1",
                version_id="v1",
                text="b chunk",
            )
        ],
        [[0.2]],
    )

    # One category linked to a1 only.
    cat_repo = InMemoryCategoryRepository()
    cat = cat_repo.create("tenant-a", "Invoices", "invoices")
    assert cat is not None
    cat_repo.set_document_categories("tenant-a", "a1", [cat.id])

    client = _client(
        _repo(doc_a, doc_b),
        entities=entity_repo,
        chunks=chunk_repo,
        categories=cat_repo,
    )
    body = client.get("/api/v1/documents", headers=AUTH).json()

    # The stats sidecar must be keyed by document id, not on the document item itself.
    assert "stats" not in body["items"][0]
    assert "stats" in body

    stats_a = body["stats"]["a1"]
    assert stats_a["entity_count"] == 2
    assert stats_a["chunk_count"] == 3
    assert stats_a["category"] == "Invoices"

    stats_b = body["stats"]["b1"]
    assert stats_b["entity_count"] == 0
    assert stats_b["chunk_count"] == 1
    assert stats_b["category"] is None


def test_sort_by_status_orders_lexicographically() -> None:
    """sort=status orders documents by status string (asc = alphabetical, desc = reverse)."""
    # "active" < "failed" < "processing" lexicographically.
    a = _doc("da", status=DocumentStatus.ACTIVE)
    f = _doc("df", status=DocumentStatus.FAILED)
    p = _doc("dp", status=DocumentStatus.PROCESSING)
    client = _client(_repo(a, f, p))

    asc = client.get("/api/v1/documents?sort=status&dir=asc", headers=AUTH).json()
    assert [d["id"] for d in asc["items"]] == ["da", "df", "dp"]

    desc = client.get("/api/v1/documents?sort=status&dir=desc", headers=AUTH).json()
    assert [d["id"] for d in desc["items"]] == ["dp", "df", "da"]


def test_sort_by_entities_uses_count_from_seam() -> None:
    """sort=entities orders by the entity_counts_by_doc test seam on the in-memory repo."""
    repo = _repo(_doc("d1"), _doc("d2"), _doc("d3"))
    repo.entity_counts_by_doc = {"d1": 5, "d2": 10, "d3": 1}
    client = _client(repo)

    desc = client.get("/api/v1/documents?sort=entities&dir=desc", headers=AUTH).json()
    assert [d["id"] for d in desc["items"]] == ["d2", "d1", "d3"]

    asc = client.get("/api/v1/documents?sort=entities&dir=asc", headers=AUTH).json()
    assert [d["id"] for d in asc["items"]] == ["d3", "d1", "d2"]


def test_sort_by_chunks_paginates_with_cursor() -> None:
    """sort=chunks supports keyset pagination: the cursor round-trips without overlap."""
    repo = _repo(_doc("d1"), _doc("d2"), _doc("d3"), _doc("d4"))
    repo.chunk_counts_by_doc = {"d1": 3, "d2": 7, "d3": 1, "d4": 5}
    client = _client(repo)

    # DESC order: d2(7), d4(5), d1(3), d3(1).
    p1 = client.get("/api/v1/documents?sort=chunks&dir=desc&limit=2", headers=AUTH).json()
    assert [d["id"] for d in p1["items"]] == ["d2", "d4"]
    assert p1["next_cursor"] is not None

    p2 = client.get(
        f"/api/v1/documents?sort=chunks&dir=desc&limit=2&cursor={p1['next_cursor']}",
        headers=AUTH,
    ).json()
    assert [d["id"] for d in p2["items"]] == ["d1", "d3"]
    assert p2["next_cursor"] is None


def test_unified_query_matches_title_filename_and_entities_with_anded_terms() -> None:
    title = _doc("title", title="Northstar")
    filename = _doc("filename", title="Other")
    filename.original_filename = "0000982.pdf"
    entity = _doc("entity", title="Other")
    fulltext = _doc("fulltext", title="Other")
    fulltext.metadata = {"extracted_text": "only-in-extracted-text"}
    repo = _repo(title, filename, entity, fulltext)
    repo.tokens_by_doc = {
        "title": {("CUSTOM_TOKEN", "2026")},
        "entity": {("ORG", "acme gmbh")},
    }
    client = _client(repo)

    def matching_ids(query: str) -> set[str]:
        response = client.get("/api/v1/documents", params={"q": query}, headers=AUTH)
        assert response.status_code == 200
        return {d["id"] for d in response.json()["items"]}

    assert matching_ids("northstar") == {"title"}
    assert matching_ids("0000982.pdf") == {"filename"}
    assert matching_ids("ACME") == {"entity"}
    assert matching_ids("northstar \t 2026") == {"title"}
    assert matching_ids("northstar missing") == set()
    assert matching_ids("only-in-extracted-text") == set()


def test_repeated_status_and_category_filters_match_list_and_ids() -> None:
    active = _doc("active", title="Northstar", status=DocumentStatus.ACTIVE)
    failed = _doc("failed", title="Northstar", status=DocumentStatus.FAILED)
    processing = _doc("processing", title="Northstar", status=DocumentStatus.PROCESSING)
    other = _doc("other", title="Other", status=DocumentStatus.ACTIVE)
    repo = _repo(active, failed, processing, other)
    repo.categories_by_doc = {
        "active": {"Invoices"},
        "failed": {"Contracts"},
        "processing": {"Invoices"},
        "other": {"Invoices"},
    }
    repo.tokens_by_doc = {
        "active": {("ORG", "Acme")},
        "failed": {("PERSON", "Bob")},
        "processing": {("ORG", "Acme")},
        "other": {("ORG", "Acme")},
    }
    client = _client(repo)
    query = (
        "q=northstar&status=active&status=failed"
        "&category=Invoices&category=Contracts&token=Acme&token=Bob&token_match=any"
    )

    page = client.get(f"/api/v1/documents?{query}", headers=AUTH).json()
    selection = client.get(f"/api/v1/documents/ids?{query}", headers=AUTH).json()
    assert {d["id"] for d in page["items"]} == {"active", "failed"}
    assert page["total"] == 2
    assert sorted(selection["ids"]) == ["active", "failed"]
    assert selection["total"] == 2 and selection["truncated"] is False

    legacy = client.get("/api/v1/documents?status=active&category=Invoices", headers=AUTH).json()
    assert {d["id"] for d in legacy["items"]} == {"active", "other"}


def test_list_enriches_size_for_failed_docs_from_metadata_and_disk(tmp_path: Path) -> None:
    staged = tmp_path / "staged-source.pdf"
    staged.write_bytes(b"x" * 12345)
    orig_dir = tmp_path / "failed-storage"
    orig_dir.mkdir()
    (orig_dir / "original.pdf").write_bytes(b"y" * 2048)
    (orig_dir / "notes.txt").write_bytes(b"ignore")

    a = Document(
        id="a",
        tenant_id="tenant-a",
        sha256="a" * 64,
        original_filename="a.pdf",
        status=DocumentStatus.FAILED,
        storage_path=None,
        created_at=datetime.now(UTC),
        metadata={"size_bytes": 4096, "error_code": "source_missing"},
    )
    b = Document(
        id="b",
        tenant_id="tenant-a",
        sha256="b" * 64,
        original_filename="b.pdf",
        status=DocumentStatus.FAILED,
        storage_path=None,
        created_at=datetime.now(UTC),
        metadata={"staged_source": str(staged), "error_code": "extract_interrupted"},
    )
    c = Document(
        id="c",
        tenant_id="tenant-a",
        sha256="c" * 64,
        original_filename="c.pdf",
        status=DocumentStatus.FAILED,
        storage_path=str(orig_dir),
        created_at=datetime.now(UTC),
        metadata={"original": "original.pdf", "error_code": "intake_interrupted"},
    )
    d = Document(
        id="d",
        tenant_id="tenant-a",
        sha256="d" * 64,
        original_filename="d.pdf",
        status=DocumentStatus.FAILED,
        storage_path=None,
        created_at=datetime.now(UTC),
        metadata={"staged_source": str(tmp_path / "gone.pdf"), "error_code": "source_missing"},
    )
    client = _client(_repo(a, b, c, d))
    res = client.get("/api/v1/documents?status=failed", headers=AUTH)
    assert res.status_code == 200
    by_id = {item["id"]: item for item in res.json()["items"]}
    assert by_id["a"]["metadata"]["size_bytes"] == 4096
    assert by_id["b"]["metadata"]["size_bytes"] == 12345
    assert by_id["c"]["metadata"]["size_bytes"] == 2048
    assert "size_bytes" not in by_id["d"]["metadata"]
