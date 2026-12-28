from __future__ import annotations

import os

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import AuditEvent, EntityType, KgEntity
from doktok_core.config import Settings
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


class _Audit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)

    def list_events(self, tenant_id: str, **kwargs: object) -> list[AuditEvent]:
        return [e for e in self.events if e.tenant_id == tenant_id]


def _client(kg: InMemoryKnowledgeGraphRepository, audit: _Audit) -> TestClient:
    reg = build_registry()
    reg.register(KnowledgeGraphRepository, kg)  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    st = Settings(
        env="test",
        tenant_tokens=TOKENS,
        ollama_base_url="http://127.0.0.1:9",
        _env_file=None,
    )  # type: ignore[call-arg]
    return TestClient(create_app(settings=st, registry=reg))


def _seed_unite() -> InMemoryKnowledgeGraphRepository:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            KgEntity(
                id="v-full",
                tenant_id="tenant-a",
                entity_type=EntityType.PERSON,
                normalized_value="viviana-cornelia cotirlea",
                display_name="Viviana (Cornelia) Cotirlea",
            ),
            KgEntity(
                id="v-1",
                tenant_id="tenant-a",
                entity_type=EntityType.PERSON,
                normalized_value="frau viviana cotirlea",
            ),
            KgEntity(
                id="v-2",
                tenant_id="tenant-a",
                entity_type=EntityType.PERSON,
                normalized_value="cotirleaviviana",
            ),
            KgEntity(
                id="v-3",
                tenant_id="tenant-a",
                entity_type=EntityType.PERSON,
                normalized_value="cotirlea viviana-vornolia",
            ),
            KgEntity(
                id="mag",
                tenant_id="tenant-a",
                entity_type=EntityType.PERSON,
                normalized_value="magdalena cotirlea",
            ),
            KgEntity(
                id="org1",
                tenant_id="tenant-a",
                entity_type=EntityType.ORG,
                normalized_value="allianz",
            ),
        ]
    )
    return kg


def test_unite_multiple_with_name_override_warnings_and_undo() -> None:
    kg = _seed_unite()
    audit = _Audit()
    c = _client(kg, audit)
    h = {"Authorization": "Bearer tok-a"}

    # Include Magdalena to verify non-blocking soft warning on conflicting given names.
    r = c.post(
        "/api/v1/entities/unite",
        json={
            "canonical_id": "v-full",
            "alias_ids": ["v-1", "v-2", "v-3", "mag", "v-1"],
            "display_name": "Viviana (Cornelia) Cotirlea",
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["merged_count"] == 4
    assert body["warnings"], "expected soft warning for Magdalena vs Viviana"
    assert body["canonical"]["display_name"] == "Viviana (Cornelia) Cotirlea"
    assert body["canonical"]["id"] == "v-full"

    # get_entity on any merged alias follows canonical chain back to survivor.
    for aid in ("v-1", "v-2", "v-3", "mag"):
        assert kg.get_entity("tenant-a", aid).id == "v-full"  # type: ignore[union-attr]

    # Undo each fold via split -> nodes become canonical again.
    for aid in ("v-1", "v-2", "v-3", "mag"):
        rs = c.post(f"/api/v1/entities/{aid}/split", headers=h)
        assert rs.status_code == 200
        restored = kg.get_entity("tenant-a", aid)
        assert restored is not None and restored.id == aid and restored.canonical_id is None


def test_unite_validation_errors() -> None:
    kg = _seed_unite()
    c = _client(kg, _Audit())
    h = {"Authorization": "Bearer tok-a"}

    # Cross-type -> 400
    r = c.post(
        "/api/v1/entities/unite", json={"canonical_id": "v-full", "alias_ids": ["org1"]}, headers=h
    )
    assert r.status_code == 400
    # Self-only after resolution -> 400
    r2 = c.post(
        "/api/v1/entities/unite",
        json={"canonical_id": "v-full", "alias_ids": ["v-full"]},
        headers=h,
    )
    assert r2.status_code == 400
    # Unknown id -> 404
    r3 = c.post(
        "/api/v1/entities/unite", json={"canonical_id": "v-full", "alias_ids": ["nope"]}, headers=h
    )
    assert r3.status_code == 404
    # Other tenant's token cannot see tenant-a nodes -> 404
    kg.upsert_entities(
        [
            KgEntity(
                id="b-node",
                tenant_id="tenant-b",
                entity_type=EntityType.PERSON,
                normalized_value="x y",
            )
        ]
    )
    # Tenant-b node passed to tenant-a request -> 404 (tenant scoped)
    r4 = c.post(
        "/api/v1/entities/unite",
        json={"canonical_id": "v-full", "alias_ids": ["b-node"]},
        headers=h,
    )
    assert r4.status_code == 404


def test_bulk_merge_decisions_approve_reject_and_skip() -> None:
    kg = _seed_unite()
    audit = _Audit()
    c = _client(kg, audit)
    h = {"Authorization": "Bearer tok-a"}

    r = c.post(
        "/api/v1/entities/merge-suggestions/bulk",
        json={
            "decisions": [
                {"canonical_id": "v-full", "alias_id": "v-1", "action": "approve"},
                {
                    "canonical_id": "v-full",
                    "alias_id": "v-3",
                    "action": "reject",
                    "canonical_value": "viviana-cornelia cotirlea",
                    "alias_value": "cotirlea viviana-vornolia",
                },
                {"canonical_id": "v-full", "alias_id": "missing", "action": "approve"},
            ]
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"approved": 1, "rejected": 1, "skipped": 1}
    assert len(audit.events) == 1
    # Rejected pair key recorded so suggestions filter it out.
    from doktok_core.knowledge_graph.entity_resolution import merge_adjudication_pair_key

    pk = merge_adjudication_pair_key("viviana-cornelia cotirlea", "cotirlea viviana-vornolia")
    assert pk in kg.rejected_pair_keys("tenant-a")
