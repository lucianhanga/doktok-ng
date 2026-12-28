"""Step A KG hygiene integration tests (#1128) against Postgres."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from doktok_api.kg_hygiene import run_kg_hygiene
from doktok_contracts.schemas import EntityType, KgEdge, KgEntity
from doktok_core.knowledge_graph.predicates import canonical_edge_id
from doktok_storage_postgres import Database, PostgresKnowledgeGraphRepository

TENANT = "test-kg1128"


@pytest.fixture
def kg_db() -> Iterator[tuple[Database, PostgresKnowledgeGraphRepository]]:
    import os

    dsn = (
        os.environ.get("DOKTOK_TEST_DATABASE_URL")
        or os.environ.get("DOKTOK_DATABASE_URL")
        or "postgresql://doktok:doktok@127.0.0.1:5454/doktok"
    )
    db = Database(dsn)
    _clean(db)
    try:
        yield db, PostgresKnowledgeGraphRepository(db)
    finally:
        _clean(db)


def _clean(db: Database) -> None:
    with db.connection() as conn:
        conn.execute(
            "DELETE FROM kg_edge_provenance WHERE tenant_id=%s "
            "OR edge_id IN (SELECT id FROM kg_edges WHERE tenant_id=%s)",
            (TENANT, TENANT),
        )
        conn.execute("DELETE FROM kg_edges WHERE tenant_id=%s", (TENANT,))
        conn.execute("DELETE FROM kg_entity_aliases WHERE tenant_id=%s", (TENANT,))
        conn.execute("DELETE FROM kg_entity_mentions WHERE tenant_id=%s", (TENANT,))
        conn.execute("DELETE FROM kg_entity_merge_log WHERE tenant_id=%s", (TENANT,))
        conn.execute("DELETE FROM kg_entities WHERE tenant_id=%s", (TENANT,))


def _scalar(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> Any:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


def _ent(eid: str, etype: EntityType, nv: str, disp: str | None = None) -> KgEntity:
    return KgEntity(
        id=eid,
        tenant_id=TENANT,
        entity_type=etype,
        normalized_value=nv,
        display_name=disp or nv,
        metadata={"display_name_auto": True},
    )


def _insert_edge_sql(
    db: Database, eid: str, src: str, dst: str, pred: str, meta: dict[str, Any] | None = None
) -> None:
    import json

    with db.connection() as conn:
        conn.execute(
            "INSERT INTO kg_edges (id, tenant_id, src_entity_id, predicate, "
            "dst_entity_id, evidence_count, metadata) "
            "VALUES (%s,%s,%s,%s,%s,0,%s)",
            (eid, TENANT, src, pred, dst, json.dumps(meta or {})),
        )
        conn.execute(
            "INSERT INTO kg_edge_provenance (id, tenant_id, edge_id, "
            "document_id, chunk_id, evidence) "
            "VALUES (%s,%s,%s,%s,NULL,%s)",
            (uuid4().hex, TENANT, eid, "doc-test", f"evidence for {pred}"),
        )


def test_upsert_person_display_votes_manual_rename_and_self_loop_guard(
    kg_db: tuple[Database, PostgresKnowledgeGraphRepository],
) -> None:
    db, kg = kg_db
    e1 = _ent("p1", EntityType.PERSON, "viviana cotirlea", "Viviana Cotirlea")
    kg.upsert_entities([e1])
    # Two clean mentions -> votes 3; one later OCR typo mention -> still clean display wins.
    kg.upsert_entities([_ent("p1", EntityType.PERSON, "viviana cotirlea", "Viviana Cotirlea")])
    kg.upsert_entities([_ent("p1", EntityType.PERSON, "viviana cotirlea", "Viviana Cortirlea")])
    got = kg.get_entity(TENANT, "p1")
    assert got is not None and got.display_name == "Viviana Cotirlea"

    # Manual rename sets display_name_auto=false and must survive later auto upserts.
    kg.rename_entity(TENANT, "p1", "Vivi Cotirlea Custom")
    kg.upsert_entities([_ent("p1", EntityType.PERSON, "viviana cotirlea", "Other Name")])
    got2 = kg.get_entity(TENANT, "p1")
    assert got2 is not None and got2.display_name == "Vivi Cotirlea Custom"
    assert got2.metadata.get("display_name_auto") is False

    # Self-loop rejected in add_edges for both Postgres and provenance
    kg.add_edges(
        [
            KgEdge(
                id="self-e",
                tenant_id=TENANT,
                src_entity_id="p1",
                predicate="RELATED_TO",
                dst_entity_id="p1",
            )
        ],
        [],
    )
    assert all(e.src_entity_id != e.dst_entity_id for e in kg.edges_for_entity(TENANT, "p1"))


def test_connected_only_and_manual_family_pair_visibility(
    kg_db: tuple[Database, PostgresKnowledgeGraphRepository],
) -> None:
    db, kg = kg_db
    kg.upsert_entities(
        [
            _ent("pa", EntityType.PERSON, "anna adler", "Anna Adler"),
            _ent("pb", EntityType.PERSON, "beate berg", "Beate Berg"),
            _ent("pc", EntityType.PERSON, "carla cerny", "Carla Cerny"),
            _ent("org1", EntityType.ORG, "acme ag", "Acme AG"),
        ]
    )
    # pa <-> org1 edge (connected); pa <-> pb generic RELATED_TO (noise); pc isolated
    kg.add_edges(
        [
            KgEdge(
                id="e1",
                tenant_id=TENANT,
                src_entity_id="pa",
                predicate="EMPLOYED_BY",
                dst_entity_id="org1",
                evidence_count=1,
            ),
            KgEdge(
                id="e2",
                tenant_id=TENANT,
                src_entity_id="pa",
                predicate="RELATED_TO",
                dst_entity_id="pb",
                evidence_count=1,
            ),
        ],
        [],
    )
    all_rows = kg.list_entities_page(TENANT)
    assert {r.id for r in all_rows} == {"pa", "pb", "pc", "org1"}
    connected = kg.list_entities_page(TENANT, connected_only=True)
    assert {r.id for r in connected} == {"pa", "pb", "org1"}
    assert "pc" not in {r.id for r in connected}

    # Surname group for pa/pb ('adler' vs 'berg' different — use same surname)
    kg.upsert_entities(
        [
            _ent("m1", EntityType.PERSON, "lena cotirlea", "Lena Cotirlea"),
            _ent("m2", EntityType.PERSON, "mona cotirlea", "Mona Cotirlea"),
        ]
    )
    # Tag family_name metadata via clean upsert path (person_name_metadata sets it)
    with db.connection() as conn:
        for mid in ("m1", "m2"):
            conn.execute(
                "UPDATE kg_entities SET metadata = metadata || "
                '\'{"family_name": "Cotirlea"}\'::jsonb WHERE id=%s',
                (mid,),
            )
    # Auto non-manual RELATED_TO edge between m1 & m2 must NOT hide family pair
    kg.add_edges(
        [
            KgEdge(
                id="fam-auto",
                tenant_id=TENANT,
                src_entity_id="m1",
                predicate="RELATED_TO",
                dst_entity_id="m2",
            )
        ],
        [],
    )
    groups = kg.list_shared_surname_groups(TENANT)
    cot = next(g for g in groups if g.family_name == "Cotirlea")
    assert cot.hidden_pairs == []
    # Marking the link as manual family DOES hide the pair
    with db.connection() as conn:
        conn.execute(
            'UPDATE kg_edges SET metadata=\'{"source":"manual_family"}\'::jsonb '
            "WHERE id='fam-auto'"
        )
    groups2 = kg.list_shared_surname_groups(TENANT)
    cot2 = [g for g in groups2 if g.family_name == "Cotirlea"]
    assert not cot2 or len(cot2[0].hidden_pairs) >= 1


def test_backfill_dry_run_apply_and_idempotency(
    kg_db: tuple[Database, PostgresKnowledgeGraphRepository],
) -> None:
    db, kg = kg_db
    # Person with typo display_name but clean normalized_value + alias clean labels
    kg.upsert_entities(
        [
            _ent("viv", EntityType.PERSON, "viviana cotirlea", "Viviana Cortirlea"),
            _ent("dennis", EntityType.PERSON, "daniel dennis h a n g a", "Daniel Dennis H a n g a"),
            _ent("org-spaced", EntityType.ORG, "signal iduna gruppe", "Signal Iduna Gruppe"),
            _ent("org-glued", EntityType.ORG, "signalidunagruppe", "Signalidunagruppe"),
            _ent("org-other", EntityType.ORG, "stadtsparkasse", "Stadtsparkasse"),
            _ent("p-cust", EntityType.PERSON, "kunde person", "Kunde Person"),
            _ent("p-emp", EntityType.PERSON, "angestellt person", "Angestellt Person"),
            _ent("p-pat", EntityType.PERSON, "patient person", "Patient Person"),
        ]
    )
    # Override viv display to typo with auto true and family_name junk 'A' on dennis
    with db.connection() as conn:
        conn.execute("UPDATE kg_entities SET display_name='Viviana Cortirlea' WHERE id='viv'")
        conn.execute(
            "UPDATE kg_entities SET metadata = metadata || "
            "'{\"family_name\": \"A\"}'::jsonb WHERE id='dennis'"
        )
    # Clean alias surfaces feeding votes for Viviana Cotirlea
    with db.connection() as conn:
        for i in range(4):
            aid = f"alias-viv-{i}"
            conn.execute(
                "INSERT INTO kg_entities (id, tenant_id, entity_type, normalized_value, "
                "display_name, canonical_id, metadata) VALUES "
                "(%s,%s,'PERSON','viviana cotirlea','Viviana Cotirlea',%s,'{}'::jsonb)",
                (aid, TENANT, "viv"),
            )

    # Edge between the merged ORGs must collapse cleanly, never become a self-loop.
    _insert_edge_sql(db, "inter-org", "org-spaced", "org-glued", "CONTRACTS_WITH")
    # Seed self-loop, auto/manual RELATED_TO and 3 EMPLOYED_BY cases
    _insert_edge_sql(db, "sl1", "viv", "viv", "RESIDES_IN")
    _insert_edge_sql(db, "rn1", "dennis", "p-cust", "RELATED_TO")
    _insert_edge_sql(db, "mf1", "viv", "p-pat", "RELATED_TO", {"source": "manual_family"})
    _insert_edge_sql(db, "emp1", "p-emp", "org-other", "EMPLOYED_BY")
    with db.connection() as conn:
        conn.execute(
            "UPDATE kg_edge_provenance SET evidence='Max arbeitet bei Stadtsparkasse.' "
            "WHERE edge_id='emp1'"
        )
    _insert_edge_sql(db, "emp-cust", "p-cust", "org-spaced", "EMPLOYED_BY")
    with db.connection() as conn:
        conn.execute(
            "UPDATE kg_edge_provenance SET evidence='Kunde: Kunde Person' WHERE edge_id='emp-cust'"
        )
    _insert_edge_sql(db, "emp-bad", "viv", "org-glued", "EMPLOYED_BY")
    with db.connection() as conn:
        conn.execute(
            "UPDATE kg_edge_provenance SET evidence='Frau Cotirlea geb.17.09 Herberger & Kollegen' "
            "WHERE edge_id='emp-bad'"
        )

    kg.upsert_entities([_ent("mag", EntityType.PERSON, "magdalena cotirlea", "Cotarlea Magdalena")])
    with db.connection() as conn:
        conn.execute(
            "UPDATE kg_entities SET display_name='Cotarlea Magdalena', "
            "metadata=metadata || '{\"family_name\":\"Magdalena\"}'::jsonb WHERE id='mag'"
        )
    # Dry run must NOT write anything
    dry = run_kg_hygiene(db, apply=False, tenant_id=TENANT)
    assert dry["applied"] == 0
    assert dry["self_loops_deleted"] >= 1 and dry["related_to_noise_deleted"] >= 1
    assert dry["employed_by_reclassified_customer"] == 1 and dry["employed_by_dropped"] == 1
    assert dry["employed_by_kept"] == 1 and dry["org_folds_planned"] == 1
    with db.connection() as conn:
        assert _scalar(conn, "SELECT count(*) FROM kg_edges WHERE id='sl1'") == 1
        row_disp = _scalar(conn, "SELECT display_name FROM kg_entities WHERE id='viv'")
        assert row_disp == "Viviana Cortirlea"

    # Apply
    ap = run_kg_hygiene(db, apply=True, tenant_id=TENANT)
    assert ap["applied"] == 1
    with db.connection() as conn:
        assert _scalar(conn, "SELECT count(*) FROM kg_edges WHERE id='sl1'") == 0
        assert _scalar(conn, "SELECT count(*) FROM kg_edges WHERE id='rn1'") == 0
        assert _scalar(conn, "SELECT count(*) FROM kg_edges WHERE id='mf1'") == 1
        assert _scalar(conn, "SELECT count(*) FROM kg_edges WHERE id='emp1'") == 1
        assert _scalar(conn, "SELECT count(*) FROM kg_edges WHERE id='emp-bad'") == 0
        # reclassified to CUSTOMER_OF with new target id
        cust_target = canonical_edge_id(TENANT, "p-cust", "CUSTOMER_OF", "org-spaced")
        cust_n = _scalar(
            conn,
            "SELECT count(*) FROM kg_edges WHERE predicate='CUSTOMER_OF' "
            "AND src_entity_id='p-cust'",
        )
        assert cust_n == 1
        assert _scalar(conn, "SELECT count(*) FROM kg_edges WHERE id=%s", (cust_target,)) == 1
        glued_n = _scalar(
            conn,
            "SELECT count(*) FROM kg_entities WHERE id='org-glued' AND canonical_id='org-spaced'",
        )
        assert glued_n == 1
        ml_n = _scalar(
            conn,
            "SELECT count(*) FROM kg_entity_merge_log "
            "WHERE tenant_id=%s AND method='auto_org_exact'",
            (TENANT,),
        )
        assert ml_n == 1

    with db.connection() as conn:
        sl_left = _scalar(
            conn,
            "SELECT count(*) FROM kg_edges WHERE tenant_id=%s AND src_entity_id=dst_entity_id",
            (TENANT,),
        )
        assert sl_left == 0
    viv_row = kg.get_entity(TENANT, "viv")
    assert viv_row is not None and viv_row.display_name == "Viviana Cotirlea"
    mag_row = kg.get_entity(TENANT, "mag")
    assert mag_row is not None and mag_row.display_name == "Magdalena Cotirlea"
    assert mag_row.metadata.get("family_name") == "Cotirlea"
    dennis_row = kg.get_entity(TENANT, "dennis")
    assert dennis_row is not None and dennis_row.metadata.get("family_name") == "Hanga"

    # Second apply is idempotent — nothing left to clean/merge
    ap2 = run_kg_hygiene(db, apply=True, tenant_id=TENANT)
    assert ap2["self_loops_deleted"] == 0 and ap2["related_to_noise_deleted"] == 0
    assert ap2["employed_by_dropped"] == 0 and ap2["employed_by_reclassified_customer"] == 0
    assert ap2["org_folds_planned"] == 0
    assert ap2["person_display_changed"] == 0 and ap2["family_name_changed"] == 0
