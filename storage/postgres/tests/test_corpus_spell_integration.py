from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import (
    Document,
    DocumentChunk,
    DocumentEntity,
    DocumentStatus,
    EntityType,
)
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
)

TENANT = "test-corpus-spell"


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 1024 for _ in texts]


def test_corpus_spell_correction_recovers_absent_typo(db: Database) -> None:
    ent_repo = PostgresEntityRepository(db)
    doc_repo = PostgresDocumentRepository(db)
    chunk_repo = PostgresChunkRepository(db)
    for i in range(5):
        did = f"cs-doc-{i}"
        doc_repo.add(
            Document(
                id=did,
                tenant_id=TENANT,
                sha256=(did + "c" * 64)[:64],
                original_filename=f"cs-{i}.pdf",
                title=f"Beleg {i}",
                status=DocumentStatus.ACTIVE,
                created_at=datetime.now(UTC),
            )
        )
        text = f"Dokument {i} FUHRERSCHEIN Inhalt Nummer {i}."
        chunk_repo.add_chunks(
            [
                DocumentChunk(
                    id=f"{did}-c0",
                    tenant_id=TENANT,
                    document_id=did,
                    version_id="",
                    page_start=1,
                    page_end=1,
                    heading_path=[],
                    text=text,
                    token_count=10,
                )
            ],
            [[0.0] * 1024],
        )
        # Token also stored in document_entities (indexed tokens vocabulary).
        ent_repo.add_entities(
            [
                DocumentEntity(
                    id=f"cs-ent-{i}",
                    tenant_id=TENANT,
                    document_id=did,
                    version_id="",
                    entity_text="fuhrerschein",
                    entity_type=EntityType.CUSTOM_TOKEN,
                    normalized_value="fuhrerschein",
                    frequency=1,
                )
            ]
        )

    retr = HybridPostgresRetriever(db, _Emb())
    variants = retr._spell_variants(TENANT, "fuhreschein")
    assert variants.get("fuhreschein") == ["fuhrerschein"]
    # Well-attested token itself is not corrected.
    assert "fuhrerschein" not in retr._spell_variants(TENANT, "fuhrerschein")

    # Typo itself is absent from every chunk's tsvector (sanity baseline without correction).
    assert retr.fts_or_search(TENANT, ["zzqxwvabsent"], limit=10) == []

    # Spell-corrected lexical tsquery finds chunks carrying the frequent corpus spelling.
    expected = {f"cs-doc-{i}" for i in range(5)}
    fts_hits = retr.fts_or_search(TENANT, ["fuhreschein"], limit=10)
    assert {h.document_id for h in fts_hits} == expected

    hyb = retr.search(TENANT, "fuhreschein", limit=10)
    assert {h.document_id for h in hyb} == expected
    assert all(h.text_score is not None and h.text_score > 0 for h in hyb)
