"""#989 Postgres integration: star-edge priority and canonical root seeding."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

from doktok_api.dependencies import Tenant
from doktok_api.routers.entities import get_kg_neighborhood
from doktok_contracts.schemas import EntityType, KgEdge, KgEntity
from doktok_core.knowledge_graph.predicates import canonical_edge_id
from doktok_storage_postgres import Database, PostgresKnowledgeGraphRepository

TENANT = "test-kg-nbh-989"


def test_pg_neighborhood_star_priority_and_alias_id_seed(db: Database) -> None:
    kg = PostgresKnowledgeGraphRepository(db)
    hub = KgEntity(
        id="hub989",
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="lucian hanga",
    )
    alias = KgEntity(
        id="alias989",
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="lucianhanga",
        canonical_id=hub.id,
    )
    nodes = [hub]
    edges: list[KgEdge] = []
    for i in range(75):
        nid = f"n989-{i:03d}"
        nodes.append(
            KgEntity(
                id=nid, tenant_id=TENANT, entity_type=EntityType.ORG, normalized_value=f"org {i}"
            )
        )
        eid = canonical_edge_id(TENANT, hub.id, "INSURED_BY", nid)
        edges.append(
            KgEdge(
                id=eid,
                tenant_id=TENANT,
                src_entity_id=hub.id,
                predicate="INSURED_BY",
                dst_entity_id=nid,
                evidence_count=1,
            )
        )
    for i in range(40):
        a, b = f"n989-{i:03d}", f"n989-{i + 1:03d}"
        eid = canonical_edge_id(TENANT, a, "RELATED_TO", b)
        edges.append(
            KgEdge(
                id=eid,
                tenant_id=TENANT,
                src_entity_id=a,
                predicate="RELATED_TO",
                dst_entity_id=b,
                evidence_count=5,
            )
        )

    kg.upsert_entities(nodes)
    kg.upsert_entities([alias])
    # Insert edges before merging alias into hub (router test then uses merged alias id).
    kg.add_edges(edges, [])

    # 1) Repository SQL prioritizes direct star edges before cross edges at tight limit.
    edges_80, _ = kg.neighborhood(TENANT, [hub.id], hops=1, edge_limit=80)
    star_80 = [e for e in edges_80 if hub.id in (e.src_entity_id, e.dst_entity_id)]
    assert len(star_80) == 75

    # Default limit returns whole subgraph (115 edges).
    edges_default, _ = kg.neighborhood(TENANT, [hub.id], hops=1)
    assert len(edges_default) == 115

    # 2) Router resolves merged alias id to root and seeds traversal with focus.id.
    assert kg.merge_entities(TENANT, hub.id, alias.id, method="manual")
    tenant = cast(Tenant, SimpleNamespace(tenant_id=TENANT))
    nb = get_kg_neighborhood(
        tenant=tenant,
        kg=kg,
        entity_id=alias.id,  # request via merged alias id
        hops=1,
        edge_limit=250,
    )
    assert nb.focus.id == hub.id
    star_nb = [e for e in nb.edges if hub.id in (e.src_entity_id, e.dst_entity_id)]
    assert len(star_nb) == 75
    returned_ids = {n.id for n in nb.nodes}
    assert hub.id in returned_ids
    for e in nb.edges:
        assert e.src_entity_id in returned_ids and e.dst_entity_id in returned_ids
