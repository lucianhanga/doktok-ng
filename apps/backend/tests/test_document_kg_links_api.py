"""Document KG links API contract tests (#1156): validation, tenancy, auth, and audit."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, DocumentRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import (
    AuditEventType,
    Document,
    DocumentStatus,
    EntityType,
    KgEntity,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.resolve import canonical_entity_id
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a", "tok-b": "tenant-b"}
AUTH_A = {"Authorization": "Bearer tok-a"}
AUTH_B = {"Authorization": "Bearer tok-b"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _seed_entity(tid: str, etype: EntityType, label: str) -> KgEntity:
    return KgEntity(
        id=canonical_entity_id(tid, etype.value, label),
        tenant_id=tid,
        entity_type=etype,
        normalized_value=label.lower(),
        display_name=label,
    )


def _client(
    tmp_path: Path,
) -> tuple[TestClient, InMemoryKnowledgeGraphRepository, InMemoryAuditLogRepository]:
    docs = InMemoryDocumentRepository()
    for did, tid in (("d1", "tenant-a"), ("d2", "tenant-a"), ("db", "tenant-b")):
        docs.add(
            Document(
                id=did,
                tenant_id=tid,
                sha256=(did + "a" * 64)[:64],
                original_filename=f"{did}.pdf",
                status=DocumentStatus.ACTIVE,
                created_at=datetime.now(UTC),
            )
        )
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            _seed_entity("tenant-a", EntityType.PERSON, "Lucian Hanga"),
            _seed_entity("tenant-a", EntityType.ORG, "BMW AG"),
            _seed_entity("tenant-b", EntityType.PERSON, "Other Person"),
        ]
    )
    audit = InMemoryAuditLogRepository()
    registry = build_registry()
    registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    registry.register(KnowledgeGraphRepository, kg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, files_root=str(tmp_path), _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry)), kg, audit


def test_kg_link_crud_idempotent_and_audited(tmp_path: Path) -> None:
    client, kg, audit = _client(tmp_path)
    payload = {
        "person_label": "Maria Muster",
        "plate": "M-DH2008E",
        "predicate": "uses",
        "vin": " WBA123 ",
    }
    first = client.post("/api/v1/documents/d1/kg-links", json=payload, headers=AUTH_A)
    assert first.status_code == 201, first.text
    link = first.json()
    assert link["document_id"] == "d1"
    assert link["person_label"] == "Maria Muster"
    assert link["plate"] == "M DH 2008 E"
    assert link["vin"] == "WBA123"
    assert link["predicate"] == "USES" and link["predicate_label"] == "uses"
    assert set(link) == {
        "id",
        "document_id",
        "person_id",
        "person_label",
        "vehicle_id",
        "vehicle_label",
        "plate",
        "vin",
        "predicate",
        "predicate_label",
    }

    again = client.post("/api/v1/documents/d1/kg-links", json=payload, headers=AUTH_A)
    assert again.status_code == 201 and again.json()["id"] == link["id"]
    listed = client.get("/api/v1/documents/d1/kg-links", headers=AUTH_A)
    assert listed.status_code == 200 and len(listed.json()) == 1

    added = [
        e
        for e in audit.list_events("tenant-a", document_id="d1")
        if e.event_type == AuditEventType.ENTITY_KG_LINK_ADDED.value
    ]
    assert added and added[0].record_kind == "entity" and added[0].actor_kind == "user"

    deleted = client.delete(f"/api/v1/documents/d1/kg-links/{link['id']}", headers=AUTH_A)
    assert deleted.status_code == 204 and deleted.content == b""
    assert (
        client.delete(f"/api/v1/documents/d1/kg-links/{link['id']}", headers=AUTH_A).status_code
        == 404
    )
    removed = [
        e
        for e in audit.list_events("tenant-a", document_id="d1")
        if e.event_type == AuditEventType.ENTITY_KG_LINK_REMOVED.value
    ]
    assert len(removed) == 1 and removed[0].document_id == "d1"
    assert kg.list_manual_doc_links("tenant-a", "d1") == []


def test_kg_link_by_existing_ids_resolves_canonical_and_types(tmp_path: Path) -> None:
    client, kg, _ = _client(tmp_path)
    vehicle = kg.create_manual_doc_link(
        "tenant-a", "d2", person_label="Temp Owner", plate="S AB 1234"
    )
    vid = vehicle.vehicle_id
    p = client.post(
        "/api/v1/documents/d1/kg-links",
        json={"person_label": "Lucian Hanga", "vehicle_id": vid, "predicate": "OWNS"},
        headers=AUTH_A,
    )
    assert p.status_code == 201, p.text
    assert p.json()["vehicle_id"] == vid

    # Linking a merged alias person_id links its canonical survivor.
    canon_id = p.json()["person_id"]
    alias_id = canonical_entity_id("tenant-a", EntityType.PERSON, "L. Hanga alias")
    kg.upsert_entities(
        [
            KgEntity(
                id=alias_id,
                tenant_id="tenant-a",
                entity_type=EntityType.PERSON,
                normalized_value="l hanga alias",
                canonical_id=canon_id,
            )
        ]
    )
    via_alias = client.post(
        "/api/v1/documents/d2/kg-links",
        json={"person_id": alias_id, "vehicle_id": vid},
        headers=AUTH_A,
    )
    assert via_alias.status_code == 201 and via_alias.json()["person_id"] == canon_id


def test_kg_link_validation_errors_400_and_missing_refs_404(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path)
    url = "/api/v1/documents/d1/kg-links"

    org = _seed_entity("tenant-a", EntityType.ORG, "BMW AG")
    bad_payloads = [
        {"plate": "M DH 1"},  # missing person
        {"person_label": "A"},  # missing plate and vehicle_id
        {"person_label": "A", "plate": "M"},  # short plate
        {"person_label": "A", "plate": "--"},  # no alphanumeric plate identity
        {"person_label": "A", "plate": "X" * 21},
        {"person_label": "A", "plate": "M DH 2008 E", "predicate": "RELATED_TO"},
        {"person_label": "A", "plate": "M DH 2008 E", "vin": "V" * 33},
        {"person_label": "A", "vehicle_id": org.id},  # non-VEHICLE
    ]
    for body in bad_payloads:
        resp = client.post(url, json=body, headers=AUTH_A)
        assert resp.status_code == 400, (body, resp.status_code, resp.text)

    assert (
        client.post(
            url, json={"person_id": "missing-person", "plate": "M DH 2008"}, headers=AUTH_A
        ).status_code
        == 404
    )
    assert (
        client.post(
            url, json={"person_label": "A", "vehicle_id": "missing-car"}, headers=AUTH_A
        ).status_code
        == 404
    )

    person_a = kg_person_id(client)
    # Non-PERSON id rejected.
    org_id = org.id
    assert (
        client.post(
            url, json={"person_id": org_id, "plate": "M DH 2008"}, headers=AUTH_A
        ).status_code
        == 400
    )
    assert person_a


def kg_person_id(client: TestClient) -> str:
    resp = client.post(
        "/api/v1/documents/d1/kg-links",
        json={"person_label": "Seed Person", "plate": "M SEED 1"},
        headers=AUTH_A,
    )
    assert resp.status_code == 201
    return str(resp.json()["person_id"])


def test_kg_link_tenancy_and_auth(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path)
    assert client.get("/api/v1/documents/d1/kg-links").status_code == 401
    assert (
        client.post(
            "/api/v1/documents/d1/kg-links", json={"person_label": "P", "plate": "AB12"}
        ).status_code
        == 401
    )

    assert client.get("/api/v1/documents/db/kg-links", headers=AUTH_A).status_code == 404
    assert (
        client.post(
            "/api/v1/documents/db/kg-links",
            json={"person_label": "P", "plate": "AB12"},
            headers=AUTH_A,
        ).status_code
        == 404
    )
    assert client.get("/api/v1/documents/d1/kg-links", headers=AUTH_B).status_code == 404

    created = client.post(
        "/api/v1/documents/d1/kg-links",
        json={"person_label": "P", "plate": "AB 123"},
        headers=AUTH_A,
    ).json()
    assert client.get("/api/v1/documents/d1/kg-links", headers=AUTH_B).status_code == 404
    assert (
        client.delete(f"/api/v1/documents/d1/kg-links/{created['id']}", headers=AUTH_B).status_code
        == 404
    )
    assert (
        client.delete(f"/api/v1/documents/d2/kg-links/{created['id']}", headers=AUTH_A).status_code
        == 404
    )
    assert client.get("/api/v1/documents/d1/kg-links", headers=AUTH_A).status_code == 200
