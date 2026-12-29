from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime

from doktok_contracts.schemas import (
    Document,
    DocumentChunk,
    DocumentEntity,
    DocumentStatus,
    EntityType,
    KgEntity,
)
from doktok_core.chat.pipeline_common import format_context
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresKnowledgeGraphRepository,
)

TENANT = "test-ret1303"
E_NEW_ID = "kg-ret1303-lucian"


def _vec(index: int) -> list[float]:
    v = [0.0] * 1024
    v[index] = 1.0
    return v


class _Emb:
    def __init__(self, vec: list[float] | None = None) -> None:
        self._vec = vec or _vec(0)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec for _ in texts]


def _add_doc(
    db: Database,
    doc_id: str,
    filename: str,
    title: str,
    texts: list[str],
    doc_date: date,
    vec_index: int,
) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=hashlib.sha256(doc_id.encode()).hexdigest(),
            original_filename=filename,
            title=title,
            summary=f"{title} Bericht",
            status=DocumentStatus.ACTIVE,
            document_date=doc_date,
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
                page_start=1,
                page_end=1,
                heading_path=[],
                text=t,
                token_count=20,
            )
            for i, t in enumerate(texts)
        ],
        [_vec(vec_index) for _ in texts],
    )


def test_compound_lane_matches_skelettmuskelmasse_with_doc_level_name(db: Database) -> None:
    target = "r1303-target"
    _add_doc(
        db,
        target,
        "target.pdf",
        "Körperzusammensetzung",
        [
            "seca mBCA Name:Hanga,Lucian Datum derMessung:23.Nov.2026 Geschlecht Male",
            "Hinweise zum Befund Skelettmuskelmasse: 29.47kg Wassergehalt normal",
        ],
        date(2026, 11, 23),
        vec_index=3,
    )
    # Name-only ticket: has person name on a chunk but NO muscle term anywhere.
    _add_doc(
        db,
        "r1303-ticket",
        "ticket.jpg",
        "Val Gardena Mobilcard",
        ["MANGA LUCIAN HANGA VIVIANA Ticket Nome 10-1/02/29"],
        date(2020, 1, 1),
        vec_index=0,
    )
    # Muscle-only doc for a different person (no Lucian/Hanga in any chunk or title).
    _add_doc(
        db,
        "r1303-other-person",
        "studie.pdf",
        "Muskelmasse Studie",
        ["Muskelmasse Steigerung bei Max Mustermann im Versuch"],
        date(2024, 1, 1),
        vec_index=0,
    )

    retr = HybridPostgresRetriever(db, _Emb(_vec(0)))
    compound_rows = retr._compound_text_rows(
        TENANT, ["muskelmasse"], "'lucian' & 'hanga'", "", (), 20
    )
    assert {r["document_id"] for r in compound_rows} == {target}
    assert any("29.47kg" in r["text"] for r in compound_rows)

    # Full hybrid search surfaces the cross-chunk measurement body despite weak vector rank.
    hits = retr.search(TENANT, "Lucian Hanga Muskelmasse", limit=10)
    ids = [h.chunk_id for h in hits]
    assert f"{target}-c1" in ids
    assert len(ids) == len(set(ids))
    assert sum(1 for h in hits if h.document_id == target) <= 2


def test_mention_chunk_rows_require_tsq_match_and_pick_matching_chunk_not_page1(
    db: Database,
) -> None:
    kg = PostgresKnowledgeGraphRepository(db)
    kg.upsert_entities(
        [
            KgEntity(
                id=E_NEW_ID,
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="lucian hanga",
                display_name="Lucian Hanga",
            )
        ]
    )
    mention_doc = "r1303-mentioned"
    _add_doc(
        db,
        mention_doc,
        "mentioned.pdf",
        "Aktennotiz",
        [
            "Allgemeiner Kopfzeilentext ohne Kennzahl",
            "Zumbuschbericht Messwert 42 mit Analyse",
        ],
        date(2025, 5, 1),
        vec_index=1,
    )
    PostgresEntityRepository(db).add_entities(
        [
            DocumentEntity(
                id="r1303-me",
                tenant_id=TENANT,
                document_id=mention_doc,
                version_id="",
                entity_text="Lucian Hanga",
                entity_type=EntityType.PERSON,
                normalized_value="lucian hanga",
                frequency=1,
            )
        ]
    )
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO kg_entity_mentions "
            "(mention_id, tenant_id, canonical_entity_id, document_id, entity_type, "
            "normalized_value) VALUES (%s, %s, %s, %s, %s, %s)",
            ("r1303-me", TENANT, E_NEW_ID, mention_doc, "PERSON", "lucian hanga"),
        )

    retr = HybridPostgresRetriever(db, _Emb(_vec(0)))
    rows = retr._mention_chunk_rows(TENANT, {E_NEW_ID: 1.0}, "'zumbuschbericht'", None)
    assert len(rows) == 1
    assert rows[0]["document_id"] == mention_doc
    assert rows[0]["chunk_id"] == f"{mention_doc}-c1"  # matching chunk, NOT page-1 chunk

    # Zero lexical match -> mention doc contributes no row at all.
    assert retr._mention_chunk_rows(TENANT, {E_NEW_ID: 1.0}, "'nichtvorhandenxyz'", None) == []


def test_recency_search_places_newest_relevant_doc_above_older_values(db: Database) -> None:
    _add_doc(
        db,
        "r1303-old",
        "old.pdf",
        "Körperzusammensetzung",
        [
            "seca mBCA Name:Hanga,Lucian Datum derMessung:25.Aug.2025",
            "Messwert Skelettmuskelmasse: 27.91kg im Referenzbereich",
        ],
        date(2025, 8, 25),
        vec_index=2,
    )
    _add_doc(
        db,
        "r1303-new",
        "new.pdf",
        "Körperzusammensetzung",
        [
            "seca mBCA Name:Hanga,Lucian Datum derMessung:23.Nov.2026",
            "Messwert Skelettmuskelmasse: 29.47kg im Referenzbereich",
        ],
        date(2026, 11, 23),
        vec_index=3,
    )
    _add_doc(
        db,
        "r1303-unrel-newer",
        "invoice.pdf",
        "Rechnung",
        ["Stromrechnung Abschlag November Betrag 50 EUR"],
        date(2027, 2, 1),
        vec_index=0,
    )

    retr = HybridPostgresRetriever(db, _Emb(_vec(0)))
    hits = retr.search(TENANT, "Lucian Hanga letzte Muskelmasse", limit=10)
    new_positions = [i for i, h in enumerate(hits) if h.document_id == "r1303-new"]
    old_positions = [i for i, h in enumerate(hits) if h.document_id == "r1303-old"]
    assert new_positions, f"new measurement doc missing: {[h.document_id for h in hits]}"
    assert new_positions[0] == 0
    assert not old_positions or new_positions[0] < old_positions[0]
    top_new = hits[new_positions[0]]
    assert top_new.document_date == "2026-11-23"
    assert "document date 2026-11-23" in format_context(hits[:2])
    # Newest irrelevant invoice was not promoted ahead of the newest relevant measurement.
    assert hits[0].document_id != "r1303-unrel-newer"
