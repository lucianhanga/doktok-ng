from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal

from doktok_core.aggregation.format import format_aggregate_answer
from doktok_core.aggregation.query_executor import QueryRunner, execute_aggregate
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_storage_postgres import Database
from psycopg.rows import dict_row

TENANT = "test-agg-pg"
OTHER = "test-agg-pg-other"


def _runner(db: Database) -> QueryRunner:
    def run(sql: str, params: Any) -> list[dict[str, Any]]:
        with db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            return [dict(r) for r in cur.execute(sql, tuple(params)).fetchall()]

    return run


def _doc(
    db: Database,
    did: str,
    title: str,
    *,
    tenant: str = TENANT,
    doc_date: date | None = None,
    created: datetime | None = None,
    status: str = "active",
) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO documents (id, tenant_id, sha256, original_filename, title, status, "
            "document_date, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                did,
                tenant,
                (abs(hash(did)) % (10**60)).__format__("060d"),
                f"{did}.pdf",
                title,
                status,
                doc_date,
                created or datetime(2025, 1, 1, tzinfo=UTC),
            ),
        )


def _chunk(db: Database, did: str, text: str, page: int = 1) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_chunks (id, tenant_id, document_id, version_id, "
            "page_start, text) "
            "VALUES (%s,%s,%s,'',%s,%s)",
            (f"ch-{did}-{page}", TENANT, did, page, text),
        )


def _de(db: Database, did: str, value: str, etype: str = "PERSON") -> str:
    de_id = f"de-{did}-{abs(hash(value)) % 10**8}"
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_entities (id, tenant_id, document_id, entity_text, "
            "entity_type, normalized_value) VALUES (%s,%s,%s,%s,%s,%s)",
            (de_id, TENANT, did, value, etype, value),
        )
    return de_id


def test_folded_umlaut_title_and_fts_and_title_exclusions(db: Database) -> None:
    _doc(db, "u1", "Führerschein Klasse B")
    _chunk(db, "u1", "Fahrerlaubnis Klasse B gültig")
    _doc(db, "u2", "Fuehrerschein international")
    _chunk(db, "u2", "Fuehrerschein Klasse B")
    _doc(db, "u3", "Dokument ohne Titelhinweis")
    _chunk(db, "u3", "Dieser Führerschein gehört zu Anna")
    _doc(db, "u4", "Abholschein für Führerschein")
    _chunk(db, "u4", "Abholschein Führerschein")
    _doc(db, "u5", "Führerschein anderer Mandant", tenant=OTHER)
    _doc(db, "u6", "Führerschein fehlgeschlagen", status="failed")

    plan = AggregatePlan(
        is_aggregate=True,
        operation="count",
        doc_type="driving_license",
        type_terms=["Führerschein", "fuhrerschein"],
        exclude_terms=["Abholschein"],
    )
    res = execute_aggregate(plan, _runner(db), tenant_id=TENANT)
    assert res.total_count == 3
    assert set(res.sample_doc_ids) == {"u1", "u2", "u3"}

    # Reverse direction: query without umlaut matches stored umlaut title.
    plan2 = AggregatePlan(
        is_aggregate=True,
        operation="count",
        type_terms=["fuhrerschein"],
        exclude_terms=["Abholschein"],
    )
    res2 = execute_aggregate(plan2, _runner(db), tenant_id=TENANT)
    assert res2.total_count == 3


