"""#1206 Postgres integration: reversible merges, lineage chains, metadata and auto-unite."""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from doktok_contracts.schemas import (
    Document,
    DocumentEntity,
    DocumentStatus,
    EntityType,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    KgEntityMention,
)
from doktok_core.knowledge_graph.alias import resolve_tenant_aliases
from doktok_core.knowledge_graph.entity_resolution import merge_adjudication_pair_key
from doktok_core.knowledge_graph.predicates import canonical_edge_id, family_pair_key
from doktok_core.knowledge_graph.resolver import run_auto_unite_pass
from doktok_storage_postgres import (
    Database,
    PostgresAuditLogRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
    PostgresKnowledgeGraphRepository,
)


@pytest.fixture
def tenant_id(db: Database) -> Iterator[str]:
    tid = f"test-kg1206-{uuid.uuid4().hex[:12]}"
    yield tid
    with db.connection() as conn:
        conn.execute("DELETE FROM kg_merge_lineage WHERE tenant_id=%s", (tid,))
        conn.execute("DELETE FROM kg_entity_merge_log WHERE tenant_id=%s", (tid,))
        conn.execute("DELETE FROM kg_family_focus WHERE tenant_id=%s", (tid,))
        conn.execute("DELETE FROM kg_family_dismissal WHERE tenant_id=%s", (tid,))
        conn.execute("DELETE FROM kg_merge_rejection WHERE tenant_id=%s", (tid,))


def _doc(db: Database, tid: str, did: str) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=did,
            tenant_id=tid,
            sha256=uuid.uuid5(uuid.NAMESPACE_URL, did).hex
            + uuid.uuid5(uuid.NAMESPACE_DNS, did).hex[:32],
            original_filename=f"{did}.pdf",
            status=DocumentStatus.ACTIVE,
            storage_path=f"/tmp/{did}",
            created_at=datetime.now(UTC),
        )
    )


def _add_mention(
    db: Database,
    kg: PostgresKnowledgeGraphRepository,
    tid: str,
    eid: str,
    name: str,
    doc_id: str,
) -> str:
    _doc(db, tid, doc_id)
    mid = f"m-{eid}-{doc_id}-{uuid.uuid4().hex[:6]}"
    PostgresEntityRepository(db).add_entities(
        [
            DocumentEntity(
                id=mid,
                tenant_id=tid,
                document_id=doc_id,
                version_id="",
                entity_text=name,
                entity_type=EntityType.PERSON,
                normalized_value=name,
            )
        ]
    )
    kg.replace_mentions_for_document(
        tid,
        doc_id,
        [
            KgEntityMention(
                mention_id=mid,
                tenant_id=tid,
                canonical_entity_id=eid,
                document_id=doc_id,
                entity_type=EntityType.PERSON,
                normalized_value=name,
            )
        ],
    )
    return mid


def _add_person(
    db: Database,
    kg: PostgresKnowledgeGraphRepository,
    tid: str,
    eid: str,
    name: str,
    doc_id: str,
    *,
    metadata: dict[str, Any] | None = None,
    display_name: str | None = None,
) -> str:
    kg.upsert_entities(
        [
            KgEntity(
                id=eid,
                tenant_id=tid,
                entity_type=EntityType.PERSON,
                normalized_value=name,
                display_name=display_name,
                metadata=metadata or {"family_name": name.split()[-1]},
            )
        ]
    )
    return _add_mention(db, kg, tid, eid, name, doc_id)


def _add_org(db: Database, kg: PostgresKnowledgeGraphRepository, tid: str, name: str) -> str:
    oid = "o-" + uuid.uuid4().hex[:10]
    kg.upsert_entities(
        [KgEntity(id=oid, tenant_id=tid, entity_type=EntityType.ORG, normalized_value=name)]
    )
    return oid


