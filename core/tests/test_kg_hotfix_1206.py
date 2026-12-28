from __future__ import annotations

import unittest.mock as mock
from collections.abc import Sequence

import pytest
from doktok_contracts.schemas import (
    AliasFold,
    AuditEvent,
    EntityType,
    FamilyFocusPerson,
    KgEntity,
    KgEntityMention,
    KgMergeSuggestion,
)
from doktok_core.config import Settings
from doktok_core.knowledge_graph.alias import compute_alias_folds, resolve_tenant_aliases
from doktok_core.knowledge_graph.entity_resolution import merge_adjudication_pair_key
from doktok_core.knowledge_graph.family_focus import focus_matches_entity
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.person_match import PersonOcrCascade
from doktok_core.knowledge_graph.resolver import (
    ResolutionPlan,
    plan_person_merges,
    run_auto_unite_pass,
    run_person_resolution,
)

T = "tenant-hotfix-1206"


class _Audit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)

    def list_events(self, tenant_id: str, **kwargs: object) -> list[AuditEvent]:
        return [e for e in self.events if e.tenant_id == tenant_id]


def _ent(nid: str, value: str, etype: EntityType = EntityType.PERSON) -> KgEntity:
    return KgEntity(id=nid, tenant_id=T, entity_type=etype, normalized_value=value)


def _mention(mid: str, eid: str, doc: str, val: str) -> KgEntityMention:
    return KgEntityMention(
        mention_id=mid,
        tenant_id=T,
        canonical_entity_id=eid,
        document_id=doc,
        entity_type=EntityType.PERSON,
        normalized_value=val,
    )


def test_compute_alias_folds_excludes_person_and_non_root_nodes() -> None:
    person_nodes = [
        _ent("p1", "popescu", EntityType.PERSON),
        _ent("p2", "popescu ion marian", EntityType.PERSON),
        _ent("p3", "ion", EntityType.PERSON),
        _ent("p4", "ion popescu", EntityType.PERSON),
    ]
    assert compute_alias_folds(person_nodes) == []

    non_root_alias = _ent("a1", "m-net", EntityType.ORG).model_copy(
        update={"canonical_id": "other"}
    )
    non_root_target = _ent("c1", "m-net telekommunikations gmbh", EntityType.ORG).model_copy(
        update={"canonical_id": "other"}
    )
    root_target = _ent("c2", "m-net telekommunikations gmbh", EntityType.ORG)
    assert compute_alias_folds([non_root_alias, root_target]) == []
    assert compute_alias_folds([_ent("a2", "m-net", EntityType.ORG), non_root_target]) == []
    folds = compute_alias_folds([_ent("a2", "m-net", EntityType.ORG), root_target])
    assert [(f.alias_id, f.canonical_id) for f in folds] == [("a2", "c2")]


def test_resolve_tenant_aliases_reversible_respects_rejections_and_audits_applied_only() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    alias_n = _ent("org-a", "m-net", EntityType.ORG)
    canon_n = _ent("org-c", "m-net telekommunikations gmbh", EntityType.ORG)
    kg.upsert_entities([alias_n, canon_n])

    kg.reject_merge(
        T, merge_adjudication_pair_key(alias_n.normalized_value, canon_n.normalized_value)
    )
    audit = _Audit()
    assert resolve_tenant_aliases(kg, T, audit=audit) == 0
    assert audit.events == []
    assert kg._entities["org-a"].canonical_id is None

    kg2 = InMemoryKnowledgeGraphRepository()
    kg2.upsert_entities([alias_n, canon_n])
    audit2 = _Audit()
    assert resolve_tenant_aliases(kg2, T, audit=audit2) == 1
    # Node is NEVER hard-deleted; it is kept as an alias pointing at the canonical root.
    assert "org-a" in kg2._entities
    assert kg2._entities["org-a"].canonical_id == "org-c"
    got_org_a = kg2.get_entity(T, "org-a")
    assert got_org_a is not None and got_org_a.id == "org-c"
    assert len(audit2.events) == 1
    details = audit2.events[0].metadata
    assert details["reversible_via"] == "entity.split"
    assert details["method"] == "alias_containment"
    assert details["alias_ids"] == ["org-a"]
    assert kg2.split_entity(T, "org-a") is True
    assert kg2._entities["org-a"].canonical_id is None

    # Port-level resolve_aliases must also be reversible (no DELETE without lineage).
    kg3 = InMemoryKnowledgeGraphRepository()
    kg3.upsert_entities([alias_n, canon_n])
    assert (
        kg3.resolve_aliases(
            T,
            [
                AliasFold(
                    alias_id="org-a",
                    alias_type="ORG",
                    alias_normalized="m-net",
                    canonical_id="org-c",
                )
            ],
        )
        == 1
    )
    assert "org-a" in kg3._entities
    assert kg3.split_entity(T, "org-a") is True


