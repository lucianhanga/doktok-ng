from doktok_contracts.schemas import AuditEvent, EntityType, KgEntity, KgEntityMention
from doktok_core.config import Settings
from doktok_core.knowledge_graph.alias import resolve_tenant_aliases
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.resolver import (
    ResolutionCluster,
    cluster_group_docs,
    qualifies_for_auto_unite,
    run_auto_unite_pass,
)


def _cl(
    canon_docs: int, alias_docs: tuple[int, ...], n_aliases: int | None = None
) -> ResolutionCluster:
    aliases = tuple(f"a{i}" for i in range(n_aliases if n_aliases is not None else len(alias_docs)))
    labels = tuple(f"A{i}" for i in range(len(aliases)))
    return ResolutionCluster(
        canonical_id="canon",
        canonical_label="Canon",
        canonical_value="canon",
        alias_ids=aliases,
        alias_labels=labels,
        methods=("token_set",),
        tier="tier_a",
        canonical_docs=canon_docs,
        alias_docs=alias_docs,
    )


def test_docs_threshold_default_is_at_least_4() -> None:
    # R2 (#1066): >= 4 total docs (min_docs_exclusive=3). 3 total docs (2/3=66.7%) cannot exceed 70%
    # anyway; explicit override min_docs_exclusive=5 still requires strictly >5.
    c4 = _cl(3, (1,))
    assert cluster_group_docs(c4) == 4
    assert qualifies_for_auto_unite(c4) is True
    assert qualifies_for_auto_unite(c4, min_docs_exclusive=4) is False
    c5 = _cl(4, (1,))
    assert cluster_group_docs(c5) == 5
    assert qualifies_for_auto_unite(c5) is True
    assert qualifies_for_auto_unite(c5, min_docs_exclusive=5) is False


def test_share_threshold_is_strictly_greater_than_70_percent() -> None:
    # Exactly 0.70 (7 of 10) is NOT eligible; above 0.70 (5 of 7 = 71.4%) IS eligible.
    eq = _cl(7, (3,))
    assert eq.canonical_docs / cluster_group_docs(eq) == 0.7
    assert qualifies_for_auto_unite(eq) is False
    above = _cl(5, (2,))
    assert 5 / 7 > 0.7
    assert qualifies_for_auto_unite(above) is True


def test_zero_docs_and_empty_aliases_never_auto_unite() -> None:
    assert qualifies_for_auto_unite(_cl(0, (0,))) is False
    assert qualifies_for_auto_unite(_cl(10, (), n_aliases=0)) is False


def test_custom_thresholds_respected() -> None:
    c = _cl(3, (1,))
    assert qualifies_for_auto_unite(c, min_docs_exclusive=3, min_share_exclusive=0.5) is True
    assert qualifies_for_auto_unite(c, min_docs_exclusive=4, min_share_exclusive=0.5) is False


class _Audit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)

    def list_events(self, tenant_id: str, **kwargs: object) -> list[AuditEvent]:
        return [e for e in self.events if e.tenant_id == tenant_id]


def _person(eid: str, name: str) -> KgEntity:
    return KgEntity(
        id=eid,
        tenant_id="tenant-a",
        entity_type=EntityType.PERSON,
        normalized_value=name.lower(),
        display_name=name,
    )


def _mention(doc_id: str, eid: str, val: str) -> KgEntityMention:
    return KgEntityMention(
        mention_id=f"{doc_id}-{eid}",
        tenant_id="tenant-a",
        canonical_entity_id=eid,
        document_id=doc_id,
        entity_type=EntityType.PERSON,
        normalized_value=val,
    )


def test_run_auto_unite_pass_audits_worker_merges_and_is_idempotent() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            _person("canon", "viviana-cornelia cotirlea"),
            _person("v1", "frau viviana cotirlea"),
            _person("v2", "cotirleaviviana"),
        ]
    )
    for i in range(5):
        kg.replace_mentions_for_document(
            "tenant-a", f"d{i}", [_mention(f"d{i}", "canon", "viviana-cornelia cotirlea")]
        )
    kg.replace_mentions_for_document(
        "tenant-a", "dv1", [_mention("dv1", "v1", "frau viviana cotirlea")]
    )
    audit = _Audit()

    summary = run_auto_unite_pass(
        kg,
        audit,
        "tenant-a",
        actor="kg-auto-merge-worker",
        actor_kind="worker",
        trigger="worker_schedule",
    )
    assert summary.merged_groups == 1
    assert summary.merged_aliases >= 1
    auto = [e for e in audit.events if e.event_type == "entity.auto_merged"]
    assert len(auto) == 1
    ev = auto[0]
    assert ev.actor == "kg-auto-merge-worker"
    assert ev.actor_kind == "worker"
    assert ev.metadata["trigger"] == "worker_schedule"
    assert ev.record_kind == "entity"

    again = run_auto_unite_pass(kg, audit, "tenant-a", trigger="worker_schedule")
    assert again.merged_groups == 0
    assert len([e for e in audit.events if e.event_type == "entity.auto_merged"]) == 1


def test_resolve_tenant_aliases_logs_every_fold_in_activity() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            KgEntity(
                id="a1",
                tenant_id="tenant-a",
                entity_type=EntityType.ORG,
                normalized_value="m-net",
            ),
            KgEntity(
                id="c1",
                tenant_id="tenant-a",
                entity_type=EntityType.ORG,
                normalized_value="m-net telekommunikations gmbh",
            ),
        ]
    )
    audit = _Audit()
    merged = resolve_tenant_aliases(
        kg, "tenant-a", audit=audit, actor="kg-alias-worker", actor_kind="worker"
    )
    assert merged == 1
    auto = [e for e in audit.events if e.event_type == "entity.auto_merged"]
    assert len(auto) == 1
    assert auto[0].metadata["method"] == "alias_containment"
    assert auto[0].metadata["trigger"] == "worker_alias_pass"
    assert auto[0].actor_kind == "worker"

    assert resolve_tenant_aliases(kg, "tenant-a", audit=audit) == 0
    assert len([e for e in audit.events if e.event_type == "entity.auto_merged"]) == 1


def test_settings_defaults_are_minute_auto_merge_enabled() -> None:
    st = Settings(
        env="test",
        tenant_tokens={},
        ollama_base_url="http://127.0.0.1:9",
        _env_file=None,
    )  # type: ignore[call-arg]
    assert st.kg_auto_merge is True
    assert st.kg_auto_merge_interval_seconds == 60.0


def test_run_auto_unite_pass_reports_progress() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities(
        [
            _person("canon", "viviana-cornelia cotirlea"),
            _person("v1", "frau viviana cotirlea"),
            _person("v2", "cotirleaviviana"),
        ]
    )
    for i in range(5):
        kg.replace_mentions_for_document(
            "tenant-a", f"d{i}", [_mention(f"d{i}", "canon", "viviana-cornelia cotirlea")]
        )
    kg.replace_mentions_for_document(
        "tenant-a", "dv1", [_mention("dv1", "v1", "frau viviana cotirlea")]
    )
    calls: list[tuple[int, int]] = []
    run_auto_unite_pass(kg, _Audit(), "tenant-a", on_progress=lambda d, t: calls.append((d, t)))
    assert calls and calls[0] == (0, len(calls) - 1)
    assert calls[-1] == (len(calls) - 1, len(calls) - 1)
