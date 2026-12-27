"""Integration tests for the Postgres knowledge-graph repository + EntityGraphFeature (KAG P1+P2).

Runs against a real database; the ``db`` fixture skips automatically when none is reachable and only
ever touches ``test*`` tenants.
"""

from __future__ import annotations

import uuid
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
from doktok_core.features.processors import EntityGraphFeature
from doktok_core.knowledge_graph.predicates import canonical_edge_id, family_pair_key
from doktok_core.knowledge_graph.resolve import canonical_entity_id
from doktok_storage_postgres import (
    Database,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresKnowledgeGraphRepository,
)

TENANT = "test-kg"
TENANT_B = "test-kg-b"


def _add_document(db: Database, tenant: str, document_id: str) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=document_id,
            tenant_id=tenant,
            sha256=(document_id + "a" * 64)[:64],
            original_filename=f"{document_id}.pdf",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )


def _add_mention(
    db: Database, tenant: str, document_id: str, entity_type: EntityType, value: str
) -> None:
    PostgresEntityRepository(db).add_entities(
        [
            DocumentEntity(
                id=uuid.uuid4().hex,
                tenant_id=tenant,
                document_id=document_id,
                version_id="",
                entity_text=value,
                entity_type=entity_type,
                normalized_value=value,
            )
        ]
    )


def test_cross_document_merge_and_idempotent_reprocess(db: Database) -> None:
    _add_document(db, TENANT, "d1")
    _add_document(db, TENANT, "d2")
    _add_mention(db, TENANT, "d1", EntityType.PERSON, "Ada Lovelace")
    _add_mention(db, TENANT, "d2", EntityType.PERSON, "Ada Lovelace")
    _add_mention(db, TENANT, "d2", EntityType.ORG, "Analytical Engine Co")

    kg = PostgresKnowledgeGraphRepository(db)
    feature = EntityGraphFeature(PostgresEntityRepository(db), kg)
    feature.process(TENANT, "d1")
    feature.process(TENANT, "d2")

    assert kg.entity_count(TENANT) == 2  # one shared PERSON + one ORG
    person = canonical_entity_id(TENANT, EntityType.PERSON.value, "Ada Lovelace")
    node = kg.get_entity(TENANT, person)
    assert node is not None and node.normalized_value == "Ada Lovelace"
    assert {m.document_id for m in kg.mentions_for_entity(TENANT, person)} == {"d1", "d2"}

    # Re-running both documents must not duplicate nodes or mentions.
    feature.process(TENANT, "d1")
    feature.process(TENANT, "d2")
    assert kg.entity_count(TENANT) == 2
    assert len(kg.mentions_for_entity(TENANT, person)) == 2


def test_tenant_isolation(db: Database) -> None:
    _add_document(db, TENANT, "d1")
    _add_document(db, TENANT_B, "d2")
    _add_mention(db, TENANT, "d1", EntityType.PERSON, "Grace Hopper")
    _add_mention(db, TENANT_B, "d2", EntityType.PERSON, "Grace Hopper")

    kg = PostgresKnowledgeGraphRepository(db)
    feature = EntityGraphFeature(PostgresEntityRepository(db), kg)
    feature.process(TENANT, "d1")
    feature.process(TENANT_B, "d2")

    a_id = canonical_entity_id(TENANT, EntityType.PERSON.value, "Grace Hopper")
    b_id = canonical_entity_id(TENANT_B, EntityType.PERSON.value, "Grace Hopper")
    assert a_id != b_id
    assert kg.get_entity(TENANT, b_id) is None  # cannot read tenant B's node as tenant A
    assert kg.get_entity(TENANT_B, a_id) is None
    assert kg.entity_count(TENANT) == 1
    assert kg.entity_count(TENANT_B) == 1


def test_document_delete_cascades_mentions(db: Database) -> None:
    _add_document(db, TENANT, "d1")
    _add_mention(db, TENANT, "d1", EntityType.PERSON, "Alan Turing")

    kg = PostgresKnowledgeGraphRepository(db)
    feature = EntityGraphFeature(PostgresEntityRepository(db), kg)
    feature.process(TENANT, "d1")
    assert len(kg.mentions_for_document(TENANT, "d1")) == 1

    # Deleting the document cascades documents -> document_entities -> kg_entity_mentions.
    PostgresDocumentRepository(db).delete(TENANT, "d1")
    assert kg.mentions_for_document(TENANT, "d1") == []


