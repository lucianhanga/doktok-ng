"""Real-Postgres tests for the Boolean AST compiler and query runner (#1259).

Uses scratch Postgres via ``DOKTOK_TEST_DATABASE_URL`` (tenants start with ``test`` so the shared
``conftest.py`` cleanup removes all seeded rows after each test).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime

import pytest
from doktok_contracts.schemas import (
    Document,
    DocumentChunk,
    DocumentEntity,
    DocumentStatus,
    EntityType,
    Tag,
)
from doktok_core.search.query_ast import normalize_ast
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresTagRepository,
)
from doktok_storage_postgres.search_query import (
    compile_ast_where,
    compute_matched_fields,
    run_query,
)

TENANT_A = "test-sq-a"
TENANT_B = "test-sq-b"


def _sha(doc_id: str) -> str:
    return hashlib.sha256(doc_id.encode()).hexdigest()


def _seed_doc(
    db: Database,
    tenant: str,
    doc_id: str,
    filename: str,
    title: str,
    summary: str | None,
    doc_date: date | None,
    ingested: datetime | None,
    chunks: list[str],
    entities: list[str] | None = None,
    tags: list[str] | None = None,
    status: DocumentStatus = DocumentStatus.ACTIVE,
) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=tenant,
            sha256=_sha(doc_id),
            original_filename=filename,
            title=title,
            summary=summary,
            status=status,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ingested_at=ingested,
            document_date=doc_date,
        )
    )
    if chunks:
        PostgresChunkRepository(db).add_chunks(
            [
                DocumentChunk(
                    id=f"{doc_id}-c{i}",
                    tenant_id=tenant,
                    document_id=doc_id,
                    version_id="",
                    page_start=i + 1,
                    page_end=i + 1,
                    heading_path=[],
                    text=t,
                    token_count=10,
                )
                for i, t in enumerate(chunks)
            ],
            [[0.0] * 1024 for _ in chunks],
        )
    if entities:
        PostgresEntityRepository(db).add_entities(
            [
                DocumentEntity(
                    id=f"{doc_id}-e{i}",
                    tenant_id=tenant,
                    document_id=doc_id,
                    version_id="",
                    entity_text=e,
                    entity_type=EntityType.ORG,
                    normalized_value=e,
                )
                for i, e in enumerate(entities)
            ]
        )
    if tags:
        tag_repo = PostgresTagRepository(db)
        for tname in tags:
            tid = f"{tenant}-{tname}"
            if tag_repo.get_tag(tenant, tid) is None:
                tag_repo.create_tag(
                    Tag(
                        id=tid,
                        tenant_id=tenant,
                        name=tname,
                        normalized=tname.lower().strip(),
                        created_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
            tag_repo.link(tenant, doc_id, tid)


@pytest.fixture
def seeded(db: Database) -> Database:
    docs = [
        # doc_id, filename, title, summary, doc_date, ingested, chunks, entities, tags
        (
            "sq-d1",
            "0006901.pdf",
            "KFZ-Versicherung Lucian",
            "Haftpflicht und Teilkasko Versicherung",
            date(2026, 4, 18),
            datetime(2026, 4, 20, 10, 0, tzinfo=UTC),
            ["Versicherungsschein KFZ Haftpflicht Allianz"],
            ["Allianz", "Hauptstrasse 14"],
            ["Versicherung", "Vertrag"],
        ),
        (
            "sq-d2",
            "0006902.pdf",
            "Lucian PKW Leasing 2026",
            "Leasingvertrag für den neuen PKW",
            date(2026, 3, 10),
            datetime(2026, 3, 12, 8, 30, tzinfo=UTC),
            ["Leasingrate monatlich 389 Euro PKW"],
            ["BMW Bank"],
            ["Mobilität", "Vertrag"],
        ),
        (
            "sq-d3",
            "0006919.jpg",
            "Lucian Daniel PKW Kauf",
            "KFZ Kauf zwischen Lucian und Daniel",
            date(2026, 2, 15),
            datetime(2026, 2, 16, 9, 0, tzinfo=UTC),
            ["Gemeinsamer Kaufvertrag Daniel und Lucian"],
            ["Nürnberg"],
            ["Mobilität"],
        ),
        (
            "sq-d4",
            "viviana.pdf",
            "Vereinbarung PKW Familie",
            "Vereinbarung mit Viviana über PKW Nutzung von Lucian",
            date(2026, 5, 1),
            datetime(2026, 5, 2, 12, 0, tzinfo=UTC),
            ["Viviana und Lucian teilen Unterhaltskosten"],
            ["ADAC"],
            ["Mobilität"],
        ),
        (
            "sq-d5",
            "lkw.pdf",
            "LKW-Vertrag von Lucian",
            "Nutzfahrzeug Kaufvertrag LKW",
            date(2024, 6, 12),
            datetime(2024, 6, 13, 9, 0, tzinfo=UTC),
            ["LKW Kaufvertrag mit Liefertermin"],
            ["MAN Truck"],
            ["Transport"],
        ),
        (
            "sq-d6",
            "hausrat.pdf",
            "Hausrat Police 50% Rabatt",
            "Sonderposten a_b Code 50% Rabatt",
            None,
            datetime(2025, 5, 10, 10, 0, tzinfo=UTC),
            ["Hausrat Deckung 50% abgesichert Kaltmiete"],
            ["Bosch München"],
            ["Wohnen"],
        ),
        (
            "sq-d7",
            "reifen.pdf",
            "Reifenwechsel Lucian KFZ",
            "KFZ Reifenwechsel Winterreifen",
            date(2025, 11, 3),
            datetime(2025, 11, 4, 0, 30, tzinfo=UTC),
            ["Continental Reifenmontage"],
            ["Continental"],
            ["Mobilität"],
        ),
        (
            "sq-d8",
            "strom.pdf",
            "Stromrechnung Jahresabrechnung",
            "Jahresrechnung Strom mit Guthaben",
            date(2025, 12, 1),
            datetime(2025, 12, 5, 10, 15, tzinfo=UTC),
            ["Verbrauch 2850 kWh Stadtwerke"],
            ["Stadtwerke"],
            ["Rechnung", "Wohnen"],
        ),
        # Status filter check: must be excluded even when AST matches.
        (
            "sq-failed",
            "failed.pdf",
            "Lucian KFZ Fehlgeschlagen",
            "failed import",
            date(2026, 5, 20),
            datetime(2026, 5, 20, 9, 0, tzinfo=UTC),
            ["Lucian KFZ"],
            [],
            [],
            DocumentStatus.FAILED,
        ),
    ]
    for row in docs:
        _seed_doc(db, TENANT_A, *row)  # type: ignore[arg-type]

    for decoy_id in ("sq-b1", "sq-b2"):
        _seed_doc(
            db,
            TENANT_B,
            decoy_id,
            f"{decoy_id}.pdf",
            "KFZ-Versicherung Lucian",
            "Haftpflicht KFZ",
            date(2026, 4, 18),
            datetime(2026, 4, 20, 10, 0, tzinfo=UTC),
            ["KFZ Lucian Allianz"],
            ["Allianz"],
            ["Versicherung"],
        )
    return db


def _ids(res: dict[str, object]) -> list[str]:
    items = res["items"]
    assert isinstance(items, list)
    return sorted(str(i["document_id"]) for i in items)


def _rule_ast(field: str, op: str, value: str, value2: str | None = None) -> dict[str, object]:
    r: dict[str, object] = {
        "kind": "rule",
        "field": field,
        "operator": op,
        "value": value,
    }
    if value2 is not None:
        r["value2"] = value2
    return {"kind": "group", "combinator": "and", "not": False, "children": [r]}


def test_canonical_user_query_exact_docs_and_tenant_isolation(seeded: Database) -> None:
    ast = normalize_ast(
        {
            "kind": "group",
            "combinator": "and",
            "children": [
                {"kind": "rule", "field": "title", "operator": "contains", "value": "Lucian"},
                {
                    "kind": "group",
                    "combinator": "or",
                    "not": True,
                    "children": [
                        {
                            "kind": "rule",
                            "field": "any",
                            "operator": "contains",
                            "value": "daniel",
                        },
                        {
                            "kind": "rule",
                            "field": "any",
                            "operator": "contains",
                            "value": "viviana",
                        },
                    ],
                },
                {
                    "kind": "group",
                    "combinator": "or",
                    "children": [
                        {
                            "kind": "rule",
                            "field": "any",
                            "operator": "contains",
                            "value": "KFZ",
                        },
                        {
                            "kind": "rule",
                            "field": "any",
                            "operator": "contains",
                            "value": "PKW",
                        },
                    ],
                },
            ],
        }
    )
    res = run_query(seeded, TENANT_A, ast, limit=30)
    ids = _ids(res)
    assert ids == sorted(["sq-d1", "sq-d2", "sq-d7"])
    assert "0006919.jpg" not in [i["original_filename"] for i in res["items"]]
    assert res["total"] == 3
    assert all(isinstance(i["matched_fields"], list) for i in res["items"])

    # Decoy tenant B sees ONLY its own matching docs; tenant A docs never leak.
    res_b = run_query(seeded, TENANT_B, ast, limit=30)
    assert set(_ids(res_b)) == {"sq-b1", "sq-b2"}
    assert res_b["total"] == 2


def test_tenant_b_only_sees_own_docs(seeded: Database) -> None:
    ast = normalize_ast(_rule_ast("title", "contains", "Lucian"))
    res_a = run_query(seeded, TENANT_A, ast, limit=100)
    res_b = run_query(seeded, TENANT_B, ast, limit=100)
    assert set(_ids(res_a)) == {
        "sq-d1",
        "sq-d2",
        "sq-d3",
        "sq-d5",
        "sq-d7",
    }
    assert set(_ids(res_b)) == {"sq-b1", "sq-b2"}


def test_fields_entities_tags_and_dates(seeded: Database) -> None:
    assert _ids(
        run_query(
            seeded,
            TENANT_A,
            normalize_ast(_rule_ast("summary", "contains", "Haftpflicht")),
            limit=30,
        )
    ) == ["sq-d1"]
    assert _ids(
        run_query(
            seeded, TENANT_A, normalize_ast(_rule_ast("entity", "contains", "Allianz")), limit=30
        )
    ) == ["sq-d1"]
    assert _ids(
        run_query(
            seeded,
            TENANT_A,
            normalize_ast(_rule_ast("entity", "contains", "bosch munchen")),
            limit=30,
        )
    ) == ["sq-d6"]
    assert _ids(
        run_query(
            seeded, TENANT_A, normalize_ast(_rule_ast("tag", "has", "VERSICHERUNG")), limit=30
        )
    ) == ["sq-d1"]
    assert _ids(
        run_query(seeded, TENANT_A, normalize_ast(_rule_ast("tag", "contains", "mobil")), limit=30)
    ) == sorted(["sq-d2", "sq-d3", "sq-d4", "sq-d7"])
    assert _ids(
        run_query(
            seeded, TENANT_A, normalize_ast(_rule_ast("tag", "not_contains", "mobil")), limit=100
        )
    ) == sorted(["sq-d1", "sq-d5", "sq-d6", "sq-d8"])
    assert _ids(
        run_query(
            seeded, TENANT_A, normalize_ast(_rule_ast("any", "contains", "Kaltmiete")), limit=30
        )
    ) == ["sq-d6"]
    assert _ids(
        run_query(
            seeded, TENANT_A, normalize_ast(_rule_ast("any", "contains", "München")), limit=30
        )
    ) == ["sq-d6"]

    # document_date: strict before/after, on, inclusive between.
    dd = "document_date"
    assert _ids(
        run_query(seeded, TENANT_A, normalize_ast(_rule_ast(dd, "on", "2026-03-10")), limit=30)
    ) == ["sq-d2"]
    after_ids = _ids(
        run_query(seeded, TENANT_A, normalize_ast(_rule_ast(dd, "after", "2026-03-10")), limit=30)
    )
    assert after_ids == sorted(["sq-d1", "sq-d4"])  # strictly > 2026-03-10; sq-d2 excluded
    before_ids = _ids(
        run_query(seeded, TENANT_A, normalize_ast(_rule_ast(dd, "before", "2025-12-01")), limit=30)
    )
    assert before_ids == sorted(["sq-d5", "sq-d7"])  # strictly < 2025-12-01
    between = _ids(
        run_query(
            seeded,
            TENANT_A,
            normalize_ast(_rule_ast(dd, "between", "2026-03-10", "2026-04-18")),
            limit=30,
        )
    )
    assert between == sorted(["sq-d1", "sq-d2"])  # inclusive both ends

    # ingestion_date: whole-day inclusive between/on and strict before/after.
    ing = "ingestion_date"
    assert _ids(
        run_query(seeded, TENANT_A, normalize_ast(_rule_ast(ing, "on", "2025-11-04")), limit=30)
    ) == ["sq-d7"]
    ib = _ids(
        run_query(
            seeded,
            TENANT_A,
            normalize_ast(_rule_ast(ing, "between", "2025-11-04", "2025-11-04")),
            limit=30,
        )
    )
    assert ib == ["sq-d7"]
    ibefore = _ids(
        run_query(seeded, TENANT_A, normalize_ast(_rule_ast(ing, "before", "2024-06-13")), limit=30)
    )
    assert ibefore == []  # ingested at 09:00 on 2024-06-13 is NOT before start of 2024-06-13
    iafter = _ids(
        run_query(seeded, TENANT_A, normalize_ast(_rule_ast(ing, "after", "2026-04-20")), limit=30)
    )
    assert iafter == ["sq-d4"]  # only 2026-05-02 is calendar date > 2026-04-20


def test_literal_percent_and_underscore_escaping(seeded: Database) -> None:
    pct = run_query(
        seeded, TENANT_A, normalize_ast(_rule_ast("title", "contains", "50%")), limit=30
    )
    assert _ids(pct) == ["sq-d6"]  # only literal 50% matches, not 50 followed by any chars
    pct2 = run_query(
        seeded, TENANT_A, normalize_ast(_rule_ast("title", "contains", "50% Rab")), limit=30
    )
    assert _ids(pct2) == ["sq-d6"]
    underscore = run_query(
        seeded, TENANT_A, normalize_ast(_rule_ast("summary", "contains", "a_b")), limit=30
    )
    assert _ids(underscore) == ["sq-d6"]
    underscore_false = run_query(
        seeded, TENANT_A, normalize_ast(_rule_ast("summary", "contains", "xby")), limit=30
    )
    assert _ids(underscore_false) == []


def test_sql_injection_strings_are_bound_parameters(seeded: Database) -> None:
    inj = "' OR 1=1 --"
    res = run_query(seeded, TENANT_A, normalize_ast(_rule_ast("title", "contains", inj)), limit=30)
    assert _ids(res) == [] and res["total"] == 0
    # Classic tag/regex injection variants also stay literal and tables intact.
    run_query(seeded, TENANT_A, normalize_ast(_rule_ast("tag", "contains", inj)), limit=30)
    sql, params = compile_ast_where(normalize_ast(_rule_ast("title", "contains", inj)))
    assert inj.lower() not in sql.lower() and any(inj.lower() in str(p) for p in params)
    # Subsequent normal query still works and table is intact.
    assert _ids(
        run_query(
            seeded, TENANT_A, normalize_ast(_rule_ast("title", "contains", "Lucian")), limit=30
        )
    )


def test_null_document_date_and_not_group(seeded: Database) -> None:
    # NOT (document_date before 2026-01-01): doc with NULL document_date must not be
    # unexpectedly excluded/included by SQL three-valued logic — fragment is coalesce(..., false),
    # so NOT(NULL->false) = true (NULL date does not match "before", NOT keeps it).
    ast = normalize_ast(
        {
            "kind": "group",
            "combinator": "and",
            "children": [
                {
                    "kind": "group",
                    "combinator": "and",
                    "not": True,
                    "children": [
                        {
                            "kind": "rule",
                            "field": "document_date",
                            "operator": "before",
                            "value": "2026-01-01",
                        }
                    ],
                }
            ],
        }
    )
    ids = _ids(run_query(seeded, TENANT_A, ast, limit=100))
    assert "sq-d6" in ids  # NULL doc date -> inner false -> NOT inner = true
    assert "sq-d2" in ids  # 2026-03-10 is not before 2026-01-01
    assert "sq-d5" not in ids  # 2024-06-12 before 2026-01-01 -> excluded


def test_regex_case_insensitive_entity_and_any(seeded: Database) -> None:
    r1 = run_query(
        seeded, TENANT_A, normalize_ast(_rule_ast("entity", "regex", "^allianz$")), limit=30
    )
    assert _ids(r1) == ["sq-d1"]
    r2 = run_query(
        seeded,
        TENANT_A,
        normalize_ast(_rule_ast("title", "regex", "lucian.*(leasing|vertrag)")),
        limit=30,
    )
    assert set(_ids(r2)) == {"sq-d2"}
    r3 = run_query(
        seeded,
        TENANT_A,
        normalize_ast(_rule_ast("any", "regex", "Kaltmiete|Liefertermin")),
        limit=30,
    )
    assert set(_ids(r3)) == {"sq-d5", "sq-d6"}


def test_pagination_and_out_of_range_offset_total(seeded: Database) -> None:
    ast = normalize_ast(_rule_ast("title", "contains", "e"))
    all_res = run_query(seeded, TENANT_A, ast, limit=100, offset=0)
    total = all_res["total"]
    page1 = run_query(seeded, TENANT_A, ast, limit=2, offset=0)
    assert len(page1["items"]) == 2 and page1["total"] == total
    beyond = run_query(seeded, TENANT_A, ast, limit=2, offset=999)
    assert beyond["items"] == [] and beyond["total"] == total
    clamped = run_query(seeded, TENANT_A, ast, limit=500, offset=0)
    assert len(clamped["items"]) == total


def test_matched_fields_pure_helper() -> None:
    item = {
        "title": "KFZ Police Lucian",
        "summary": "Haftpflicht",
        "tags": ["Versicherung"],
        "entities": ["Allianz"],
        "document_date": "2026-01-01",
        "ingested_at": "2026-02-01T10:00:00Z",
    }
    ast = normalize_ast(
        {
            "kind": "group",
            "combinator": "and",
            "children": [
                {"kind": "rule", "field": "title", "operator": "contains", "value": "KFZ"},
                {"kind": "rule", "field": "tag", "operator": "has", "value": "versicherung"},
                {
                    "kind": "rule",
                    "field": "document_date",
                    "operator": "after",
                    "value": "2025-12-31",
                },
                {
                    "kind": "rule",
                    "field": "summary",
                    "operator": "not_contains",
                    "value": "gibtsnicht",
                },
            ],
        }
    )
    assert compute_matched_fields(ast, item) == ["title", "tag", "date"]
