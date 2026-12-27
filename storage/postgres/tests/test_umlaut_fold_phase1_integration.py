from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import (
    Document,
    DocumentChunk,
    DocumentEntity,
    DocumentStatus,
    EntityType,
    KgEntity,
)
from doktok_core.search_fold import fold_search_text
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresKnowledgeGraphRepository,
)

TENANT = "test-umlaut-p1"
LUCIAN_LICENSE_ID = "test-lucian-lic"


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 1024 for _ in texts]


def _add_doc(db: Database, doc_id: str, filename: str, title: str, texts: list[str]) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "b" * 64)[:64],
            original_filename=filename,
            title=title,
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
                token_count=40,
            )
            for i, t in enumerate(texts)
        ],
        [[0.0] * 1024 for _ in texts],
    )


def test_umlaut_phase1_end_to_end(db: Database) -> None:
    # 1) SQL doktok_fold matches Python fold_search_text on tricky characters.
    samples = [
        "Grüßen",
        "Fuehrerschein",
        "Führerschein",
        "Șofer Țară ă",
        "Émile Straße",
        "Müller Übung",
    ]
    with db.connection() as conn:
        for s in samples:
            row = conn.execute("SELECT doktok_fold(%s)", (s,)).fetchone()
            assert row is not None
            got = row[0]
            assert got == fold_search_text(s), (s, got, fold_search_text(s))

    # 2) Lucian's real OCR text on prod + distractor docs.
    _add_doc(
        db,
        LUCIAN_LICENSE_ID,
        "0000339.pdf",
        "Deutscher Führerschein",
        [
            "FUHRERSCHEIN BUNDESREPUBLIK DEUTSCHLAND D Hanga CEUHRERSCHEI 2. Lucian.Cosmin "
            "3. 05.08.75 Timisoara 4a.27.02.02 4c.Landeshauptstadt Munchen GEADONAS 4b B0207693951",
            "10. 12. 11 A1 14. Ausstellungsdatum Geburtsdatum Erteilungsdatum Fahrerlaubnisklasse",
        ],
    )
    for i in range(10):
        _add_doc(
            db,
            f"test-distractor-{i}",
            f"distract-{i}.pdf",
            "Kfz-Versicherung und Mietwagen",
            [
                "Versicherungsschutz fuer Fahrzeughalter. Fuehrerschein oder Führerschein Nummer "
                "und Fahrerlaubnis wichtig fuer Vertrag. Lucian genannt. "
                "Wiederholung Führerschein und Fahrer im langen Text."
            ],
        )

    retr = HybridPostgresRetriever(db, _Emb())

    # Cross-lingual German terms come from LLM search-plan phrases (#1087), not static groups.
    hits_de = retr.fts_or_search(
        TENANT, ["driver license", "Führerschein", "Fuehrerschein"], limit=5
    )
    assert hits_de, "expected fts_or_search hits with German terms"
    assert hits_de[0].document_id == LUCIAN_LICENSE_ID

    # Fuehrerschein (ue form) and Führerschein both find FUHRERSCHEIN body/title.
    for q in ("Fuehrerschein", "Führerschein"):
        hits = retr.fts_or_search(TENANT, [q], limit=5)
        assert any(h.document_id == LUCIAN_LICENSE_ID for h in hits), (
            q,
            [h.original_filename for h in hits],
        )

    # Combined name + doc type co-occurrence ranks target #1 above single-term repeats.
    hits_both = retr.fts_or_search(TENANT, ["Lucian Führerschein", "Fuehrerschein"], limit=5)
    assert hits_both[0].document_id == LUCIAN_LICENSE_ID
    assert hits_both[0].text_score is not None and hits_both[0].text_score > 0

    # Hybrid search with uniform embeddings still surfaces target via boosted FTS rows.
    hyb = retr.search(TENANT, "Führerschein", limit=8)
    assert any(h.document_id == LUCIAN_LICENSE_ID for h in hyb)

    # 3) Indexed tokens (document_entities) + KG entity search fuzzy/diacritic-insensitive.
    ent_repo = PostgresEntityRepository(db)
    ent_repo.add_entities(
        [
            DocumentEntity(
                id="te-fuhr",
                tenant_id=TENANT,
                document_id=LUCIAN_LICENSE_ID,
                version_id="",
                entity_text="FUHRERSCHEIN",
                entity_type=EntityType.CUSTOM_TOKEN,
                normalized_value="fuhrerschein",
                frequency=1,
            )
        ]
    )
    assert "fuhrerschein" in [s.value for s in ent_repo.suggest_tokens(TENANT, "Führerschein")]
    assert "fuhrerschein" in [s.value for s in ent_repo.suggest_tokens(TENANT, "driver license")]
    assert "fuhrerschein" in [s.value for s in ent_repo.suggest_tokens(TENANT, "fuhreschein")]
    docs_found = ent_repo.documents_for_tokens(TENANT, ["FÜHRERSCHEIN"])
    assert {d.id for d in docs_found} == {LUCIAN_LICENSE_ID}

    kg = PostgresKnowledgeGraphRepository(db)
    kg.upsert_entities(
        [
            KgEntity(
                id="test-kg-fuhr",
                tenant_id=TENANT,
                entity_type=EntityType.ORG,
                normalized_value="fuhrerschein",
                display_name="Fuehrerschein Begriff",
            )
        ]
    )
    assert len(kg.list_entities_page(TENANT, query="Führerschein")) >= 1
    assert any(e.id == "test-kg-fuhr" for e in kg.list_entities_page(TENANT, query="fuhreschein"))