def _add_edge(
    kg: PostgresKnowledgeGraphRepository,
    tid: str,
    src: str,
    dst: str,
    pred: str,
    doc_id: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> tuple[str, str]:
    eid = canonical_edge_id(tid, src, pred, dst)
    prov_id = f"prov-{eid[-12:]}-{uuid.uuid4().hex[:6]}"
    kg.add_edges(
        [
            KgEdge(
                id=eid,
                tenant_id=tid,
                src_entity_id=src,
                predicate=pred,
                dst_entity_id=dst,
                metadata=metadata or {},
            )
        ],
        [
            KgEdgeProvenance(
                id=prov_id,
                tenant_id=tid,
                edge_id=eid,
                document_id=doc_id,
                evidence=f"{pred} evidence",
            )
        ],
    )
    return eid, prov_id


def _mention_ids_for(kg: PostgresKnowledgeGraphRepository, tid: str, eid: str) -> set[str]:
    return {m.mention_id for m in kg.mentions_for_entity(tid, eid)}


def _node_canonical_id(db: Database, eid: str) -> str | None:
    with db.connection() as conn:
        row = conn.execute("SELECT canonical_id FROM kg_entities WHERE id=%s", (eid,)).fetchone()
    assert row is not None, f"node {eid} hard-deleted!"
    return None if row[0] is None else str(row[0])


def _all_prov_edge_map(db: Database, tenant_id: str, prov_ids: Sequence[str]) -> dict[str, str]:
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT id, edge_id FROM kg_edge_provenance WHERE tenant_id=%s AND id = ANY(%s)",
            (tenant_id, list(prov_ids)),
        ).fetchall()
    return {r[0]: r[1] for r in rows}


def test_pg_chained_merge_split_b_then_a_restores_mentions_edges_metadata(
    db: Database, tenant_id: str
) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    org = _add_org(db, kg, tid, "allianz")
    suffix = uuid.uuid4().hex[:8]
    a_id, b_id, c_id = f"na-{suffix}", f"nb-{suffix}", f"nc-{suffix}"
    ma = _add_person(db, kg, tid, a_id, "viviana cotirlea", f"d-a-{suffix}")
    mb = _add_person(db, kg, tid, b_id, "frau viviana cotirlea", f"d-b-{suffix}")
    _add_person(db, kg, tid, c_id, "viviana cornelia cotirlea", f"d-c-{suffix}")
    doc_b = f"d-b-{suffix}"
    doc_a = f"d-a-{suffix}"

    e_b_fam, p_b_fam = _add_edge(
        kg, tid, b_id, org, "RELATED_TO", doc_b, metadata={"source": "manual_family"}
    )
    e_a_ins, p_a_ins = _add_edge(
        kg,
        tid,
        a_id,
        org,
        "INSURED_BY",
        doc_a,
        metadata={"source": "manual", "manual_origin": "keep_a"},
    )
    e_b_ins, p_b_ins = _add_edge(
        kg,
        tid,
        b_id,
        org,
        "INSURED_BY",
        doc_b,
        metadata={"manual_origin": "doc_link", "extra_b": True},
    )
    assert e_a_ins != e_b_ins

    # b -> A then A -> C.
    assert kg.merge_entities(tid, a_id, b_id, method="manual", actor="tester") is True
    # Edge metadata preserved and merged onto surviving edge (survivor keys win on collision).
    merged_a_edges = {e.id: e for e in kg.edges_for_entity(tid, a_id)}
    merged_fam_id = canonical_edge_id(tid, a_id, "RELATED_TO", org)
    assert e_a_ins in merged_a_edges and merged_fam_id in merged_a_edges
    assert merged_a_edges[e_a_ins].metadata["source"] == "manual"
    assert merged_a_edges[e_a_ins].metadata["manual_origin"] == "keep_a"
    assert merged_a_edges[e_a_ins].metadata["extra_b"] is True
    assert merged_a_edges[merged_fam_id].metadata["source"] == "manual_family"

    assert kg.merge_entities(tid, c_id, a_id, method="manual", actor="tester") is True
    # Re-key invariant: active child b's lineage now points at current root C.
    assert _node_canonical_id(db, b_id) == c_id
    with db.connection() as conn:
        lin_root = conn.execute(
            "SELECT canonical_id FROM kg_merge_lineage WHERE tenant_id=%s AND alias_id=%s",
            (tid, b_id),
        ).fetchone()
    assert lin_root is not None and lin_root[0] == c_id

    # Split b from C: b restored with its OWN mentions, edges, provenance and edge metadata.
    assert kg.split_entity(tid, b_id, actor="tester") is True
    got_b = kg.get_entity(tid, b_id)
    assert got_b is not None and got_b.id == b_id
    assert _mention_ids_for(kg, tid, b_id) == {mb}
    b_edges = {e.id: e for e in kg.edges_for_entity(tid, b_id)}
    assert set(b_edges) == {e_b_fam, e_b_ins}
    assert b_edges[e_b_fam].metadata["source"] == "manual_family"
    assert b_edges[e_b_ins].metadata["manual_origin"] == "doc_link"
    assert b_edges[e_b_ins].metadata["extra_b"] is True
    prov_owner = _all_prov_edge_map(db, tid, [p_b_fam, p_b_ins, p_a_ins])
    assert prov_owner[p_b_fam] == e_b_fam
    assert prov_owner[p_b_ins] == e_b_ins

    # Split A from C afterwards: A gets ONLY its own remaining mention/edge, never re-swallows b.
    assert kg.split_entity(tid, a_id, actor="tester") is True
    assert _mention_ids_for(kg, tid, a_id) == {ma}
    assert _mention_ids_for(kg, tid, b_id) == {mb}
    assert _node_canonical_id(db, b_id) is None
    a_edges = {e.id: e for e in kg.edges_for_entity(tid, a_id)}
    assert e_a_ins in a_edges
    assert a_edges[e_a_ins].metadata["source"] == "manual"
    assert _all_prov_edge_map(db, tid, [p_a_ins, p_b_ins]) == {
        p_a_ins: e_a_ins,
        p_b_ins: e_b_ins,
    }


