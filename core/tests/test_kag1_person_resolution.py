from __future__ import annotations

import uuid

from doktok_contracts.schemas import DocumentEntity, EntityType, KgEntity
from doktok_core.entities.inmemory import InMemoryEntityRepository
from doktok_core.features.processors import EntityGraphFeature
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.resolve import canonical_entity_id


def _m(doc: str, text: str, etype: EntityType = EntityType.PERSON) -> DocumentEntity:
    return DocumentEntity(
        id=uuid.uuid4().hex,
        tenant_id="t1",
        document_id=doc,
        version_id="",
        entity_text=text,
        entity_type=etype,
        normalized_value=text.casefold(),
    )


def test_honorific_variants_collapse_to_one_clean_node() -> None:
    entities = InMemoryEntityRepository()
    kg = InMemoryKnowledgeGraphRepository()
    feat = EntityGraphFeature(entities, kg)
    entities.add_entities(
        [
            _m("d1", "Frau Viviana Cotirlea"),
            _m("d1", "cotirlea, viviana mrs"),
            _m("d2", "Viviana Cotirlea"),
        ]
    )
    feat.process("t1", "d1")
    feat.process("t1", "d2")

    nodes = kg.list_entities("t1")
    assert len(nodes) == 1
    node = nodes[0]
    assert node.normalized_value == "Viviana Cotirlea"
    assert node.display_name == "Viviana Cotirlea"
    assert node.metadata["family_name"] == "Cotirlea"
    assert node.id == canonical_entity_id("t1", "PERSON", "viviana cotirlea")
    assert len(kg.mentions_for_document("t1", "d1")) == 2


def test_middle_name_clean_display_name() -> None:
    entities = InMemoryEntityRepository()
    kg = InMemoryKnowledgeGraphRepository()
    entities.add_entities([_m("d1", "Cotirlea, Viviana-Cornelia")])
    EntityGraphFeature(entities, kg).process("t1", "d1")
    node = kg.list_entities("t1")[0]
    assert node.display_name == "Viviana (Cornelia) Cotirlea"
    assert node.normalized_value == "Viviana Cornelia Cotirlea"


def test_joint_blob_creates_no_node_but_clean_members_still_link() -> None:
    entities = InMemoryEntityRepository()
    kg = InMemoryKnowledgeGraphRepository()
    entities.add_entities(
        [
            _m("d1", "lucian cosmin hanga und viviana cornelia cotirlea"),
            _m("d1", "Viviana Cotirlea"),
        ]
    )
    EntityGraphFeature(entities, kg).process("t1", "d1")
    nodes = kg.list_entities("t1")
    assert len(nodes) == 1
    assert nodes[0].display_name == "Viviana Cotirlea"
    assert len(kg.mentions_for_document("t1", "d1")) == 1


def test_merged_person_alias_survives_reingestion_of_equivalent_key() -> None:
    entities = InMemoryEntityRepository()
    kg = InMemoryKnowledgeGraphRepository()
    feat = EntityGraphFeature(entities, kg)

    entities.add_entities([_m("d1", "Viviana Cotirlea"), _m("d2", "Frau Viviana Cotirlea")])
    feat.process("t1", "d1")
    canon = kg.list_entities("t1")[0]
    # Simulate an old pre-#968 variant node with raw noisy normalized_value.
    legacy = KgEntity(
        id="legacyvariant0000000000000000001",
        tenant_id="t1",
        entity_type=EntityType.PERSON,
        normalized_value="vivianacotirlea",
    )
    kg.upsert_entities([legacy])
    assert kg.merge_entities("t1", canon.id, legacy.id, method="token_subset", score=0.85)

    # Mentions carrying either the raw alias surface or its resolution-key equivalent hit canon.
    entities.add_entities([_m("d3", "Viviana Cotirlea")])
    feat.process("t1", "d3")
    assert kg.mentions_for_document("t1", "d3")[0].canonical_entity_id == canon.id
    assert kg.alias_map("t1")[("PERSON", "vivianacotirlea")] == canon.id


def test_manual_rename_not_overwritten_by_upsert() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    eid = canonical_entity_id("t1", "PERSON", "viviana cotirlea")
    kg.upsert_entities(
        [
            KgEntity(
                id=eid,
                tenant_id="t1",
                entity_type=EntityType.PERSON,
                normalized_value="Viviana Cotirlea",
                display_name="Viviana Cotirlea",
                metadata={"display_name_auto": True},
            )
        ]
    )
    assert kg.rename_entity("t1", eid, "V. Cotirlea")
    kg.upsert_entities(
        [
            KgEntity(
                id=eid,
                tenant_id="t1",
                entity_type=EntityType.PERSON,
                normalized_value="Viviana Cotirlea",
                display_name="Viviana (Cornelia) Cotirlea",
                metadata={"display_name_auto": True, "family_name": "Cotirlea"},
            )
        ]
    )
    node = kg.list_entities("t1")[0]
    assert node.display_name == "V. Cotirlea"
    assert node.metadata["family_name"] == "Cotirlea"


