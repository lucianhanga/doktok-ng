"""KAG-1 (#968) Postgres integration: clean PERSON keys, display_name rules, alias keys."""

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
)
from doktok_core.features.processors import EntityGraphFeature
from doktok_core.knowledge_graph.resolve import canonical_entity_id
from doktok_storage_postgres import (
    Database,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresKnowledgeGraphRepository,
)

TENANT = "test-kg-clean-968"


def _setup(db: Database) -> tuple[PostgresEntityRepository, PostgresKnowledgeGraphRepository]:
    docs = PostgresDocumentRepository(db)
    for did in ("d1", "d2"):
        docs.add(
            Document(
                id=did,
                tenant_id=TENANT,
                sha256=uuid.uuid4().hex,
                original_filename=f"{did}.pdf",
                detected_mime="application/pdf",
                status=DocumentStatus.ACTIVE,
                storage_path=f"/tmp/{did}",
                created_at=datetime.now(UTC),
            )
        )
    return PostgresEntityRepository(db), PostgresKnowledgeGraphRepository(db)


def _mention(doc: str, text: str, etype: EntityType = EntityType.PERSON) -> DocumentEntity:
    return DocumentEntity(
        id=uuid.uuid4().hex,
        tenant_id=TENANT,
        document_id=doc,
        version_id="",
        entity_text=text,
        entity_type=etype,
        normalized_value=text.casefold(),
    )


def test_clean_person_keys_and_manual_rename_guard(db: Database) -> None:
    entities, kg = _setup(db)
    kg.upsert_entities(
        [
            KgEntity(
                id=canonical_entity_id(TENANT, "PERSON", "viviana cotirlea"),
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="Viviana Cotirlea",
            )
        ]
    )
    entities.add_entities(
        [
            _mention("d1", "Frau Viviana Cotirlea"),
            _mention("d1", "cotirlea,vivianamrs"),
            _mention("d1", "Cotirlea, Viviana"),
            _mention("d1", "lucian hanga und viviana cotirlea"),
        ]
    )
    EntityGraphFeature(entities, kg).process(TENANT, "d1")
    nodes = [n for n in kg.list_entities(TENANT) if n.entity_type is EntityType.PERSON]
    assert len(nodes) == 1
    node = nodes[0]
    assert node.display_name == "Viviana Cotirlea"
    assert node.metadata["family_name"] == "Cotirlea"

    # Human rename must survive later upserts with auto display names.
    assert kg.rename_entity(TENANT, node.id, "V. Cotirlea")
    entities.add_entities([_mention("d2", "Viviana Cornelia Cotirlea")])
    # Merge variant into node, or upsert same node id directly:
    kg.upsert_entities(
        [
            KgEntity(
                id=node.id,
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="Viviana Cotirlea",
                display_name="Viviana (Cornelia) Cotirlea",
                metadata={"display_name_auto": True, "family_name": "Cotirlea"},
            )
        ]
    )
    got = kg.get_entity(TENANT, node.id)
    assert got is not None and got.display_name == "V. Cotirlea"


def test_merge_alias_keys_and_edge_safe_orphan_prune(db: Database) -> None:
    _entities, kg = _setup(db)
    canon_id = canonical_entity_id(TENANT, "PERSON", "viviana cotirlea")
    alias_id = uuid.uuid4().hex
    kg.upsert_entities(
        [
            KgEntity(
                id=canon_id,
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="Viviana Cotirlea",
            ),
            KgEntity(
                id=alias_id,
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="frau viviana cotirlea",
            ),
        ]
    )
    assert kg.merge_entities(TENANT, canon_id, alias_id, method="manual")
    amap = kg.alias_map(TENANT)
    assert amap[("PERSON", "frau viviana cotirlea")] == canon_id
    assert amap[("PERSON", "cotirlea viviana")] == canon_id

    # Split removes both alias keys.
    assert kg.split_entity(TENANT, alias_id)
    amap2 = kg.alias_map(TENANT)
    assert ("PERSON", "frau viviana cotirlea") not in amap2
    assert ("PERSON", "cotirlea viviana") not in amap2

    # Orphan node with an incident edge is kept by prune_orphan_entities.
    kg.upsert_entities(
        [
            KgEntity(
                id=alias_id,
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="frau viviana cotirlea",
            )
        ]
    )
    kg.add_edges(
        [
            KgEdge(
                id="edge968test",
                tenant_id=TENANT,
                src_entity_id=canon_id,
                predicate="RELATED_TO",
                dst_entity_id=alias_id,
            )
        ],
        [
            KgEdgeProvenance(
                id="prov968test",
                tenant_id=TENANT,
                edge_id="edge968test",
                document_id="d1",
                evidence="frau viviana cotirlea",
            )
        ],
    )
    kg.prune_orphan_entities(TENANT)
    # alias_id after split was standalone; fetch raw via list_entities (includes canonical_id NULL)
    assert any(n.id == alias_id for n in kg.list_entities(TENANT))