def test_kg_canonical_child_and_alias_and_fallback_person_filter(db: Database) -> None:
    _doc(db, "p1", "Reisepass")
    _doc(db, "p2", "Reisepass")
    _doc(db, "p3", "Reisepass")
    _doc(db, "p4", "Reisepass")
    de1 = _de(db, "p1", "Viviana Cotirlea")
    _de(db, "p4", "Mara Unlinked")
    with db.connection() as conn:
        # Canonical survivor canon-root; child alias-entity points to it via canonical_id.
        conn.execute(
            "INSERT INTO kg_entities (id, tenant_id, entity_type, normalized_value, canonical_id) "
            "VALUES ('canon-root', %s, 'PERSON', 'Viviana C.', NULL)",
            (TENANT,),
        )
        conn.execute(
            "INSERT INTO kg_entities (id, tenant_id, entity_type, normalized_value, canonical_id) "
            "VALUES ('alias-child', %s, 'PERSON', 'Viviana Cotirlea', 'canon-root')",
            (TENANT,),
        )
        # Mention points at child node; canonical CASE resolves to canon-root.
        conn.execute(
            "INSERT INTO kg_entity_mentions (mention_id, tenant_id, canonical_entity_id, "
            "document_id, entity_type, normalized_value) "
            "VALUES (%s,%s,'alias-child',%s,'PERSON',%s)",
            (de1, TENANT, "p1", "Viviana Cotirlea"),
        )
        # Second mention on p2 directly on canonical root.
        de2 = _de(db, "p2", "Viviana C.")
        conn.execute(
            "INSERT INTO kg_entity_mentions (mention_id, tenant_id, canonical_entity_id, "
            "document_id, entity_type, normalized_value) "
            "VALUES (%s,%s,'canon-root',%s,'PERSON',%s)",
            (de2, TENANT, "p2", "Viviana C."),
        )
        conn.execute(
            "INSERT INTO kg_entity_aliases (tenant_id, entity_type, "
            "alias_normalized, canonical_entity_id) "
            "VALUES (%s,'PERSON','V. Cotirlea','alias-child')",
            (TENANT,),
        )

    run = _runner(db)
    plan = AggregatePlan(
        is_aggregate=True, operation="count", type_terms=["Reisepass"], entity="Viviana Cotirlea"
    )
    res = execute_aggregate(plan, run, tenant_id=TENANT)
    assert res.total_count == 2
    assert set(res.sample_doc_ids) == {"p1", "p2"}
    assert "mention" in res.scope_label

    # Alias surface resolves through kg_entity_aliases -> child -> canonical survivor.
    alias_plan = AggregatePlan(
        is_aggregate=True, operation="count", type_terms=["Reisepass"], entity="V. Cotirlea"
    )
    alias_res = execute_aggregate(alias_plan, run, tenant_id=TENANT)
    assert alias_res.total_count == 2

    # Fallback to document_entities when KG has no mentions for the person.
    fb_plan = AggregatePlan(
        is_aggregate=True, operation="count", type_terms=["Reisepass"], entity="Mara Unlinked"
    )
    fb_res = execute_aggregate(fb_plan, run, tenant_id=TENANT)
    assert fb_res.total_count == 1 and fb_res.sample_doc_ids == ["p4"]

    # Unknown person -> exact grounded 0 (never all docs!).
    zero_plan = AggregatePlan(
        is_aggregate=True, operation="count", type_terms=["Reisepass"], entity="Nobody Here"
    )
    zero_res = execute_aggregate(zero_plan, run, tenant_id=TENANT)
    assert zero_res.total_count == 0


