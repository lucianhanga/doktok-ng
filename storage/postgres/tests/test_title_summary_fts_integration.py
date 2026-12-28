"""A1 + A2 (#1240): title+summary in FTS WHERE, summary indexing, OCR token split, per-doc cap,
and bounded anchor-OR fallback against real Postgres."""

from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import Document, DocumentChunk, DocumentStatus
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import Database, PostgresChunkRepository, PostgresDocumentRepository

TENANT = "test-a1a2-fts"


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 1024 for _ in texts]


def _add_doc(
    db: Database,
    doc_id: str,
    filename: str,
    title: str,
    summary: str,
    texts: list[str],
) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "a" * 64)[:64],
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
                id=f"{doc_id}-c{i}",
                tenant_id=TENANT,
                document_id=doc_id,
                version_id="",
                page_start=i + 1,
                page_end=i + 1,
                heading_path=[],
                text=t,
                token_count=20,
            )
            for i, t in enumerate(texts)
        ],
        [[0.0] * 1024 for _ in texts],
    )


def test_chunk_tsv_splits_field_numbers_and_camelcase(db: Database) -> None:
    _add_doc(
        db,
        "test-a1a2-tsv",
        "tsv.pdf",
        "Karte",
        "",
        ["1.Hanga 2.DanielDennis 4c.Landeshauptstadt"],
    )
    with db.connection() as conn:
        row = conn.execute(
            "SELECT tsvector_to_array(tsv) FROM document_chunks WHERE id = %s",
            ("test-a1a2-tsv-c0",),
        ).fetchone()
    assert row is not None
    lexemes = set(row[0])
    assert {"hanga", "daniel", "dennis"} <= lexemes
    assert "landeshauptstadt" in lexemes
    # Original compact tokens are still indexed too (no recall regression).
    assert "1.hanga" in lexemes and "2.danieldennis" in lexemes


def test_fts_where_matches_title_and_ocr_glued_names(db: Database) -> None:
    target = "test-a1a2-stefan"
    _add_doc(
        db,
        target,
        "0007001.jpg",
        "Deutscher Führerschein von Stefan Mihai Ionescu",
        "Deutscher Führerschein für Stefan Mihai Ionescu, ausgestellt in Cluj.",
        [
            "FUHRERSCHEIN BUNDESREPUBLIK DEUTSCHLAND D 1.Ionescu 2.StefanMihai "
            "3.12.05.10 Cluj 4c.Municipiul Cluj-Napoca"
        ],
    )
    for i in range(8):
        _add_doc(
            db,
            f"test-a1a2-fuhr-{i}",
            f"fuhr-{i}.pdf",
            "Schreiben an Versicherung",
            "Allgemeiner Briefwechsel.",
            ["Schreiben zum Thema Führerschein und Fahrerlaubnis Klasse B. " * 3],
        )
    retr = HybridPostgresRetriever(db, _Emb())

    # Body chunk has neither 'stefan' clean nor 'ionescu' separate from '1.ionescu' file token
    # before 0074; strict OR-of-AND groups fail in body for full name + title words.
    hits = retr.fts_or_search(TENANT, ["Stefan Mihai Ionescu Führerschein"], limit=5)
    assert hits and hits[0].document_id == target

    # Title-only strict AND query: 'mihai' and 'ionescu' together exist in title_tsv.
    hits_title = retr.fts_or_search(TENANT, ["Mihai Ionescu"], limit=5)
    assert hits_title and any(h.document_id == target for h in hits_title)
    assert hits_title[0].document_id == target

    # Hybrid search path also includes title_tsv in its text WHERE.
    hyb = retr.search(TENANT, "Stefan Mihai Ionescu Führerschein", limit=5)
    assert any(h.document_id == target for h in hyb)


def test_summary_words_match_in_where_for_both_search_paths(db: Database) -> None:
    target = "test-a1a2-sumonly"
    _add_doc(
        db,
        target,
        "notiz-2026.pdf",
        "Bescheinigung",
        "Bestätigt die Mitgliedschaft von Katrin Zumbusch im Verein Lindau Süd.",
        ["Bescheinigung Nr. 449. Hier steht nur allgemeiner Verwaltungstext ohne Namen."],
    )
    retr = HybridPostgresRetriever(db, _Emb())

    hits = retr.fts_or_search(TENANT, ["Katrin Zumbusch"], limit=5)
    assert hits and hits[0].document_id == target

    hyb = retr.search(TENANT, "Zumbusch Lindau", limit=5)
    assert any(h.document_id == target for h in hyb)


def test_fts_per_doc_cap_limits_chunks_from_one_document(db: Database) -> None:
    _add_doc(
        db,
        "test-a1a2-many",
        "many.pdf",
        "Quaderbericht",
        "",
        [f"Quaternion Abschnitt {i} mit Fachwort Polyeder" for i in range(8)],
    )
    for j in range(4):
        _add_doc(
            db,
            f"test-a1a2-other-{j}",
            f"other-{j}.pdf",
            "Kurznotiz",
            "",
            ["Quaternion und Kugelgeometrie"],
        )
    retr = HybridPostgresRetriever(db, _Emb())
    hits = retr.fts_or_search(TENANT, ["Quaternion"], limit=10)
    from_many = [h for h in hits if h.document_id == "test-a1a2-many"]
    assert 1 <= len(from_many) <= 2
    assert len({h.document_id for h in hits}) >= 3


def test_relaxed_anchor_fallback_recovers_sparse_strict_results(db: Database) -> None:
    target = "test-a1a2-relax"
    _add_doc(
        db,
        target,
        "police-77.pdf",
        "Versicherungspolice Zumbusch",
        "",
        ["Hausratversicherung Police Zumbusch Beitrag jährlich"],
    )
    retr = HybridPostgresRetriever(db, _Emb())
    # Strict group ANDs 'zumbusch' with a token absent from the corpus -> 0 strict hits; anchor OR
    # still matches 'zumbusch' on the relaxed pass.
    hits = retr.fts_or_search(TENANT, ["Zumbusch Nonexistenttermxyzqw"], limit=5)
    assert any(h.document_id == target for h in hits)


def test_search_hits_carry_summary_for_reranking(db: Database) -> None:
    _add_doc(
        db,
        "test-a1a2-sretr",
        "sretr.pdf",
        "Führerschein Testtitel",
        "Sauberer Zusammenfassungstext mit Namen Aurelia Bendele.",
        ["FUHRERSCHEIN 1.Bendele 2.Aurelia Testtext"],
    )
    retr = HybridPostgresRetriever(db, _Emb())
    hits = retr.fts_or_search(TENANT, ["Aurelia Bendele"], limit=5)
    target = next(h for h in hits if h.document_id == "test-a1a2-sretr")
    assert target.summary == "Sauberer Zusammenfassungstext mit Namen Aurelia Bendele."
    hyb = retr.search(TENANT, "Aurelia Bendele", limit=5)
    target_h = next(h for h in hyb if h.document_id == "test-a1a2-sretr")
    assert target_h.summary == "Sauberer Zusammenfassungstext mit Namen Aurelia Bendele."
