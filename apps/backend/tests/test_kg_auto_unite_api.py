from __future__ import annotations

import os

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import AuditEvent, EntityType, KgEntity, KgEntityMention
from doktok_core.config import Settings
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TENANT = "tenant-a"
TOKENS = {"tok-a": TENANT}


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


def _p(eid: str, name: str) -> KgEntity:
    return KgEntity(
        id=eid,
        tenant_id=TENANT,
        entity_type=EntityType.PERSON,
        normalized_value=name.lower(),
        display_name=name,
    )


def _seed_docs(
    kg: InMemoryKnowledgeGraphRepository, eid: str, name: str, n_docs: int, prefix: str
) -> None:
    for i in range(n_docs):
        doc_id = f"{prefix}-doc-{i}"
        m = KgEntityMention(
            mention_id=f"{doc_id}-m-{eid}",
            tenant_id=TENANT,
            canonical_entity_id=eid,
            document_id=doc_id,
            entity_type=EntityType.PERSON,
            normalized_value=name.lower(),
        )
        kg.replace_mentions_for_document(TENANT, doc_id, [m])


def _seed_kg() -> InMemoryKnowledgeGraphRepository:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            # Group A: 7 total docs, 5/7 = 71.4% on survivor -> qualifies (>5 & >70%, also <75%)
            _p("canon", "viviana-cornelia cotirlea"),
            _p("v1", "frau viviana cotirlea"),
            _p("v2", "cotirleaviviana"),
            _p("v3", "cotirlea viviana-corne1ia"),
            # Group B: 6 total docs but only 2/6 = 33% on survivor -> stays
            _p("b1", "barbara schmidt"),
            _p("b2", "schmidt barbara"),
            # Group C: 4 total docs (3/4 = 75%) -> merges under R2 (>=4 docs & >70%)
            _p("j1", "josef berger"),
            _p("j2", "berger josef"),
        ]
    )
    _seed_docs(kg, "canon", "viviana-cornelia cotirlea", 5, "a")
    _seed_docs(kg, "v1", "frau viviana cotirlea", 1, "av1")
    _seed_docs(kg, "v2", "cotirleaviviana", 1, "av2")
    _seed_docs(kg, "b1", "barbara schmidt", 2, "bb1")
    _seed_docs(kg, "b2", "schmidt barbara", 4, "bb2")
    _seed_docs(kg, "j1", "josef berger", 3, "jb1")
    _seed_docs(kg, "j2", "berger josef", 1, "jb2")
    return kg


def test_auto_merge_unites_only_qualifying_groups_and_writes_audit() -> None:
    kg = _seed_kg()
    audit = _Audit()
    client = _client(kg, audit)
    headers = {"Authorization": "Bearer tok-a"}

    pre = client.post("/api/v1/entities/resolution/preview", json={}, headers=headers).json()
    pre_by_canon = {c["canonical_id"]: c for c in pre["clusters"]}
    # Barbara canonical chosen by survivorship (most doc support on b2) — 33% share stays
    barb_canon = next(
        cid for cid, c in pre_by_canon.items() if "b2" in c["alias_ids"] or cid == "b2"
    )
    josef_canon = next(
        cid for cid, c in pre_by_canon.items() if "j2" in c["alias_ids"] or cid == "j1"
    )
    assert "canon" in pre_by_canon

    resp = client.post("/api/v1/entities/resolution/auto-merge", json={}, headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["auto_merged_groups"] == 2
    assert data["auto_merged_aliases"] == 4

    # Qualifying groups are NOT shown in returned clusters; non-qualifying groups remain.
    remaining_ids = {c["canonical_id"] for c in data["clusters"]}
    assert "canon" not in remaining_ids
    assert barb_canon in remaining_ids
    assert "j1" not in remaining_ids and "j2" not in remaining_ids
    assert josef_canon not in remaining_ids

    # Folded via canonical alias map (same as manual unite) and mentions re-pointed.
    amap = kg.alias_map(TENANT)
    assert amap[("PERSON", "frau viviana cotirlea")] == "canon"
    assert amap[("PERSON", "cotirleaviviana")] == "canon"
    assert amap[("PERSON", "berger josef")] == "j1"
    support = kg.node_support_counts(TENANT)
    assert support["canon"][0] == 7

    # One entity.auto_merged audit event per merged group, with full rule + lineage detail.
    auto_events = [e for e in audit.events if e.event_type == "entity.auto_merged"]
    assert len(auto_events) == 2
    ev = next(e for e in auto_events if e.record_id == "canon")
    assert ev.record_kind == "entity"
    assert ev.record_id == "canon"
    assert ev.severity == "info"
    assert ev.phase == "user"
    assert ev.metadata["method"] == "auto_unite"
    assert ev.metadata["trigger"] == "duplicates_inbox"
    assert ev.actor_kind == "user"
    assert ev.metadata["total_docs"] == 7
    assert ev.metadata["canonical_docs"] == 5
    assert ev.metadata["survivor_share"] == round(5 / 7, 4)
    assert set(ev.metadata["alias_ids"]) == {"v1", "v2", "v3"}
    assert ev.metadata["min_docs_exclusive"] == 3
    assert ev.metadata["min_survivor_share_exclusive"] == 0.7
    assert "Auto-united" in ev.description

    # Idempotent: re-running merges nothing new and adds no duplicate audit rows.
    second = client.post("/api/v1/entities/resolution/auto-merge", json={}, headers=headers)
    assert second.status_code == 200
    assert second.json()["auto_merged_groups"] == 0
    assert len([e for e in audit.events if e.event_type == "entity.auto_merged"]) == 2

    # Fold is undoable via split (lineage preserved by unite_entities).
    assert bool(kg.split_entity(TENANT, "v1"))


def test_manual_unite_without_display_name_sets_clean_plain_label() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            _p("blob", "dr.med.grigorecipriandeaconescu"),
            KgEntity(
                id="clean",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="Grigore Ciprian Deaconescu",
                display_name="Grigore (Ciprian) Deaconescu",
            ),
        ]
    )
    audit = _Audit()
    client = _client(kg, audit)
    headers = {"Authorization": "Bearer tok-a"}
    # Fold clean alias INTO blob survivor with display_name=None -> clean plain label.
    r = client.post(
        "/api/v1/entities/unite",
        json={"canonical_id": "blob", "alias_ids": ["clean"], "display_name": None},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["canonical"]["display_name"] == "Grigore Ciprian Deaconescu"
    assert audit.events[-1].metadata.get("display_name") == "Grigore Ciprian Deaconescu"