def test_pg_chained_merge_split_parent_first_then_children(db: Database, tenant_id: str) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    suffix = uuid.uuid4().hex[:8]
    a_id, b_id, c1_id, c2_id = (f"n-{k}-{suffix}" for k in ("a", "b", "c1", "c2"))
    ma = _add_person(db, kg, tid, a_id, "viviana cotirlea", f"pa-{suffix}")
    mb = _add_person(db, kg, tid, b_id, "frau viviana cotirlea", f"pb-{suffix}")
    mc = _add_person(db, kg, tid, c1_id, "viviana-cornelia cotirlea", f"pc-{suffix}")
    mtop = _add_person(db, kg, tid, c2_id, "viviana cornelia markl", f"pt-{suffix}")

    assert kg.merge_entities(tid, a_id, b_id, method="manual")
    assert kg.merge_entities(tid, a_id, c1_id, method="manual")
    assert kg.merge_entities(tid, c2_id, a_id, method="manual")

    # Split parent A from C first: A detaches and children b, c re-attach under A.
    assert kg.split_entity(tid, a_id, actor="tester") is True
    assert _node_canonical_id(db, a_id) is None
    assert _node_canonical_id(db, b_id) == a_id
    assert _node_canonical_id(db, c1_id) == a_id
    assert _mention_ids_for(kg, tid, a_id) == {ma} | {mb} | {mc}

    # Now split b and c from A: each finds its lineage (re-keyed to A) and restores its own items.
    assert kg.split_entity(tid, b_id, actor="tester") is True
    assert kg.split_entity(tid, c1_id, actor="tester") is True
    assert _mention_ids_for(kg, tid, a_id) == {ma}
    assert _mention_ids_for(kg, tid, b_id) == {mb}
    assert _mention_ids_for(kg, tid, c1_id) == {mc}
    assert _mention_ids_for(kg, tid, c2_id) == {mtop}


def test_pg_split_missing_lineage_returns_false_without_detaching_or_logging(
    db: Database, tenant_id: str
) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    suffix = uuid.uuid4().hex[:8]
    a_id, b_id = f"ml-a-{suffix}", f"ml-b-{suffix}"
    _add_person(db, kg, tid, a_id, "viviana cotirlea", f"mla-{suffix}")
    _add_person(db, kg, tid, b_id, "viviana cotirlea alias", f"mlb-{suffix}")
    # Simulate a legacy/stranded pointer with NO lineage row.
    with db.connection() as conn:
        conn.execute(
            "UPDATE kg_entities SET canonical_id=%s WHERE tenant_id=%s AND id=%s",
            (a_id, tid, b_id),
        )
    assert kg.split_entity(tid, b_id, actor="tester") is False
    assert _node_canonical_id(db, b_id) == a_id
    with db.connection() as conn:
        cnt = conn.execute(
            "SELECT count(*) FROM kg_entity_merge_log WHERE tenant_id=%s AND action='split'",
            (tid,),
        ).fetchone()
    assert cnt is not None and cnt[0] == 0


