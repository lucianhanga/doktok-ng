"""Postgres integration tests for #1155 indexed notes and #1157 in-place re-extract."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

from doktok_contracts.schemas import (
    Document,
    DocumentChunk,
    DocumentNote,
    DocumentStatus,
    Tag,
)
from doktok_core.extraction.service import ExtractionResult
from doktok_core.ingestion.extract_stage import ExtractStage
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_filesystem import LocalFileStorage
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentNoteRepository,
    PostgresDocumentRepository,
    PostgresFeatureRepository,
    PostgresTagRepository,
    migrate,
)

TENANT = "test-notes1155"
DIM = 1024


def _unit(index: int) -> list[float]:
    vec = [0.0] * DIM
    vec[index] = 1.0
    return vec


class FakeEmbedder:
    def __init__(self, vector: list[float]) -> None:
        self.vector = vector

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(self.vector) for _ in texts]


def _doc(
    doc_id: str, *, title: str = "Doc", sha: str | None = None, storage: str | None = None
) -> Document:
    return Document(
        id=doc_id,
        tenant_id=TENANT,
        sha256=sha or hashlib.sha256(doc_id.encode()).hexdigest(),
        original_filename=f"{doc_id}.pdf",
        detected_mime="application/pdf",
        title=title,
        title_source="manual" if title != "Doc" else "auto",
        status=DocumentStatus.ACTIVE,
        storage_path=storage,
        metadata={"custom_meta": "keep-me", "size_bytes": 100},
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
    )


def _note(note_id: str, doc_id: str, body: str) -> DocumentNote:
    return DocumentNote(
        id=note_id,
        tenant_id=TENANT,
        document_id=doc_id,
        author_id="u1",
        author_email="u@example.com",
        body=body,
        created_at=datetime.now(UTC),
    )


def test_migration_0068_body_tsv_compact_and_embedding_and_list_filter(db: Database) -> None:
    assert migrate(db) == []  # worker session fixture already migrated; re-run is a clean no-op
    docs = PostgresDocumentRepository(db)
    notes = PostgresDocumentNoteRepository(db)
    docs.add(_doc("ndoc1"))
    notes.add_note(
        _note("nn1", "ndoc1", "Kennzeichen M-DH2008E Führerschein Kfz"),
        embedding=_unit(3),
    )
    notes.add_note(_note("nn2", "ndoc1", "second note without vector"))

    with db.connection() as conn:
        row = conn.execute(
            "SELECT (body_tsv @@ to_tsquery('simple', 'dh')) AS has_dh, "
            "(body_tsv @@ to_tsquery('simple', '2008')) AS has_2008, "
            "(body_tsv @@ to_tsquery('simple', 'fuhrerschein')) AS has_folded, "
            "body_compact, vector_dims(embedding) AS dim "
            "FROM document_notes WHERE id='nn1'"
        ).fetchone()
        assert row is not None
        assert row[0] and row[1] and row[2]
        assert row[3] == "kennzeichenmdh2008efuhrerscheinkfz"
        assert row[4] == DIM
        null_dim = conn.execute(
            "SELECT embedding IS NULL FROM document_notes WHERE id='nn2'"
        ).fetchone()
        assert null_dim is not None and null_dim[0] is True

    found, total, _ = docs.list_documents(TENANT, q="M-DH2008E")
    assert total == 1 and found[0].id == "ndoc1"
    found, total, _ = docs.list_documents(TENANT, q="Führerschein")
    assert total == 1 and found[0].id == "ndoc1"
    other_tenant_docs, other_total, _ = docs.list_documents("test-other-tenant", q="M-DH2008E")
    assert other_total == 0 and other_tenant_docs == []


def test_note_lanes_surface_note_only_docs_in_fts_and_hybrid_search(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    notes = PostgresDocumentNoteRepository(db)
    chunks = PostgresChunkRepository(db)

    docs.add(_doc("base-doc", title="Base"))
    chunks.add_chunks(
        [
            DocumentChunk(
                id="base-c1",
                tenant_id=TENANT,
                document_id="base-doc",
                version_id="v1",
                text="quantumzebra alpha term in chunk",
                page_start=1,
                page_end=1,
            )
        ],
        [_unit(1)],
    )
    # Note-only doc has NO chunks: base chunk lanes cannot surface it at all.
    docs.add(_doc("note-only-doc", title="NoteOnly"))
    notes.add_note(
        _note("no-n1", "note-only-doc", "quantumzebra plate DH2008E"),
        embedding=_unit(5),
    )
    notes.add_note(
        _note("no-n2", "note-only-doc", "quantumzebra second mention"), embedding=_unit(6)
    )

    # Semantic-only vector note doc with orthogonal-to-query-free query text.
    docs.add(_doc("vec-note-doc", title="VecNoteOnly"))
    notes.add_note(_note("vn-n1", "vec-note-doc", "parkplatzkarte vector only"), embedding=_unit(7))

    retriever = HybridPostgresRetriever(db, FakeEmbedder(_unit(8)))
    fts_hits = retriever.fts_or_search(TENANT, ["quantumzebra"], limit=10)
    note_hits = [h for h in fts_hits if h.document_id == "note-only-doc"]
    assert len(note_hits) == 1, [h.chunk_id for h in fts_hits]
    assert note_hits[0].chunk_id == "note:no-n1" or note_hits[0].chunk_id.startswith("note:")
    assert note_hits[0].snippet.startswith("Note:")
    assert note_hits[0].text.startswith("User note on this document:")
    assert note_hits[0].page_start is None and note_hits[0].page_end is None
    assert note_hits[0].score > 0
    # When doc is also in base chunk hits it is not duplicated via the note lane.
    assert sum(1 for h in fts_hits if h.document_id == "base-doc") == 1

    # Hybrid search: query_vec = _unit(7) matches vec-note-doc's note embedding at distance 0.
    vec_retriever = HybridPostgresRetriever(db, FakeEmbedder(_unit(7)))
    search_hits = vec_retriever.search(TENANT, "zzunmatchedtermzz", limit=5)
    vec_note_hits = [h for h in search_hits if h.document_id == "vec-note-doc"]
    assert len(vec_note_hits) == 1
    assert vec_note_hits[0].snippet.startswith("Note:")

    lex_hits = retriever.search(TENANT, "quantumzebra", limit=5)
    assert sum(1 for h in lex_hits if h.document_id == "note-only-doc") == 1


def test_inplace_reextract_preserves_note_tag_and_metadata_on_real_pg(
    db: Database, tmp_path: Path
) -> None:
    files_root = tmp_path / "files"
    layout = FilesystemLayout(files_root, TENANT)
    layout.ensure()
    doc_id = "inplace-doc"
    active_dir = layout.active_dir(doc_id)
    active_dir.mkdir(parents=True)
    old_bytes = b"%PDF-1.4 old original bytes"
    (active_dir / "original.pdf").write_bytes(old_bytes)

    docs = PostgresDocumentRepository(db)
    notes = PostgresDocumentNoteRepository(db)
    tags = PostgresTagRepository(db)
    features = PostgresFeatureRepository(db)

    doc = _doc(doc_id, title="Manual title kept", storage=str(active_dir)).model_copy(
        update={"title_source": "manual"}
    )
    docs.add(doc)
    notes.add_note(_note("keep-note", doc_id, "note must survive reingest"))
    now = datetime.now(UTC)
    tags.create_tag(
        Tag(
            id="tag-keep",
            tenant_id=TENANT,
            name="KeepTag",
            normalized="keeptag",
            status="active",
            created_at=now,
            updated_at=now,
        )
    )
    tags.link(TENANT, doc_id, "tag-keep")
    features.seed_for_document(TENANT, doc_id, [("extract", 1), ("chunk_embed", 1)])
    for row in features.list_for_document(TENANT, doc_id):
        features.mark_done(row.id, feature_version=row.feature_version)

    new_bytes = b"%PDF-1.4 rotated original bytes"
    staged = layout.in_process / "reextract-1" / "inplace-doc.pdf"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(new_bytes)
    assert docs.prepare_reextract(
        TENANT,
        doc_id,
        sha256=hashlib.sha256(new_bytes).hexdigest(),
        detected_mime="application/pdf",
        staged_source=str(staged),
        size_bytes=len(new_bytes),
    )
    processing = docs.get(TENANT, doc_id)
    assert processing is not None and processing.status is DocumentStatus.PROCESSING
    features.seed_for_document(TENANT, doc_id, [("extract", 1), ("chunk_embed", 1)])
    for row in features.list_for_document(TENANT, doc_id):
        features.reset(TENANT, doc_id, row.feature)
    assert all(r.status.value == "pending" for r in features.list_for_document(TENANT, doc_id))

    def stub_extract(t: str, mime: str, path: str) -> tuple[ExtractionResult, bytes | None]:
        assert Path(path).read_bytes() == new_bytes
        return (
            ExtractionResult(
                content_md="fresh upright text",
                pages=["fresh upright text"],
                extraction_method="ocr",
                page_count=1,
            ),
            None,
        )

    ExtractStage(docs, LocalFileStorage(), str(files_root), stub_extract).process(TENANT, doc_id)

    updated = docs.get(TENANT, doc_id)
    assert updated is not None and updated.id == doc_id and updated.status is DocumentStatus.ACTIVE
    assert updated.title == "Manual title kept" and updated.title_source == "manual"
    assert updated.metadata.get("custom_meta") == "keep-me"
    assert "staged_source" not in updated.metadata
    assert "inplace_reextract" not in updated.metadata
    assert notes.get_note(TENANT, "keep-note") is not None
    assert [t.id for t in tags.list_for_document(TENANT, doc_id)] == ["tag-keep"]
    assert (Path(updated.storage_path or "") / "original.pdf").read_bytes() == new_bytes

    # Duplicate-sha case: another active doc already owns the target sha -> fail, never delete.
    other_bytes = b"%PDF-1.4 different content owned by another doc"
    other_sha = hashlib.sha256(other_bytes).hexdigest()
    other_doc = _doc("other-owner", sha=other_sha)
    docs.add(other_doc)
    staged2 = layout.in_process / "reextract-2" / "inplace-doc.pdf"
    staged2.parent.mkdir(parents=True)
    staged2.write_bytes(other_bytes)
    assert docs.prepare_reextract(
        TENANT,
        doc_id,
        sha256=other_sha,
        detected_mime="application/pdf",
        staged_source=str(staged2),
        size_bytes=len(other_bytes),
    )
    ExtractStage(
        docs,
        LocalFileStorage(),
        str(files_root),
        lambda t, m, p: (
            ExtractionResult(
                content_md="dup", pages=["dup"], extraction_method="ocr", page_count=1
            ),
            None,
        ),
    ).process(TENANT, doc_id)

    failed = docs.get(TENANT, doc_id)
    assert failed is not None and failed.status is DocumentStatus.FAILED
    assert failed.metadata.get("error_code") == "duplicate_active_sha"
    assert notes.get_note(TENANT, "keep-note") is not None
    assert docs.get(TENANT, "other-owner") is not None
