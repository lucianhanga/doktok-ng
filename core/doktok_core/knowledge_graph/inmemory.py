"""In-memory knowledge-graph repository for tests and local/dev runs (tenant-scoped, KAG Phase 1+2).

Mirrors the Postgres adapter's semantics exactly: ``upsert_entities`` keeps the first-seen node for
an id (deterministic identity, so re-running never changes it), and the replace-by-document calls
delete-then-insert a document's mention/provenance rows.
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Sequence
from typing import Any

from doktok_contracts.schemas import (
    AliasFold,
    DocumentKgLink,
    DocumentRelationEntity,
    DocumentRelations,
    DocumentRelationTriple,
    EntityType,
    EntityTypeCount,
    FamilyFocusPerson,
    KgAdjudicationVerdict,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    KgEntityMatch,
    KgEntityMention,
    KgMergeSuggestion,
    KgSurnameGroup,
)

from doktok_core.knowledge_graph.entity_resolution import (
    is_canonical,
    trigram_similarity,
)
from doktok_core.knowledge_graph.manual_links import (
    MANUAL_DOC_PREDICATES,
    normalize_plate_display,
    plate_alias_keys,
    plate_alias_pairs,
    plate_compact,
)
from doktok_core.knowledge_graph.person_match import propose_all_merges
from doktok_core.knowledge_graph.person_name import choose_auto_person_display
from doktok_core.knowledge_graph.predicates import canonical_edge_id, family_pair_key
from doktok_core.knowledge_graph.resolve import canonical_entity_id, entity_resolution_key
from doktok_core.search_fold import fold_search_text


class InMemoryKnowledgeGraphRepository:
    def __init__(self) -> None:
        # node id -> node
        self._entities: dict[str, KgEntity] = {}
        # mention_id -> mention (PK is mention_id, one canonical per mention)
        self._mentions: dict[str, KgEntityMention] = {}
        # edge id -> edge
        self._edges: dict[str, KgEdge] = {}
        # provenance id -> provenance
        self._provenance: dict[str, KgEdgeProvenance] = {}
        # (tenant_id, entity_type, alias_normalized) -> canonical_entity_id
        self._aliases: dict[tuple[str, str, str], str] = {}
        # merge/split audit rows (mirrors kg_entity_merge_log)
        self._merge_log: list[dict[str, Any]] = []
        # adjudication verdict cache (mirrors kg_merge_adjudication, #535):
        # (tenant_id, pair_key, method, score_bucket) -> KgAdjudicationVerdict
        self._adjudication: dict[tuple[str, str, str, str], KgAdjudicationVerdict] = {}
        # rejected merge pair keys (mirrors kg_merge_rejection, #530): tenant_id -> {pair_key}
        self._rejections: dict[str, set[str]] = {}
        # dismissed shared-surname pair keys (mirrors kg_family_dismissal, #609): tenant -> {key}
        self._family_dismissals: dict[str, set[str]] = {}
        # family-hints focus list (mirrors kg_family_focus, #1148): tenant -> {id -> entry}
        self._family_focus: dict[str, dict[str, FamilyFocusPerson]] = {}
        self._kg_epoch = 0
        # merge_log_id -> lineage snapshot (mirrors kg_merge_lineage table)
        self._merge_lineage: dict[str, dict[str, Any]] = {}
        self._manual_mention_ids: set[str] = set()
        # (tenant_id, document_id, edge_id) -> DocumentKgLink
        self._manual_links: dict[tuple[str, str, str], DocumentKgLink] = {}

    def _touch_kg(self) -> None:
        self._kg_epoch += 1

    def upsert_entities(self, entities: list[KgEntity]) -> None:
        self._touch_kg()
        for entity in entities:
            existing = self._entities.get(entity.id)
            if existing is None:
                if entity.entity_type == EntityType.PERSON:
                    disp, votes = choose_auto_person_display(
                        None, None, entity.display_name, entity.normalized_value
                    )
                    meta = {**entity.metadata, "display_name_votes": votes}
                    self._entities[entity.id] = entity.model_copy(
                        update={"display_name": disp, "metadata": meta}, deep=True
                    )
                else:
                    self._entities[entity.id] = entity.model_copy(deep=True)
            else:
                ex_auto = str(existing.metadata.get("display_name_auto", True)).lower() != "false"
                merged = {**existing.metadata, **entity.metadata}
                if not ex_auto:
                    merged["display_name_auto"] = False
                if entity.entity_type == EntityType.PERSON:
                    if ex_auto:
                        disp, votes = choose_auto_person_display(
                            existing.display_name,
                            existing.metadata.get("display_name_votes"),
                            entity.display_name,
                            entity.normalized_value,
                        )
                        merged["display_name_votes"] = votes
                    else:
                        disp = existing.display_name
                else:
                    disp = (
                        entity.display_name
                        if (entity.display_name is not None and ex_auto)
                        else existing.display_name
                    )
                if merged != existing.metadata or disp != existing.display_name:
                    self._entities[entity.id] = existing.model_copy(
                        update={"metadata": merged, "display_name": disp}, deep=True
                    )

    def replace_mentions_for_document(
        self, tenant_id: str, document_id: str, mentions: list[KgEntityMention]
    ) -> None:
        self._mentions = {
            mid: m
            for mid, m in self._mentions.items()
            if not (
                m.tenant_id == tenant_id
                and m.document_id == document_id
                and mid not in self._manual_mention_ids
            )
        }
        for m in mentions:
            self._mentions[m.mention_id] = m.model_copy(deep=True)

    def get_entity(self, tenant_id: str, entity_id: str) -> KgEntity | None:
        # Reads resolve through canonical_id (#508): fetching a merged alias node returns its
        # canonical - the node's effective identity (chain-following, cycle-guarded).
        entity = self._entities.get(entity_id)
        if entity is None or entity.tenant_id != tenant_id:
            return None
        seen = {entity.id}
        while entity.canonical_id and entity.canonical_id not in seen:
            target = self._entities.get(entity.canonical_id)
            if target is None or target.tenant_id != tenant_id:
                break
            seen.add(target.id)
            entity = target
        return entity.model_copy(deep=True)

    def mentions_for_document(self, tenant_id: str, document_id: str) -> list[KgEntityMention]:
        return [
            m.model_copy(deep=True)
            for m in self._mentions.values()
            if m.tenant_id == tenant_id and m.document_id == document_id
        ]

    def relations_for_document(self, tenant_id: str, document_id: str) -> DocumentRelations:
        """Same contract as the Postgres two-query version (#731): mentions resolved through the
        canonical chain, edges touching at least one of the document's nodes."""
        mentions = [
            m
            for m in self._mentions.values()
            if m.tenant_id == tenant_id and m.document_id == document_id
        ]
        entities: list[DocumentRelationEntity] = []
        node_ids: set[str] = set()
        for m in sorted(mentions, key=lambda x: (x.entity_type.value, x.normalized_value)):
            node = self.get_entity(tenant_id, m.canonical_entity_id)
            if node is None:
                continue
            node_ids.add(node.id)
            entities.append(
                DocumentRelationEntity(
                    mention_value=m.normalized_value,
                    entity_type=m.entity_type.value,
                    node_id=node.id,
                    node_label=node.normalized_value,
                )
            )
        relations: list[DocumentRelationTriple] = []
        for e in self._edges.values():
            if e.tenant_id != tenant_id or (
                e.src_entity_id not in node_ids and e.dst_entity_id not in node_ids
            ):
                continue
            src = self.get_entity(tenant_id, e.src_entity_id)
            dst = self.get_entity(tenant_id, e.dst_entity_id)
            if src is None or dst is None:
                continue
            relations.append(
                DocumentRelationTriple(
                    subject=src.normalized_value,
                    predicate=e.predicate,
                    object=dst.normalized_value,
                    evidence_count=e.evidence_count,
                )
            )
        relations.sort(key=lambda r: (-r.evidence_count, r.subject, r.predicate, r.object))
        return DocumentRelations(entities=entities, relations=relations[:50])

    def mentions_for_entity(
        self, tenant_id: str, entity_id: str, *, limit: int | None = None, offset: int = 0
    ) -> list[KgEntityMention]:
        rows = [
            m.model_copy(deep=True)
            for m in self._mentions.values()
            if m.tenant_id == tenant_id and m.canonical_entity_id == entity_id
        ]
        rows.sort(key=lambda m: m.mention_id)  # mirror the Postgres ORDER BY mention_id
        return rows if limit is None else rows[offset : offset + limit]

    def entity_count(self, tenant_id: str) -> int:
        # Canonical nodes only: a merged alias is not a distinct entity (#508).
        return sum(
            1 for e in self._entities.values() if e.tenant_id == tenant_id and is_canonical(e)
        )

    def purge_document(self, tenant_id: str, document_id: str) -> int:
        for link in self.list_manual_doc_links(tenant_id, document_id):
            self.delete_manual_doc_link(tenant_id, document_id, link.id)
        # Clear the document's edge provenance + prune now-evidenceless edges (reuse the edge path).
        self.replace_edges_for_document(tenant_id, document_id, [], [])
        return self.prune_orphan_entities(tenant_id)

    def prune_orphan_entities(self, tenant_id: str) -> int:
        # Prune canonical entities with no remaining mentions; their edges + provenance cascade.
        # Alias nodes are intentional zero-mention state (their mentions were re-pointed at the
        # canonical on merge), NOT orphans - they are kept so the merge stays reversible.
        self._touch_kg()
        live = {m.canonical_entity_id for m in self._mentions.values() if m.tenant_id == tenant_id}
        with_edges = {
            nid
            for edge in self._edges.values()
            if edge.tenant_id == tenant_id
            for nid in (edge.src_entity_id, edge.dst_entity_id)
        }
        orphans = [
            eid
            for eid, e in self._entities.items()
            if e.tenant_id == tenant_id
            and eid not in live
            and eid not in with_edges
            and is_canonical(e)
        ]
        for eid in orphans:
            del self._entities[eid]
            dead_edges = {
                k
                for k, edge in self._edges.items()
                if edge.src_entity_id == eid or edge.dst_entity_id == eid
            }
            for k in dead_edges:
                del self._edges[k]
            self._provenance = {
                pid: p for pid, p in self._provenance.items() if p.edge_id not in dead_edges
            }
        return len(orphans)

    # ------------------------------------------------------------------ Phase 2: edges

    def replace_edges_for_document(
        self,
        tenant_id: str,
        document_id: str,
        edges: list[KgEdge],
        provenance: list[KgEdgeProvenance],
    ) -> None:
        # Edges that currently draw provenance from this document - they may lose evidence below and
        # must be recomputed + pruned even if absent from the new edges/provenance (parity with the
        # Postgres repo; otherwise an orphaned edge keeps a stale evidence_count).
        manual_edge_ids = {
            eid
            for eid, e in self._edges.items()
            if e.tenant_id == tenant_id and e.metadata.get("source") == "manual"
        }
        prior_edge_ids = {
            p.edge_id
            for p in self._provenance.values()
            if p.tenant_id == tenant_id
            and p.document_id == document_id
            and p.edge_id not in manual_edge_ids
        }
        # Step 1: remove old provenance for this document (manual link provenance survives)
        self._provenance = {
            pid: p
            for pid, p in self._provenance.items()
            if not (
                p.tenant_id == tenant_id
                and p.document_id == document_id
                and p.edge_id not in manual_edge_ids
            )
        }
        # Step 2: upsert edge rows (DO NOTHING on conflict - keep first-seen identity fields)
        for edge in edges:
            if edge.id not in self._edges:
                self._edges[edge.id] = edge.model_copy(deep=True)
        # Step 3: insert new provenance rows
        for prov in provenance:
            self._provenance[prov.id] = prov.model_copy(deep=True)
        # Step 4: recompute evidence_count for all affected edges (new + those that lost provenance)
        all_edge_ids = prior_edge_ids | {e.id for e in edges} | {p.edge_id for p in provenance}
        for eid in all_edge_ids:
            count = sum(1 for p in self._provenance.values() if p.edge_id == eid)
            if eid in self._edges:
                stored = self._edges[eid]
                self._edges[eid] = stored.model_copy(update={"evidence_count": count})
        # Step 5: prune edges with zero evidence_count (manual edges never pruned here)
        self._edges = {
            eid: e
            for eid, e in self._edges.items()
            if e.evidence_count > 0 or e.metadata.get("source") == "manual"
        }

    def add_edges(self, edges: list[KgEdge], provenance: list[KgEdgeProvenance]) -> None:
        self_loop_ids = {e.id for e in edges if e.src_entity_id == e.dst_entity_id}
        for edge in edges:
            if edge.src_entity_id != edge.dst_entity_id and edge.id not in self._edges:
                self._edges[edge.id] = edge.model_copy(deep=True)
        for prov in provenance:
            if prov.edge_id not in self_loop_ids:
                self._provenance.setdefault(prov.id, prov.model_copy(deep=True))
        for eid in {e.id for e in edges} | {p.edge_id for p in provenance}:
            if eid in self._edges:
                count = sum(1 for p in self._provenance.values() if p.edge_id == eid)
                self._edges[eid] = self._edges[eid].model_copy(update={"evidence_count": count})

    def create_manual_doc_link(
        self,
        tenant_id: str,
        document_id: str,
        *,
        person_id: str | None = None,
        person_label: str | None = None,
        vehicle_id: str | None = None,
        plate: str | None = None,
        vehicle_label: str | None = None,
        vin: str | None = None,
        predicate: str = "OWNS",
    ) -> DocumentKgLink:
        self._touch_kg()
        pred = (predicate or "").strip().upper()
        if pred not in MANUAL_DOC_PREDICATES:
            raise ValueError(f"unsupported manual predicate: {predicate}")
        person_label_clean = (person_label or "").strip() or None
        vehicle_label_clean = (vehicle_label or "").strip() or None
        plate_raw = (plate or "").strip()
        if plate_raw and not (2 <= len(plate_raw) <= 20):
            raise ValueError("plate must be 2-20 characters")
        plate_clean = normalize_plate_display(plate_raw) if plate_raw else ""
        vin_clean = (vin or "").strip() or None
        if vin_clean is not None and len(vin_clean) > 32:
            raise ValueError("vin must be at most 32 characters")
        person_id_clean = (person_id or "").strip() or None
        vehicle_id_clean = (vehicle_id or "").strip() or None
        if person_id_clean is None and not person_label_clean:
            raise ValueError("person_id or person_label is required")
        if vehicle_id_clean is None and not plate_clean:
            raise ValueError("plate is required when vehicle_id is omitted")

        if person_id_clean is not None:
            pnode = self.get_entity(tenant_id, person_id_clean)
            if pnode is None:
                raise LookupError("person entity not found")
            if pnode.entity_type != EntityType.PERSON:
                raise ValueError("person_id is not a PERSON entity")
        else:
            assert person_label_clean is not None
            pid = canonical_entity_id(tenant_id, "PERSON", person_label_clean)
            existing_p = self.get_entity(tenant_id, pid)
            if existing_p is not None:
                pnode = existing_p
            else:
                self.upsert_entities(
                    [
                        KgEntity(
                            id=pid,
                            tenant_id=tenant_id,
                            entity_type=EntityType.PERSON,
                            normalized_value=fold_search_text(person_label_clean),
                            display_name=person_label_clean,
                            metadata={"origin": "manual", "display_name_auto": False},
                        )
                    ]
                )
                got = self.get_entity(tenant_id, pid)
                assert got is not None
                pnode = got

        if vehicle_id_clean is not None:
            vnode = self.get_entity(tenant_id, vehicle_id_clean)
            if vnode is None:
                raise LookupError("vehicle entity not found")
            if vnode.entity_type != EntityType.VEHICLE:
                raise ValueError("vehicle_id is not a VEHICLE entity")
            if plate_clean:
                vmeta = dict(vnode.metadata)
                vmeta.update(
                    {
                        "license_plate": plate_clean,
                        "plate_compact": plate_compact(plate_clean),
                        "origin": "manual",
                    }
                )
                if vin_clean is not None:
                    vmeta["vin"] = vin_clean
                vdisp = (
                    f"{vehicle_label_clean} · {plate_clean}"
                    if vehicle_label_clean is not None
                    else vnode.display_name
                )
                self._store_manual_vehicle(vnode, vmeta, vdisp)
                self._store_plate_aliases(tenant_id, vnode.id, plate_clean)
                refreshed = self.get_entity(tenant_id, vnode.id)
                assert refreshed is not None
                vnode = refreshed
        else:
            compact = plate_compact(plate_clean)
            alias_targets = {
                self._aliases[(tenant_id, "VEHICLE", k)]
                for k in plate_alias_keys(plate_clean)
                if (tenant_id, "VEHICLE", k) in self._aliases
            }
            vnode = next(
                (
                    e
                    for e in self.list_entities(tenant_id)
                    if e.entity_type == EntityType.VEHICLE
                    and (e.metadata.get("plate_compact") == compact or e.id in alias_targets)
                ),
                None,
            )
            if vnode is None:
                vid = canonical_entity_id(tenant_id, "VEHICLE", plate_clean)
                vnode = KgEntity(
                    id=vid,
                    tenant_id=tenant_id,
                    entity_type=EntityType.VEHICLE,
                    normalized_value=fold_search_text(plate_clean),
                    display_name=(
                        f"{vehicle_label_clean} · {plate_clean}"
                        if vehicle_label_clean is not None
                        else plate_clean
                    ),
                    metadata={
                        "license_plate": plate_clean,
                        "plate_compact": compact,
                        "origin": "manual",
                        "display_name_auto": False,
                        **({"vin": vin_clean} if vin_clean is not None else {}),
                    },
                )
                self._store_manual_vehicle(vnode, vnode.metadata, vnode.display_name)
            elif vin_clean is not None and not vnode.metadata.get("vin"):
                vmeta = {**vnode.metadata, "vin": vin_clean}
                self._store_manual_vehicle(vnode, vmeta, vnode.display_name)
            self._store_plate_aliases(tenant_id, vnode.id, plate_clean)
            refreshed = self.get_entity(tenant_id, vnode.id)
            assert refreshed is not None
            vnode = refreshed

        edge_id = canonical_edge_id(tenant_id, pnode.id, pred, vnode.id)
        edge = self._edges.get(edge_id)
        edge_meta = {
            **(edge.metadata if edge is not None else {}),
            "source": "manual",
            "manual_origin": "doc_link",
            "linked_document_id": document_id,
        }
        self._edges[edge_id] = KgEdge(
            id=edge_id,
            tenant_id=tenant_id,
            src_entity_id=pnode.id,
            predicate=pred,
            dst_entity_id=vnode.id,
            evidence_count=edge.evidence_count if edge is not None else 0,
            metadata=edge_meta,
        )
        prov_id = uuid.uuid5(uuid.NAMESPACE_URL, f"manual-prov:{edge_id}:{document_id}").hex
        vehicle_plate_label = str(vnode.metadata.get("license_plate") or plate_clean or "")
        person_surface = str(pnode.display_name or person_label_clean or pnode.normalized_value)
        evidence = (
            f"manual link: {person_surface} {pred.lower()} "
            f"{vnode.display_name or vehicle_plate_label} (plate {vehicle_plate_label})"
        )
        self._provenance[prov_id] = KgEdgeProvenance(
            id=prov_id,
            tenant_id=tenant_id,
            edge_id=edge_id,
            document_id=document_id,
            chunk_id=None,
            evidence=evidence,
        )
        for node, etype in (
            (pnode, EntityType.PERSON),
            (vnode, EntityType.VEHICLE),
        ):
            mention_id = uuid.uuid5(
                uuid.NAMESPACE_URL, f"manual-de:{edge_id}:{document_id}:{node.id}"
            ).hex
            self._manual_mention_ids.add(mention_id)
            self._mentions[mention_id] = KgEntityMention(
                mention_id=mention_id,
                tenant_id=tenant_id,
                canonical_entity_id=node.id,
                document_id=document_id,
                chunk_id=None,
                entity_type=etype,
                normalized_value=node.normalized_value,
            )
        link = DocumentKgLink(
            id=edge_id,
            document_id=document_id,
            person_id=pnode.id,
            person_label=person_surface,
            vehicle_id=vnode.id,
            vehicle_label=str(vnode.display_name or vnode.normalized_value),
            plate=vehicle_plate_label or str(vnode.display_name or vnode.normalized_value),
            vin=str(vnode.metadata["vin"]) if vnode.metadata.get("vin") else None,
            predicate=pred,
            predicate_label=MANUAL_DOC_PREDICATES[pred],
        )
        self._manual_links[(tenant_id, document_id, edge_id)] = link
        self._recompute_edge_evidence(edge_id)
        return link.model_copy(deep=True)

    def _store_manual_vehicle(
        self, base: KgEntity, metadata: dict[str, Any], display_name: str | None
    ) -> None:
        self._entities[base.id] = base.model_copy(
            update={"metadata": metadata, "display_name": display_name}, deep=True
        )
        self._touch_kg()

    def _store_plate_aliases(self, tenant_id: str, vehicle_id: str, plate: str) -> None:
        for alias_key, _surface in plate_alias_pairs(plate):
            self._aliases[(tenant_id, "VEHICLE", alias_key)] = vehicle_id

    def _recompute_edge_evidence(self, edge_id: str) -> None:
        edge = self._edges.get(edge_id)
        if edge is not None:
            count = sum(1 for p in self._provenance.values() if p.edge_id == edge_id)
            self._edges[edge_id] = edge.model_copy(update={"evidence_count": count})

    def list_manual_doc_links(self, tenant_id: str, document_id: str) -> list[DocumentKgLink]:
        return sorted(
            (
                link.model_copy(deep=True)
                for (tid, did, _eid), link in self._manual_links.items()
                if tid == tenant_id and did == document_id
            ),
            key=lambda link: link.id,
        )

    def delete_manual_doc_link(self, tenant_id: str, document_id: str, link_id: str) -> bool:
        self._touch_kg()
        key = (tenant_id, document_id, link_id)
        link = self._manual_links.get(key)
        if link is None:
            return False
        edge = self._edges.get(link_id)
        if edge is None or edge.metadata.get("source") != "manual":
            self._manual_links.pop(key, None)
            return True
        prov_id = uuid.uuid5(uuid.NAMESPACE_URL, f"manual-prov:{link_id}:{document_id}").hex
        self._provenance.pop(prov_id, None)
        dead_mentions = [
            mid
            for mid in self._manual_mention_ids
            if mid in self._mentions
            and self._mentions[mid].document_id == document_id
            and self._mentions[mid].canonical_entity_id in (link.person_id, link.vehicle_id)
        ]
        for mid in dead_mentions:
            self._mentions.pop(mid, None)
            self._manual_mention_ids.discard(mid)
        self._manual_links.pop(key, None)
        if not any(p.edge_id == link_id for p in self._provenance.values()):
            self._edges.pop(link_id, None)
        else:
            self._recompute_edge_evidence(link_id)
        return True

    def edges_for_entity(self, tenant_id: str, entity_id: str) -> list[KgEdge]:
        return [
            e.model_copy(deep=True)
            for e in self._edges.values()
            if e.tenant_id == tenant_id
            and (e.src_entity_id == entity_id or e.dst_entity_id == entity_id)
        ]

    def edge_count(self, tenant_id: str) -> int:
        return sum(1 for e in self._edges.values() if e.tenant_id == tenant_id)

    # ------------------------------------------------------------------ Phase 3: traversal

    def neighborhood(
        self,
        tenant_id: str,
        entity_ids: Sequence[str],
        *,
        hops: int = 1,
        edge_limit: int = 250,
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        seed_set = set(entity_ids)
        tenant_edges = [e for e in self._edges.values() if e.tenant_id == tenant_id]
        reached: set[str] = set(entity_ids)
        frontier: set[str] = set(entity_ids)
        for _ in range(max(0, hops)):
            nxt: set[str] = set()
            for e in tenant_edges:
                if e.src_entity_id in frontier and e.dst_entity_id not in reached:
                    nxt.add(e.dst_entity_id)
                if e.dst_entity_id in frontier and e.src_entity_id not in reached:
                    nxt.add(e.src_entity_id)
            if not nxt:
                break
            reached |= nxt
            frontier = nxt
        edges = [
            e for e in tenant_edges if e.src_entity_id in reached and e.dst_entity_id in reached
        ]
        edges.sort(
            key=lambda e: (
                0 if (e.src_entity_id in seed_set or e.dst_entity_id in seed_set) else 1,
                -e.evidence_count,
                e.id,
            )
        )
        edges = edges[: max(0, edge_limit)]
        prov = self._provenance_for(tenant_id, {e.id for e in edges})
        return [e.model_copy(deep=True) for e in edges], prov

    def path_between(
        self,
        tenant_id: str,
        src_entity_id: str,
        dst_entity_id: str,
        *,
        max_hops: int = 2,
        edge_limit: int = 64,
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        if src_entity_id == dst_entity_id:
            return [], []
        adjacency: dict[str, list[tuple[str, KgEdge]]] = {}
        for e in self._edges.values():
            if e.tenant_id != tenant_id:
                continue
            adjacency.setdefault(e.src_entity_id, []).append((e.dst_entity_id, e))
            adjacency.setdefault(e.dst_entity_id, []).append((e.src_entity_id, e))
        queue: deque[tuple[str, list[KgEdge]]] = deque([(src_entity_id, [])])
        visited: set[str] = {src_entity_id}
        while queue:
            node, path = queue.popleft()
            if len(path) >= max(1, max_hops):
                continue
            for neighbor, edge in adjacency.get(node, []):
                if neighbor == dst_entity_id:
                    edges = (path + [edge])[:edge_limit]
                    prov = self._provenance_for(tenant_id, {e.id for e in edges})
                    return [e.model_copy(deep=True) for e in edges], prov
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, path + [edge]))
        return [], []

    def _provenance_for(self, tenant_id: str, edge_ids: set[str]) -> list[KgEdgeProvenance]:
        return [
            p.model_copy(deep=True)
            for p in self._provenance.values()
            if p.tenant_id == tenant_id and p.edge_id in edge_ids
        ]

    # ------------------------------------------------------------------ alias-folding tier

    def list_entities(self, tenant_id: str) -> list[KgEntity]:
        # Canonical nodes only (#508): alias nodes are folded identities, not list entries.
        return [
            e.model_copy(deep=True)
            for e in self._entities.values()
            if e.tenant_id == tenant_id and is_canonical(e)
        ]

    def list_entities_page(
        self,
        tenant_id: str,
        *,
        entity_type: EntityType | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
        connected_only: bool = False,
    ) -> list[KgEntity]:
        rows = [e for e in self._entities.values() if e.tenant_id == tenant_id and is_canonical(e)]
        deg: dict[str, int] = {}
        if connected_only:
            for ed in self._edges.values():
                if ed.tenant_id != tenant_id:
                    continue
                deg[ed.src_entity_id] = deg.get(ed.src_entity_id, 0) + 1
                if ed.dst_entity_id != ed.src_entity_id:
                    deg[ed.dst_entity_id] = deg.get(ed.dst_entity_id, 0) + 1
            rows = [e for e in rows if deg.get(e.id, 0) > 0]
        if entity_type is not None:
            rows = [e for e in rows if e.entity_type == entity_type]
        if query is not None:
            import difflib

            fq = fold_search_text(query)
            fuzzy = len(fq) >= 4

            def _matches(ent: KgEntity) -> bool:
                nv = fold_search_text(ent.normalized_value or "")
                dn = fold_search_text(ent.display_name or "")
                if fq in nv or fq in dn:
                    return True
                if fuzzy:
                    return difflib.SequenceMatcher(None, nv, fq).ratio() >= 0.4 or (
                        bool(dn) and difflib.SequenceMatcher(None, dn, fq).ratio() >= 0.4
                    )
                return False

            rows = [e for e in rows if _matches(e)]
        rows.sort(
            key=(lambda e: (-deg.get(e.id, 0), e.normalized_value))
            if connected_only
            else (lambda e: e.normalized_value)
        )
        return [e.model_copy(deep=True) for e in rows[offset : offset + limit]]

    def get_entities(self, tenant_id: str, entity_ids: Sequence[str]) -> list[KgEntity]:
        ids = set(entity_ids)
        return [
            e.model_copy(deep=True)
            for e in self._entities.values()
            if e.tenant_id == tenant_id and e.id in ids
        ]

    def entity_type_counts(self, tenant_id: str) -> list[EntityTypeCount]:
        counts: dict[str, int] = {}
        for e in self._entities.values():
            if e.tenant_id == tenant_id and is_canonical(e):
                counts[e.entity_type.value] = counts.get(e.entity_type.value, 0) + 1
        return [EntityTypeCount(entity_type=t, count=c) for t, c in sorted(counts.items())]

    def list_shared_surname_groups(
        self, tenant_id: str, *, limit: int = 100
    ) -> list[KgSurnameGroup]:
        buckets: dict[str, list[KgEntity]] = {}
        for e in self._entities.values():
            if e.tenant_id != tenant_id or not is_canonical(e):
                continue
            if e.entity_type != EntityType.PERSON:
                continue
            fam = str(e.metadata.get("family_name") or "").strip()
            if not fam:
                continue
            buckets.setdefault(fam.lower(), []).append(e.model_copy(deep=True))
        # Resolved (hidden) pairs: manual family links only (#1128) or dismissed (#609).
        related = {
            family_pair_key(e.src_entity_id, e.dst_entity_id)
            for e in self._edges.values()
            if e.tenant_id == tenant_id
            and e.predicate == "RELATED_TO"
            and e.metadata.get("source") == "manual_family"
        }
        resolved = related | self.dismissed_family_pairs(tenant_id)
        groups: list[KgSurnameGroup] = []
        for key in sorted(buckets):
            members = buckets[key]
            if len(members) < 2:
                continue
            members.sort(key=lambda m: m.normalized_value)
            pairs = [
                family_pair_key(members[i].id, members[j].id)
                for i in range(len(members))
                for j in range(i + 1, len(members))
            ]
            hidden = [pk for pk in pairs if pk in resolved]
            if len(hidden) == len(pairs):
                continue  # nothing left to review in this surname
            groups.append(
                KgSurnameGroup(
                    family_name=str(members[0].metadata.get("family_name") or key),
                    members=members,
                    hidden_pairs=[pk.split("|") for pk in hidden],
                )
            )
            if len(groups) >= limit:
                break
        return groups

    def dismiss_family_pair(self, tenant_id: str, pair_key: str, *, actor: str = "user") -> None:
        self._family_dismissals.setdefault(tenant_id, set()).add(pair_key)

    def dismissed_family_pairs(self, tenant_id: str) -> set[str]:
        return set(self._family_dismissals.get(tenant_id, set()))

    def list_family_focus(self, tenant_id: str) -> list[FamilyFocusPerson]:
        rows = list(self._family_focus.get(tenant_id, {}).values())
        rows.sort(key=lambda r: r.label.lower())
        return [r.model_copy(deep=True) for r in rows]

    def add_family_focus(
        self,
        tenant_id: str,
        label: str,
        *,
        entity_id: str | None = None,
        actor: str = "user",
    ) -> FamilyFocusPerson:
        clean = label.strip()
        bucket = self._family_focus.setdefault(tenant_id, {})
        by_entity = next(
            (e for e in bucket.values() if entity_id is not None and e.entity_id == entity_id),
            None,
        )
        by_label = next((e for e in bucket.values() if e.label.lower() == clean.lower()), None)
        if by_entity is not None and (by_label is None or by_label.id == by_entity.id):
            updated = by_entity.model_copy(
                update={"label": clean, "entity_id": entity_id or by_entity.entity_id}
            )
            bucket[by_entity.id] = updated
            return updated.model_copy(deep=True)
        if by_label is not None:
            updated = by_label.model_copy(
                update={"label": clean, "entity_id": entity_id or by_label.entity_id}
            )
            bucket[by_label.id] = updated
            return updated.model_copy(deep=True)
        focus_id = uuid.uuid5(uuid.NAMESPACE_URL, f"family-focus:{tenant_id}:{clean.lower()}").hex
        entry = FamilyFocusPerson(id=focus_id, label=clean, entity_id=entity_id)
        bucket[focus_id] = entry
        return entry.model_copy(deep=True)

    def remove_family_focus(self, tenant_id: str, focus_id: str) -> bool:
        return self._family_focus.get(tenant_id, {}).pop(focus_id, None) is not None

    def alias_map(self, tenant_id: str) -> dict[tuple[str, str], str]:
        return {
            (etype, alias): canonical
            for (tid, etype, alias), canonical in self._aliases.items()
            if tid == tenant_id
        }

    def resolve_aliases(self, tenant_id: str, folds: list[AliasFold]) -> int:
        # Reversible fold (#1206): never delete kg_entities; route through merge_entities lineage.
        merged = 0
        for fold in folds:
            if self.merge_entities(
                tenant_id,
                fold.canonical_id,
                fold.alias_id,
                method="alias_containment",
                score=None,
                actor="system",
            ):
                merged += 1
        return merged

    # ------------------------------------------------------------------ entity resolution (#508)

    def find_similar_entities(
        self,
        tenant_id: str,
        entity_type: EntityType,
        normalized_value: str,
        *,
        threshold: float = 0.7,
        limit: int = 10,
    ) -> list[KgEntityMatch]:
        matches = [
            KgEntityMatch(entity=e.model_copy(deep=True), score=score)
            for e in self._entities.values()
            if e.tenant_id == tenant_id
            and e.entity_type == entity_type
            and is_canonical(e)
            and (score := trigram_similarity(normalized_value, e.normalized_value)) >= threshold
        ]
        matches.sort(key=lambda m: (-m.score, m.entity.id))
        return matches[:limit]

    def merge_entities(
        self,
        tenant_id: str,
        canonical_id: str,
        alias_id: str,
        *,
        method: str,
        score: float | None = None,
        actor: str = "system",
    ) -> bool:
        self._touch_kg()
        canonical = self._entities.get(canonical_id)
        alias = self._entities.get(alias_id)
        if (
            canonical is None
            or alias is None
            or canonical.tenant_id != tenant_id
            or alias.tenant_id != tenant_id
            or canonical.entity_type != alias.entity_type
        ):
            return False
        canonical = self._canonical_root(tenant_id, canonical)
        alias = self._canonical_root(tenant_id, alias)
        if canonical.id == alias.id or canonical.entity_type != alias.entity_type:
            return False

        mention_ids = [
            mid
            for mid, m in self._mentions.items()
            if m.tenant_id == tenant_id and m.canonical_entity_id == alias.id
        ]
        prior_alias_keys = [
            key[2] for key, val in self._aliases.items() if key[0] == tenant_id and val == alias.id
        ]
        child_node_ids = [
            eid
            for eid, e in self._entities.items()
            if e.tenant_id == tenant_id and e.canonical_id == alias.id
        ]
        edge_snaps: list[dict[str, Any]] = []
        for eid, edge in self._edges.items():
            if edge.tenant_id == tenant_id and (
                edge.src_entity_id == alias.id or edge.dst_entity_id == alias.id
            ):
                edge_snaps.append(
                    {
                        "id": eid,
                        "src": edge.src_entity_id,
                        "dst": edge.dst_entity_id,
                        "predicate": edge.predicate,
                        "metadata": dict(edge.metadata),
                        "prov_ids": [
                            pid for pid, prov in self._provenance.items() if prov.edge_id == eid
                        ],
                    }
                )

        etype_s = alias.entity_type.value
        res_key = entity_resolution_key(etype_s, alias.normalized_value)
        own_keys = list(dict.fromkeys((res_key, alias.normalized_value)))
        for alias_key in own_keys:
            self._aliases[(tenant_id, etype_s, alias_key)] = canonical.id
        for key, canon in list(self._aliases.items()):
            if key[0] == tenant_id and canon == alias.id:
                self._aliases[key] = canonical.id
        for eid, e in list(self._entities.items()):
            if e.tenant_id == tenant_id and e.canonical_id == alias.id:
                self._entities[eid] = e.model_copy(update={"canonical_id": canonical.id})
        # Re-key active child lineage rows to follow their new canonical root (#1206).
        for entry in self._merge_log:
            if (
                entry["tenant_id"] == tenant_id
                and entry["action"] == "merge"
                and entry["canonical_id"] == alias.id
                and entry["alias_id"] != alias.id
                and entry["id"] in self._merge_lineage
            ):
                entry["canonical_id"] = canonical.id
        self._repoint_mentions(tenant_id, alias.id, canonical.id)
        self._repoint_edges(tenant_id, alias.id, canonical.id)
        self._entities[alias.id] = alias.model_copy(update={"canonical_id": canonical.id})
        merge_log_id = uuid.uuid4().hex
        self._merge_log.append(
            {
                "id": merge_log_id,
                "tenant_id": tenant_id,
                "action": "merge",
                "canonical_id": canonical.id,
                "alias_id": alias.id,
                "method": method,
                "score": score,
                "actor": actor,
            }
        )
        self._merge_lineage[merge_log_id] = {
            "mention_ids": mention_ids,
            "prior_alias_keys": prior_alias_keys,
            "own_alias_keys": own_keys,
            "child_node_ids": child_node_ids,
            "edges": edge_snaps,
            "canonical_display_name": canonical.display_name,
            "canonical_display_name_auto": canonical.metadata.get("display_name_auto"),
        }
        return True

    def unite_entities(
        self,
        tenant_id: str,
        canonical_id: str,
        alias_ids: Sequence[str],
        *,
        display_name: str | None = None,
        actor: str = "user",
        method: str = "manual_unite",
    ) -> int:
        self._touch_kg()
        can_row = self._entities.get(canonical_id)
        if can_row is None or can_row.tenant_id != tenant_id:
            return 0
        can_root = self._canonical_root(tenant_id, can_row)
        etype = can_root.entity_type
        seen: set[str] = {can_root.id}
        targets: list[str] = []
        for aid in alias_ids:
            row = self._entities.get(aid)
            if row is None or row.tenant_id != tenant_id or row.entity_type != etype:
                continue
            root = self._canonical_root(tenant_id, row)
            if root.id not in seen:
                seen.add(root.id)
                targets.append(root.id)
        merged = 0
        for aid in targets:
            if self.merge_entities(
                tenant_id, can_root.id, aid, method=method, score=None, actor=actor
            ):
                merged += 1
        clean_display = (display_name or "").strip() or None
        if clean_display is not None:
            cur = self._entities.get(can_root.id)
            if cur is not None:
                meta = {**cur.metadata, "display_name_auto": method == "auto_unite"}
                self._entities[cur.id] = cur.model_copy(
                    update={"display_name": clean_display, "metadata": meta}
                )
        return merged

    def split_entity(self, tenant_id: str, alias_id: str, *, actor: str = "system") -> bool:
        self._touch_kg()
        node = self._entities.get(alias_id)
        if node is None or node.tenant_id != tenant_id or is_canonical(node):
            return False
        former_canonical = node.canonical_id or ""
        lin_log_id: str | None = None
        for entry in reversed(self._merge_log):
            if (
                entry["tenant_id"] == tenant_id
                and entry["action"] == "merge"
                and entry["alias_id"] == alias_id
                and entry["canonical_id"] == former_canonical
                and entry["id"] in self._merge_lineage
            ):
                lin_log_id = str(entry["id"])
                break
        if lin_log_id is None:
            for entry in reversed(self._merge_log):
                if (
                    entry["tenant_id"] == tenant_id
                    and entry["action"] == "merge"
                    and entry["alias_id"] == alias_id
                    and entry["id"] in self._merge_lineage
                ):
                    lin_log_id = str(entry["id"])
                    break
        if lin_log_id is None:
            return False
        lineage = self._merge_lineage.pop(lin_log_id)

        mset = set(lineage["mention_ids"])
        for mid in mset:
            m = self._mentions.get(mid)
            if (
                m is not None
                and m.tenant_id == tenant_id
                and m.canonical_entity_id == former_canonical
            ):
                self._mentions[mid] = m.model_copy(update={"canonical_entity_id": alias_id})

        old_ids = {e["id"] for e in lineage["edges"]}
        root_incident_ids = {
            eid
            for eid, e in self._edges.items()
            if e.tenant_id == tenant_id
            and (e.src_entity_id == former_canonical or e.dst_entity_id == former_canonical)
        }
        touched_survivors: set[str] = set()
        for oe in lineage["edges"]:
            for pid in oe["prov_ids"]:
                p = self._provenance.get(pid)
                if p is not None and p.edge_id not in old_ids and p.edge_id in root_incident_ids:
                    touched_survivors.add(p.edge_id)
        for oe in lineage["edges"]:
            snap_meta = dict(oe.get("metadata") or {})
            if oe["id"] not in self._edges:
                self._edges[oe["id"]] = KgEdge(
                    id=oe["id"],
                    tenant_id=tenant_id,
                    src_entity_id=oe["src"],
                    predicate=oe["predicate"],
                    dst_entity_id=oe["dst"],
                    evidence_count=0,
                    metadata=snap_meta,
                )
            else:
                existing_meta = self._edges[oe["id"]].metadata
                self._edges[oe["id"]] = self._edges[oe["id"]].model_copy(
                    update={"metadata": {**existing_meta, **snap_meta}}
                )
            for pid in oe["prov_ids"]:
                p = self._provenance.get(pid)
                if p is not None and (p.edge_id in old_ids or p.edge_id in root_incident_ids):
                    self._provenance[pid] = p.model_copy(update={"edge_id": oe["id"]})
        affected = set(old_ids) | touched_survivors
        for eid in list(affected):
            cnt = sum(1 for p in self._provenance.values() if p.edge_id == eid)
            if eid in self._edges:
                if cnt == 0 and eid not in old_ids:
                    del self._edges[eid]
                else:
                    self._edges[eid] = self._edges[eid].model_copy(update={"evidence_count": cnt})
        moved_children: list[str] = []
        for cid in lineage.get("child_node_ids", []):
            ce = self._entities.get(cid)
            if ce is not None and ce.canonical_id == former_canonical:
                self._entities[cid] = ce.model_copy(update={"canonical_id": alias_id})
                moved_children.append(cid)
        if moved_children:
            for entry in self._merge_log:
                if (
                    entry["tenant_id"] == tenant_id
                    and entry["action"] == "merge"
                    and entry["canonical_id"] == former_canonical
                    and entry["alias_id"] in moved_children
                    and entry["id"] in self._merge_lineage
                ):
                    entry["canonical_id"] = alias_id
        for akey in lineage["prior_alias_keys"]:
            k = (tenant_id, node.entity_type.value, akey)
            if self._aliases.get(k) == former_canonical:
                self._aliases[k] = alias_id
        for akey in lineage["own_alias_keys"]:
            k = (tenant_id, node.entity_type.value, akey)
            if self._aliases.get(k) == former_canonical:
                self._aliases.pop(k, None)

        self._entities[alias_id] = node.model_copy(update={"canonical_id": None})
        has_remaining_lineage = any(
            entry["tenant_id"] == tenant_id
            and entry["action"] == "merge"
            and entry["canonical_id"] == former_canonical
            and entry["id"] in self._merge_lineage
            for entry in self._merge_log
        )
        if not has_remaining_lineage and "canonical_display_name" in lineage:
            root_node = self._entities.get(former_canonical)
            if root_node is not None and root_node.tenant_id == tenant_id:
                meta = dict(root_node.metadata)
                prev_auto = lineage.get("canonical_display_name_auto")
                if prev_auto is None:
                    meta.pop("display_name_auto", None)
                else:
                    meta["display_name_auto"] = bool(prev_auto)
                self._entities[root_node.id] = root_node.model_copy(
                    update={"display_name": lineage.get("canonical_display_name"), "metadata": meta}
                )
        self._merge_log.append(
            {
                "id": uuid.uuid4().hex,
                "tenant_id": tenant_id,
                "action": "split",
                "canonical_id": former_canonical,
                "alias_id": alias_id,
                "method": "manual",
                "score": None,
                "actor": actor,
            }
        )
        return True

    def node_support_counts(self, tenant_id: str) -> dict[str, tuple[int, int]]:
        docs: dict[str, set[str]] = {}
        for m in self._mentions.values():
            if m.tenant_id == tenant_id:
                docs.setdefault(m.canonical_entity_id, set()).add(m.document_id)
        edge_counts: dict[str, int] = {}
        for e in self._edges.values():
            if e.tenant_id == tenant_id:
                edge_counts[e.src_entity_id] = edge_counts.get(e.src_entity_id, 0) + 1
                edge_counts[e.dst_entity_id] = edge_counts.get(e.dst_entity_id, 0) + 1
        out: dict[str, tuple[int, int]] = {}
        for eid in set(docs) | set(edge_counts):
            out[eid] = (len(docs.get(eid, set())), edge_counts.get(eid, 0))
        return out

    def list_merge_suggestions(
        self,
        tenant_id: str,
        *,
        threshold: float = 0.6,
        limit: int = 50,
    ) -> list[KgMergeSuggestion]:
        # Mirrors Postgres list_merge_suggestions exactly via the shared propose_all_merges (#969).
        return propose_all_merges(self.list_entities(tenant_id), threshold=threshold, limit=limit)

    # ------------------------------------------------------------------ adjudication cache (#535)

    def get_cached_verdicts(
        self, tenant_id: str, keys: Sequence[tuple[str, str, str]]
    ) -> dict[tuple[str, str, str], KgAdjudicationVerdict]:
        result: dict[tuple[str, str, str], KgAdjudicationVerdict] = {}
        for pair_key, method, score_bucket in keys:
            verdict = self._adjudication.get((tenant_id, pair_key, method, score_bucket))
            if verdict is not None:
                # Tenant isolation: the store key includes tenant_id, so a hit is this tenant's.
                result[(pair_key, method, score_bucket)] = verdict.model_copy(deep=True)
        return result

    def put_cached_verdict(
        self,
        tenant_id: str,
        *,
        pair_key: str,
        method: str,
        score_bucket: str,
        verdict: KgAdjudicationVerdict,
    ) -> None:
        self._adjudication[(tenant_id, pair_key, method, score_bucket)] = verdict.model_copy(
            deep=True
        )

    def reject_merge(self, tenant_id: str, pair_key: str, *, actor: str = "user") -> None:
        self._rejections.setdefault(tenant_id, set()).add(pair_key)

    def rejected_pair_keys(self, tenant_id: str) -> set[str]:
        return set(self._rejections.get(tenant_id, set()))

    def rename_entity(self, tenant_id: str, entity_id: str, display_name: str | None) -> bool:
        self._touch_kg()
        entity = self._entities.get(entity_id)
        if entity is None or entity.tenant_id != tenant_id:
            return False
        clean = (display_name or "").strip() or None
        meta = {**entity.metadata, "display_name_auto": False}
        self._entities[entity_id] = entity.model_copy(
            update={"display_name": clean, "metadata": meta}
        )
        return True

    def _canonical_root(self, tenant_id: str, entity: KgEntity) -> KgEntity:
        """Follow the canonical chain to its root (cycle-guarded) so merges never build chains."""
        seen = {entity.id}
        while entity.canonical_id and entity.canonical_id not in seen:
            target = self._entities.get(entity.canonical_id)
            if target is None or target.tenant_id != tenant_id:
                break
            seen.add(target.id)
            entity = target
        return entity

    def _repoint_mentions(self, tenant_id: str, alias_id: str, canonical_id: str) -> None:
        for mid, m in list(self._mentions.items()):
            if m.tenant_id == tenant_id and m.canonical_entity_id == alias_id:
                self._mentions[mid] = m.model_copy(update={"canonical_entity_id": canonical_id})

    def _repoint_edges(self, tenant_id: str, alias_id: str, canonical_id: str) -> None:
        affected = [
            e
            for e in self._edges.values()
            if e.tenant_id == tenant_id
            and (e.src_entity_id == alias_id or e.dst_entity_id == alias_id)
        ]
        touched: set[str] = set()
        for edge in affected:
            new_src = canonical_id if edge.src_entity_id == alias_id else edge.src_entity_id
            new_dst = canonical_id if edge.dst_entity_id == alias_id else edge.dst_entity_id
            if new_src == new_dst:
                for pid in [pid for pid, p in self._provenance.items() if p.edge_id == edge.id]:
                    del self._provenance[pid]
                del self._edges[edge.id]
                continue
            new_id = canonical_edge_id(tenant_id, new_src, edge.predicate, new_dst)
            if new_id == edge.id:
                continue
            # Ensure the surviving target edge exists (DO NOTHING if it already did - merge case).
            if new_id not in self._edges:
                self._edges[new_id] = edge.model_copy(
                    update={
                        "id": new_id,
                        "src_entity_id": new_src,
                        "dst_entity_id": new_dst,
                        "evidence_count": 0,
                    }
                )
            else:
                ex_meta = self._edges[new_id].metadata
                # Incoming missing keys added; existing survivor keys win on conflict.
                self._edges[new_id] = self._edges[new_id].model_copy(
                    update={"metadata": {**edge.metadata, **ex_meta}}
                )
            # Move the old edge's provenance onto the survivor, then drop the old edge.
            for pid, p in list(self._provenance.items()):
                if p.edge_id == edge.id:
                    self._provenance[pid] = p.model_copy(update={"edge_id": new_id})
            del self._edges[edge.id]
            touched.add(new_id)
        # Recompute evidence_count for survivors and prune any that ended up with none.
        for eid in touched:
            count = sum(1 for p in self._provenance.values() if p.edge_id == eid)
            if eid in self._edges:
                if count == 0:
                    del self._edges[eid]
                else:
                    self._edges[eid] = self._edges[eid].model_copy(update={"evidence_count": count})