# =============================== Phase 2: edges ================================


def _make_edge(tenant: str, src_id: str, dst_id: str, predicate: str = "EMPLOYED_BY") -> KgEdge:
    edge_id = canonical_edge_id(tenant, src_id, predicate, dst_id)
    return KgEdge(
        id=edge_id,
        tenant_id=tenant,
        src_entity_id=src_id,
        predicate=predicate,
        dst_entity_id=dst_id,
    )


def _make_prov(
    tenant: str, edge_id: str, doc_id: str, evidence: str = "some text"
) -> KgEdgeProvenance:
    return KgEdgeProvenance(
        id=uuid.uuid4().hex,
        tenant_id=tenant,
        edge_id=edge_id,
        document_id=doc_id,
        evidence=evidence,
    )


def _ensure_entity_nodes(db: Database, tenant: str, doc_id: str) -> tuple[str, str]:
    """Insert PERSON 'p1' + ORG 'o1' nodes via EntityGraphFeature; return (person_id, org_id)."""
    _add_mention(db, tenant, doc_id, EntityType.PERSON, "p1")
    _add_mention(db, tenant, doc_id, EntityType.ORG, "o1")
    kg = PostgresKnowledgeGraphRepository(db)
    EntityGraphFeature(PostgresEntityRepository(db), kg).process(tenant, doc_id)
    return (
        canonical_entity_id(tenant, EntityType.PERSON.value, "p1"),
        canonical_entity_id(tenant, EntityType.ORG.value, "o1"),
    )


def test_edge_replace_and_idempotent(db: Database) -> None:
    """Insert edges for a document; re-running produces the same edge count."""
    _add_document(db, TENANT, "d1")
    person_id, org_id = _ensure_entity_nodes(db, TENANT, "d1")

    kg = PostgresKnowledgeGraphRepository(db)
    edge = _make_edge(TENANT, person_id, org_id)
    prov = _make_prov(TENANT, edge.id, "d1")

    kg.replace_edges_for_document(TENANT, "d1", [edge], [prov])
    assert kg.edge_count(TENANT) == 1

    # Re-run: idempotent
    kg.replace_edges_for_document(TENANT, "d1", [edge], [_make_prov(TENANT, edge.id, "d1")])
    assert kg.edge_count(TENANT) == 1


def test_edge_evidence_count_tracks_provenance(db: Database) -> None:
    """Two documents contributing the same edge -> evidence_count=2; remove one -> count=1."""
    _add_document(db, TENANT, "d1")
    _add_document(db, TENANT, "d2")
    person_id, org_id = _ensure_entity_nodes(db, TENANT, "d1")
    # d2 also needs the entity rows (EntityGraphFeature only processes one doc at a time)
    _add_mention(db, TENANT, "d2", EntityType.PERSON, "p1")
    _add_mention(db, TENANT, "d2", EntityType.ORG, "o1")
    kg_repo = PostgresKnowledgeGraphRepository(db)
    EntityGraphFeature(PostgresEntityRepository(db), kg_repo).process(TENANT, "d2")

    kg = PostgresKnowledgeGraphRepository(db)
    edge = _make_edge(TENANT, person_id, org_id)
    prov1 = _make_prov(TENANT, edge.id, "d1", "doc 1 evidence")
    prov2 = _make_prov(TENANT, edge.id, "d2", "doc 2 evidence")

    kg.replace_edges_for_document(TENANT, "d1", [edge], [prov1])
    kg.replace_edges_for_document(TENANT, "d2", [edge], [prov2])

    edges = kg.edges_for_entity(TENANT, person_id)
    assert len(edges) == 1
    assert edges[0].evidence_count == 2

    # Remove d2's contribution
    kg.replace_edges_for_document(TENANT, "d2", [], [])
    edges = kg.edges_for_entity(TENANT, person_id)
    assert len(edges) == 1
    assert edges[0].evidence_count == 1