def test_settings_kg_alias_fold_defaults_false_and_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DOKTOK_KG_ALIAS_FOLD", raising=False)
    st = Settings(  # type: ignore[call-arg]
        env="test", tenant_tokens={}, ollama_base_url="http://127.0.0.1:9", _env_file=None
    )
    assert st.kg_alias_fold is False
    monkeypatch.setenv("DOKTOK_KG_ALIAS_FOLD", "true")
    st2 = Settings(  # type: ignore[call-arg]
        env="test", tenant_tokens={}, ollama_base_url="http://127.0.0.1:9", _env_file=None
    )
    assert st2.kg_alias_fold is True


@pytest.mark.parametrize(
    ("name_a", "name_b"),
    [
        ("alexandru popescu", "alexandra popescu"),
        ("cristian popescu", "cristina popescu"),
        ("daniel popescu", "daniela popescu"),
        ("marian popescu", "mariana popescu"),
        ("alexandru markl", "alexandra markl"),
    ],
)
def test_distinct_given_names_never_tier_a_and_land_in_review(name_a: str, name_b: str) -> None:
    nodes = [_ent("n1", name_a), _ent("n2", name_b)]
    plan = plan_person_merges(nodes, {"n1": (20, 0), "n2": (1, 0)})
    assert plan.actions == ()
    assert plan.clusters == ()
    review_pairs = {frozenset((s.canonical_id, s.alias_id)) for s in plan.review}
    assert frozenset(("n1", "n2")) in review_pairs


def test_ion_iulian_never_merge_and_initial_only_name_guard() -> None:
    nodes = [_ent("ion1", "ion popescu"), _ent("ion2", "iulian popescu")]
    plan = plan_person_merges(nodes, {})
    assert plan.actions == () and plan.clusters == ()


def test_surname_ocr_typo_still_tier_a_and_score_pair_unchanged() -> None:
    a = _ent("s1", "viviana cotirlea")
    b = _ent("s2", "viviana cortirlea")
    assert PersonOcrCascade().score_pair(a, b) == ("ocr_typo", 0.82)
    plan = plan_person_merges([a, b], {})
    assert len(plan.actions) == 1


def test_initial_subset_and_unequal_cardinality_typo_not_tier_a_but_reviewed() -> None:
    p1 = _ent("p1", "p markl")
    p2 = _ent("p2", "p markl a")
    plan = plan_person_merges([p1, p2], {})
    assert plan.actions == ()
    assert any({s.canonical_id, s.alias_id} == {"p1", "p2"} for s in plan.review)

    t1 = _ent("t1", "vivianna cotirlea")
    t2 = _ent("t2", "viviana cornelia cotirlea")
    assert PersonOcrCascade().score_pair(t1, t2) == ("ocr_typo", 0.78)
    plan2 = plan_person_merges([t1, t2], {})
    assert plan2.actions == ()
    assert any({s.canonical_id, s.alias_id} == {"t1", "t2"} for s in plan2.review)