def test_pg_merge_already_merged_alias_resolves_root_without_stranding(
    db: Database, tenant_id: str
) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    suffix = uuid.uuid4().hex[:8]
    a_id, x_id, b_id = f"r-a-{suffix}", f"r-x-{suffix}", f"r-b-{suffix}"
    ma = _add_person(db, kg, tid, a_id, "viviana cotirlea", f"ra-{suffix}")
    mx = _add_person(db, kg, tid, x_id, "viviana cornelia cotirlea", f"rx-{suffix}")
    mb = _add_person(db, kg, tid, b_id, "frau viviana cotirlea", f"rb-{suffix}")

    assert kg.merge_entities(tid, x_id, b_id, method="manual") is True
    # Re-merging B into its current root X is a clean no-op False.
    assert kg.merge_entities(tid, x_id, b_id, method="manual") is False
    # Now merge already-merged B into A: resolves alias root X and merges X -> A.
    assert kg.merge_entities(tid, a_id, b_id, method="manual") is True
    assert _node_canonical_id(db, b_id) == a_id
    assert _node_canonical_id(db, x_id) == a_id
    assert _mention_ids_for(kg, tid, x_id) == set()  # nothing stranded on X
    assert _mention_ids_for(kg, tid, a_id) == {ma, mx, mb}

    # Splitting X from A restores X and its captured child B consistently.
    assert kg.split_entity(tid, x_id, actor="tester") is True
    assert _node_canonical_id(db, b_id) == x_id
    assert _mention_ids_for(kg, tid, x_id) == {mx, mb}


def test_pg_merge_manual_family_edge_metadata_keeps_family_suppression(
    db: Database, tenant_id: str
) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    suffix = uuid.uuid4().hex[:8]
    p1, p2, p3 = f"fp1-{suffix}", f"fp2-{suffix}", f"fp3-{suffix}"
    _add_person(
        db, kg, tid, p1, "marian cotirlea", f"f1-{suffix}", metadata={"family_name": "Cotirlea"}
    )
    _add_person(
        db, kg, tid, p2, "ion cotirlea", f"f2-{suffix}", metadata={"family_name": "Cotirlea"}
    )
    _add_person(
        db, kg, tid, p3, "vasile cotirlea", f"f3-{suffix}", metadata={"family_name": "Cotirlea"}
    )
    _add_edge(kg, tid, p2, p3, "RELATED_TO", f"f2-{suffix}", metadata={"source": "manual_family"})

    before = kg.list_shared_surname_groups(tid)
    assert len(before) == 1 and len(before[0].hidden_pairs) == 1

    # Merge p2 into p1: manual family edge moves to (p1, p3) with source='manual_family' intact.
    assert kg.merge_entities(tid, p1, p2, method="manual") is True
    survivor_edge_id = canonical_edge_id(tid, p1, "RELATED_TO", p3)
    se = next(e for e in kg.edges_for_entity(tid, p1) if e.id == survivor_edge_id)
    assert se.metadata.get("source") == "manual_family"
    # Remaining pair (p1, p3) is now linked by the surviving manual_family edge, so all pairs in
    # the surname bucket are resolved and the group converges to empty (only possible if the
    # manual_family metadata survived the re-point).
    after = kg.list_shared_surname_groups(tid)
    assert after == []
    assert family_pair_key(p1, p3)


