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
    registry = build_registry()
    registry.register(KnowledgeGraphRepository, kg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        tenant_tokens=TOKENS,
        ollama_base_url="http://127.0.0.1:9",
        _env_file=None,
    )  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _seed() -> InMemoryKnowledgeGraphRepository:
    kg = InMemoryKnowledgeGraphRepository()
    vals = [
        "viviana-cornelia cotirlea",
        "frau viviana cotirlea",
        "cotirlea viviana-corne1ia",
        "magdalena cotirlea",
    ]
    kg.upsert_entities(
        [
            KgEntity(
                id=f"n-{i:03d}",
                tenant_id="tenant-a",
                entity_type=EntityType.PERSON,
                normalized_value=v,
            )
            for i, v in enumerate(vals)
        ]
    )
    return kg


def test_preview_then_run_then_undo_via_split() -> None:
    kg = _seed()
    audit = _Audit()
    c = _client(kg, audit)
    h = {"Authorization": "Bearer tok-a"}

    r0 = c.post("/api/v1/entities/resolution/preview", json={}, headers=h)
    assert r0.status_code == 200, r0.text
    body0 = r0.json()
    assert body0["applied"] is False and body0["merge_count"] >= 2
    assert all(n.canonical_id is None for n in kg.list_entities("tenant-a"))

    r1 = c.post("/api/v1/entities/resolution/run", json={}, headers=h)
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    assert body1["applied"] is True and body1["merge_count"] >= 2
    assert any(e.event_type == "entity.merged" for e in audit.events)
    canon_id = body1["clusters"][0]["canonical_id"]
    alias_ids = [a for cl in body1["clusters"] for a in cl["alias_ids"]]
    assert alias_ids

    # Split the first alias back out through the existing endpoint.
    first_alias = alias_ids[0]
    rs = c.post(f"/api/v1/entities/{first_alias}/split", headers=h)
    assert rs.status_code == 200
    restored = kg.get_entity("tenant-a", first_alias)
    assert restored is not None and restored.id == first_alias
    assert canon_id != first_alias

    # Second run after applying (minus split one) is idempotent on already-merged nodes.
    r2 = c.post("/api/v1/entities/resolution/run", json={}, headers=h)
    assert r2.status_code == 200


def test_unauthenticated_and_tenant_scope() -> None:
    kg = _seed()
    c = _client(kg, _Audit())
    assert c.post("/api/v1/entities/resolution/preview", json={}).status_code in (401, 403)
    # Tenant without PERSON nodes gets an empty plan.
    tokens_two = {"tok-b": "tenant-b"}
    reg = build_registry()
    reg.register(KnowledgeGraphRepository, kg)  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, _Audit())  # type: ignore[type-abstract]
    st = Settings(
        env="test", tenant_tokens=tokens_two, ollama_base_url="http://127.0.0.1:9", _env_file=None
    )  # type: ignore[call-arg]
    cb = TestClient(create_app(settings=st, registry=reg))
    body = cb.post(
        "/api/v1/entities/resolution/preview", json={}, headers={"Authorization": "Bearer tok-b"}
    ).json()
    assert body["person_node_count"] == 0 and body["clusters"] == []