def test_edge_prune_on_zero_evidence(db: Database) -> None:
    """After removing all provenance, the edge row is deleted."""
    _add_document(db, TENANT, "d1")
    person_id, org_id = _ensure_entity_nodes(db, TENANT, "d1")

    kg = PostgresKnowledgeGraphRepository(db)
    edge = _make_edge(TENANT, person_id, org_id)
    prov = _make_prov(TENANT, edge.id, "d1")

    kg.replace_edges_for_document(TENANT, "d1", [edge], [prov])
    assert kg.edge_count(TENANT) == 1

    # Remove the only provenance -> edge should be pruned
    kg.replace_edges_for_document(TENANT, "d1", [], [])
    assert kg.edge_count(TENANT) == 0


def test_edge_tenant_isolation(db: Database) -> None:
    """Edges from two tenants are separate and cannot cross-read."""
    _add_document(db, TENANT, "d1")
    _add_document(db, TENANT_B, "d2")
    person_a, org_a = _ensure_entity_nodes(db, TENANT, "d1")
    _add_mention(db, TENANT_B, "d2", EntityType.PERSON, "p1")
    _add_mention(db, TENANT_B, "d2", EntityType.ORG, "o1")
    kg_repo = PostgresKnowledgeGraphRepository(db)
    EntityGraphFeature(PostgresEntityRepository(db), kg_repo).process(TENANT_B, "d2")
    person_b = canonical_entity_id(TENANT_B, EntityType.PERSON.value, "p1")
    org_b = canonical_entity_id(TENANT_B, EntityType.ORG.value, "o1")

    kg = PostgresKnowledgeGraphRepository(db)
    edge_a = _make_edge(TENANT, person_a, org_a)
    edge_b = _make_edge(TENANT_B, person_b, org_b)

    kg.replace_edges_for_document(TENANT, "d1", [edge_a], [_make_prov(TENANT, edge_a.id, "d1")])
    kg.replace_edges_for_document(TENANT_B, "d2", [edge_b], [_make_prov(TENANT_B, edge_b.id, "d2")])

    assert kg.edge_count(TENANT) == 1
    assert kg.edge_count(TENANT_B) == 1
    # Cannot see the other tenant's edges
    assert kg.edges_for_entity(TENANT, person_b) == []
    assert kg.edges_for_entity(TENANT_B, person_a) == []


def test_reject_merge_persists_and_is_idempotent(db: Database) -> None:
    """reject_merge stores a pair key; rejected_pair_keys reads it back, tenant-scoped (#530)."""
    kg = PostgresKnowledgeGraphRepository(db)
    assert kg.rejected_pair_keys(TENANT) == set()
    kg.reject_merge(TENANT, "pair-a")
    kg.reject_merge(TENANT, "pair-a")  # idempotent: no duplicate, no error
    kg.reject_merge(TENANT, "pair-b")
    kg.reject_merge(TENANT_B, "pair-c")  # other tenant, must not leak
    assert kg.rejected_pair_keys(TENANT) == {"pair-a", "pair-b"}
    assert kg.rejected_pair_keys(TENANT_B) == {"pair-c"}


TENANT_514 = "test-kg-514"


def _person_nodes_with_value(db: Database, tenant: str, normalized_value: str) -> list[str]:
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT id FROM kg_entities "
            "WHERE tenant_id=%s AND entity_type='PERSON' AND normalized_value=%s",
            (tenant, normalized_value),
        ).fetchall()
    return [row[0] for row in rows]


