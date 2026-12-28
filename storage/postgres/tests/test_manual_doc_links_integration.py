"""Postgres integration tests for manual vehicle-to-person KG links (#1156)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

from doktok_contracts.schemas import (
    Document,
    DocumentEntity,
    DocumentStatus,
    EntityType,
    KgEntity,
    KgEntityMention,
)
from doktok_core.knowledge_graph.retrieval import DefaultGraphRetriever
from doktok_storage_postgres import (
    Database,
    PostgresAuditLogRepository,
    PostgresDocumentNoteRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresFeatureRepository,
    PostgresIngestionJobRepository,
    PostgresKnowledgeGraphRepository,
    PostgresTagRepository,
)

TENANT = "test-manual-kg1156"
OTHER = "test-manual-kg1156-other"
DSN = "postgresql://doktok:doktok@127.0.0.1:5464/doktok"  # pragma: allowlist secret


def db_dsn(db: Database) -> str:
    return DSN


def _doc(doc_id: str, tenant: str = TENANT) -> Document:
    return Document(
        id=doc_id,
        tenant_id=tenant,
        sha256=(doc_id + "0" * 64)[:64],
        original_filename="0005897.pdf" if doc_id == "doc-kag" else f"{doc_id}.pdf",
        detected_mime="application/pdf",
        title=f"Registration {doc_id}",
        status=DocumentStatus.ACTIVE,
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
    )


def test_manual_link_lifecycle_idempotent_multidoc_and_cross_tenant(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)
    docs.add(_doc("d1"))
    docs.add(_doc("d2"))
    docs.add(_doc("d1-other", tenant=OTHER))

    link = kg.create_manual_doc_link(
        TENANT,
        "d1",
        person_label="Lucian Hanga",
        plate="M DH 2008 E",
        vehicle_label="BMW i4",
        predicate="OWNS",
    )
    assert link.document_id == "d1"
    assert link.plate == "M DH 2008 E"
    assert link.vehicle_label == "BMW i4 · M DH 2008 E"
    assert link.predicate == "OWNS" and link.predicate_label == "owns"

    dup = kg.create_manual_doc_link(
        TENANT,
        "d1",
        person_id=link.person_id,
        vehicle_id=link.vehicle_id,
        predicate="owns",
    )
    assert dup.id == link.id
    assert len(kg.list_manual_doc_links(TENANT, "d1")) == 1

    # Same plate from another document reuses the existing canonical VEHICLE node.
    link2 = kg.create_manual_doc_link(
        TENANT, "d2", person_id=link.person_id, plate="M-DH2008E", predicate="OWNS"
    )
    assert link2.vehicle_id == link.vehicle_id and link2.id == link.id
    assert len(kg.list_manual_doc_links(TENANT, "d1")) == 1
    assert len(kg.list_manual_doc_links(TENANT, "d2")) == 1

    # Cross-tenant isolation.
    assert kg.list_manual_doc_links(OTHER, "d1") == []
    assert kg.delete_manual_doc_link(OTHER, "d1", link.id) is False
    assert kg.list_manual_doc_links(TENANT, "d1")[0].id == link.id

    # Deleting doc2's reference removes its provenance/mentions but keeps doc1's edge alive.
    assert kg.delete_manual_doc_link(TENANT, "d2", link.id) is True
    assert kg.list_manual_doc_links(TENANT, "d2") == []
    assert len(kg.list_manual_doc_links(TENANT, "d1")) == 1
    assert len(kg.mentions_for_document(TENANT, "d2")) == 0
    assert len(kg.mentions_for_document(TENANT, "d1")) == 2

    assert kg.delete_manual_doc_link(TENANT, "d1", link.id) is True
    assert kg.list_manual_doc_links(TENANT, "d1") == []
    with db.connection() as conn:
        mentions_row = conn.execute(
            "SELECT count(*) FROM kg_entity_mentions WHERE tenant_id=%s AND document_id='d1'",
            (TENANT,),
        ).fetchone()
        nodes_row = conn.execute(
            "SELECT count(*) FROM kg_entities WHERE tenant_id=%s AND id = ANY(%s)",
            (TENANT, [link.person_id, link.vehicle_id]),
        ).fetchone()
    assert mentions_row is not None and nodes_row is not None
    mentions_left = mentions_row[0]
    nodes_left = nodes_row[0]
    assert mentions_left == 0  # FK cascade from document_entities cleaned kg_entity_mentions
    assert nodes_left == 2  # shared canonical nodes are NOT deleted


def test_manual_link_survives_reprocess_and_kag_retrieves_plate_variants(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    entities = PostgresEntityRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)
    doc = _doc("doc-kag")
    docs.add(doc)

    link = kg.create_manual_doc_link(
        TENANT,
        doc.id,
        person_label="Lucian Hanga",
        plate="M DH 2008 E",
        predicate="OWNS",
    )
    alias_map = kg.alias_map(TENANT)
    assert alias_map[("VEHICLE", "m dh2008e")] == link.vehicle_id
    assert alias_map[("VEHICLE", "mdh2008e")] == link.vehicle_id

    retriever = DefaultGraphRetriever(kg, documents=docs)
    for question in ("Which car has plate M DH2008E?", "M DH 2008 E", "MDH2008E"):
        result = retriever.retrieve(TENANT, question, limit=10)
        triples = [t for t in result.triples if t.predicate == "OWNS"]
        assert triples, (question, result.triples)
        hits = [h for h in result.hits if h.document_id == doc.id]
        assert hits and hits[0].original_filename == "0005897.pdf", (question, result.hits)
        assert hits[0].title == doc.title

    rel = kg.relations_for_document(TENANT, doc.id)
    assert {e.entity_type for e in rel.entities} == {"PERSON", "VEHICLE"}

    # Simulate LLM extraction reprocess touching mentions, edges, and document_entities.
    other_node = kg.get_entity(TENANT, link.person_id)
    assert other_node is not None
    auto_ent = DocumentEntity(
        id="auto-de-1",
        tenant_id=TENANT,
        document_id=doc.id,
        version_id="v1",
        entity_text="Lucian",
        entity_type=EntityType.PERSON,
        normalized_value="lucian",
    )
    entities.add_entities([auto_ent])
    kg.replace_mentions_for_document(
        TENANT,
        doc.id,
        [
            KgEntityMention(
                mention_id=auto_ent.id,
                tenant_id=TENANT,
                canonical_entity_id=link.person_id,
                document_id=doc.id,
                entity_type=EntityType.PERSON,
                normalized_value="lucian",
            )
        ],
    )
    entities.delete_for_document_types(TENANT, doc.id, ["PERSON", "VEHICLE"])
    kg.replace_mentions_for_document(TENANT, doc.id, [])
    kg.replace_edges_for_document(TENANT, doc.id, [], [])
    entities.delete_for_document(TENANT, doc.id)

    assert len(kg.list_manual_doc_links(TENANT, doc.id)) == 1
    surviving_manual_de = [
        e
        for e in entities.list_for_document(TENANT, doc.id)
        if e.metadata.get("origin") == "manual"
    ]
    assert len(surviving_manual_de) == 2
    assert len(kg.mentions_for_document(TENANT, doc.id)) == 2
    after = retriever.retrieve(TENANT, "M DH 2008 E", limit=10)
    assert any(t.predicate == "OWNS" for t in after.triples)
    assert any(h.document_id == doc.id for h in after.hits)

    # Explicit purge_document cleans the manual edge for the deleted document.
    docs.delete(TENANT, doc.id)
    kg.purge_document(TENANT, doc.id)
    assert kg.list_manual_doc_links(TENANT, doc.id) == []
    assert kg.edges_for_entity(TENANT, link.vehicle_id) == []


def test_entity_graph_reprocess_with_manual_links_never_conflicts_or_clobbers(
    db: Database,
) -> None:
    from doktok_core.features.processors import EntityGraphFeature

    docs = PostgresDocumentRepository(db)
    entities = PostgresEntityRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)
    doc_id = "d-manual-kg1207"
    docs.add(_doc(doc_id))

    link = kg.create_manual_doc_link(
        TENANT,
        doc_id,
        person_label="Lucian Hanga",
        plate="M DH 2008 E",
        predicate="OWNS",
    )
    before = {m.mention_id: m for m in kg.mentions_for_document(TENANT, doc_id)}
    assert len(before) == 2

    entities.add_entities(
        [
            DocumentEntity(
                id="auto-kg1207-1",
                tenant_id=TENANT,
                document_id=doc_id,
                version_id="v1",
                entity_text="Lucian Hanga",
                entity_type=EntityType.PERSON,
                normalized_value="hanga lucian",
            )
        ]
    )
    feature = EntityGraphFeature(entities, kg)
    feature.process(TENANT, doc_id)
    feature.process(TENANT, doc_id)

    after = kg.mentions_for_document(TENANT, doc_id)
    after_by_id = {m.mention_id: m for m in after}
    assert len(after) == len(after_by_id)
    for mid, manual_m in before.items():
        assert after_by_id[mid] == manual_m

    # Direct replace passing manual mentions back in (even with altered fields) must not
    # insert duplicates or overwrite the preserved manual rows.
    tampered_manual = [
        m.model_copy(update={"normalized_value": "clobbered"}) for m in before.values()
    ]
    auto_mention = KgEntityMention(
        mention_id="auto-kg1207-1",
        tenant_id=TENANT,
        canonical_entity_id=link.person_id,
        document_id=doc_id,
        entity_type=EntityType.PERSON,
        normalized_value="lucian hanga",
    )
    kg.replace_mentions_for_document(TENANT, doc_id, [*tampered_manual, auto_mention])
    final = {m.mention_id: m for m in kg.mentions_for_document(TENANT, doc_id)}
    assert set(final) == {*before.keys(), "auto-kg1207-1"}
    for mid, manual_m in before.items():
        assert final[mid] == manual_m


def test_manual_link_by_existing_person_alias_resolves_to_root(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    kg = PostgresKnowledgeGraphRepository(db)
    docs.add(_doc("d-alias"))
    existing = KgEntity(
        id="person-root-1",
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="hanga lucian",
        display_name="Lucian Hanga",
    )
    kg.upsert_entities([existing])
    alias = KgEntity(
        id="person-alias-1",
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="hanga lucian mr",
        canonical_id=existing.id,
    )
    kg.upsert_entities([alias])
    # Point kg_entities.canonical_id for the alias node explicitly via merge helper.
    kg.merge_entities(TENANT, existing.id, alias.id, method="manual", score=None, actor="test")

    link = kg.create_manual_doc_link(TENANT, "d-alias", person_id=alias.id, plate="M DH 2008 E")
    stored_person = kg.get_entity(TENANT, existing.id)
    assert stored_person is not None
    assert link.person_id == existing.id and link.person_label == stored_person.display_name


def test_api_kg_links_and_inplace_reingest_with_postgres_audit_and_survival(
    db: Database, tmp_path: Path
) -> None:
    import fitz
    from doktok_api.main import create_app
    from doktok_contracts.ports import (
        AuditLogRepository,
        DocumentNoteRepository,
        DocumentRepository,
        FeatureRepository,
        IngestionJobRepository,
        KnowledgeGraphRepository,
        TagRepository,
    )
    from doktok_core.config import Settings
    from doktok_core.registry import build_registry
    from fastapi.testclient import TestClient

    tenant = "test-api-1157"
    tokens = {f"tok-{tenant}": tenant}
    auth = {"Authorization": f"Bearer tok-{tenant}"}
    files_root = tmp_path / "files"
    doc_dir = files_root / tenant / "docs.active" / "real-doc"
    doc_dir.mkdir(parents=True)
    pdf = fitz.open()
    pdf.new_page()
    (doc_dir / "report.pdf").write_bytes(pdf.tobytes())
    pdf.close()

    doc_repo = PostgresDocumentRepository(db)
    doc_repo.add(
        Document(
            id="real-doc",
            tenant_id=tenant,
            sha256="f" * 64,
            original_filename="report.pdf",
            detected_mime="application/pdf",
            title="Real document",
            title_source="manual",
            status=DocumentStatus.ACTIVE,
            storage_path=str(doc_dir),
            metadata={"original": "report.pdf"},
            created_at=datetime.now(UTC),
            activated_at=datetime.now(UTC),
        )
    )
    kg = PostgresKnowledgeGraphRepository(db)
    notes = PostgresDocumentNoteRepository(db)
    tags = PostgresTagRepository(db)
    features = PostgresFeatureRepository(db)
    audit = PostgresAuditLogRepository(db)

    now = datetime.now(UTC)
    from doktok_contracts.schemas import Tag

    tags.create_tag(
        Tag(
            id="real-tag",
            tenant_id=tenant,
            name="Survives",
            normalized="survives",
            status="active",
            created_at=now,
            updated_at=now,
        )
    )
    tags.link(tenant, "real-doc", "real-tag")
    features.seed_for_document(tenant, "real-doc", [("chunk_embed", 1)])

    registry = build_registry()
    registry.register(DocumentRepository, doc_repo)  # type: ignore[type-abstract]
    registry.register(KnowledgeGraphRepository, kg)  # type: ignore[type-abstract]
    registry.register(DocumentNoteRepository, notes)  # type: ignore[type-abstract]
    registry.register(TagRepository, tags)  # type: ignore[type-abstract]
    registry.register(FeatureRepository, features)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    registry.register(IngestionJobRepository, PostgresIngestionJobRepository(db))  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        tenant_tokens=tokens,
        files_root=str(files_root),
        database_url=(
            os.environ.get("DOKTOK_TEST_DATABASE_URL")
            or os.environ.get("DOKTOK_DATABASE_URL")
            or str(db_dsn(db))
        ),
        staged_ingestion=True,
        _env_file=None,
    )  # type: ignore[call-arg]
    client = TestClient(create_app(settings=settings, registry=registry))

    # Note creation via API works even with unreachable Ollama (best-effort embedding).
    note_resp = client.post(
        "/api/v1/documents/real-doc/notes", json={"body": "note survives API rotate"}, headers=auth
    )
    assert note_resp.status_code == 201, note_resp.text

    kg_resp = client.post(
        "/api/v1/documents/real-doc/kg-links",
        json={"person_label": "Lucian Hanga", "plate": "M DH 2008 E"},
        headers=auth,
    )
    assert kg_resp.status_code == 201, kg_resp.text
    link_id = kg_resp.json()["id"]

    rot = client.post("/api/v1/documents/real-doc/rotate?degrees=90", headers=auth)
    assert rot.status_code == 200 and rot.json()["document_id"] == "real-doc"
    assert doc_repo.get(tenant, "real-doc").status is DocumentStatus.PROCESSING  # type: ignore[union-attr]
    assert client.get("/api/v1/documents/real-doc/notes", headers=auth).status_code == 200
    assert len(client.get("/api/v1/documents/real-doc/notes", headers=auth).json()) == 1
    assert len(client.get("/api/v1/documents/real-doc/tags", headers=auth).json()) == 1
    assert len(client.get("/api/v1/documents/real-doc/kg-links", headers=auth).json()) == 1

    reing = client.post("/api/v1/documents/real-doc/reingest", headers=auth)
    assert reing.status_code == 200 and reing.json()["document_id"] == "real-doc"
    assert doc_repo.get(tenant, "real-doc").status is DocumentStatus.PROCESSING  # type: ignore[union-attr]

    del_resp = client.delete(f"/api/v1/documents/real-doc/kg-links/{link_id}", headers=auth)
    assert del_resp.status_code == 204
    events = audit.list_events(tenant, document_id="real-doc", limit=100)
    kinds = {e.event_type for e in events}
    assert "entity.kg_link_added" in kinds and "entity.kg_link_removed" in kinds
    assert "document.rotated" in kinds and "document.reingested" in kinds
