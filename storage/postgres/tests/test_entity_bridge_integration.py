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
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresKnowledgeGraphRepository,
)

TENANT = "test-entity-bridge"
LUC_ID = "kg-eb-lucian"
CHILD_ID = "kg-eb-lucian-child"


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 1024 for _ in texts]


def _add_doc(db: Database, doc_id: str, filename: str, title: str, text: str) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "a" * 64)[:64],
            original_filename=filename,
            title=title,
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    PostgresChunkRepository(db).add_chunks(
        [
            DocumentChunk(
                id=f"{doc_id}-c0",
                tenant_id=TENANT,
                document_id=doc_id,
                version_id="",
                page_start=1,
                page_end=1,
                heading_path=[],
                text=text,
                token_count=20,
            )
        ],
        [[0.0] * 1024],
    )


def _add_mention(db: Database, mid: str, entity_id: str, doc_id: str, norm: str) -> None:
    PostgresEntityRepository(db).add_entities(
        [
            DocumentEntity(
                id=mid,
                tenant_id=TENANT,
                document_id=doc_id,
                version_id="",
                entity_text=norm,
                entity_type=EntityType.PERSON,
                normalized_value=norm,
                frequency=1,
            )
        ]
    )
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO kg_entity_mentions "
            "(mention_id, tenant_id, canonical_entity_id, document_id, entity_type, "
            "normalized_value) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (mention_id) DO NOTHING",
            (mid, TENANT, entity_id, doc_id, "PERSON", norm),
        )


def test_entity_bridge_mention_boost_alias_feedback_and_soft_filter(db: Database) -> None:
    kg = PostgresKnowledgeGraphRepository(db)
    kg.upsert_entities(
        [
            KgEntity(
                id=LUC_ID,
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="lucian cosmin hanga",
                display_name="Lucian Cosmin Hanga",
            ),
            KgEntity(
                id=CHILD_ID,
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="hanja lucian",
                display_name="hanja lucian",
                canonical_id=LUC_ID,
            ),
        ]
    )
    with db.connection() as conn:
        conn.execute("UPDATE kg_entities SET canonical_id = %s WHERE id = %s", (LUC_ID, CHILD_ID))
        conn.execute(
            "INSERT INTO kg_entity_aliases "
            "(tenant_id, entity_type, alias_normalized, canonical_entity_id, surface_form, source) "
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, entity_type, alias_normalized) DO NOTHING",
            (TENANT, "PERSON", "hanja lucian", LUC_ID, "hanja lucian", "test"),
        )

    # Target doc: OCR text with folded name spellings, linked via mention.
    _add_doc(
        db,
        "eb-lic",
        "lic.pdf",
        "Deutscher Fuehrerschein",
        "FUHRERSCHEIN D Hanga Lucian Cosmin Klasse B Dokument",
    )
    # Mention-only doc: shares NO query word, reachable only via kg_entity_mentions bridge.
    _add_doc(
        db, "eb-mentioned", "brief.pdf", "Behoerdenschreiben", "Aktenzeichen 9928 ohne Trefferwort"
    )
    # Mention points to child KG node (canonical_id = LUC_ID) to verify child resolution.
    _add_doc(
        db, "eb-child-mentioned", "antrag.pdf", "Antrag", "Formularfeld ohne gemeinsame Woerter"
    )
    # Non-mentioned doc containing query words: proves bridge is a soft boost, never a filter.
    _add_doc(
        db,
        "eb-unlinked",
        "unlinked.pdf",
        "Bescheid",
        "Behoerdenschreiben Bescheid fuer Antragsteller ohne Verknuepfung",
    )
    # Alias-only doc: matches feedback phrase "hanja lucian" but not full canonical name.
    _add_doc(db, "eb-alias-doc", "ocr.pdf", "Notiz", "Vermerk hanja lucian auf Rand notiert")

    _add_mention(db, "eb-m1", LUC_ID, "eb-lic", "hanga lucian")
    _add_mention(db, "eb-m2", LUC_ID, "eb-mentioned", "lucian hanga")
    _add_mention(db, "eb-m3", CHILD_ID, "eb-child-mentioned", "hanja lucian")

    retr = HybridPostgresRetriever(db, _Emb())

    # Bridge seed & alias feedback unit-level check on real SQL.
    alias_phrases, seed_weights = retr._bridge_context(TENANT, "Lucian Cosmin Hanga")
    assert LUC_ID in seed_weights
    assert any("hanja" in p.lower() for p in alias_phrases)

    # Mention bridge only lifts docs that lexically match tsq (body or title_tsv); a doc with
    # zero lexical match must never be injected via mention-only boost.
    hits = retr.fts_or_search(TENANT, ["Lucian", "Behoerdenschreiben"], limit=10)
    found = {h.document_id for h in hits}
    assert "eb-mentioned" in found  # title matches Behoerdenschreiben AND is mention-linked
    assert "eb-child-mentioned" not in found  # zero lexical match in body/title -> no injection
    assert "eb-unlinked" in found  # soft boost: unlinked matching doc still returned

    # Pure name query: eb-mentioned/child have no lexical name match anywhere, only mentions.
    name_only = retr.fts_or_search(TENANT, ["Lucian"], limit=10)
    name_found = {h.document_id for h in name_only}
    assert "eb-lic" in name_found
    assert "eb-mentioned" not in name_found
    assert "eb-child-mentioned" not in name_found

    # Hybrid search keeps the mention-linked lexical hit (vector lane itself is independent).
    hyb = retr.search(TENANT, "Lucian", limit=10)
    assert "eb-lic" in {h.document_id for h in hyb}

    # Alias feedback phrase reaches documents matching the alias surface ("hanja lucian").
    alias_hits = retr.fts_or_search(TENANT, ["hanja lucian"], limit=5)
    assert "eb-alias-doc" in {h.document_id for h in alias_hits}