def test_reprocess_over_legacy_unsorted_node_does_not_crash_and_converges(db: Database) -> None:
    """#514 regression: a KG reprocess must not crash on a pre-#508 node that stored the same
    (unsorted) normalized_value under a different id, and must converge onto the sorted-key
    canonical - the dropped UNIQUE(tenant, type, normalized_value) constraint made the second
    INSERT collide with the legacy row even though the ids differ."""
    _add_document(db, TENANT_514, "d514")
    _add_mention(db, TENANT_514, "d514", EntityType.PERSON, "Viviana Cornelia Cotirlea")
    entities = PostgresEntityRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)

    raw = "Viviana Cornelia Cotirlea"
    sorted_id = canonical_entity_id(TENANT_514, "PERSON", raw)
    # A node minted before #508: identity derived from the raw (unsorted) value, so its id differs
    # from today's token-sorted-key id while it stores the very same normalized_value.
    legacy_id = uuid.uuid4().hex
    assert legacy_id != sorted_id
    kg.upsert_entities(
        [
            KgEntity(
                id=legacy_id,
                tenant_id=TENANT_514,
                entity_type=EntityType.PERSON,
                normalized_value=raw,
            )
        ]
    )
    # The document's mention currently resolves to that legacy node (the pre-fix state on disk).
    mention = entities.list_for_document(TENANT_514, "d514")[0]
    kg.replace_mentions_for_document(
        TENANT_514,
        "d514",
        [
            KgEntityMention(
                mention_id=mention.id,
                tenant_id=TENANT_514,
                canonical_entity_id=legacy_id,
                document_id="d514",
                chunk_id=None,
                entity_type=EntityType.PERSON,
                normalized_value=raw,
            )
        ],
    )

    # Reprocess with the current code. Before #514's fix this raised a UniqueViolation on the
    # legacy normalized_value; now it succeeds and converges.
    EntityGraphFeature(entities, kg).process(TENANT_514, "d514")

    # The mention resolves to the sorted-key canonical; the orphaned legacy node is pruned; and
    # exactly one PERSON node carries this normalized_value (no lingering duplicate).
    assert kg.get_entity(TENANT_514, sorted_id) is not None
    assert kg.get_entity(TENANT_514, legacy_id) is None
    assert _person_nodes_with_value(db, TENANT_514, raw) == [sorted_id]


TENANT_531 = "test-kg-531"


def test_reprocess_populates_person_name_parts_on_existing_node(db: Database) -> None:
    """#531: reprocessing a PERSON must populate given/middle/family metadata, including onto a
    node that predates the feature (metadata is merged, not left untouched)."""
    _add_document(db, TENANT_531, "d531")
    _add_mention(db, TENANT_531, "d531", EntityType.PERSON, "Lucian Cosmin Hanga")
    entities = PostgresEntityRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)

    sorted_id = canonical_entity_id(TENANT_531, "PERSON", "Lucian Cosmin Hanga")
    # A node that already exists with unrelated metadata and NO name parts (the pre-#531 state).
    kg.upsert_entities(
        [
            KgEntity(
                id=sorted_id,
                tenant_id=TENANT_531,
                entity_type=EntityType.PERSON,
                normalized_value="Lucian Cosmin Hanga",
                metadata={"seen_before": True},
            )
        ]
    )

    EntityGraphFeature(entities, kg).process(TENANT_531, "d531")

    node = kg.get_entity(TENANT_531, sorted_id)
    assert node is not None
    # Name parts populated by the reprocess...
    assert node.metadata["family_name"] == "Hanga"
    assert node.metadata["given_name"] == "Lucian"
    assert node.metadata["middle_names"] == ["Cosmin"]
    # ...while the pre-existing metadata key is preserved (merge, not overwrite).
    assert node.metadata["seen_before"] is True


def test_reprocess_leaves_non_person_metadata_empty(db: Database) -> None:
    """An ORG node gets no name-part metadata - parsing is PERSON-only."""
    _add_document(db, TENANT_531, "d531org")
    _add_mention(db, TENANT_531, "d531org", EntityType.ORG, "Analytical Engine Co")
    entities = PostgresEntityRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)

    EntityGraphFeature(entities, kg).process(TENANT_531, "d531org")

    org_id = canonical_entity_id(TENANT_531, "ORG", "Analytical Engine Co")
    node = kg.get_entity(TENANT_531, org_id)
    assert node is not None
    assert "family_name" not in node.metadata


TENANT_532 = "test-kg-532"


def _person_node(tenant: str, name: str, family: str) -> KgEntity:
    return KgEntity(
        id=canonical_entity_id(tenant, "PERSON", name),
        tenant_id=tenant,
        entity_type=EntityType.PERSON,
        normalized_value=name,
        metadata={"family_name": family},
    )


