"""KAG-3 (#970) Postgres integration: lineage-backed merge -> split restores mentions & edges."""

from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import (
    Document,
    DocumentEntity,
    DocumentStatus,
    EntityType,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    KgEntityMention,
)
from doktok_core.knowledge_graph.predicates import canonical_edge_id
from doktok_core.knowledge_graph.resolver import run_person_resolution
from doktok_storage_postgres import (
    Database,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresKnowledgeGraphRepository,
)

TENANT = "test-kg-lineage-970"


def _doc(db: Database, did: str) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=did,
            tenant_id=TENANT,
            sha256=(did + "b" * 64)[:64],
            original_filename=f"{did}.pdf",
            status=DocumentStatus.ACTIVE,
            storage_path=f"/tmp/{did}",
            created_at=datetime.now(UTC),
        )
    )


def test_pg_merge_split_lineage_restores_mentions_edges_and_support(db: Database) -> None:
    for did in ("d1", "d2", "d3"):
        _doc(db, did)
    entities = PostgresEntityRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)

    c = KgEntity(
        id="pc" + "0" * 30,
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="viviana cornelia cotirlea",
    )
    a = KgEntity(
        id="pa" + "0" * 30,
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="viviana cotirlea",
    )
    o = KgEntity(
        id="po" + "0" * 30, tenant_id=TENANT, entity_type=EntityType.ORG, normalized_value="allianz"
    )
    kg.upsert_entities([c, a, o])

    def add_m(doc_id: str, nid: str, val: str) -> str:
        row_id = f"m-{doc_id}-{nid[:4]}"
        entities.add_entities(
            [
                DocumentEntity(
                    id=row_id,
                    tenant_id=TENANT,
                    document_id=doc_id,
                    version_id="",
                    entity_text=val,
                    entity_type=EntityType.PERSON,
                    normalized_value=val,
                )
            ]
        )
        kg.replace_mentions_for_document(
            TENANT,
            doc_id,
            [
                KgEntityMention(
                    mention_id=row_id,
                    tenant_id=TENANT,
                    canonical_entity_id=nid,
                    document_id=doc_id,
                    entity_type=EntityType.PERSON,
                    normalized_value=val,
                )
            ],
        )
        return row_id

    mc = add_m("d1", c.id, c.normalized_value)
    ma1 = add_m("d2", a.id, a.normalized_value)
    ma2 = add_m("d3", a.id, a.normalized_value)

    ec_id = canonical_edge_id(TENANT, c.id, "INSURED_BY", o.id)
    edup_id = canonical_edge_id(TENANT, a.id, "INSURED_BY", o.id)
    kg.add_edges(
        [
            KgEdge(
                id=ec_id,
                tenant_id=TENANT,
                src_entity_id=c.id,
                predicate="INSURED_BY",
                dst_entity_id=o.id,
            ),
            KgEdge(
                id=edup_id,
                tenant_id=TENANT,
                src_entity_id=a.id,
                predicate="INSURED_BY",
                dst_entity_id=o.id,
            ),
        ],
        [
            KgEdgeProvenance(
                id="prov-c-1", tenant_id=TENANT, edge_id=ec_id, document_id="d1", evidence="c"
            ),
            KgEdgeProvenance(
                id="prov-a-1", tenant_id=TENANT, edge_id=edup_id, document_id="d2", evidence="a"
            ),
        ],
    )

    support_before = kg.node_support_counts(TENANT)
    assert support_before.get(a.id, (0, 0))[0] == 2

    assert kg.merge_entities(TENANT, c.id, a.id, method="manual")
    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, c.id)} == {mc, ma1, ma2}
    merged_edges = kg.edges_for_entity(TENANT, c.id)
    assert len(merged_edges) == 1 and merged_edges[0].evidence_count == 2

    assert kg.split_entity(TENANT, a.id)
    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, a.id)} == {ma1, ma2}
    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, c.id)} == {mc}
    assert len(kg.edges_for_entity(TENANT, c.id)) == 1
    a_edges = kg.edges_for_entity(TENANT, a.id)
    assert len(a_edges) == 1 and a_edges[0].id == edup_id and a_edges[0].evidence_count == 1
    after = kg.node_support_counts(TENANT)
    assert after[a.id] == support_before[a.id]
    assert after[c.id] == support_before[c.id]


