from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import Document, DocumentChunk, DocumentStatus
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import Database, PostgresChunkRepository, PostgresDocumentRepository

TENANT = "test-fts-multi"


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 1023 + [1.0] for _ in texts]


def test_fts_or_matches_umlautless_ocr_and_compounds(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    docs.add(
        Document(
            id="doc-urkunde-fts",
            tenant_id=TENANT,
            sha256="9" * 64,
            original_filename="0000272.pdf",
            title="Einbürgerungsurkunde von Viviana Cornelia Cotirlea",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    PostgresChunkRepository(db).add_chunks(
        [
            DocumentChunk(
                id="urkunde-chunk-1",
                tenant_id=TENANT,
                document_id="doc-urkunde-fts",
                version_id="",
                page_start=1,
                page_end=1,
                heading_path=[],
                text=(
                    "BUNDESREPUBLIK DEUTSCHLAND Einburgerungsurkunde Vorname(n) Viviana Cornelia "
                    "Cotirlea hat mit dem Zeitpunkt der Aushandigung dieser Urkunde die deutsche "
                    "Staatsangehorigkeit durch Einburgerung erworben. Munchen, den 20. Januar 2012"
                ),
                token_count=40,
            ),
            DocumentChunk(
                id="other-chunk-1",
                tenant_id=TENANT,
                document_id="doc-urkunde-fts",
                version_id="",
                page_start=1,
                page_end=1,
                heading_path=[],
                text="Rechnung über Strom und Gas für den Monat Januar im Haushalt",
                token_count=12,
            ),
        ],
        [[0.0] * 1024, [0.0] * 1024],
    )
    retr = HybridPostgresRetriever(db, _Emb())
    hits = retr.fts_or_search(
        TENANT,
        [
            "when did Viviana Cotirlea become a German citizen?",
            "Viviana Cotirlea Einbürgerung",
            "Einbürgerung",
            "deutsche Staatsbürgerschaft",
        ],
        limit=5,
    )
    ids = [h.chunk_id for h in hits]
    assert "urkunde-chunk-1" in ids, f"target chunk missing from fts_or_search hits: {ids}"
    assert ids[0] == "urkunde-chunk-1"
    # #1240: WHERE also matches title_tsv, so a second chunk of the title-matching document can
    # surface after the body match; chunks from unrelated documents must still not appear.
    assert all(h.document_id == "doc-urkunde-fts" for h in hits)
