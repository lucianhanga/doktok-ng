from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

import pytest
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_storage_postgres import Database, PostgresDocumentRepository
from doktok_storage_postgres.corpus_lexicon import lookup_corpus_hints_for_query

TENANT_A = "test-asr-a"
TENANT_B = "test-asr-b"


def _doc(db: Database, tenant_id: str, doc_id: str) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=tenant_id,
            sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
            original_filename=f"{doc_id}.pdf",
            title=doc_id,
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )


def _insert_entity_rows(
    db: Database, tenant_id: str, surface: str, normalized: str, doc_ids: list[str]
) -> list[str]:
    row_ids: list[str] = []
    with db.connection() as conn:
        for did in doc_ids:
            rid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO document_entities "
                "(id, tenant_id, document_id, entity_text, entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (rid, tenant_id, did, surface, "PERSON", normalized),
            )
            row_ids.append(rid)
    return row_ids


def _kg_person_with_mentions(
    db: Database,
    tenant_id: str,
    display_name: str,
    normalized: str,
    mention_doc_ids: list[str],
) -> str:
    kg_id = uuid.uuid4().hex
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO kg_entities (id, tenant_id, entity_type, normalized_value, display_name) "
            "VALUES (%s, %s, 'PERSON', %s, %s)",
            (kg_id, tenant_id, normalized, display_name),
        )
        for did in mention_doc_ids:
            rid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO document_entities "
                "(id, tenant_id, document_id, entity_text, entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, 'PERSON', %s)",
                (rid, tenant_id, did, display_name, display_name),
            )
            conn.execute(
                "INSERT INTO kg_entity_mentions "
                "(mention_id, tenant_id, canonical_entity_id, document_id, "
                "entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, 'PERSON', %s)",
                (rid, tenant_id, kg_id, did, display_name),
            )
    return kg_id


def test_hunger_context_candidate_and_canonical_exact_protection(db: Database) -> None:
    docs_h = [f"doc-hanga-{i}" for i in range(40)]
    for d in docs_h:
        _doc(db, TENANT_A, d)
    _kg_person_with_mentions(db, TENANT_A, "Lucian Hanga", "lician hanga", docs_h)
    # Cotarlea Ioan canonical entity with 12 mentions
    cota_docs = [f"doc-cotarlea-{i}" for i in range(12)]
    for d in cota_docs:
        _doc(db, TENANT_A, d)
    _kg_person_with_mentions(db, TENANT_A, "Cotarlea Ioan", "cotarlea ioan", cota_docs)

    t0 = time.monotonic()
    h = lookup_corpus_hints_for_query(db, TENANT_A, "show me the last blood work of Lucian hunger")
    elapsed = time.monotonic() - t0
    assert h.top_suggestions.get("hunger") == "Hanga", h.prompt_text
    assert "Lucian Hanga" in h.prompt_text
    assert h.entity_fixes == {}

    hc = lookup_corpus_hints_for_query(db, TENANT_A, "Wann wurde Cotarlea geboren?")
    assert "cotarlea" not in hc.top_suggestions
    assert "Cotarlea Ioan" in hc.prompt_text  # listed as confirmed exact keep spelling
    assert elapsed < 1.5


@pytest.mark.parametrize("q", ["", "der die das und für"])
def test_empty_or_stopword_query(db: Database, q: str) -> None:
    h = lookup_corpus_hints_for_query(db, TENANT_A, q)
    assert h.prompt_text == "" and h.entity_fixes == {}