def test_extremum_time_field_ordering_and_null_date_note_and_group_counts(db: Database) -> None:
    _doc(
        db,
        "t1",
        "Vertrag Alpha",
        doc_date=date(2024, 1, 10),
        created=datetime(2026, 1, 1, tzinfo=UTC),
    )
    _doc(
        db,
        "t2",
        "Vertrag Beta",
        doc_date=date(2025, 5, 5),
        created=datetime(2025, 1, 1, tzinfo=UTC),
    )
    _doc(
        db,
        "t3",
        "Vertrag Ohne Datum",
        doc_date=None,
        created=datetime(2026, 6, 1, tzinfo=UTC),
    )
    _de(db, "t1", "Lucian")
    _de(db, "t2", "Lucian")
    _de(db, "t2", "Viviana")
    _de(db, "t3", "Lucian")

    run = _runner(db)

    def _contract_plan(
        operation: Literal["extremum", "group_count"],
        *,
        time_field: Literal["document_date", "created_at"] = "document_date",
        order: Literal["asc", "desc"] = "desc",
        limit: int = 1,
        group_by: Literal["person", "month"] | None = None,
    ) -> AggregatePlan:
        return AggregatePlan(
            is_aggregate=True,
            operation=operation,
            doc_type="contract",
            type_terms=["Vertrag"],
            time_field=time_field,
            order=order,
            limit=limit,
            group_by=group_by,
        )

    doc_latest = execute_aggregate(
        _contract_plan("extremum", time_field="document_date", order="desc", limit=1),
        run,
        tenant_id=TENANT,
    )
    assert doc_latest.items[0].document_id == "t2"
    assert doc_latest.null_date_count == 1
    ans = format_aggregate_answer(
        _contract_plan("extremum", time_field="document_date", limit=1), doc_latest, "en"
    )
    assert "1 matching documents have no date on the document" in ans.answer

    up_created = execute_aggregate(
        _contract_plan("extremum", time_field="created_at", order="desc", limit=2),
        run,
        tenant_id=TENANT,
    )
    assert [it.document_id for it in up_created.items] == ["t3", "t1"]

    first_doc = execute_aggregate(
        _contract_plan("extremum", time_field="document_date", order="asc", limit=1),
        run,
        tenant_id=TENANT,
    )
    assert first_doc.items[0].document_id == "t1"

    by_person = execute_aggregate(
        _contract_plan("group_count", group_by="person"),
        run,
        tenant_id=TENANT,
    )
    assert dict(by_person.group_counts) == {"Lucian": 3, "Viviana": 1}

    by_month = execute_aggregate(
        _contract_plan("group_count", group_by="month"),
        run,
        tenant_id=TENANT,
    )
    assert dict(by_month.group_counts) == {"2024-01": 1, "2025-05": 1}
    assert by_month.null_group_count == 1


def test_keyset_cursor_paginates_all_65_with_ties_and_nulls(db: Database) -> None:
    expected: set[str] = set()
    for i in range(65):
        did = f"doc-{i:03d}"
        expected.add(did)
        # Many ties on the same date and 7 NULL document_dates to stress keyset tie-breaking.
        dd = None if i % 9 == 0 else date(2025, 1, (i % 5) + 1)
        _doc(db, did, f"Reisepass Serie {i:03d}", doc_date=dd)

    run = _runner(db)
    orders: list[Literal["asc", "desc"]] = ["asc", "desc"]
    for order in orders:
        cursor: str | None = None
        seen: list[str] = []
        pages = 0
        while True:
            plan = AggregatePlan(
                is_aggregate=True,
                operation="list",
                type_terms=["Reisepass"],
                order=order,
                limit=17,
                cursor=cursor,
            )
            res = execute_aggregate(plan, run, tenant_id=TENANT)
            pages += 1
            assert res.total_count == 65
            seen.extend(it.document_id for it in res.items)
            if not res.has_more:
                break
            assert res.next_cursor is not None
            cursor = res.next_cursor
            assert pages < 20
        assert len(seen) == 65 and len(set(seen)) == 65
        assert set(seen) == expected


