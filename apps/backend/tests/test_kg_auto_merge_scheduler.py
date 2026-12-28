from __future__ import annotations

import os
import threading
import time

import pytest
from doktok_api.kg_auto_merge_scheduler import KgAutoMergeScheduler
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import AuditEvent, EntityType, KgEntity, KgEntityMention
from doktok_core.config import Settings
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.resolver import AutoUniteSummary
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


def _seed_kg() -> InMemoryKnowledgeGraphRepository:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            KgEntity(
                id="canon",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="viviana-cornelia cotirlea",
                display_name="viviana-cornelia cotirlea",
            ),
            KgEntity(
                id="v1",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value="frau viviana cotirlea",
                display_name="frau viviana cotirlea",
            ),
        ]
    )
    for i in range(5):
        m = KgEntityMention(
            mention_id=f"d{i}-m",
            tenant_id=TENANT,
            canonical_entity_id="canon",
            document_id=f"d{i}",
            entity_type=EntityType.PERSON,
            normalized_value="viviana-cornelia cotirlea",
        )
        kg.replace_mentions_for_document(TENANT, f"d{i}", [m])
    m1 = KgEntityMention(
        mention_id="dv1-m",
        tenant_id=TENANT,
        canonical_entity_id="v1",
        document_id="dv1",
        entity_type=EntityType.PERSON,
        normalized_value="frau viviana cotirlea",
    )
    kg.replace_mentions_for_document(TENANT, "dv1", [m1])
    return kg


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


def test_scheduler_run_tracked_timing_and_schedule_timestamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kg = _seed_kg()
    audit = _Audit()
    scheduler = KgAutoMergeScheduler([TENANT], lambda: kg, lambda: audit)

    summary = scheduler.run_tracked(
        TENANT, trigger="duplicates_inbox", actor="tester", actor_kind="user"
    )
    snap = scheduler.snapshot(TENANT)
    assert summary.merged_groups == 1
    assert snap["running"] is False
    assert snap["last_trigger"] == "duplicates_inbox"
    assert snap["last_merged_groups"] == 1
    assert snap["last_finished_at"] is not None
    assert snap["last_scheduled_finished_at"] is None
    assert snap["interval_seconds"] == 60.0
    assert snap["next_run_at"] > time.time() + 50

    monkeypatch.setattr(
        "doktok_api.kg_auto_merge_scheduler.run_auto_unite_pass",
        lambda *a, **kw: (
            kw["on_progress"](0, 2),
            kw["on_progress"](1, 2),
            kw["on_progress"](2, 2),
            AutoUniteSummary(merged_groups=2, merged_aliases=3),
        )[-1],
    )
    slow_scheduler = KgAutoMergeScheduler(
        [TENANT],
        lambda: kg,
        lambda: audit,
        slow_threshold_seconds=0.0,
    )
    slow_scheduler.run_tracked(TENANT, trigger="schedule", actor="w", actor_kind="worker")
    slow_snap = slow_scheduler.snapshot(TENANT)
    assert slow_snap["interval_seconds"] == 180.0
    assert slow_snap["last_scheduled_finished_at"] == slow_snap["last_finished_at"]
    assert slow_snap["last_merged_groups"] == 2
    assert slow_snap["last_merged_aliases"] == 3


def test_scheduler_per_tenant_lock_raises_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = threading.Event()
    release = threading.Event()

    def _blocking_pass(*args: object, **kwargs: object) -> AutoUniteSummary:
        entered.set()
        release.wait(timeout=3.0)
        return AutoUniteSummary(merged_groups=0, merged_aliases=0)

    monkeypatch.setattr("doktok_api.kg_auto_merge_scheduler.run_auto_unite_pass", _blocking_pass)
    scheduler = KgAutoMergeScheduler([TENANT], _seed_kg, _Audit)
    results: list[str] = []

    def _first() -> None:
        scheduler.run_tracked(TENANT, trigger="schedule", actor="w", actor_kind="worker")
        results.append("done")

    t = threading.Thread(target=_first)
    t.start()
    assert entered.wait(timeout=2.0)
    assert scheduler.snapshot(TENANT)["running"] is True
    assert scheduler.snapshot(TENANT)["run_phase"] == "planning"
    with pytest.raises(RuntimeError, match="kg_resolution_busy"):
        scheduler.run_tracked(TENANT, trigger="duplicates_inbox", actor="u", actor_kind="user")
    release.set()
    t.join(timeout=3.0)
    assert results == ["done"]
    assert scheduler.snapshot(TENANT)["running"] is False


def test_resolution_status_and_auto_merge_endpoints() -> None:
    kg = _seed_kg()
    audit = _Audit()
    client = _client(kg, audit)
    headers = {"Authorization": "Bearer tok-a"}

    before = client.get("/api/v1/entities/resolution/status", headers=headers)
    assert before.status_code == 200, before.text
    data = before.json()
    assert data["running"] is False
    assert data["last_trigger"] is None
    assert data["last_scheduled_finished_at"] is None
    assert data["interval_seconds"] == 60.0
    assert data["server_time"] is not None

    resp = client.post("/api/v1/entities/resolution/auto-merge", json={}, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["auto_merged_groups"] == 1

    after = client.get("/api/v1/entities/resolution/status", headers=headers).json()
    assert after["last_trigger"] == "duplicates_inbox"
    assert after["last_merged_groups"] == 1
    assert after["last_duration_ms"] is not None
    assert after["last_finished_at"] is not None
    assert after["last_scheduled_finished_at"] is None
