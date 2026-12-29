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
            "INSERT INTO kg_entities "
            "(id, tenant_id, entity_type, normalized_value, display_name) "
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
    assert isinstance(h.entity_fixes, dict)

    hc = lookup_corpus_hints_for_query(db, TENANT_A, "Wann wurde Cotarlea geboren?")
    assert "cotarlea" not in hc.top_suggestions
    assert "Cotarlea Ioan" in hc.prompt_text  # listed as confirmed exact keep spelling
    assert elapsed < 1.5


@pytest.mark.parametrize("q", ["", "der die das und für"])
def test_empty_or_stopword_query(db: Database, q: str) -> None:
    h = lookup_corpus_hints_for_query(db, TENANT_A, q)
    assert h.prompt_text == "" and h.entity_fixes == {} and h.phrase_fixes == {}


def test_luchean_hunger_joint_phrase_clean_display_and_orgs_noise(db: Database) -> None:
    from doktok_core.chat.corpus_asr import apply_deterministic_plan_fixes

    docs_h = [f"doc-joint-{i}" for i in range(50)]
    for d in docs_h:
        _doc(db, TENANT_A, d)
    # Clean display_name is "Lucian Hanga" while normalized_value has OCR typo "lician hanga"
    # (matches production row shape).
    _kg_person_with_mentions(db, TENANT_A, "Lucian Hanga", "lician hanga", docs_h)
    # Decoy noisy ORG labels with low mention counts that match 4-char trigrams / prefix
    with db.connection() as conn:
        for i in range(8):
            oid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO kg_entities "
                "(id, tenant_id, entity_type, normalized_value, display_name) "
                "VALUES (%s, %s, 'ORG', %s, %s)",
                (oid, TENANT_A, "fluchtlinge bundesamt", "Flüchtlinge Bundesamt"),
            )
            did = f"doc-org-{i}"
            _doc(db, TENANT_A, did)
            rid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO document_entities "
                "(id, tenant_id, document_id, entity_text, entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, 'ORG', %s)",
                (rid, TENANT_A, did, "Flüchtlinge Bundesamt", "fluchtlinge"),
            )
            conn.execute(
                "INSERT INTO kg_entity_mentions "
                "(mention_id, tenant_id, canonical_entity_id, document_id, "
                "entity_type, normalized_value) VALUES (%s, %s, %s, %s, 'ORG', %s)",
                (rid, TENANT_A, oid, did, "fluchtlinge"),
            )

    h = lookup_corpus_hints_for_query(
        db, TENANT_A, "how much muscle mass and fat has luchean hunger"
    )
    assert "much" not in h.top_suggestions and "muscle" not in h.top_suggestions
    assert h.top_suggestions.get("hunger") == "Hanga", h.prompt_text
    assert h.phrase_fixes.get("luchean hunger") == "Lucian Hanga", (h.phrase_fixes, h.prompt_text)

    s, _ph, _q, ent, applied = apply_deterministic_plan_fixes(
        "How much muscle mass and fat does Luchean Hunger have?",
        ["Luchean Hunger"],
        ["Luchean Hunger"],
        ["Luchean Hunger"],
        h,
    )
    assert s == "How much muscle mass and fat does Lucian Hanga have?"
    assert ent[0] == "Lucian Hanga"
    assert applied.get("luchean hunger") == "Lucian Hanga"


def test_verb_next_to_protected_name_does_not_get_surname(db: Database) -> None:
    docs = [f"doc-vb-{i}" for i in range(40)]
    for d in docs:
        _doc(db, TENANT_A, d)
    _kg_person_with_mentions(db, TENANT_A, "Lucian Hanga", "lucian hanga", docs)
    h = lookup_corpus_hints_for_query(db, TENANT_A, "finde lucian hanger letzte muskelmasse")
    assert "finde" not in h.top_suggestions
    assert h.top_suggestions.get("hanger") == "Hanga"
    assert "finde" not in h.entity_fixes


def _kg_person_with_custom_mentions(
    db: Database,
    tenant_id: str,
    entity_type: str,
    display_name: str,
    normalized: str,
    mention_text: str,
    mention_doc_ids: list[str],
) -> str:
    kg_id = uuid.uuid4().hex
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO kg_entities (id, tenant_id, entity_type, normalized_value, display_name) "
            "VALUES (%s, %s, %s, %s, %s)",
            (kg_id, tenant_id, entity_type, normalized, display_name),
        )
        for did in mention_doc_ids:
            rid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO document_entities "
                "(id, tenant_id, document_id, entity_text, entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (rid, tenant_id, did, mention_text, entity_type, mention_text),
            )
            conn.execute(
                "INSERT INTO kg_entity_mentions "
                "(mention_id, tenant_id, canonical_entity_id, document_id, "
                "entity_type, normalized_value) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (rid, tenant_id, kg_id, did, entity_type, mention_text),
            )
    return kg_id


def test_dominant_mention_spelling_overrides_typo_display_name_and_links_entities(
    db: Database,
) -> None:
    from doktok_core.chat.corpus_asr import apply_post_llm_entity_fixes
    from doktok_storage_postgres.corpus_lexicon import lookup_entity_link_fixes

    docs = [f"doc-dom-{i}" for i in range(40)]
    for d in docs:
        _doc(db, TENANT_A, d)
    # display_name carries typo 'Cortirlea' but dominant mention text is 'viviana cotirlea'
    _kg_person_with_custom_mentions(
        db, TENANT_A, "PERSON", "Viviana Cortirlea", "viviana cotirlea", "Viviana Cotirlea", docs
    )
    h = lookup_corpus_hints_for_query(db, TENANT_A, "Wann ist Viviana Cotirlea geboren?")
    assert h.protected_exact.get("cotirlea") == "Cotirlea"
    assert "cortirlea" not in h.protected_exact

    fixes, prot_extra = lookup_entity_link_fixes(
        db, TENANT_A, "when was Viviana last on a cruise", ["Viviana Cortirlea"]
    )
    assert fixes.get("cortirlea") == "Cotirlea", (fixes, prot_extra)
    prot_all = {**h.protected_exact, **prot_extra}
    s, _ph, _q, ent, _app = apply_post_llm_entity_fixes(
        "When was Viviana Cortirlea on a cruise?",
        ["Viviana Cortirlea"],
        ["Viviana Cortirlea"],
        ["Viviana Cortirlea"],
        fixes,
        prot_all,
        "when was Viviana last on a cruise",
    )
    assert s == "When was Viviana Cotirlea on a cruise?"
    assert ent == ["Viviana Cotirlea"]


def test_gpe_protection_and_no_common_word_candidates(db: Database) -> None:
    docs_g = [f"doc-gpe-{i}" for i in range(30)]
    for d in docs_g:
        _doc(db, TENANT_A, d)
    _kg_person_with_custom_mentions(db, TENANT_A, "GPE", "Honolulu", "honolulu", "Honolulu", docs_g)
    for q in (
        "when was the last time viviana have been in Honolulu",
        "when was viviana last time in a cruise",
        "how many passports are registered",
        "zeig mir die letzte Rechnung von der Werkstatt",
    ):
        h = lookup_corpus_hints_for_query(db, TENANT_A, q)
        for common in (
            "time",
            "last",
            "cruise",
            "passports",
            "passport",
            "registered",
            "werkstatt",
        ):
            assert common not in h.top_suggestions, (q, common, h.prompt_text)
        assert "honolulu" not in h.top_suggestions
        assert (
            h.protected_exact.get("honolulu") == "Honolulu"
            or "Honolulu" in h.prompt_text
            or "honolulu" not in q.lower()
        )
