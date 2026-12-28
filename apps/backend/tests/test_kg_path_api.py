from __future__ import annotations

import os

import pytest
from doktok_api.main import create_app
from doktok_api.routers.entities import _ordered_path_node_ids
from doktok_contracts.ports import AuditLogRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import AuditEvent, EntityType, KgEdge, KgEdgeProvenance, KgEntity
from doktok_core.config import Settings
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.predicates import canonical_edge_id
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}
TENANT = "tenant-a"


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


def _edge(src: str, pred: str, dst: str) -> KgEdge:
    return KgEdge(
        id=canonical_edge_id(TENANT, src, pred, dst),
        tenant_id=TENANT,
        src_entity_id=src,
        predicate=pred,
        dst_entity_id=dst,
    )


def _seed() -> InMemoryKnowledgeGraphRepository:
    kg = InMemoryKnowledgeGraphRepository()
    specs = [
        ("a", EntityType.PERSON, "Alice"),
        ("b", EntityType.ORG, "Acme"),
        ("c", EntityType.GPE, "Munich"),
        ("d", EntityType.PERSON, "Bob"),
        ("iso", EntityType.ORG, "Isolated Org"),
    ]
    kg.upsert_entities(
        [
            KgEntity(
                id=i,
                tenant_id=TENANT,
                entity_type=t,
                normalized_value=v,
            )
            for i, t, v in specs
        ]
    )
    e1 = _edge("a", "WORKS_AT", "b")
    e2 = _edge("b", "LOCATED_IN", "c")
    e3 = _edge("a", "KNOWS", "d")
    e4 = _edge("d", "LOCATED_IN", "c")
    prov = [
        KgEdgeProvenance(
            id=f"p-{e.id}",
            tenant_id=TENANT,
            edge_id=e.id,
            document_id=doc,
            chunk_id="c1",
            evidence="ev",
        )
        for doc, e in (("doc1", e1), ("doc1", e2), ("doc2", e3), ("doc2", e4))
    ]
    kg.replace_edges_for_document(TENANT, "doc1", [e1, e2], prov[:2])
    kg.replace_edges_for_document(TENANT, "doc2", [e3, e4], prov[2:])
    return kg


def test_path_between_found_returns_ordered_chain_and_nodes() -> None:
    c = _client(_seed(), _Audit())
    r = c.get(
        "/api/v1/entities/path-between",
        params={"src_id": "a", "dst_id": "c", "max_hops": 3},
        headers={"Authorization": "Bearer tok-a"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] is True
    assert body["path_node_ids"] in (["a", "b", "c"], ["a", "d", "c"])
    assert len(body["edges"]) == 2
    assert {n["id"] for n in body["nodes"]} >= set(body["path_node_ids"])


def test_path_between_respects_max_hops_and_missing_entity() -> None:
    c = _client(_seed(), _Audit())
    h = {"Authorization": "Bearer tok-a"}
    short = c.get(
        "/api/v1/entities/path-between",
        params={"src_id": "a", "dst_id": "c", "max_hops": 1},
        headers=h,
    )
    assert short.status_code == 200
    assert short.json()["found"] is False
    assert short.json()["edges"] == []

    iso = c.get(
        "/api/v1/entities/path-between",
        params={"src_id": "a", "dst_id": "iso"},
        headers=h,
    )
    assert iso.status_code == 200
    assert iso.json()["found"] is False

    missing = c.get(
        "/api/v1/entities/path-between",
        params={"src_id": "a", "dst_id": "nope"},
        headers=h,
    )
    assert missing.status_code == 404

    same = c.get(
        "/api/v1/entities/path-between",
        params={"src_id": "a", "dst_id": "a"},
        headers=h,
    )
    assert same.status_code == 200
    assert same.json()["found"] is True
    assert same.json()["path_node_ids"] == ["a"]

    # Static route must not be shadowed by /{entity_id}
    r_ok = c.get(
        "/api/v1/entities/path-between",
        params={"src_id": "a", "dst_id": "b"},
        headers=h,
    )
    assert r_ok.status_code == 200


def test_ordered_path_node_ids_unordered_edge_list() -> None:
    edges = [_edge("c", "P2", "b"), _edge("a", "P1", "b")]
    assert _ordered_path_node_ids("a", "c", edges) == ["a", "b", "c"]
    assert _ordered_path_node_ids("a", "z", edges) == []