def test_shared_surname_groups_only_returns_shared_families(db: Database) -> None:
    """#532: canonical PERSON nodes are grouped by family_name (case-insensitive), and a surname
    held by only one node is not a group."""
    kg = PostgresKnowledgeGraphRepository(db)
    kg.upsert_entities(
        [
            _person_node(TENANT_532, "Lucian Cosmin Hanga", "Hanga"),
            _person_node(TENANT_532, "Daniel Dennis Hanga", "Hanga"),
            _person_node(TENANT_532, "Ana Maria Hanga", "hanga"),  # case-insensitive -> same bucket
            _person_node(TENANT_532, "Angela Merkel", "Merkel"),  # singleton -> excluded
        ]
    )

    groups = kg.list_shared_surname_groups(TENANT_532)

    assert len(groups) == 1
    group = groups[0]
    assert group.family_name.lower() == "hanga"
    assert sorted(m.normalized_value for m in group.members) == [
        "Ana Maria Hanga",
        "Daniel Dennis Hanga",
        "Lucian Cosmin Hanga",
    ]


def test_shared_surname_groups_ignore_aliases_and_missing_family(db: Database) -> None:
    """A merged alias node and a node with no parsed family_name never appear in a group."""
    kg = PostgresKnowledgeGraphRepository(db)
    canonical = _person_node(TENANT_532, "Maria Ionescu", "Ionescu")
    other = _person_node(TENANT_532, "Ion Ionescu", "Ionescu")
    no_family = KgEntity(
        id=canonical_entity_id(TENANT_532, "PERSON", "Madonna"),
        tenant_id=TENANT_532,
        entity_type=EntityType.PERSON,
        normalized_value="Madonna",
        metadata={},  # single-token, no surname parsed
    )
    kg.upsert_entities([canonical, other, no_family])
    # Fold `other` into `canonical`: an alias node must drop out of the grouping.
    kg.merge_entities(TENANT_532, canonical.id, other.id, method="manual", actor="test")

    groups = {g.family_name.lower(): g for g in kg.list_shared_surname_groups(TENANT_532)}

    # Only one Ionescu node remains canonical -> no longer a shared-surname group.
    assert "ionescu" not in groups
    assert "" not in groups


TENANT_608 = "test-kg-608"


def _link_related(db: Database, tenant: str, a: str, b: str) -> None:
    kg = PostgresKnowledgeGraphRepository(db)
    eid = canonical_edge_id(tenant, a, "RELATED_TO", b)
    kg.add_edges(
        [
            KgEdge(
                id=eid,
                tenant_id=tenant,
                src_entity_id=a,
                predicate="RELATED_TO",
                dst_entity_id=b,
            )
        ],
        [
            KgEdgeProvenance(
                id=uuid.uuid4().hex,
                tenant_id=tenant,
                edge_id=eid,
                document_id="manual",
                chunk_id=None,
                evidence="test",
            )
        ],
    )


def test_shared_surname_hidden_pairs_reflect_links_and_dismissals(db: Database) -> None:
    """Only manual family links and dismissals hide pairs (#1128); auto RELATED_TO does not."""
    kg = PostgresKnowledgeGraphRepository(db)
    a = _person_node(TENANT_608, "Ana Hanga", "Hanga")
    b = _person_node(TENANT_608, "Bea Hanga", "Hanga")
    c = _person_node(TENANT_608, "Cara Hanga", "Hanga")
    kg.upsert_entities([a, b, c])
    _link_related(db, TENANT_608, a.id, b.id)  # auto co-occurrence RELATED_TO -> NOT hidden (#1128)
    lo, hi = sorted((a.id, b.id))
    with db.connection() as conn:
        conn.execute(
            'UPDATE kg_edges SET metadata=\'{"source":"manual_family"}\'::jsonb '
            "WHERE tenant_id=%s AND predicate='RELATED_TO' "
            "AND src_entity_id=%s AND dst_entity_id=%s",
            (TENANT_608, lo, hi),
        )
    # c linked by auto edge to b stays unhidden, then dismissed -> hidden
    _link_related(db, TENANT_608, b.id, c.id)
    kg.dismiss_family_pair(TENANT_608, family_pair_key(a.id, c.id))

    groups = kg.list_shared_surname_groups(TENANT_608)
    assert len(groups) == 1
    hidden = {tuple(p) for p in groups[0].hidden_pairs}
    assert tuple(sorted((a.id, b.id))) in hidden  # manual now
    assert tuple(sorted((a.id, c.id))) in hidden  # dismissed
    assert tuple(sorted((b.id, c.id))) not in hidden  # auto-only not hidden


