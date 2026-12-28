"""Real Postgres tests for #1240 title/summary FTS WHERE, OCR token split, summary index."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import psycopg
from doktok_contracts.schemas import Document, DocumentChunk, DocumentStatus
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    migrate,
)
from doktok_storage_postgres.db import MIGRATIONS_DIR

TENANT = "test-1240-fts"
DIM = 1024
LICENSE_DOC = "doc-1240-license"
LICENSE_CHUNK = "chunk-1240-license"


class _DeterministicEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [_unit(0) for _ in texts]


def _unit(index: int) -> list[float]:
    vec = [0.0] * DIM
    vec[index] = 1.0
    return vec


def _add_doc(
    db: Database,
    doc_id: str,
    filename: str,
    title: str,
    summary: str,
    chunks: list[str],
    vec_index: int = 3,
) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "f" * 64)[:64],
            original_filename=filename,
            title=title,
            summary=summary,
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    PostgresChunkRepository(db).add_chunks(
        [
            DocumentChunk(
                id=f"{doc_id}-c{i}" if len(chunks) > 1 else f"{doc_id}-c0",
                tenant_id=TENANT,
                document_id=doc_id,
                version_id="",
                page_start=1,
                page_end=1,
                heading_path=[],
                text=text,
                token_count=30,
            )
            for i, text in enumerate(chunks)
        ],
        [_unit(vec_index) for _ in chunks],
    )


def _seed_corpus(db: Database) -> None:
    _add_doc(
        db,
        LICENSE_DOC,
        "0006919.jpg",
        "Deutscher Führerschein von Daniel Dennis Hanga",
        (
            "Deutscher Führerschein für Daniel Dennis Hanga, geboren am 17.04.2008. "
            "Ausgestellt von der Landeshauptstadt München, Strassenverkehrsamt Zentralabteilung."
        ),
        [
            "FÜHRERSCHEIN BUNDESREPUBLIK DEUTSCHLAND 1.Hanga 2.DanielDennis 3.17.04.08 "
            "4a.08.01.26 4c.Landeshauptstadt"
        ],
        vec_index=0,
    )
    # Passport of same person: title matches name + Deutscher, body mentions Führerschein in prose.
    _add_doc(
        db,
        "doc-1240-passport",
        "0006920.jpg",
        "Deutscher Reisepass von Daniel Dennis Hanga",
        "Reisepass der Bundesrepublik Deutschland ausgestellt in München.",
        [
            "REISEPASS PASSPORT BUNDESREPUBLIK DEUTSCHLAND Hanga Daniel Dennis Passnummer "
            "C01X23Y45 Ausstellungsdatum 12.05.2024. Hinweis zum Mitführen von Führerschein und "
            "Personalausweis auf Reisen."
        ],
    )
    # Cover letters / insurance letters with rich prose mentioning Führerschein repeatedly.
    for i in range(5):
        _add_doc(
            db,
            f"doc-1240-letter-{i}",
            f"letter-{i}.pdf",
            f"Anschreiben zur Kfz-Versicherung Nummer {i}",
            "Schreiben an den Kunden bezüglich der Kfz-Versicherung und Schadensregulierung.",
            [
                "Sehr geehrte Damen und Herren, für die Kfz-Versicherung benötigen wir Ihren "
                "Führerschein sowie eine Kopie des Führerschein Führerschein Nachweises. "
                "Bitte reichen Sie den Führerschein im Büro ein."
            ],
        )


def test_migration_0074_full_migrate_from_empty_and_token_normalization(db: Database) -> None:
    # Explicit full migrate() from an empty database applies every migration including 0074.
    base_url = os.environ.get("DOKTOK_TEST_DATABASE_URL") or os.environ.get("DOKTOK_DATABASE_URL")
    assert base_url is not None
    temp_db = "test_1240_migrate_scratch"
    with psycopg.connect(base_url, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{temp_db}"')
        admin.execute(f'CREATE DATABASE "{temp_db}"')
    try:
        scratch_dsn = base_url.rsplit("/", 1)[0] + "/" + temp_db
        scratch = Database(scratch_dsn)
        try:
            applied = migrate(scratch)
            expected = sorted(p.name for p in MIGRATIONS_DIR.glob("*.sql"))
            assert applied == expected
            assert "0074_ocr_title_summary_fts_tokens.sql" in applied
            assert migrate(scratch) == []
        finally:
            scratch.close()
    finally:
        with psycopg.connect(base_url, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{temp_db}"')

    # Exact card OCR sample lexeme verification on real generated chunk tsv and title_tsv.
    sample_doc_id = "doc-1240-tok-check"
    PostgresDocumentRepository(db).add(
        Document(
            id=sample_doc_id,
            tenant_id=TENANT,
            sha256="e" * 64,
            original_filename="card.jpg",
            title="Führerschein",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    sample_text = "FÜHRERSCHEIN BUNDESREPUBLIK DEUTSCHLAND 1.Hanga 2.DanielDennis"
    PostgresChunkRepository(db).add_chunks(
        [
            DocumentChunk(
                id="tok-check-1",
                tenant_id=TENANT,
                document_id=sample_doc_id,
                version_id="",
                page_start=1,
                page_end=1,
                heading_path=[],
                text=sample_text,
                token_count=10,
            )
        ],
        [_unit(0)],
    )
    with db.connection() as conn:
        row = conn.execute(
            "SELECT tsvector_to_array(tsv) FROM document_chunks WHERE id = 'tok-check-1'"
        ).fetchone()
        assert row is not None
        lexemes = row[0]
        print("\nSAMPLE CARD OCR tsvector_to_array(tsv):", lexemes)
        for expected_token in ("daniel", "dennis", "hanga", "fuhrerschein"):
            assert expected_token in lexemes, (expected_token, lexemes)


def test_card_found_by_title_name_and_ocr_body_in_both_search_modes(db: Database) -> None:
    _seed_corpus(db)
    retr = HybridPostgresRetriever(db, _DeterministicEmbedder())

    for query in (
        "Führerschein Daniel",
        "Deutscher Führerschein Daniel Dennis Hanga",
        "fuhrerschein",
        "Fuehrerschein",
    ):
        for method in ("search", "fts_or_search"):
            if method == "search":
                hits = retr.search(TENANT, query, limit=20)
            else:
                hits = retr.fts_or_search(TENANT, [query], limit=20)
            doc_ids = [h.document_id for h in hits]
            assert LICENSE_DOC in doc_ids, (method, query, doc_ids)

    for query in ("Deutscher Führerschein Daniel Dennis Hanga", "Führerschein Daniel"):
        s_hits = retr.search(TENANT, query, limit=10)
        assert s_hits[0].document_id == LICENSE_DOC, (
            query,
            [(h.document_id, h.score) for h in s_hits],
        )
        f_hits = retr.fts_or_search(TENANT, [query], limit=10)
        assert f_hits[0].document_id == LICENSE_DOC, (
            query,
            [(h.document_id, h.score) for h in f_hits],
        )


def test_summary_only_term_and_unrelated_card_names_match(db: Database) -> None:
    _seed_corpus(db)
    # Term present ONLY in summary (neither title nor chunk body nor filename).
    summary_only = "Zentralabteilung"
    retr = HybridPostgresRetriever(db, _DeterministicEmbedder())
    s_hits = retr.search(TENANT, summary_only, limit=5)
    assert [h.document_id for h in s_hits][:1] == [LICENSE_DOC]
    f_hits = retr.fts_or_search(TENANT, [summary_only], limit=5)
    assert f_hits and f_hits[0].document_id == LICENSE_DOC

    # Generic unrelated ID card with different names and camelCase-glued OCR fields.
    _add_doc(
        db,
        "doc-1240-generic-id",
        "0007777.jpg",
        "Ausweisdokument Personalausweis",
        "Personalausweis für Mara Ileana Neagu, ausgestellt von der Stadt Cluj.",
        ["PERSONALAUSWEIS 1.Neagu 2.MaraIleana 3.12.09.90"],
        vec_index=0,
    )
    for method in ("search", "fts_or_search"):
        for q in ("Mara Ileana", "Neagu Personalausweis"):
            if method == "search":
                hits = retr.search(TENANT, q, limit=5)
            else:
                hits = retr.fts_or_search(TENANT, [q], limit=5)
            assert hits and hits[0].document_id == "doc-1240-generic-id", (method, q, hits)
