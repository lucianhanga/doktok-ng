from __future__ import annotations

from doktok_contracts.schemas import EntityType, KgEdge, KgEntity
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.predicates import canonical_edge_id

TENANT = "t-nbh989"


def build_star_plus_cross_edges(kg: InMemoryKnowledgeGraphRepository) -> None:
    hub = KgEntity(
        id="hub", tenant_id=TENANT, entity_type=EntityType.PERSON, normalized_value="lucian hanga"
    )
    nodes = [hub]
    edges: list[KgEdge] = []
    # 75 direct star edges with low evidence_count=1
    for i in range(75):
        nid = f"n-{i:03d}"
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
    # 40 cross edges between neighbors with HIGH evidence_count=5

    for i in range(40):
        a, b = f"n-{i:03d}", f"n-{i + 1:03d}"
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
    kg.add_edges(edges, [])


def test_neighborhood_prioritizes_star_edges_over_cross_edges_and_default_250() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    build_star_plus_cross_edges(kg)

    # Default limit (now 250) returns every incident edge (75 star + 40 cross = 115).
    edges_default, _ = kg.neighborhood(TENANT, ["hub"], hops=1)
    assert len(edges_default) == 115
    star_default = [
        e for e in edges_default if e.src_entity_id == "hub" or e.dst_entity_id == "hub"
    ]
    assert len(star_default) == 75

    # Even with a tighter explicit limit=80 (<115 cross+star), ALL 75 star edges win first.
    edges_80, _ = kg.neighborhood(TENANT, ["hub"], hops=1, edge_limit=80)
    assert len(edges_80) == 80
    star_80 = [e for e in edges_80 if e.src_entity_id == "hub" or e.dst_entity_id == "hub"]
    assert len(star_80) == 75
    neighbor_ids = {e.dst_entity_id for e in star_80 if e.src_entity_id == "hub"} | {
        e.src_entity_id for e in star_80 if e.dst_entity_id == "hub"
    }
    assert len(neighbor_ids) == 75