def test_entity_union_kg_and_document_entities_with_honorific_and_relaxed_date(
    db: Database,
) -> None:
    _doc(db, "k1", "Brief alt", doc_date=date(2026, 11, 3))
    _doc(db, "k2", "Brief Dezember", doc_date=date(2026, 12, 16))
    de1 = _de(db, "k1", "K. Familie")
    _de(db, "k2", "Keilmann")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO kg_entities (id, tenant_id, entity_type, normalized_value) "
            "VALUES ('kg-keil', %s, 'PERSON', 'Keilmann')",
            (TENANT,),
        )
        conn.execute(
            "INSERT INTO kg_entity_mentions (mention_id, tenant_id, canonical_entity_id, "
            "document_id, entity_type, normalized_value) "
            "VALUES (%s, %s, 'kg-keil', 'k1', 'PERSON', 'K. Familie')",
            (de1, TENANT),
        )

    run = _runner(db)
    # Union of KG mention (k1, no matching DE row) and document_entities LIKE (k2).
    dec_plan = AggregatePlan(
        is_aggregate=True,
        operation="list",
        entity="Herr Keilmann",
        date_from="2026-12-01",
        date_to="2026-12-31",
        limit=10,
    )
    dec_res = execute_aggregate(dec_plan, run, tenant_id=TENANT)
    assert dec_res.total_count == 1 and dec_res.items[0].document_id == "k2"

    relaxed = execute_aggregate(
        dec_plan.model_copy(update={"date_from": None, "date_to": None}),
        run,
        tenant_id=TENANT,
    )
    assert relaxed.total_count == 2
    assert {it.document_id for it in relaxed.items} == {"k1", "k2"}

    # Reversed: document only in document_entities (k2) is not dropped when KG matches k1 only.
    other_dec = execute_aggregate(
        AggregatePlan(
            is_aggregate=True,
            operation="count",
            entity="Dr. med. Keilmann",
            date_from="2026-12-01",
            date_to="2026-12-31",
        ),
        run,
        tenant_id=TENANT,
    )
    assert other_dec.total_count == 1


def test_group_count_sql_full_set_person_category_and_citations_pg(db: Database) -> None:
    import re

    _doc(db, "g1", "Vertrag Alpha")
    _doc(db, "g2", "Vertrag Beta")
    _doc(db, "g3", "Vertrag Gamma")
    _de(db, "g1", "Anna")
    _de(db, "g2", "Anna")
    _de(db, "g3", "Ben")
    # Multi-person doc g1 belongs to both Anna and a second person group.
    _de(db, "g1", "Ben")

    with db.connection() as conn:
        for cid, name, norm in (
            ("cat-a", "Finanzen", "finanzen"),
            ("cat-b", "Buchhaltung", "buchhaltung"),
        ):
            conn.execute(
                "INSERT INTO categories (id, tenant_id, name, normalized) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, normalized) DO NOTHING",
                (cid, TENANT, name, norm),
            )
        conn.execute(
            "INSERT INTO document_category_links (tenant_id, document_id, category_id) "
            "VALUES (%s, %s, %s), (%s, %s, %s), (%s, %s, %s) "
            "ON CONFLICT (tenant_id, document_id, category_id) DO NOTHING",
            (TENANT, "g1", "cat-a", TENANT, "g2", "cat-a", TENANT, "g3", "cat-b"),
        )

    run = _runner(db)
    p_plan = AggregatePlan(is_aggregate=True, operation="group_count", group_by="person")
    p_res = execute_aggregate(p_plan, run, tenant_id=TENANT)
    assert dict(p_res.group_counts) == {"Anna": 2, "Ben": 2}
    assert p_res.total_count == 3 and p_res.group_refs == [1, 2]
    ans_p = format_aggregate_answer(p_plan, p_res, "en")
    assert ans_p.grounded and "- Anna: 2 [1]" in ans_p.answer and "- Ben: 2 [2]" in ans_p.answer
    refs = [int(x) for x in re.findall(r"\[(\d+)\]", ans_p.answer)]
    assert set(refs) <= {c.index for c in ans_p.citations}
    # group_refs[0] -> items[0] belongs to Anna's rep row.
    ref0 = p_res.group_refs[0]
    assert ref0 is not None
    rep_for_anna = ans_p.citations[ref0 - 1].document_id
    assert rep_for_anna in {"g1", "g2"}

    c_plan = AggregatePlan(is_aggregate=True, operation="group_count", group_by="category")
    c_res = execute_aggregate(c_plan, run, tenant_id=TENANT)
    assert dict(c_res.group_counts) == {"Finanzen": 2, "Buchhaltung": 1}
    assert c_res.group_refs == [1, 2] and len(c_res.items) == 2
    ans_c = format_aggregate_answer(c_plan, c_res, "de")
    assert "- Finanzen: 2 [1]" in ans_c.answer and "Gruppenzählung" in ans_c.answer
