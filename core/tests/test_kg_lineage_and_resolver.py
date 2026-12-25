from __future__ import annotations

from doktok_contracts.schemas import (
    EntityType,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    KgEntityMention,
)
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.resolver import (
    plan_person_merges,
    run_person_resolution,
)

TENANT = "t-lineage"


def _n(nid: str, val: str, etype: EntityType = EntityType.PERSON) -> KgEntity:
    return KgEntity(id=nid, tenant_id=TENANT, entity_type=etype, normalized_value=val)


def _m(mid: str, eid: str, doc: str, val: str) -> KgEntityMention:
    return KgEntityMention(
        mention_id=mid,
        tenant_id=TENANT,
        canonical_entity_id=eid,
        document_id=doc,
        entity_type=EntityType.PERSON,
        normalized_value=val,
    )


def test_merge_then_split_restores_mentions_edges_provenance_and_chains() -> None:
    from doktok_core.knowledge_graph.predicates import canonical_edge_id

    kg = InMemoryKnowledgeGraphRepository()
    c = _n("c", "viviana cornelia cotirlea")
    a = _n("a", "viviana cotirlea")
    b = _n("b", "frau viviana cotirlea")
    o = _n("o", "allianz", EntityType.ORG)
    kg.upsert_entities([c, a, b, o])
    kg.replace_mentions_for_document(TENANT, "d1", [_m("m-c", c.id, "d1", c.normalized_value)])
    kg.replace_mentions_for_document(TENANT, "d2", [_m("m-a1", a.id, "d2", a.normalized_value)])
    kg.replace_mentions_for_document(TENANT, "d3", [_m("m-a2", a.id, "d3", a.normalized_value)])
    kg._entities[b.id] = b.model_copy(update={"canonical_id": a.id})
    kg._aliases[(TENANT, "PERSON", b.normalized_value)] = a.id

    ec_id = canonical_edge_id(TENANT, c.id, "INSURED_BY", o.id)
    edup_id = canonical_edge_id(TENANT, a.id, "INSURED_BY", o.id)
    e_extra_id = canonical_edge_id(TENANT, a.id, "BANKS_WITH", o.id)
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
            KgEdge(
                id=e_extra_id,
                tenant_id=TENANT,
                src_entity_id=a.id,
                predicate="BANKS_WITH",
                dst_entity_id=o.id,
            ),
        ],
        [
            KgEdgeProvenance(
                id="pc", tenant_id=TENANT, edge_id=ec_id, document_id="d1", evidence="c"
            ),
            KgEdgeProvenance(
                id="pa1", tenant_id=TENANT, edge_id=edup_id, document_id="d2", evidence="a"
            ),
            KgEdgeProvenance(
                id="pa2", tenant_id=TENANT, edge_id=e_extra_id, document_id="d3", evidence="a2"
            ),
        ],
    )

    assert kg.merge_entities(TENANT, c.id, a.id, method="token_subset", score=0.85)
    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, c.id)} == {"m-c", "m-a1", "m-a2"}
    assert kg._edges[ec_id].evidence_count == 2
    assert kg._entities[b.id].canonical_id == c.id

    assert kg.split_entity(TENANT, a.id)

    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, a.id)} == {"m-a1", "m-a2"}
    assert {m.mention_id for m in kg.mentions_for_entity(TENANT, c.id)} == {"m-c"}

    assert ec_id in kg._edges and kg._edges[ec_id].evidence_count == 1
    assert {p.id for p in kg._provenance.values() if p.edge_id == ec_id} == {"pc"}
    assert edup_id in kg._edges and kg._edges[edup_id].evidence_count == 1
    assert {p.id for p in kg._provenance.values() if p.edge_id == edup_id} == {"pa1"}
    assert e_extra_id in kg._edges and kg._edges[e_extra_id].evidence_count == 1

    assert kg._entities[b.id].canonical_id == a.id
    assert kg.alias_map(TENANT)[("PERSON", b.normalized_value)] == a.id


def _cotirlea_seed() -> tuple[list[KgEntity], dict[str, tuple[int, int]]]:
    names = [
        ("canon", "viviana-cornelia cotirlea"),
        ("v1", "frau viviana cotirlea"),
        ("v2", "cotirleaviviana"),
        ("v3", "cotirlea viviana-corne1ia"),
        ("v4", "cotirlea viviana-vornolia"),
        ("mag", "magdalena cotirlea"),
        ("bare", "cotirlea"),
    ]
    nodes = [_n(nid, val) for nid, val in names]
    support = {nid: (100 if nid == "canon" else 1, 50 if nid == "canon" else 1) for nid, _ in names}
    return nodes, support


def test_planner_tier_a_folds_clean_variants_into_viviana_not_magdalena() -> None:
    nodes, support = _cotirlea_seed()
    plan = plan_person_merges(nodes, support)
    targets = {a.alias_id: a.canonical_id for a in plan.actions}
    assert targets.get("v1") == "canon"
    assert targets.get("v2") == "canon"
    assert targets.get("v3") == "canon"
    assert "mag" not in targets and targets.get("mag") != "canon"
    assert "bare" not in targets
    assert all(t != "bare" for t in targets.values())
    # Magdalena alias stays untouched; v4 (vornolia) is Tier B review (not in deterministic plan).
    assert "v4" not in targets


def test_runner_dry_run_does_not_write_apply_is_idempotent_and_rejected_pairs_skipped() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    nodes, _ = _cotirlea_seed()
    kg.upsert_entities(nodes)

    dry = run_person_resolution(kg, TENANT, apply=False)
    assert dry.merged_count >= 3
    assert all(n.canonical_id is None for n in kg.list_entities(TENANT))  # dry-run wrote nothing

    first = run_person_resolution(kg, TENANT, apply=True)
    assert first.merged_count >= 3
    second = run_person_resolution(kg, TENANT, apply=True)
    assert second.merged_count == 0  # idempotent second run

    # Rejected pair never auto-merged into its canonical root.
    kg2 = InMemoryKnowledgeGraphRepository()
    kg2.upsert_entities(nodes)
    from doktok_core.knowledge_graph.entity_resolution import merge_adjudication_pair_key

    pk = merge_adjudication_pair_key("frau viviana cotirlea", "viviana-cornelia cotirlea")
    kg2.reject_merge(TENANT, pk)
    canon_id = next(n.id for n in nodes if n.normalized_value == "viviana-cornelia cotirlea")
    frau_id = next(n.id for n in nodes if n.normalized_value == "frau viviana cotirlea")
    only2 = [n for n in nodes if n.id in {canon_id, frau_id}]
    plan_iso = plan_person_merges(only2, {}, rejected_keys={pk})
    assert plan_iso.actions == ()
    assert plan_iso.clusters == ()
