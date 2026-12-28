from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from doktok_core.aggregation.query_executor import QueryRunner, execute_aggregate
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_storage_postgres import Database
from psycopg.rows import dict_row

TENANT = "test-entity-fb-pg"
OTHER = "test-entity-fb-pg-other"


def _runner(db: Database) -> QueryRunner:
    def run(sql: str, params: Any) -> list[dict[str, Any]]:
        with db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            return [dict(r) for r in cur.execute(sql, tuple(params)).fetchall()]

    return run


def _doc(
    db: Database, did: str, title: str, tenant: str = TENANT, summary: str | None = None
) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO documents (id, tenant_id, sha256, original_filename, title, summary, "
            "status, document_date, created_at) VALUES (%s,%s,%s,%s,%s,%s,'active',%s,%s)",
            (
                did,
                tenant,
                (abs(hash(did)) % (10**60)).__format__("060d"),
                f"{did}.pdf",
                title,
                summary,
                date(2025, 1, 10),
                datetime(2025, 1, 11, tzinfo=UTC),
            ),
        )


def _de(db: Database, did: str, value: str, etype: str) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_entities (id, tenant_id, document_id, entity_text, "
            "entity_type, normalized_value) VALUES (%s,%s,%s,%s,%s,%s)",
            (f"de-{did}-{value}-{etype}", TENANT, did, value, etype, value),
        )


def test_org_and_custom_token_entities_found_with_default_mention_role(db: Database) -> None:
    _doc(db, "mnet1", "Stromrechnung Januar")
    _doc(db, "mnet2", "Versorgung Vertrag")
    _doc(db, "other", "Sonstiges Dokument")
    _de(db, "mnet1", "M-Net", "ORG")
    _de(db, "mnet2", "M-Net", "CUSTOM_TOKEN")
    _doc(db, "other-tenant", "M-Net Rechnung", tenant=OTHER)
    _de_other(db)

    run = _runner(db)
    plan = AggregatePlan(is_aggregate=True, operation="count", entity="M-Net")
    assert plan.entity_role == "mention"
    res = execute_aggregate(plan, run, tenant_id=TENANT)
    assert res.total_count == 2
    assert set(res.sample_doc_ids) == {"mnet1", "mnet2"}
    assert "entity_not_resolved" not in res.note_codes


def _de_other(db: Database) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_entities (id, tenant_id, document_id, entity_text, "
            "entity_type, normalized_value) VALUES ('de-other-t', %s, 'other-tenant', 'M-Net', "
            "'ORG', 'M-Net')",
            (OTHER,),
        )


def test_entity_absent_from_entity_tables_matched_by_title_summary_or_chunk_text(
    db: Database,
) -> None:
    _doc(db, "t1", "M-Net Netzbetrieb Rechnung")
    _doc(db, "t2", "Rechnung Februar", summary="Abrechnung für M-Net Kunden")
    _doc(db, "t3", "Unbeteiligte Rechnung")
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO document_chunks (id, tenant_id, document_id, version_id, "
            "page_start, text) VALUES ('ch-t3-body', %s, 't3', '', 1, "
            "'Kundennummer bei M-Net lautet 42')",
            (TENANT,),
        )
    # No KG/document_entities rows for M-Net -> title/summary/FTS text fallback.
    run = _runner(db)
    plan = AggregatePlan(is_aggregate=True, operation="count", entity="M-Net")
    res = execute_aggregate(plan, run, tenant_id=TENANT)
    assert res.total_count == 3
    assert set(res.sample_doc_ids) == {"t1", "t2", "t3"}
    assert "entity_not_resolved" in res.note_codes
    assert any("matched by text" in a for a in res.assumptions)

    none_plan = AggregatePlan(
        is_aggregate=True, operation="count", entity="Zzyxwv Nonexistent Entity 987"
    )
    none_res = execute_aggregate(none_plan, run, tenant_id=TENANT)
    assert none_res.total_count == 0
