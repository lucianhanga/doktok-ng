"""One-time Step A KG hygiene runner (#1128, items 2 & 3).

Usage inside the backend container (uses DOKTOK_DATABASE_URL from container env):

  # Dry run (default): prints exact planned change counts, writes NOTHING.
  python -m doktok_api.kg_hygiene

  # Apply changes:
  python -m doktok_api.kg_hygiene --apply

Order matters: ORG folds run first (merges can create self-loops when two linked endpoints unify),
then person display/family_name labels, then edge noise cleanup (self-loops, non-manual RELATED_TO,
unsupported EMPLOYED_BY re-classify/drop) so no merge step can re-introduce edges we just removed.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from typing import Any
from uuid import uuid4

from doktok_contracts.schemas import (
    EntityType,
    KgEdge,
    KgEdgeProvenance,
)
from doktok_core.knowledge_graph.hygiene import (
    employment_evidence_verdict,
    plan_org_duplicate_folds,
)
from doktok_core.knowledge_graph.person_name import (
    choose_auto_person_display,
    clean_person_label_text,
    clean_person_name,
    person_name_metadata,
)
from doktok_core.knowledge_graph.predicates import canonical_edge_id
from doktok_storage_postgres import Database
from doktok_storage_postgres.repositories import PostgresKnowledgeGraphRepository
from psycopg.types.json import Json

_TENANT_ENTITY_FILTER = "(canonical_id IS NULL OR canonical_id = id)"


def _person_display_and_meta_plan(
    kg: PostgresKnowledgeGraphRepository,
    db: Database,
    tenant: str,
) -> tuple[dict[str, dict[str, Any]], int, int]:
    """Compute new (display_name, metadata) per canonical PERSON id + change counts (no writes)."""
    persons = [e for e in kg.list_entities(tenant) if e.entity_type == EntityType.PERSON]
    if not persons:
        return {}, 0, 0

    mention_counts: dict[str, dict[str, int]] = defaultdict(dict)
    with db.connection() as conn:
        for r in conn.execute(
            "SELECT canonical_entity_id, normalized_value, count(*) AS n "
            "FROM kg_entity_mentions WHERE tenant_id=%s AND entity_type='PERSON' "
            "GROUP BY canonical_entity_id, normalized_value",
            (tenant,),
        ).fetchall():
            cid, nv, n = r[0], r[1], int(r[2])
            lbl = clean_person_label_text(nv)
            if lbl:
                mention_counts[cid][lbl] = mention_counts[cid].get(lbl, 0) + n

        alias_votes: dict[str, dict[str, int]] = defaultdict(dict)
        for r in conn.execute(
            "SELECT canonical_id, normalized_value, display_name FROM kg_entities "
            f"WHERE tenant_id=%s AND entity_type='PERSON' AND NOT {_TENANT_ENTITY_FILTER}",
            (tenant,),
        ).fetchall():
            cid = r[0]
            if not cid:
                continue
            lbl = clean_person_label_text(r[2] or r[1])
            if lbl:
                alias_votes[cid][lbl] = alias_votes[cid].get(lbl, 0) + 1

    updates: dict[str, dict[str, Any]] = {}
    disp_changed = 0
    fam_changed = 0
    for e in persons:
        old_meta = dict(e.metadata or {})
        ex_auto = str(old_meta.get("display_name_auto", True)).lower() != "false"
        votes: dict[str, int] = {}
        for lbl, cnt in mention_counts.get(e.id, {}).items():
            votes[lbl] = votes.get(lbl, 0) + min(cnt, 200)  # bound one mega-mention's dominance
        for lbl, cnt in alias_votes.get(e.id, {}).items():
            votes[lbl] = votes.get(lbl, 0) + cnt
        # Always include the clean canonical normalized_value candidate.
        nv_lbl = clean_person_label_text(e.normalized_value)
        if nv_lbl:
            votes[nv_lbl] = votes.get(nv_lbl, 0) + 2

        best_disp, votes_out = choose_auto_person_display(
            e.display_name,
            votes,
            None,  # votes already seeded above; do not auto-increment a synthetic mention
            e.normalized_value,
        )
        # Name parts always derive from canonical node identity order — never from a display
        # candidate whose words might be surname-first or inverted (#1142).
        clean_for_parts = clean_person_name(e.normalized_value, e.normalized_value)
        clean_meta = person_name_metadata(clean_for_parts)

        new_meta = {
            k: v
            for k, v in old_meta.items()
            if k not in ("family_name", "given_name", "middle_names")
        }
        new_meta.update(clean_meta)
        if not ex_auto:
            new_meta["display_name_auto"] = False
        new_meta["display_name_votes"] = votes_out

        final_disp = e.display_name if not ex_auto else (best_disp or e.display_name)
        if (final_disp or None) != (e.display_name or None):
            disp_changed += 1
        if new_meta.get("family_name") != old_meta.get("family_name"):
            fam_changed += 1
        updates[e.id] = {"display_name": final_disp, "metadata": new_meta}
    return updates, disp_changed, fam_changed


def run_kg_hygiene(
    db: Database,
    *,
    apply: bool = False,
    tenant_id: str | None = None,
) -> dict[str, int]:
    """Plan (dry-run, default) or apply the Step A item 2/3 cleanup. Returns summary counts."""
    kg = PostgresKnowledgeGraphRepository(db)
    with db.connection() as conn:
        tenants = (
            [tenant_id]
            if tenant_id
            else [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT tenant_id FROM kg_entities ORDER BY 1"
                ).fetchall()
            ]
        )

    summary: dict[str, int] = {
        "persons_scanned": 0,
        "person_display_changed": 0,
        "family_name_changed": 0,
        "org_folds_planned": 0,
        "org_folds_applied": 0,
        "self_loops_deleted": 0,
        "related_to_noise_deleted": 0,
        "employed_by_kept": 0,
        "employed_by_reclassified_customer": 0,
        "employed_by_dropped": 0,
        "applied": 1 if apply else 0,
    }

    for tenant in tenants:
        # 1. Plan person labels (reads only)
        person_updates, disp_changed, fam_changed = _person_display_and_meta_plan(kg, db, tenant)
        summary["persons_scanned"] += len(person_updates)
        summary["person_display_changed"] += disp_changed
        summary["family_name_changed"] += fam_changed

        # 2. Plan obvious ORG folds (pure)
        org_pairs = plan_org_duplicate_folds(kg.list_entities(tenant))
        summary["org_folds_planned"] += len(org_pairs)
        if apply and org_pairs:
            for survivor_id, alias_id in org_pairs:
                if survivor_id == alias_id:
                    continue
                if kg.merge_entities(
                    tenant,
                    survivor_id,
                    alias_id,
                    method="auto_org_exact",
                    score=1.0,
                    actor="kg-hygiene-cli",
                ):
                    summary["org_folds_applied"] += 1
        if apply and person_updates:
            for start in range(0, len(person_updates), 500):
                batch_ids = list(person_updates.keys())[start : start + 500]
                with db.connection() as conn, conn.transaction():
                    for pid in batch_ids:
                        u = person_updates[pid]
                        conn.execute(
                            "UPDATE kg_entities SET display_name=%s, metadata=%s, updated_at=now() "
                            "WHERE tenant_id=%s AND id=%s",
                            (u["display_name"], Json(u["metadata"]), tenant, pid),
                        )

        # 3. Edge cleanup (after ORG folds so merge-created self-loops are removed too)
        with db.connection() as conn:
            sl_row = conn.execute(
                "SELECT count(*) FROM kg_edges WHERE tenant_id=%s AND src_entity_id=dst_entity_id",
                (tenant,),
            ).fetchone()
            rl_row = conn.execute(
                "SELECT count(*) FROM kg_edges WHERE tenant_id=%s AND predicate='RELATED_TO' "
                "AND COALESCE(metadata->>'source','') <> 'manual_family'",
                (tenant,),
            ).fetchone()
            self_loop_n = int(sl_row[0]) if sl_row else 0
            rel_noise_n = int(rl_row[0]) if rl_row else 0

        summary["self_loops_deleted"] += int(self_loop_n)
        summary["related_to_noise_deleted"] += int(rel_noise_n)

        if apply and (self_loop_n or rel_noise_n):
            with db.connection() as conn, conn.transaction():
                if self_loop_n:
                    conn.execute(
                        "DELETE FROM kg_edge_provenance WHERE tenant_id=%s AND edge_id IN "
                        "(SELECT id FROM kg_edges WHERE tenant_id=%s "
                        "AND src_entity_id=dst_entity_id)",
                        (tenant, tenant),
                    )
                    conn.execute(
                        "DELETE FROM kg_edges WHERE tenant_id=%s AND src_entity_id=dst_entity_id",
                        (tenant,),
                    )
                if rel_noise_n:
                    conn.execute(
                        "DELETE FROM kg_edge_provenance WHERE tenant_id=%s AND edge_id IN "
                        "(SELECT id FROM kg_edges WHERE tenant_id=%s AND predicate='RELATED_TO' "
                        "AND COALESCE(metadata->>'source','') <> 'manual_family')",
                        (tenant, tenant),
                    )
                    conn.execute(
                        "DELETE FROM kg_edges WHERE tenant_id=%s AND predicate='RELATED_TO' "
                        "AND COALESCE(metadata->>'source','') <> 'manual_family'",
                        (tenant,),
                    )

        # EMPLOYED_BY review per edge using all provenance evidence strings
        with db.connection() as conn, conn.cursor() as cur:
            emp_rows = cur.execute(
                "SELECT e.id, e.src_entity_id, e.dst_entity_id, e.metadata, "
                "COALESCE(string_agg(p.evidence, ' '), '') AS ev "
                "FROM kg_edges e LEFT JOIN kg_edge_provenance p ON p.edge_id = e.id "
                "WHERE e.tenant_id=%s AND e.predicate='EMPLOYED_BY' GROUP BY e.id ORDER BY e.id",
                (tenant,),
            ).fetchall()

        to_customer: list[tuple[Any, ...]] = []
        to_drop_ids: list[str] = []
        for eid, src_id, dst_id, meta, ev in emp_rows:
            verdict = employment_evidence_verdict(ev or "")
            if verdict == "EMPLOYED_BY":
                summary["employed_by_kept"] += 1
            elif verdict == "CUSTOMER_OF" and src_id != dst_id:
                summary["employed_by_reclassified_customer"] += 1
                target_id = canonical_edge_id(tenant, src_id, "CUSTOMER_OF", dst_id)
                to_customer.append((eid, target_id, src_id, dst_id, meta or {}))
            else:
                summary["employed_by_dropped"] += 1
                to_drop_ids.append(eid)

        if apply and (to_customer or to_drop_ids):
            for old_eid, target_id, src_id, dst_id, meta in to_customer:
                with db.connection() as conn:
                    provs_raw = conn.execute(
                        "SELECT document_id, chunk_id, evidence FROM kg_edge_provenance "
                        "WHERE edge_id=%s",
                        (old_eid,),
                    ).fetchall()
                new_edge = KgEdge(
                    id=target_id,
                    tenant_id=tenant,
                    src_entity_id=src_id,
                    predicate="CUSTOMER_OF",
                    dst_entity_id=dst_id,
                    metadata={**meta, "reclassified_from": "EMPLOYED_BY"},
                )
                new_provs = [
                    KgEdgeProvenance(
                        id=uuid4().hex,
                        tenant_id=tenant,
                        edge_id=target_id,
                        document_id=pr[0],
                        chunk_id=pr[1],
                        evidence=pr[2],
                    )
                    for pr in provs_raw
                ]
                kg.add_edges([new_edge], new_provs)
                to_drop_ids.append(old_eid)

            if to_drop_ids:
                with db.connection() as conn, conn.transaction():
                    conn.execute(
                        "DELETE FROM kg_edge_provenance WHERE edge_id = ANY(%s)",
                        (to_drop_ids,),
                    )
                    conn.execute(
                        "DELETE FROM kg_edges WHERE tenant_id=%s AND id = ANY(%s)",
                        (tenant, to_drop_ids),
                    )

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Step A KG hygiene (items 2 & 3) backfill/cleanup")
    parser.add_argument("--apply", action="store_true", help="Write changes (default is dry-run).")
    parser.add_argument(
        "--tenant", default=None, help="Tenant id (default: all tenants in kg_entities)."
    )
    args = parser.parse_args()
    dsn = os.environ.get("DOKTOK_DATABASE_URL")
    if not dsn:
        raise SystemExit("DOKTOK_DATABASE_URL is not set")
    db = Database(dsn)
    summary = run_kg_hygiene(db, apply=args.apply, tenant_id=args.tenant)
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