def test_shared_surname_group_dropped_when_all_pairs_resolved(db: Database) -> None:
    """A two-person surname group disappears once its single pair is resolved."""
    tenant = "test-kg-608b"
    # Durable dismissals persist in the shared test DB; clear this tenant's so the run is
    # deterministic (it starts with the pair unresolved).
    with db.connection() as conn:
        conn.execute("DELETE FROM kg_family_dismissal WHERE tenant_id=%s", (tenant,))
    kg = PostgresKnowledgeGraphRepository(db)
    a = _person_node(tenant, "solo-x Popescu", "Popescu")
    b = _person_node(tenant, "solo-y Popescu", "Popescu")
    kg.upsert_entities([a, b])
    present = kg.list_shared_surname_groups(tenant)
    assert any(g.family_name.lower() == "popescu" for g in present)

    kg.dismiss_family_pair(tenant, family_pair_key(a.id, b.id))

    assert not any(
        g.family_name.lower() == "popescu" for g in kg.list_shared_surname_groups(tenant)
    )


def test_dismiss_family_pair_is_idempotent_and_tenant_scoped(db: Database) -> None:
    kg = PostgresKnowledgeGraphRepository(db)
    key = family_pair_key("x1", "x2")
    kg.dismiss_family_pair(TENANT_608, key)
    kg.dismiss_family_pair(TENANT_608, key)  # idempotent, no error
    assert key in kg.dismissed_family_pairs(TENANT_608)
    assert key not in kg.dismissed_family_pairs("test-kg-608-other")


def test_replace_edges_drops_edges_whose_endpoints_were_pruned(db: Database) -> None:
    # A stale in-flight relations run can hold node ids that a concurrent reprocess already
    # pruned from kg_entities; inserting those edges must not abort the whole replace with an
    # FK violation (2026-10-25 relations incident).
    _add_document(db, TENANT, "d1")
    _add_mention(db, TENANT, "d1", EntityType.PERSON, "Ada Lovelace")
    kg = PostgresKnowledgeGraphRepository(db)
    EntityGraphFeature(PostgresEntityRepository(db), kg).process(TENANT, "d1")
    ada = canonical_entity_id(TENANT, EntityType.PERSON.value, "Ada Lovelace")

    good = KgEdge(
        id="edge-good", tenant_id=TENANT, src_entity_id=ada, predicate="knows", dst_entity_id=ada
    )
    stale = KgEdge(
        id="edge-stale",
        tenant_id=TENANT,
        src_entity_id="e-pruned",
        predicate="knows",
        dst_entity_id=ada,
    )
    provs = [
        KgEdgeProvenance(
            id=f"p-{e.id}", tenant_id=TENANT, edge_id=e.id, document_id="d1", evidence="ev"
        )
        for e in (good, stale)
    ]

    kg.replace_edges_for_document(TENANT, "d1", [good, stale], provs)

    assert {e.id for e in kg.edges_for_entity(TENANT, ada)} == {"edge-good"}


def test_add_edges_drops_edges_whose_endpoints_were_pruned(db: Database) -> None:
    _add_document(db, TENANT, "d1")
    _add_mention(db, TENANT, "d1", EntityType.PERSON, "Ada Lovelace")
    kg = PostgresKnowledgeGraphRepository(db)
    EntityGraphFeature(PostgresEntityRepository(db), kg).process(TENANT, "d1")
    ada = canonical_entity_id(TENANT, EntityType.PERSON.value, "Ada Lovelace")

    stale = KgEdge(
        id="edge-stale",
        tenant_id=TENANT,
        src_entity_id="e-pruned",
        predicate="knows",
        dst_entity_id=ada,
    )
    kg.add_edges(
        [stale],
        [
            KgEdgeProvenance(
                id="p-stale",
                tenant_id=TENANT,
                edge_id="edge-stale",
                document_id="d1",
                evidence="ev",
            )
        ],
    )

    assert kg.edges_for_entity(TENANT, ada) == []
