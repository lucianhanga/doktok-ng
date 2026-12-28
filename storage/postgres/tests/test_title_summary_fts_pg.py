"""Real Postgres tests for #1240 title/summary FTS WHERE, OCR token split, summary index."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import psycopg
from doktok_contracts.schemas import Document, DocumentChunk, DocumentStatus
from doktok_core.chat.query_expansion import build_fts_tsquery
from doktok_core.search_fold import fold_search_text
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
        # Both original contiguous/compound tokens AND split sub-tokens must be indexed.
        expected_all = {
            "1.hanga",
            "2.danieldennis",
            "daniel",
            "dennis",
            "danieldennis",
            "hanga",
            "fuhrerschein",
        }
        assert expected_all <= set(lexemes), (expected_all - set(lexemes), lexemes)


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


def test_index_has_contiguous_and_split_tokens_across_separators(db: Database) -> None:
    doc_id = "doc-1240-boundaries"
    body = (
        "2.DanielDennis 1.Hanga Halter/Name:Petra Führerschein-Nr.:B-204 Klasse:C1E "
        "Fahrgestell-Nr WBA12345"
    )
    _add_doc(db, doc_id, "boundaries.jpg", "Ausweis Halter", "Geburtsdatum:17.04.2008", [body])
    with db.connection() as conn:
        row = conn.execute(
            "SELECT tsvector_to_array(tsv) FROM document_chunks WHERE document_id = %s",
            (doc_id,),
        ).fetchone()
        assert row is not None
        lex = set(row[0])
    for original in ("2.danieldennis", "danieldennis", "1.hanga", "halter/name", "fuhrerschein-nr"):
        assert original in lex, (original, sorted(lex))
    for sub in (
        "daniel",
        "dennis",
        "hanga",
        "halter",
        "name",
        "petra",
        "fuhrerschein",
        "nr",
        "b",
        "204",
        "klasse",
        "c",
        "1",
        "wba",
        "12345",
    ):
        assert sub in lex, (sub, sorted(lex))


def test_python_query_sql_index_parity_on_tricky_strings(db: Database) -> None:
    tricky = [
        "2.DanielDennis",
        "1.Hanga",
        "Führerschein",
        "Fuhrerschein",
        "Halter/Name",
        "Führerschein-Nr.",
        "Geburtsdatum:17.04.2008",
        "Klasse/B-204",
    ]
    retr = HybridPostgresRetriever(db, _DeterministicEmbedder())
    with db.connection() as conn:
        for i, s in enumerate(tricky):
            # Python fold and SQL doktok_fold must agree on tricky strings.
            fold_row = conn.execute("SELECT doktok_fold(%s)", (s,)).fetchone()
            assert fold_row is not None
            assert fold_row[0] == fold_search_text(s)

            doc_id = f"doc-1240-parity-{i}"
            _add_doc(
                db,
                doc_id,
                f"parity-{i}.jpg",
                s,
                f"Nachweis für {s}",
                [f"OCR-Text {s} mit weiterem Inhalt"],
                vec_index=0,
            )
            tsq = build_fts_tsquery([s])
            assert tsq, s
            row = conn.execute(
                "SELECT (c.tsv @@ to_tsquery('simple', %s)) AS body_match, "
                "(d.title_tsv @@ to_tsquery('simple', %s)) AS title_match "
                "FROM document_chunks c JOIN documents d ON d.id = c.document_id "
                "WHERE c.document_id = %s",
                (tsq, tsq, doc_id),
            ).fetchone()
            assert row is not None and row[0] and row[1], (s, tsq, row)
            f_hits = retr.fts_or_search(TENANT, [s], limit=5)
            assert any(h.document_id == doc_id for h in f_hits), (s, f_hits)


def test_relaxed_fallback_recovers_from_mangled_query_token(db: Database) -> None:
    _seed_corpus(db)
    retr = HybridPostgresRetriever(db, _DeterministicEmbedder())
    # 'Zxqwmblorp' exists nowhere: the strict AND group matches 0 rows in body AND title.
    query = "Führerschein Hanga Zxqwmblorp"
    tsq = build_fts_tsquery([query])
    with db.connection() as conn:
        cnt_row = conn.execute(
            "SELECT count(*) FROM document_chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE c.tenant_id = %s AND (c.tsv @@ to_tsquery('simple', %s) "
            "OR d.title_tsv @@ to_tsquery('simple', %s))",
            (TENANT, tsq, tsq),
        ).fetchone()
        assert cnt_row is not None
        assert cnt_row[0] == 0, "precondition: strict AND query must yield zero candidates"

    for limit in (5, 20):
        f_hits = retr.fts_or_search(TENANT, [query], limit=limit)
        assert LICENSE_DOC in [h.document_id for h in f_hits][:5], f_hits
        s_hits = retr.search(TENANT, query, limit=limit)
        assert LICENSE_DOC in [h.document_id for h in s_hits][:5], s_hits


def test_invariant_title_summary_words_in_top5_multiple_generic_cards(db: Database) -> None:
    cards = [
        (
            "card-max",
            "Personalausweis von Max Mustermann",
            "Personalausweis für Max Mustermann, ausgestellt von der Stadt Köln.",
            "PERSONALAUSWEIS 3.MaxMustermann 1.Schmidt 2.Max 4a.12.01.24 N88214",
            ["Max Mustermann Personalausweis", "Mustermann Köln"],
        ),
        (
            "card-sabine",
            "Deutscher Führerschein von Sabine Bergmann",
            "Führerschein für Sabine Bergmann aus Hamburg, Klasse B.",
            "FUHRERSCHEIN 1.Bergmann 2.SabineKlara 4c.StadtHamburg X719-Q",
            ["Führerschein Sabine Bergmann", "Bergmann Hamburg"],
        ),
        (
            "card-elena",
            "Aufenthaltstitel von Elena Vasilescu",
            "Aufenthaltstitel für Elena Vasilescu, Nürnberg, unbefristet.",
            "AUFENTHALTSTITE 1.Vasilescu 2.ElenaMaria 3.14.02.85 AX99127",
            ["Aufenthaltstitel Elena Vasilescu", "Vasilescu Nürnberg"],
        ),
        (
            "card-lukas",
            "Reisepass von Lukas Steiner",
            "Reisepass der Bundesrepublik für Lukas Steiner aus Bremen.",
            "REISEPASS 1.Steiner 2.Lukas 3.08.11.79 P/994821",
            ["Reisepass Lukas Steiner", "Steiner Bremen"],
        ),
        (
            "card-aylin",
            "Einbürgerungsurkunde von Aylin Yilmaz",
            "Urkunde über die Einbürgerung von Aylin Yilmaz in Leipzig.",
            "URKUNDE 1.Yilmaz 2.Aylin 3.22.07.91 B:4412/DE",
            ["Einbürgerungsurkunde Aylin Yilmaz", "Yilmaz Leipzig"],
        ),
        (
            "card-torsten",
            "Fahrzeugbrief von Torsten Krause",
            "Zulassungsbescheinigung Teil II für Torsten Krause aus Bonn.",
            "ZULASSUNG 1.Krause 2.Torsten 4a.11.03.18 HU:90817",
            ["Fahrzeugbrief Torsten Krause", "Krause Bonn"],
        ),
    ]
    for i, (doc_id, title, summary, body, _queries) in enumerate(cards):
        _add_doc(db, doc_id, f"{doc_id}.jpg", title, summary, [body], vec_index=i)

    retr = HybridPostgresRetriever(db, _DeterministicEmbedder())
    with db.connection() as conn:
        for doc_id, title, _summary, _body, queries in cards:
            for q in [*queries, title]:
                # Antecedent: every non-stopword folded query word is in title+summary tsvector
                # (assert via strict AND tsquery on title_tsv in real PG).
                and_words = [
                    w
                    for w in fold_search_text(q).split()
                    if len(w) >= 3 and w not in ("von", "der")
                ]
                and_ts = " & ".join(f"'{w}':*" for w in and_words)
                t_row = conn.execute(
                    "SELECT title_tsv @@ to_tsquery('simple', %s) FROM documents WHERE id = %s",
                    (and_ts, doc_id),
                ).fetchone()
                assert t_row is not None and t_row[0], (doc_id, q, and_ts)

                f_hits = retr.fts_or_search(TENANT, [q], limit=5)
                f_ids = [h.document_id for h in f_hits]
                assert doc_id in f_ids[:5], (doc_id, q, "fts_or_search", f_ids)

                s_hits = retr.search(TENANT, q, limit=5)
                s_ids = [h.document_id for h in s_hits]
                assert doc_id in s_ids[:5], (doc_id, q, "search", s_ids)