def test_pg_add_family_focus_updates_stale_label_and_entity_id(
    db: Database, tenant_id: str
) -> None:
    kg = PostgresKnowledgeGraphRepository(db)
    first = kg.add_family_focus(tenant_id, "Kirsten", entity_id=f"e-{tenant_id[-4:]}")
    updated = kg.add_family_focus(tenant_id, "Kirsten Aigner", entity_id=first.entity_id)
    assert updated.id == first.id
    assert updated.label == "Kirsten Aigner" and updated.entity_id == first.entity_id

    second = kg.add_family_focus(tenant_id, "Lucian Hanga")
    assert second.entity_id is None
    filled = kg.add_family_focus(tenant_id, "Lucian Hanga", entity_id="e-lucian")
    assert filled.entity_id == "e-lucian"
    kept = kg.add_family_focus(tenant_id, "Lucian Hanga", entity_id=None)
    assert kept.entity_id == "e-lucian" and kept.label == "Lucian Hanga"


def test_pg_auto_unite_safety_display_name_and_group_isolation(
    db: Database, tenant_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    audit = PostgresAuditLogRepository(db)
    suffix = uuid.uuid4().hex[:8]

    # Alexandru vs Alexandra with heavy support must NEVER auto-unite.
    alex_c = f"al-c-{suffix}"
    alex_a = f"al-a-{suffix}"
    _add_person(
        db,
        kg,
        tid,
        alex_c,
        "alexandru markl",
        f"alc-{suffix}",
        display_name="Alexandru Original",
        metadata={"family_name": "Markl", "display_name_auto": True},
    )
    for i in range(6):
        _add_mention(db, kg, tid, alex_c, "alexandru markl", f"alc-{i}-{suffix}")
    _add_person(db, kg, tid, alex_a, "alexandra markl", f"ala-{suffix}")
    summary_alex = run_auto_unite_pass(kg, audit, tid)
    assert summary_alex.merged_groups == 0
    assert _node_canonical_id(db, alex_a) is None
    assert [
        e for e in audit.list_events(tid, limit=50) if e.event_type == "entity.auto_merged"
    ] == []

    # Two safe groups for auto-unite; first one raises so second must still fold.
    a1_c, a1_a = f"v-c-{suffix}", f"v-a-{suffix}"
    a2_c, a2_a = f"g-c-{suffix}", f"g-a-{suffix}"
    pre_labels: dict[str, str | None] = {}
    for eid, name in ((a1_c, "viviana cornelia cotirlea"), (a2_c, "grigore ciprian deaconescu")):
        kg.upsert_entities(
            [
                KgEntity(
                    id=eid,
                    tenant_id=tid,
                    entity_type=EntityType.PERSON,
                    normalized_value=name,
                    display_name=f"PreLabel {eid[-4:]}",
                    metadata={"family_name": name.split()[-1], "display_name_auto": True},
                )
            ]
        )
        for i in range(5):
            _add_mention(db, kg, tid, eid, name, f"{eid}-d{i}")
        got = kg.get_entity(tid, eid)
        pre_labels[eid] = got.display_name if got else None
    _add_person(db, kg, tid, a1_a, "frau viviana cornelia cotirlea", f"va-{suffix}")
    _add_person(db, kg, tid, a2_a, "frau grigore ciprian deaconescu", f"ga-{suffix}")

    orig_unite = kg.unite_entities
    attempted: list[str] = []

    def fail_first(
        tenant_id_arg: str,
        canonical_id: str,
        alias_ids: Sequence[str],
        **kwargs: object,
    ) -> int:
        attempted.append(canonical_id)
        if len(attempted) == 1:
            raise RuntimeError("boom on first group")
        return orig_unite(tenant_id_arg, canonical_id, alias_ids, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(kg, "unite_entities", fail_first)
    summary = run_auto_unite_pass(kg, audit, tid, trigger="worker_schedule")
    assert summary.failed_groups == 1
    assert summary.merged_groups == 1
    all_auto_events = [
        e for e in audit.list_events(tid, limit=50) if e.event_type == "entity.auto_merged"
    ]
    # Exactly one entity.auto_merged row (for the group that actually merged; 0 for skipped/failed).
    assert len(all_auto_events) == summary.merged_groups
    assert all_auto_events[0].metadata["canonical_id"] in (a1_c, a2_c)
    assert all_auto_events[0].metadata["canonical_id"] != attempted[0]
    folded_root = attempted[1]
    folded_alias = a1_a if folded_root == a1_c else a2_a
    other_alias = a2_a if folded_alias == a1_a else a1_a
    assert _node_canonical_id(db, folded_alias) == folded_root
    assert _node_canonical_id(db, other_alias) is None
    root_row = kg.get_entity(tid, folded_root)
    assert root_row is not None and root_row.metadata.get("display_name_auto") is True

    # Splitting the merged alias restores the pre-unite canonical display label.
    assert kg.split_entity(tid, folded_alias, actor="tester") is True
    after_split = kg.get_entity(tid, folded_root)
    assert after_split is not None and after_split.display_name == pre_labels[folded_root]


def test_pg_worker_alias_fold_never_hard_deletes_and_respects_rejection(
    db: Database, tenant_id: str
) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    audit = PostgresAuditLogRepository(db)
    suffix = uuid.uuid4().hex[:8]

    # PERSON single-token names never folded/hard-deleted.
    _add_person(db, kg, tid, f"pp-{suffix}", "popescu", f"ppd-{suffix}")
    _add_person(db, kg, tid, f"pf-{suffix}", "popescu ion marian", f"pfd-{suffix}")
    assert resolve_tenant_aliases(kg, tid, audit=audit) == 0
    assert _node_canonical_id(db, f"pp-{suffix}") is None

    # ORG reversible fold.
    oa, oc = f"oa-{suffix}", f"oc-{suffix}"
    kg.upsert_entities(
        [
            KgEntity(id=oa, tenant_id=tid, entity_type=EntityType.ORG, normalized_value="m-net"),
            KgEntity(
                id=oc,
                tenant_id=tid,
                entity_type=EntityType.ORG,
                normalized_value="m-net telekommunikations gmbh",
            ),
        ]
    )
    assert resolve_tenant_aliases(kg, tid, audit=audit) == 1
    assert _node_canonical_id(db, oa) == oc  # node kept, NOT deleted
    events = [e for e in audit.list_events(tid, limit=50) if e.event_type == "entity.auto_merged"]
    assert len(events) == 1
    assert events[0].metadata["reversible_via"] == "entity.split"
    assert kg.split_entity(tid, oa, actor="tester") is True
    assert _node_canonical_id(db, oa) is None

    # Rejected ORG fold is skipped and never audited.
    kg.reject_merge(tid, merge_adjudication_pair_key("m-net", "m-net telekommunikations gmbh"))
    assert resolve_tenant_aliases(kg, tid, audit=audit) == 0
    events2 = [e for e in audit.list_events(tid, limit=50) if e.event_type == "entity.auto_merged"]
    assert len(events2) == 1


def test_pg_auto_unite_rejected_pair_never_merged_via_bridge(db: Database, tenant_id: str) -> None:
    tid = tenant_id
    kg = PostgresKnowledgeGraphRepository(db)
    audit = PostgresAuditLogRepository(db)
    suffix = uuid.uuid4().hex[:8]
    ra_id, rb_id, rc_id = f"ba-{suffix}", f"bb-{suffix}", f"bc-{suffix}"
    _add_person(db, kg, tid, ra_id, "viviana cotirlea", f"bra-{suffix}")
    _add_person(db, kg, tid, rb_id, "cotirleaviviana", f"brb-{suffix}")
    _add_person(db, kg, tid, rc_id, "viviana-cornelia cotirlea", f"brc-{suffix}")
    for i in range(6):
        _add_mention(db, kg, tid, rc_id, "viviana-cornelia cotirlea", f"brcx-{i}-{suffix}")
    kg.reject_merge(
        tid, merge_adjudication_pair_key("viviana cotirlea", "viviana-cornelia cotirlea")
    )
    run_auto_unite_pass(kg, audit, tid)
    with db.connection() as conn:
        roots = conn.execute(
            "SELECT id, canonical_id FROM kg_entities WHERE tenant_id=%s AND id = ANY(%s)",
            (tid, [ra_id, rb_id, rc_id]),
        ).fetchall()
    eff = {r[0]: (r[1] or r[0]) for r in roots}
    assert eff[ra_id] != eff[rc_id]