def _bridge_names() -> tuple[KgEntity, KgEntity, KgEntity, str]:
    a = _ent("ba", "viviana cotirlea")
    b = _ent("bb", "cotirleaviviana")
    c = _ent("bc", "viviana-cornelia cotirlea")
    pk = merge_adjudication_pair_key(a.normalized_value, c.normalized_value)
    return a, b, c, pk


def _assert_no_rejected_pair_in_plan(
    plan: ResolutionPlan, rejected: set[str], by_id: dict[str, KgEntity]
) -> None:
    for cl in plan.clusters:
        ids = [cl.canonical_id, *cl.alias_ids]
        for i, x in enumerate(ids):
            for y in ids[i + 1 :]:
                pk = merge_adjudication_pair_key(
                    by_id[x].normalized_value, by_id[y].normalized_value
                )
                assert pk not in rejected
    for act in plan.actions:
        pk = merge_adjudication_pair_key(
            by_id[act.canonical_id].normalized_value, by_id[act.alias_id].normalized_value
        )
        assert pk not in rejected


def test_rejected_pair_never_merged_via_transitive_bridge() -> None:
    a, b, c, pk = _bridge_names()
    by_id = {n.id: n for n in (a, b, c)}
    rejected = {pk}
    plan = plan_person_merges(
        [a, b, c], {"bc": (10, 0), "ba": (1, 0), "bb": (1, 0)}, rejected_keys=rejected
    )
    _assert_no_rejected_pair_in_plan(plan, rejected, by_id)
    merged_ids = {act.alias_id for act in plan.actions}
    assert "ba" not in merged_ids or "bc" not in {act.canonical_id for act in plan.actions}

    # Pure transitive bridge with NO direct suggestion between A and C at all.
    only_edges = [
        KgMergeSuggestion(
            tenant_id=T,
            entity_type=EntityType.PERSON,
            canonical_id="ba",
            canonical_value=a.normalized_value,
            alias_id="bb",
            alias_value=b.normalized_value,
            method="token_set",
            score=1.0,
        ),
        KgMergeSuggestion(
            tenant_id=T,
            entity_type=EntityType.PERSON,
            canonical_id="bb",
            canonical_value=b.normalized_value,
            alias_id="bc",
            alias_value=c.normalized_value,
            method="token_subset",
            score=0.85,
        ),
    ]

    def fake_propose(self: object, *args: object, **kwargs: object) -> list[KgMergeSuggestion]:
        return list(only_edges)

    with mock.patch.object(PersonOcrCascade, "propose", fake_propose):
        bridged = plan_person_merges([a, b, c], {}, rejected_keys=rejected)
    _assert_no_rejected_pair_in_plan(bridged, rejected, by_id)
    clustered = {m for cl in bridged.clusters for m in (cl.canonical_id, *cl.alias_ids)}
    assert not {"ba", "bc"}.issubset(clustered)


