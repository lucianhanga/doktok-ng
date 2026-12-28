from __future__ import annotations

from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import AuditEvent, EntityType, KgEntity
from doktok_core.config import Settings
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TENANT = "tenant-a"
TOKENS = {"tok-a": TENANT}


class _Audit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)


def _client(kg: InMemoryKnowledgeGraphRepository, audit: _Audit) -> TestClient:
    reg = build_registry()
    reg.register(KnowledgeGraphRepository, kg)  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, audit)
    st = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=st, registry=reg))


def test_merge_route_cross_type_false_return_no_false_audit() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            KgEntity(
                id="p1",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="ion popescu",
            ),
            KgEntity(
                id="o1",
                tenant_id=TENANT,
                entity_type=EntityType.ORG,
                normalized_value="ion popescu srl",
            ),
        ]
    )
    audit = _Audit()
    client = _client(kg, audit)
    r = client.post(
        "/api/v1/entities/p1/merge",
        json={"alias_id": "o1", "method": "manual"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert r.status_code == 409
    assert [e for e in audit.events if e.event_type == "entity.merged"] == []


def test_merge_route_already_merged_noop_no_duplicate_audit() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            KgEntity(
                id="p1",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="ion popescu",
            ),
            KgEntity(
                id="p2",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="ion popescu",
            ),
        ]
    )
    audit = _Audit()
    client = _client(kg, audit)
    r1 = client.post(
        "/api/v1/entities/p1/merge",
        json={"alias_id": "p2", "method": "manual"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/v1/entities/p1/merge",
        json={"alias_id": "p2", "method": "manual"},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert r2.status_code == 200
    assert r2.json()["id"] == "p1"
    merged_events = [e for e in audit.events if e.event_type == "entity.merged"]
    assert len(merged_events) == 1


def test_split_route_missing_lineage_returns_404_without_audit() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            KgEntity(
                id="p1",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="ion popescu",
            )
        ]
    )
    kg._entities["p2"] = KgEntity(
        id="p2",
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value="i popescu",
        canonical_id="p1",
    )
    audit = _Audit()
    client = _client(kg, audit)
    r = client.post("/api/v1/entities/p2/split", headers={"Authorization": "Bearer tok-a"})
    assert r.status_code == 404
    assert [e for e in audit.events if e.event_type == "entity.split"] == []
    assert kg._entities["p2"].canonical_id == "p1"