def test_pg_resolver_runner_apply_and_second_run_zero(db: Database) -> None:
    for did in ("d1", "d2", "d3"):
        _doc(db, did)
    kg = PostgresKnowledgeGraphRepository(db)
    nodes = [
        KgEntity(
            id=f"r-{i:03d}" + "0" * 29,
            tenant_id=TENANT,
            entity_type=EntityType.PERSON,
            normalized_value=v,
        )
        for i, v in enumerate(
            [
                "viviana-cornelia cotirlea",
                "frau viviana cotirlea",
                "cotirlea viviana-corne1ia",
                "magdalena cotirlea",
            ]
        )
    ]
    kg.upsert_entities(nodes)
    dry = run_person_resolution(kg, TENANT, apply=False)
    assert dry.merged_count >= 1
    applied = run_person_resolution(kg, TENANT, apply=True)
    assert applied.merged_count >= 1
    assert run_person_resolution(kg, TENANT, apply=True).merged_count == 0
    canon_node = next(
        n for n in kg.list_entities(TENANT) if n.normalized_value == "viviana-cornelia cotirlea"
    )
    assert canon_node.display_name == "Viviana Cornelia Cotirlea"  # plain-space label (#1061)


def test_pg_unite_entities_single_tx_merge_and_rollback(db: Database) -> None:
    for did in ("d1", "d2", "d3"):
        _doc(db, did)
    entities = PostgresEntityRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)
    c = KgEntity(
        id="uc" + "0" * 30,
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="viviana cornelia cotirlea",
    )
    a1 = KgEntity(
        id="ua1" + "0" * 29,
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="frau viviana cotirlea",
    )
    a2 = KgEntity(
        id="ua2" + "0" * 29,
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="vivianacotirlea",
    )
    kg.upsert_entities([c, a1, a2])
    for doc_id, node_id, val in (
        ("d1", c.id, c.normalized_value),
        ("d2", a1.id, a1.normalized_value),
        ("d3", a2.id, a2.normalized_value),
    ):
        row_id = f"u-{doc_id}"
        entities.add_entities(
            [
                DocumentEntity(
                    id=row_id,
                    tenant_id=TENANT,
                    document_id=doc_id,
                    version_id="",
                    entity_text=val,
                    entity_type=EntityType.PERSON,
                    normalized_value=val,
                )
            ]
        )
        kg.replace_mentions_for_document(
            TENANT,
            doc_id,
            [
                KgEntityMention(
                    mention_id=row_id,
                    tenant_id=TENANT,
                    canonical_entity_id=node_id,
                    document_id=doc_id,
                    entity_type=EntityType.PERSON,
                    normalized_value=val,
                )
            ],
        )

    n = kg.unite_entities(
        TENANT,
        c.id,
        [a1.id, a2.id],
        display_name="Viviana (Cornelia) Cotirlea",
        actor="tester",
    )
    assert n == 2
    got = kg.get_entity(TENANT, c.id)
    assert got is not None and got.display_name == "Viviana (Cornelia) Cotirlea"
    assert kg.get_entity(TENANT, a1.id).id == c.id  # type: ignore[union-attr]
    assert kg.get_entity(TENANT, a2.id).id == c.id  # type: ignore[union-attr]
    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, c.id)} == {
        "u-d1",
        "u-d2",
        "u-d3",
    }
    assert kg.unite_entities(TENANT, c.id, [a1.id, a2.id]) == 0
    assert kg.split_entity(TENANT, a1.id)
    assert kg.get_entity(TENANT, a1.id).id == a1.id  # type: ignore[union-attr]
    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, a1.id)} == {"u-d2"}