def test_plan_merge_score_method_from_actual_root_edge_not_incident_best(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = _ent("root", "viviana cotirlea")
    m1 = _ent("m1", "frau viviana cotirlea")
    m2 = _ent("m2", "viviana cornelia cotirlea")
    sugs = [
        KgMergeSuggestion(
            tenant_id=T,
            entity_type=EntityType.PERSON,
            canonical_id=r.id,
            canonical_value=r.normalized_value,
            alias_id=m1.id,
            alias_value=m1.normalized_value,
            method="token_set",
            score=1.0,
        ),
        KgMergeSuggestion(
            tenant_id=T,
            entity_type=EntityType.PERSON,
            canonical_id=m1.id,
            canonical_value=m1.normalized_value,
            alias_id=m2.id,
            alias_value=m2.normalized_value,
            method="token_set",
            score=1.0,
        ),
        KgMergeSuggestion(
            tenant_id=T,
            entity_type=EntityType.PERSON,
            canonical_id=r.id,
            canonical_value=r.normalized_value,
            alias_id=m2.id,
            alias_value=m2.normalized_value,
            method="token_subset",
            score=0.85,
        ),
    ]
    monkeypatch.setattr(PersonOcrCascade, "propose", lambda self, *a, **kw: list(sugs))
    plan = plan_person_merges([r, m1, m2], {r.id: (10, 0), m1.id: (1, 0), m2.id: (1, 0)})
    by_alias = {a.alias_id: a for a in plan.actions}
    assert by_alias[m2.id].canonical_id == r.id
    assert (by_alias[m2.id].method, by_alias[m2.id].score) == ("token_subset", 0.85)


def test_run_person_resolution_and_auto_unite_never_merge_rejected_bridge() -> None:
    a, b, c, pk = _bridge_names()
    kg = InMemoryKnowledgeGraphRepository()
    kg.upsert_entities([a, b, c])
    kg.reject_merge(T, pk)
    # Give C enough support that auto-unite doc/share rule would fire if bridge merged.
    for i in range(6):
        kg.replace_mentions_for_document(
            T, f"dc{i}", [_mention(f"dc{i}-m", c.id, f"dc{i}", c.normalized_value)]
        )
    kg.replace_mentions_for_document(T, "da", [_mention("da-m", a.id, "da", a.normalized_value)])

    run_person_resolution(kg, T, apply=True)
    ga1, gc1 = kg.get_entity(T, a.id), kg.get_entity(T, c.id)
    assert ga1 is not None and gc1 is not None and ga1.id != gc1.id

    kg2 = InMemoryKnowledgeGraphRepository()
    kg2.upsert_entities([a, b, c])
    kg2.reject_merge(T, pk)
    for i in range(6):
        kg2.replace_mentions_for_document(
            T, f"dc{i}", [_mention(f"dc{i}-m", c.id, f"dc{i}", c.normalized_value)]
        )
    summary = run_auto_unite_pass(kg2, _Audit(), T)
    ga2, gc2 = kg2.get_entity(T, a.id), kg2.get_entity(T, c.id)
    assert ga2 is not None and gc2 is not None and ga2.id != gc2.id
    assert summary.merged_aliases >= 0


def test_auto_unite_sets_display_name_auto_true_and_full_split_restores_previous_label() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    canon = _ent("uc", "viviana-cornelia cotirlea").model_copy(
        update={
            "display_name": "Viviana (Cornelia) Cotirlea",
            "metadata": {"display_name_auto": True},
        }
    )
    a1 = _ent("ua1", "frau viviana cotirlea")
    kg.upsert_entities([canon, a1])
    for i in range(6):
        kg.replace_mentions_for_document(
            T, f"u-d{i}", [_mention(f"u-m{i}", canon.id, f"u-d{i}", canon.normalized_value)]
        )
    before_node = kg.get_entity(T, canon.id)
    assert before_node is not None
    before_label = before_node.display_name
    audit = _Audit()
    summary = run_auto_unite_pass(kg, audit, T, trigger="worker_schedule")
    assert summary.merged_groups == 1
    got = kg.get_entity(T, canon.id)
    assert got is not None and got.display_name == "Viviana Cornelia Cotirlea"
    assert got.metadata.get("display_name_auto") is True
    assert audit.events[0].metadata.get("previous_display_name") == before_label

    assert kg.split_entity(T, a1.id) is True
    restored = kg.get_entity(T, canon.id)
    assert restored is not None
    assert restored.display_name == before_label


def test_auto_unite_candidate_order_exception_isolation_and_failed_count() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    # Group 1: lower survivor share (4/5 = 0.8) but id sorts first.
    g1_c = _ent("a-g1", "viviana cornelia cotirlea")
    g1_a = _ent("a-g1x", "frau viviana cornelia cotirlea")
    # Group 2: higher survivor share (9/10 = 0.9) but id sorts later.
    g2_c = _ent("z-g2", "grigore ciprian deaconescu")
    g2_a = _ent("z-g2x", "frau grigore ciprian deaconescu")
    kg.upsert_entities([g1_c, g1_a, g2_c, g2_a])
    for i in range(4):
        kg.replace_mentions_for_document(
            T, f"g1-d{i}", [_mention(f"g1-m{i}", g1_c.id, f"g1-d{i}", g1_c.normalized_value)]
        )
    kg.replace_mentions_for_document(
        T, "g1-ad", [_mention("g1-am", g1_a.id, "g1-ad", g1_a.normalized_value)]
    )
    for i in range(9):
        kg.replace_mentions_for_document(
            T, f"g2-d{i}", [_mention(f"g2-m{i}", g2_c.id, f"g2-d{i}", g2_c.normalized_value)]
        )
    kg.replace_mentions_for_document(
        T, "g2-ad", [_mention("g2-am", g2_a.id, "g2-ad", g2_a.normalized_value)]
    )

    calls: list[str] = []
    orig_unite = kg.unite_entities

    def flaky_unite(
        tenant_id: str,
        canonical_id: str,
        alias_ids: Sequence[str],
        **kwargs: object,
    ) -> int:
        calls.append(canonical_id)
        if len(calls) == 1:
            raise RuntimeError("simulated group failure")
        return orig_unite(tenant_id, canonical_id, alias_ids, **kwargs)  # type: ignore[arg-type]

    kg.unite_entities = flaky_unite  # type: ignore[method-assign]
    audit = _Audit()
    summary = run_auto_unite_pass(kg, audit, T)
    assert calls[0] == g2_c.id  # higher survivor share folded first
    assert calls == [g2_c.id, g1_c.id]
    assert summary.failed_groups == 1
    assert summary.merged_groups == 1
    auto_events = [e for e in audit.events if e.event_type == "entity.auto_merged"]
    assert len(auto_events) == 1
    assert auto_events[0].metadata["canonical_id"] == g1_c.id


def test_focus_matches_entity_linked_id_never_falls_back_to_label() -> None:
    klaus = _ent("e-klaus", "klaus aigner")
    entry = FamilyFocusPerson(id="f1", label="K Aigner", entity_id="e-kirsten")
    assert focus_matches_entity(entry, klaus) is False
    kirsten = _ent("e-kirsten", "renamed node")
    assert focus_matches_entity(entry, kirsten) is True

    linked_old = FamilyFocusPerson(id="f2", label="Klaus Aigner", entity_id="old-merged-id")
    assert focus_matches_entity(linked_old, klaus, resolved_ids=["someone-else"]) is False
    assert focus_matches_entity(linked_old, klaus, resolved_ids=["e-klaus"]) is True


def test_inmemory_add_family_focus_updates_label_and_entity_id() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    first = kg.add_family_focus(T, "Kirsten", entity_id="e1")
    updated = kg.add_family_focus(T, "Kirsten Aigner", entity_id="e1")
    assert updated.id == first.id
    assert updated.label == "Kirsten Aigner" and updated.entity_id == "e1"

    second = kg.add_family_focus(T, "Lucian Hanga")
    assert second.entity_id is None
    filled = kg.add_family_focus(T, "Lucian Hanga", entity_id="e2")
    assert filled.entity_id == "e2"
    kept = kg.add_family_focus(T, "Lucian Hanga", entity_id=None)
    assert kept.entity_id == "e2"


def test_split_missing_lineage_returns_false_without_detaching() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    a = _ent("sa", "viviana cotirlea")
    b = _ent("sb", "viviana cotirlea alias").model_copy(update={"canonical_id": a.id})
    kg.upsert_entities([a])
    kg._entities[b.id] = b
    assert kg.split_entity(T, b.id) is False
    assert kg._entities[b.id].canonical_id == a.id