def test_upsert_fill_auto_display_on_legacy_null_display_name() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    eid = canonical_entity_id("t1", "PERSON", "viviana cotirlea")
    kg.upsert_entities(
        [
            KgEntity(
                id=eid,
                tenant_id="t1",
                entity_type=EntityType.PERSON,
                normalized_value="viviana cotirlea",
            )
        ]
    )
    kg.upsert_entities(
        [
            KgEntity(
                id=eid,
                tenant_id="t1",
                entity_type=EntityType.PERSON,
                normalized_value="Viviana Cotirlea",
                display_name="Viviana Cotirlea",
                metadata={"display_name_auto": True},
            )
        ]
    )
    assert kg.list_entities("t1")[0].display_name == "Viviana Cotirlea"


def test_orphan_node_with_remaining_edges_kept_mentions_not_resurrected() -> None:
    from doktok_contracts.schemas import KgEdge, KgEdgeProvenance

    kg = InMemoryKnowledgeGraphRepository()
    a = KgEntity(id="a" * 32, tenant_id="t1", entity_type=EntityType.PERSON, normalized_value="A")
    b = KgEntity(id="b" * 32, tenant_id="t1", entity_type=EntityType.PERSON, normalized_value="B")
    kg.upsert_entities([a, b])
    kg.add_edges(
        [
            KgEdge(
                id="e1",
                tenant_id="t1",
                src_entity_id=a.id,
                predicate="RELATED_TO",
                dst_entity_id=b.id,
            )
        ],
        [
            KgEdgeProvenance(
                id="p1", tenant_id="t1", edge_id="e1", document_id="d1", evidence="A und B"
            )
        ],
    )
    assert kg.prune_orphan_entities("t1") == 0  # a has an edge -> kept
    # Non-edge orphan b2 would be pruned; b also has edge so kept.
    assert kg.get_entity("t1", a.id) is not None


def test_relation_anchor_cleaning_uses_canonical_surfaces() -> None:
    from datetime import UTC, datetime

    from doktok_contracts.media import ExtractedRelation
    from doktok_contracts.schemas import Document, DocumentStatus
    from doktok_core.features.processors import RelationExtractFeature

    captured_lists: list[list[tuple[str, str]]] = []

    class _Extractor:
        def extract(self, text: str, entity_list: list[tuple[str, str]]) -> list[ExtractedRelation]:
            captured_lists.append(entity_list)
            return [
                ExtractedRelation(
                    subject="Frau Viviana Cotirlea",
                    subject_type="PERSON",
                    predicate="EMPLOYED_BY",
                    object="acme gmbh",
                    object_type="ORG",
                    evidence="Viviana Cotirlea arbeitet bei Acme GmbH",
                )
            ]

    class _Docs:
        def get(self, tenant_id: str, document_id: str) -> Document | None:
            return Document(
                id=document_id,
                tenant_id=tenant_id,
                sha256="x",
                original_filename="a.pdf",
                status=DocumentStatus.ACTIVE,
                storage_path="/store/" + document_id,
                created_at=datetime.now(UTC),
            )

    class _Files:
        def read_bytes(self, path: str) -> bytes:
            return b"Viviana Cotirlea arbeitet bei Acme GmbH"

    entities = InMemoryEntityRepository()
    kg = InMemoryKnowledgeGraphRepository()
    entities.add_entities(
        [
            _m("d1", "Frau Viviana Cotirlea"),
            _m("d1", "lucian hanga und viviana cotirlea"),
            _m("d1", "Acme GmbH", EntityType.ORG),
        ]
    )
    EntityGraphFeature(entities, kg).process("t1", "d1")
    rel = RelationExtractFeature(
        _Docs(),  # type: ignore[arg-type]
        _Files(),  # type: ignore[arg-type]
        lambda _t: _Extractor(),
        entities,
        kg,
    )
    rel.process("t1", "d1")

    assert captured_lists
    names = [v for v, _ in captured_lists[0]]
    assert "viviana cotirlea" in names
    assert "frau viviana cotirlea" not in names
    assert not any(" und " in v for v in names)
    assert kg.edge_count("t1") == 1
    doc_mentions = {m.canonical_entity_id for m in kg.mentions_for_document("t1", "d1")}
    person_node = next(e for e in kg.list_entities("t1") if e.entity_type is EntityType.PERSON)
    assert kg.edges_for_entity("t1", person_node.id)
    assert person_node.id in doc_mentions
