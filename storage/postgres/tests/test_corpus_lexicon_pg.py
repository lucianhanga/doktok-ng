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
            sha256=(doc_id + "a" * 64)[:64],
            original_filename=f"{doc_id}.pdf",
            title=doc_id,
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )


def _insert_entity_rows(
    db: Database,
    tenant_id: str,
    surface: str,
    normalized: str,
    doc_ids: list[str],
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


def test_corpus_lexicon_attestation_hanga_fix_and_tenant_isolation(db: Database) -> None:
    cotirlea_docs = [f"asr-a-cot-{i}" for i in range(12)]
    cotarlea_docs = [f"asr-a-cota-{i}" for i in range(6)]
    hanga_docs = [f"asr-a-h-{i}" for i in range(5)]
    all_docs = cotirlea_docs + cotarlea_docs + hanga_docs
    for did in all_docs:
        _doc(db, TENANT_A, did)

    _insert_entity_rows(db, TENANT_A, "Cotirlea", "Viviana Cotirlea", cotirlea_docs)
    _insert_entity_rows(db, TENANT_A, "Cotarlea", "Cotarlea", cotarlea_docs)
    _insert_entity_rows(db, TENANT_A, "Führerschein", "Führerschein", cotirlea_docs[:10])
    h_row_ids = _insert_entity_rows(db, TENANT_A, "Hanga", "Hanga", hanga_docs)

    # KG PERSON entity for Hanga with 5 mention docs.
    kg_id = uuid.uuid4().hex
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO kg_entities (id, tenant_id, entity_type, normalized_value, display_name) "
            "VALUES (%s, %s, %s, %s, %s)",
            (kg_id, TENANT_A, "PERSON", "hanga", "Hanga"),
        )
        for rid, did in zip(h_row_ids, hanga_docs, strict=True):
            conn.execute(
                "INSERT INTO kg_entity_mentions "
                "(mention_id, tenant_id, canonical_entity_id, document_id, "
                "entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (rid, TENANT_A, kg_id, did, "PERSON", "Hanga"),
            )

    # Tenant B decoy candidates that must never leak into tenant A.
    b_docs = [f"asr-b-{i}" for i in range(50)]
    for did in b_docs:
        _doc(db, TENANT_B, did)
    _insert_entity_rows(db, TENANT_B, "Banga", "Banga", b_docs)
    _insert_entity_rows(db, TENANT_B, "Cotirlea", "Banga Cotirlea", b_docs)

    t0 = time.monotonic()
    hints = lookup_corpus_hints_for_query(
        db, TENANT_A, "Wo ist mein hangar Führerschein von Cotarlea?"
    )
    elapsed = time.monotonic() - t0

    assert hints.top_suggestions.get("hangar") == "Hanga", hints.prompt_text
    assert hints.entity_fixes == {}
    assert "Hanga" in hints.prompt_text and "5" in hints.prompt_text
    # Cotarlea has 6 docs (>= min_docs=3) so never overwritten by 12-doc Cotirlea.
    assert "cotarlea" not in hints.top_suggestions
    assert "cotirlea" not in hints.prompt_text
    assert "cotarlea" in hints.prompt_text  # listed in attested words
    assert "Banga" not in hints.prompt_text
    assert "Banga" not in str(hints.top_suggestions.values())
    assert elapsed < 1.5

    # Querying Hanga itself: surname attested in 5 docs -> protected from any rewrite.
    h_hints = lookup_corpus_hints_for_query(db, TENANT_A, "Wann kommt Hanga?")
    assert "hanga" not in h_hints.top_suggestions


def test_corpus_lexicon_perf_3k_entities_and_alternatives(db: Database) -> None:
    docs = [f"asr-perf-{i}" for i in range(120)]
    for did in docs:
        _doc(db, TENANT_A, did)
    with db.connection() as conn, conn.transaction():
        rows = []
        for i in range(3000):
            did = docs[i % len(docs)]
            label = f"Kandidat{i % 150}Name"
            rows.append((uuid.uuid4().hex, TENANT_A, did, label, "CUSTOM_TOKEN", label.lower()))
        # psycopg executemany equivalent via cursor
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO document_entities "
                "(id, tenant_id, document_id, entity_text, entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                rows,
            )

    t0 = time.monotonic()
    hints = lookup_corpus_hints_for_query(
        db,
        TENANT_A,
        "Wann wurde Hanga eingebürgert?",
        asr_alternatives=["Viviana Hanga Einbürgerung", "Viviana Cotirlea"],
    )
    elapsed = time.monotonic() - t0
    assert isinstance(hints.prompt_text, str)
    assert elapsed < 1.5, f"lookup took {elapsed:.3f}s"


@pytest.mark.parametrize("q", ["", "der die das und für"])
def test_corpus_lexicon_empty_or_stopword_only(db: Database, q: str) -> None:
    hints = lookup_corpus_hints_for_query(db, TENANT_A, q)
    assert hints.prompt_text == ""
    assert hints.entity_fixes == {}


def test_corpus_lexicon_one_doc_ocr_noise_person_fixed_and_verb_not_fixed(db: Database) -> None:
    tenant = "test-asr-noise"
    noise_docs = [f"noise-luciano-{i}" for i in range(1)]
    main_docs = [f"noise-lucian-{i}" for i in range(40)]
    all_docs = noise_docs + main_docs
    for did in all_docs:
        _doc(db, tenant, did)
    noise_row_ids = _insert_entity_rows(db, tenant, "Luciano", "Luciano", noise_docs)
    _insert_entity_rows(db, tenant, "Luciano Cosmin", "Luciano Cosmin", noise_docs)
    main_row_ids = _insert_entity_rows(db, tenant, "Lucian", "Lucian", main_docs)
    _insert_entity_rows(db, tenant, "Pavel", "Pavel", main_docs[:20])

    lucian_kg = uuid.uuid4().hex
    luciano_kg = uuid.uuid4().hex
    with db.connection() as conn:
        for kg_id, etype, norm, disp in [
            (lucian_kg, "PERSON", "lucian", "Lucian Hanga"),
            (luciano_kg, "PERSON", "lucianocosmin", "Luciano Cosmin"),
        ]:
            conn.execute(
                "INSERT INTO kg_entities "
                "(id, tenant_id, entity_type, normalized_value, display_name) "
                "VALUES (%s, %s, %s, %s, %s)",
                (kg_id, tenant, etype, norm, disp),
            )
        for rid, did in zip(main_row_ids, main_docs, strict=True):
            conn.execute(
                "INSERT INTO kg_entity_mentions "
                "(mention_id, tenant_id, canonical_entity_id, document_id, "
                "entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (rid, tenant, lucian_kg, did, "PERSON", "Lucian"),
            )
        conn.execute(
            "INSERT INTO kg_entity_mentions "
            "(mention_id, tenant_id, canonical_entity_id, document_id, "
            "entity_type, normalized_value) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (noise_row_ids[0], tenant, luciano_kg, noise_docs[0], "PERSON", "Luciano"),
        )

    t0 = time.monotonic()
    hints = lookup_corpus_hints_for_query(
        db, tenant, "how much does Luciano pave for the medical insurance"
    )
    elapsed = time.monotonic() - t0

    assert hints.top_suggestions.get("luciano") == "Lucian", hints.prompt_text
    assert hints.entity_fixes == {}
    assert "pave" not in hints.top_suggestions
    assert elapsed < 1.5, f"lookup took {elapsed:.3f}s"
