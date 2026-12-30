"""Integration tests for faceted token suggest + AND search (test* tenants only)."""

from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import Document, DocumentEntity, DocumentStatus, EntityType
from doktok_storage_postgres import Database, PostgresDocumentRepository, PostgresEntityRepository

TENANT = "test-a"


def _doc(repo: PostgresDocumentRepository, doc_id: str) -> None:
    repo.add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(doc_id + "a" * 64)[:64],
            original_filename=f"{doc_id}.txt",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )


def _tok(eid: str, doc_id: str, value: str) -> DocumentEntity:
    return DocumentEntity(
        id=eid,
        tenant_id=TENANT,
        document_id=doc_id,
        version_id="",
        entity_text=value,
        entity_type=EntityType.CUSTOM_TOKEN,
        normalized_value=value,
        frequency=1,
    )


def _seed(db: Database) -> PostgresEntityRepository:
    docs = PostgresDocumentRepository(db)
    _doc(docs, "d1")
    _doc(docs, "d2")
    repo = PostgresEntityRepository(db)
    repo.add_entities(
        [
            _tok("e1", "d1", "Lucian"),  # mixed case on purpose
            _tok("e2", "d1", "luxury"),
            _tok("e3", "d1", "finance"),
            _tok("e4", "d2", "Lucian"),
            _tok("e5", "d2", "logistics"),
        ]
    )
    return repo


def test_suggest_prefix_is_case_insensitive_and_ranked(db: Database) -> None:
    repo = _seed(db)
    out = repo.suggest_tokens(TENANT, "LU")  # upper-case prefix
    pairs = [(s.value, s.document_count) for s in out]
    assert pairs == [("Lucian", 2), ("luxury", 1)]  # lucian in 2 docs ranks first


def test_suggest_narrows_to_documents_with_selected_tokens(db: Database) -> None:
    repo = _seed(db)
    out = repo.suggest_tokens(TENANT, "lu", selected=["lucian"])
    # Only tokens co-occurring with 'lucian', prefix 'lu', excluding the selected token itself.
    assert [s.value for s in out] == ["luxury"]


def test_documents_for_tokens_is_and_and_case_insensitive(db: Database) -> None:
    repo = _seed(db)
    both = repo.documents_for_tokens(TENANT, ["LUCIAN", "FINANCE"])
    assert {d.id for d in both} == {"d1"}  # only d1 has both
    just_lucian = repo.documents_for_tokens(TENANT, ["lucian"])
    assert {d.id for d in just_lucian} == {"d1", "d2"}
    none = repo.documents_for_tokens(TENANT, [])
    assert none == []


def _seed_many(db: Database, specs: list[tuple[str, int, str]]) -> PostgresEntityRepository:
    docs = PostgresDocumentRepository(db)
    entities: list[DocumentEntity] = []
    n = 0
    for value, count, doc_prefix in specs:
        for i in range(count):
            doc_id = f"{doc_prefix}-{i}"
            _doc(docs, doc_id)
            n += 1
            entities.append(_tok(f"te-{n}", doc_id, value))
    repo = PostgresEntityRepository(db)
    repo.add_entities(entities)
    return repo


def test_suggest_substring_high_doc_count_not_crowded_out_by_prefix_tier(db: Database) -> None:
    repo = _seed_many(
        db,
        [
            ("Hanga", 400, "h"),
            ("angaben", 8, "a1"),
            ("angabe", 6, "a2"),
            ("angabenzumzahlungsempfanger", 2, "a3"),
            ("angabedatum", 5, "a4"),
            ("angabenummer", 4, "a5"),
            ("angabeleistung", 3, "a6"),
        ],
    )
    out = repo.suggest_tokens(TENANT, "anga", limit=10)
    values = [s.value for s in out]
    assert "Hanga" in values[:5], values
    assert values[0] == "Hanga", values
    assert out[0].document_count == 400
    assert "angaben" in values and "angabe" in values


def test_suggest_substring_preserves_prefix_priority_and_selected_and(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    for i in range(1, 5):
        _doc(docs, f"d{i}")
    repo = PostgresEntityRepository(db)
    ents = [
        _tok("s1", "d1", "lucian"),
        _tok("s2", "d2", "lucian"),
        _tok("s3", "d3", "lucian"),
        _tok("s4", "d1", "Hanga"),
        _tok("s5", "d4", "Hanga"),
        _tok("s6", "d2", "angaben"),
        _tok("s7", "d2", "finance"),
    ]
    repo.add_entities(ents)

    out = repo.suggest_tokens(TENANT, "anga", limit=10)
    values = [s.value for s in out]
    # Prefix matches keep higher base priority over non-exact substring matches.
    assert values.index("angaben") < values.index("Hanga")

    narrowed = repo.suggest_tokens(TENANT, "anga", selected=["lucian"], limit=10)
    nvals = {s.value: s.document_count for s in narrowed}
    assert nvals.get("Hanga") == 1  # only d1 has both lucian and Hanga
    assert nvals.get("angaben") == 1
    assert "lucian" not in nvals  # selected token excluded

    narrowed2 = repo.suggest_tokens(TENANT, "anga", selected=["lucian", "finance"], limit=10)
    n2vals = {s.value: s.document_count for s in narrowed2}
    assert "Hanga" not in n2vals
    assert n2vals.get("angaben") == 1


def test_suggest_like_wildcards_are_literal(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    for i in range(1, 12):
        _doc(docs, f"w{i}")
    repo = PostgresEntityRepository(db)
    repo.add_entities(
        [
            _tok("w-e1", "w1", "a_ng"),
            _tok("w-e2", "w2", "a_ng"),
            _tok("w-e3", "w3", "abng"),
            _tok("w-e4", "w4", "axng"),
            _tok("w-e5", "w5", "100%ab"),
            _tok("w-e6", "w6", "100xab"),
            _tok("w-e7", "w7", "100xab"),
        ]
    )
    assert [s.value for s in repo.suggest_tokens(TENANT, "_ng")] == ["a_ng"]
    assert [s.value for s in repo.suggest_tokens(TENANT, "0%a")] == ["100%ab"]
