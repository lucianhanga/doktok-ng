"""Tiered PERSON auto-merge planner & reversible runner (KAG-3, #970).

Survivorship & safety design (MDM / entity-resolution best practices):
- Survivorship: canonical target per cluster is chosen deterministically by cleanest name
  (fewest OCR digit/non-alpha junk tokens), then most-attested (distinct document support, then
  edge count), then most complete clean token set, then stable id tie-break. A human-chosen target
  is never used in this planner — manual unite lives in its own path.
- Tier A (deterministic high-precision, NO LLM): exact clean/segmented token-set (`token_set`),
  single-token OCR typo (`ocr_typo`), and `token_subset` ONLY when the smaller name has exactly ONE
  subset target among canonical persons (unambiguous `viviana cotirlea` -> unique superset).
  Pairs a user explicitly rejected are never auto-merged.
- Tier B (adjudicated): `ocr_near`, `fuzzy_trgm`, and ambiguous subsets are NEVER merged without
  LLM approval (`same=True`, confidence >= 0.90) — and even then merge under the deterministic
  survivorship target. Unaccepted candidates stay in `review` for human decision.
- Planning is pure and side-effect free; applying uses `merge_entities` (logged + lineage-backed,
  reversible via `split_entity`) with a per-process non-blocking run lock so overlapping runs 409.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from doktok_contracts.ports import (
    AuditLogRepository,
    EntityMergeAdjudicator,
    KnowledgeGraphRepository,
)
from doktok_contracts.schemas import AuditEventType, EntityType, KgEntity, KgMergeSuggestion

from doktok_core.audit.logger import record_activity
from doktok_core.entities.ner import normalize_entity_name
from doktok_core.knowledge_graph.adjudication import adjudicate_suggestions
from doktok_core.knowledge_graph.entity_resolution import (
    METHOD_TOKEN_SET,
    METHOD_TOKEN_SUBSET,
    is_canonical,
    merge_adjudication_pair_key,
)
from doktok_core.knowledge_graph.hygiene import plan_org_duplicate_folds
from doktok_core.knowledge_graph.person_match import (
    METHOD_OCR_TYPO,
    PersonOcrCascade,
    qualifies_for_tier_a_auto_unite,
)
from doktok_core.knowledge_graph.person_name import (
    best_person_display_label,
    clean_person_name,
    entity_display_label,
)

logger = logging.getLogger("doktok.kag.resolver")

TIER_B_MIN_CONFIDENCE = 0.90

# Auto-unite of high-confidence duplicate groups (#1056, R2 #1066): at least 4 group docs (>3) and
# strictly >70% of document support on the suggested survivor. With >70% share on a multi-entity
# group the smallest possible total is 4 docs (3/4=75%; 2/3 is only 66.7%).
AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE = 3
AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE = 0.7


@dataclass(frozen=True)
class PlanMerge:
    canonical_id: str
    alias_id: str
    method: str
    score: float


@dataclass(frozen=True)
class ResolutionCluster:
    canonical_id: str
    canonical_label: str
    canonical_value: str
    alias_ids: tuple[str, ...]
    alias_labels: tuple[str, ...]
    methods: tuple[str, ...]
    tier: str
    canonical_docs: int = 0
    alias_docs: tuple[int, ...] = ()
    alias_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolutionPlan:
    actions: tuple[PlanMerge, ...]
    clusters: tuple[ResolutionCluster, ...]
    review: tuple[KgMergeSuggestion, ...]
    person_node_count: int
    root_labels: Mapping[str, str] = field(default_factory=dict)


def _junk_penalty(n: KgEntity) -> int:
    clean = clean_person_name(n.normalized_value)
    penalty = 0
    for t in clean.sort_key.split():
        if any(ch.isdigit() for ch in t):
            penalty += 3
        elif not t.isalpha() and len(t) > 1:
            penalty += 1
    for w in clean.words:
        if len(w) >= 14 and "-" not in w:
            penalty += 2  # long unsegmented concatenation -> less clean display base
    if "@" in (n.normalized_value or ""):
        penalty += 3
    return penalty


def pick_canonical_person(
    members: Sequence[KgEntity], support: Mapping[str, tuple[int, int]]
) -> KgEntity:
    """Deterministic survivorship target: cleanest name, then doc support, edges, completeness."""

    def key(n: KgEntity) -> tuple[int, int, int, int, str]:
        docs, edges = support.get(n.id, (0, 0))
        clean = clean_person_name(n.normalized_value)
        ntok = len(clean.sort_key.split()) if clean.sort_key else 0
        return (_junk_penalty(n), -docs, -edges, -ntok, n.id)

    return min(members, key=key)


def _display_label(n: KgEntity) -> str:
    return (
        n.display_name or clean_person_name(n.normalized_value).display_name or n.normalized_value
    )


class _UF:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        root = self.parent.setdefault(x, x)
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def plan_person_merges(
    entities: Sequence[KgEntity],
    support: Mapping[str, tuple[int, int]],
    *,
    rejected_keys: frozenset[str] | set[str] = frozenset(),
    accepted_tier_b: Sequence[KgMergeSuggestion] = (),
) -> ResolutionPlan:
    """Pure plan: flat alias->root actions, cluster summaries, and leftover review pairs."""
    nodes = [e for e in entities if e.entity_type == EntityType.PERSON and is_canonical(e)]
    by_id = {e.id: e for e in nodes}
    sugs = PersonOcrCascade().propose(nodes, threshold=0.6, limit=25000)

    tier_a_sugs: list[KgMergeSuggestion] = []
    subset_edges: list[KgMergeSuggestion] = []
    review_pool: list[KgMergeSuggestion] = []
    ntok = {n.id: len(clean_person_name(n.normalized_value).sort_key.split()) for n in nodes}

    safe_cache: dict[tuple[str, str, str, float], bool] = {}

    def tier_a_safe(s: KgMergeSuggestion) -> bool:
        key = (s.canonical_id, s.alias_id, s.method, s.score)
        if key not in safe_cache:
            a_ent, b_ent = by_id.get(s.canonical_id), by_id.get(s.alias_id)
            safe_cache[key] = (
                a_ent is not None
                and b_ent is not None
                and qualifies_for_tier_a_auto_unite(a_ent, b_ent, s.method, s.score)
            )
        return safe_cache[key]

    for s in sugs:
        if s.alias_id not in by_id or s.canonical_id not in by_id:
            continue
        pk = merge_adjudication_pair_key(s.canonical_value, s.alias_value)
        if pk in rejected_keys:
            continue
        if s.method in (METHOD_TOKEN_SET, METHOD_OCR_TYPO, METHOD_TOKEN_SUBSET):
            if tier_a_safe(s):
                if s.method == METHOD_TOKEN_SUBSET:
                    subset_edges.append(s)
                else:
                    tier_a_sugs.append(s)
            else:
                review_pool.append(s)
        else:
            review_pool.append(s)

    # Unambiguous subset guard: smaller node id must have exactly ONE subset target neighbor.
    small_targets: dict[str, set[str]] = {}
    small_of: dict[int, tuple[str, str]] = {}
    for idx, s in enumerate(subset_edges):
        a_id, b_id = s.canonical_id, s.alias_id
        smaller_id, larger_id = (a_id, b_id) if ntok[a_id] < ntok[b_id] else (b_id, a_id)
        if ntok[a_id] == ntok[b_id]:
            review_pool.append(s)
            continue
        small_of[idx] = (smaller_id, larger_id)
        small_targets.setdefault(smaller_id, set()).add(larger_id)
    cas = PersonOcrCascade()
    for idx, s in enumerate(subset_edges):
        target = small_of.get(idx)
        if target is None:
            continue
        smaller_id, larger_id = target
        siblings = small_targets.get(smaller_id, {larger_id})
        compatible = all(
            other == larger_id or cas.score_pair(by_id[larger_id], by_id[other]) is not None
            for other in siblings
        )
        if compatible:
            tier_a_sugs.append(s)
        else:
            review_pool.append(s)

    # Candidate UF edges sorted deterministically: Tier A first, then accepted Tier B; score desc.
    candidate_edges: list[tuple[int, float, str, str, str]] = []
    for s in tier_a_sugs:
        candidate_edges.append((0, -s.score, s.canonical_id, s.alias_id, s.method))
    tier_b_touched: set[str] = set()
    for s in accepted_tier_b:
        if s.alias_id not in by_id or s.canonical_id not in by_id:
            continue
        pk = merge_adjudication_pair_key(s.canonical_value, s.alias_value)
        if pk in rejected_keys:
            continue
        lbl = f"{s.method}_llm"
        candidate_edges.append((1, -s.score, s.canonical_id, s.alias_id, lbl))
        tier_b_touched.update((s.alias_id, s.canonical_id))
    candidate_edges.sort(key=lambda e: (e[0], e[1], e[2], e[3]))

    # Map rejected pair keys (normalized name pairs) to node-id adjacency for O(1) lookups.
    norm_to_ids: dict[str, list[str]] = {}
    for n in nodes:
        norm_to_ids.setdefault(normalize_entity_name(n.normalized_value), []).append(n.id)
    rejected_neighbors: dict[str, set[str]] = {}
    for rk in rejected_keys:
        if "\x1f" not in rk:
            continue
        lo, hi = rk.split("\x1f", 1)
        for u in norm_to_ids.get(lo, ()):
            for v in norm_to_ids.get(hi, ()):
                if u != v:
                    rejected_neighbors.setdefault(u, set()).add(v)
                    rejected_neighbors.setdefault(v, set()).add(u)

    uf = _UF()
    comp_members: dict[str, set[str]] = {}
    for n in nodes:
        uf.find(n.id)
        comp_members[n.id] = {n.id}

    pair_edge_info: dict[tuple[str, str], tuple[float, str]] = {}
    tree_adj: dict[str, list[tuple[str, float, str]]] = {}
    for _rank, neg_score, c_id, a_id, method_label in candidate_edges:
        pk_pair = (min(c_id, a_id), max(c_id, a_id))
        if pk_pair not in pair_edge_info:
            pair_edge_info[pk_pair] = (-neg_score, method_label)
        ru, rv = uf.find(c_id), uf.find(a_id)
        if ru == rv:
            continue
        set_u, set_v = comp_members[ru], comp_members[rv]
        # Never let a transitive bridge union two components that contain a rejected pair.
        if any(nb in set_v for x in set_u for nb in rejected_neighbors.get(x, ())):
            continue
        uf.union(c_id, a_id)
        new_root = uf.find(c_id)
        comp_members.pop(ru, None)
        comp_members.pop(rv, None)
        comp_members[new_root] = set_u | set_v
        tree_adj.setdefault(c_id, []).append((a_id, -neg_score, method_label))
        tree_adj.setdefault(a_id, []).append((c_id, -neg_score, method_label))

    components: dict[str, list[str]] = {}
    for nid in uf.parent:
        components.setdefault(uf.find(nid), []).append(nid)

    actions: list[PlanMerge] = []
    clusters: list[ResolutionCluster] = []
    root_labels: dict[str, str] = {}
    final_roots: dict[str, str] = {}

    for members_ids in sorted(
        (sorted(m) for m in components.values() if len(m) >= 2), key=lambda m: m[0]
    ):
        members = [by_id[mid] for mid in members_ids]
        root = pick_canonical_person(members, support)
        root_labels[root.id] = _display_label(root)

        # BFS over the spanning tree actually used for unions to label bridged members truthfully.
        path_edge: dict[str, tuple[float, str]] = {}
        queue = [root.id]
        seen_bfs = {root.id}
        while queue:
            cur = queue.pop(0)
            for nb, sc, meth in tree_adj.get(cur, ()):
                if nb not in seen_bfs:
                    seen_bfs.add(nb)
                    path_edge[nb] = (sc, meth)
                    queue.append(nb)

        aliases = [m for m in members if m.id != root.id]
        actions_for_cluster: list[PlanMerge] = []
        for alias_n in sorted(aliases, key=lambda m: m.id):
            root_pk = merge_adjudication_pair_key(root.normalized_value, alias_n.normalized_value)
            if root_pk in rejected_keys:
                continue
            pk_pair = (min(root.id, alias_n.id), max(root.id, alias_n.id))
            if pk_pair in pair_edge_info:
                score, method = pair_edge_info[pk_pair]
            else:
                score, method = path_edge.get(alias_n.id, (0.0, "adjudicated"))
            item = PlanMerge(
                canonical_id=root.id,
                alias_id=alias_n.id,
                method=method,
                score=score,
            )
            actions.append(item)
            actions_for_cluster.append(item)
        for mid in members_ids:
            final_roots[mid] = root.id
        if not actions_for_cluster:
            continue
        methods = tuple(sorted({a.method for a in actions_for_cluster}))
        has_tier_b = bool(set(members_ids) & tier_b_touched)
        clusters.append(
            ResolutionCluster(
                canonical_id=root.id,
                canonical_label=_display_label(root),
                canonical_value=root.normalized_value,
                alias_ids=tuple(a.alias_id for a in actions_for_cluster),
                alias_labels=tuple(_display_label(by_id[a.alias_id]) for a in actions_for_cluster),
                methods=methods,
                tier="tier_a_llm" if has_tier_b else "tier_a",
                canonical_docs=support.get(root.id, (0, 0))[0],
                alias_docs=tuple(support.get(a.alias_id, (0, 0))[0] for a in actions_for_cluster),
                alias_values=tuple(by_id[a.alias_id].normalized_value for a in actions_for_cluster),
            )
        )

    # Leftover review pairs: only those whose endpoints still land on DIFFERENT final nodes.
    review: list[KgMergeSuggestion] = []
    for s in review_pool:
        ra = final_roots.get(s.alias_id, s.alias_id)
        rb = final_roots.get(s.canonical_id, s.canonical_id)
        if ra == rb:
            continue  # both endpoints already unite into one canonical in this plan
        # Orient review pair with the SAME readability-first survivor rule as groups (#1061).
        e_a = by_id.get(s.alias_id)
        e_b = by_id.get(s.canonical_id)
        if e_a is not None and e_b is not None and e_a.id != e_b.id:
            best = pick_canonical_person([e_a, e_b], support)
            if best.id == s.alias_id:
                s = s.model_copy(
                    update={
                        "canonical_id": s.alias_id,
                        "alias_id": s.canonical_id,
                        "canonical_value": s.alias_value,
                        "alias_value": s.canonical_value,
                    }
                )
        review.append(s)
    # (Review list already excludes absorbed pairs via final_roots above.)
    review.sort(key=lambda s: (-s.score, s.canonical_id, s.alias_id))
    actions.sort(key=lambda a: (-a.score, a.canonical_id, a.alias_id))
    return ResolutionPlan(
        actions=tuple(actions),
        clusters=tuple(clusters),
        review=tuple(review),
        person_node_count=len(nodes),
        root_labels=root_labels,
    )


def cluster_group_docs(cl: ResolutionCluster) -> int:
    """Total document support across group variants (same figure shown in Duplicates inbox)."""
    return cl.canonical_docs + sum(cl.alias_docs)


_AUTO_UNITE_SAFE_METHODS = frozenset({"token_set", "token_subset", "ocr_typo"})


def qualifies_for_auto_unite(
    cl: ResolutionCluster,
    *,
    min_docs_exclusive: int = AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE,
    min_share_exclusive: float = AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE,
) -> bool:
    """Group docs > min_docs_exclusive, survivor share > min_share_exclusive, Tier A methods."""
    total_docs = cluster_group_docs(cl)
    if total_docs <= min_docs_exclusive or total_docs <= 0 or not cl.alias_ids:
        return False
    if not cl.methods or any(m not in _AUTO_UNITE_SAFE_METHODS for m in cl.methods):
        return False
    return (cl.canonical_docs / total_docs) > min_share_exclusive


@dataclass(frozen=True)
class AutoUniteSummary:
    merged_groups: int
    merged_aliases: int
    failed_groups: int = 0


def _fold_auto_unite_cluster(
    kg: KnowledgeGraphRepository,
    tenant_id: str,
    canonical_id: str,
    alias_ids: list[str],
    actor: str,
    display_name: str | None = None,
) -> int:
    """Fold alias roots via the transactional unite path (undoable, alias table preserved)."""
    unite_fn = getattr(kg, "unite_entities", None)
    merged_total = 0
    if callable(unite_fn):
        for start in range(0, len(alias_ids), 49):
            chunk = alias_ids[start : start + 49]
            merged_total += int(
                unite_fn(
                    tenant_id,
                    canonical_id,
                    chunk,
                    display_name=display_name,
                    actor=actor,
                    method="auto_unite",
                )
            )
        return merged_total
    for aid in alias_ids:
        if kg.merge_entities(tenant_id, canonical_id, aid, method="auto_unite", actor=actor):
            merged_total += 1
    return merged_total


def run_auto_unite_pass(
    kg: KnowledgeGraphRepository,
    audit: AuditLogRepository | None,
    tenant_id: str,
    *,
    min_docs_exclusive: int = AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE,
    min_survivor_share_exclusive: float = AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE,
    actor: str = "kg-auto-merge-worker",
    actor_kind: str = "worker",
    trigger: str = "worker_schedule",
    max_groups_per_run: int = 100,
    on_progress: Callable[[int, int], None] | None = None,
) -> AutoUniteSummary:
    """One automatic duplicate-unite pass: fold qualifying groups and audit EVERY change (#1059).

    Uses the pure Tier-A planner dry-run for selection (non-blocking _RUN_LOCK inside
    ``run_person_resolution``) and transactional ``unite_entities`` for the fold. Writes one
    ``entity.auto_merged`` audit event per merged group when ``audit`` is provided; writes nothing
    when no groups qualify. Does not run a second dry-run (HTTP callers that need remaining
    clusters can run their own).
    """
    initial = run_person_resolution(kg, tenant_id, apply=False)

    def sort_key(cl: ResolutionCluster) -> tuple[float, int, str]:
        total = cluster_group_docs(cl)
        share = cl.canonical_docs / total if total else 0.0
        return (-share, -total, cl.canonical_id)

    candidates = sorted(
        (
            cl
            for cl in initial.clusters
            if qualifies_for_auto_unite(
                cl,
                min_docs_exclusive=min_docs_exclusive,
                min_share_exclusive=min_survivor_share_exclusive,
            )
        ),
        key=sort_key,
    )[:max_groups_per_run]

    entities = list(kg.list_entities(tenant_id))
    by_id = {e.id: e for e in entities}
    rejected_fn = getattr(kg, "rejected_pair_keys", None)
    rejected = set(rejected_fn(tenant_id)) if callable(rejected_fn) else set()
    cas = PersonOcrCascade()

    if on_progress is not None:
        on_progress(0, len(candidates))
    auto_groups = 0
    auto_aliases = 0
    failed_groups = 0
    for index, cl in enumerate(candidates):
        try:
            can_ent = by_id.get(cl.canonical_id)
            if can_ent is None:
                continue
            # Defense-in-depth: re-verify every alias has a direct Tier-A-safe pair with the
            # survivor, is not rejected with the survivor (or other cluster members), and is root.
            safe_alias_ids: list[str] = []
            for aid in cl.alias_ids:
                alias_ent = by_id.get(aid)
                if alias_ent is None or (alias_ent.canonical_id not in (None, alias_ent.id)):
                    continue
                pk = merge_adjudication_pair_key(
                    can_ent.normalized_value, alias_ent.normalized_value
                )
                if pk in rejected:
                    continue
                decision = cas.score_pair(can_ent, alias_ent)
                if decision is None or not qualifies_for_tier_a_auto_unite(
                    can_ent, alias_ent, decision[0], decision[1]
                ):
                    continue
                safe_alias_ids.append(aid)

            if not safe_alias_ids:
                continue
            member_ids = [can_ent.id, *safe_alias_ids]
            if any(
                merge_adjudication_pair_key(by_id[x].normalized_value, by_id[y].normalized_value)
                in rejected
                for i, x in enumerate(member_ids)
                for y in member_ids[i + 1 :]
            ):
                continue

            total_docs = cluster_group_docs(cl)
            share = cl.canonical_docs / total_docs if total_docs else 0.0
            previous_display_name = can_ent.display_name
            member_entities = kg.get_entities(tenant_id, [cl.canonical_id, *safe_alias_ids])
            best_label = (
                best_person_display_label([entity_display_label(e) for e in member_entities])
                or cl.canonical_label
            )
            merged = _fold_auto_unite_cluster(
                kg, tenant_id, cl.canonical_id, safe_alias_ids, actor, best_label or None
            )
            if merged <= 0:
                continue
            canonical_ids_after = {e.id for e in kg.list_entities(tenant_id)}
            applied_alias_ids = [
                aid for aid in safe_alias_ids if aid not in canonical_ids_after
            ] or safe_alias_ids
            applied_labels = tuple(
                by_id[aid].display_name or by_id[aid].normalized_value for aid in applied_alias_ids
            )
            auto_groups += 1
            auto_aliases += merged
            result = kg.get_entity(tenant_id, cl.canonical_id)
            result_label = (
                (result.display_name or result.normalized_value) if result else cl.canonical_label
            )
            if audit is not None:
                record_activity(
                    audit,
                    tenant_id,
                    AuditEventType.ENTITY_AUTO_MERGED,
                    actor=actor,
                    actor_kind=actor_kind,
                    record_kind="entity",
                    record_id=result.id if result else cl.canonical_id,
                    description=(
                        f'Auto-united {merged} variants into "{result_label}" '
                        f"({total_docs} docs > {min_docs_exclusive}; "
                        f"{share * 100:.1f}% survivor > "
                        f"{round(min_survivor_share_exclusive * 100)}%)"
                    ),
                    details={
                        "method": "auto_unite",
                        "display_name": result_label,
                        "previous_display_name": previous_display_name,
                        "display_name_auto": True,
                        "trigger": trigger,
                        "canonical_id": result.id if result else cl.canonical_id,
                        "canonical_label": result_label,
                        "alias_ids": applied_alias_ids,
                        "alias_labels": list(applied_labels),
                        "total_docs": total_docs,
                        "canonical_docs": cl.canonical_docs,
                        "survivor_share": round(share, 4),
                        "min_docs_exclusive": min_docs_exclusive,
                        "min_survivor_share_exclusive": min_survivor_share_exclusive,
                        "merged_count": merged,
                        "reversible_via": "entity.split",
                    },
                )
        except Exception:  # noqa: BLE001 - one failing group must never abort remaining groups
            failed_groups += 1
            logger.exception(
                "auto-unite group failed for tenant %s canonical %s; continuing",
                tenant_id,
                cl.canonical_id,
            )
        finally:
            if on_progress is not None:
                on_progress(index + 1, len(candidates))
    return AutoUniteSummary(
        merged_groups=auto_groups, merged_aliases=auto_aliases, failed_groups=failed_groups
    )


def _support_for(kg: KnowledgeGraphRepository, tenant_id: str) -> dict[str, tuple[int, int]]:
    fn = getattr(kg, "node_support_counts", None)
    if callable(fn):
        result = fn(tenant_id)
        return dict(result) if isinstance(result, dict) else {}
    return {}


@dataclass(frozen=True)
class ResolutionRunResult:
    applied: bool
    person_node_count: int
    merged_count: int
    clusters: tuple[ResolutionCluster, ...]
    review: tuple[KgMergeSuggestion, ...]
    adjudicated_count: int


_RUN_LOCK = threading.Lock()


def is_resolution_running() -> bool:
    """True while any in-process ``run_person_resolution`` pass holds the run lock."""
    return _RUN_LOCK.locked()


def run_person_resolution(
    kg: KnowledgeGraphRepository,
    tenant_id: str,
    *,
    apply: bool = False,
    adjudicator: EntityMergeAdjudicator | None = None,
    include_llm: bool = False,
    max_llm_calls: int = 200,
    actor: str = "kg-auto-resolver",
) -> ResolutionRunResult:
    """Preview (``apply=False``) or apply the person-resolution plan.

    Non-blocking process lock prevents overlapping apply runs; raises ``RuntimeError('busy')``
    when another run is currently executing.
    """
    if not _RUN_LOCK.acquire(blocking=False):
        raise RuntimeError("kg_resolution_busy")
    try:
        entities = list(kg.list_entities(tenant_id))
        support = _support_for(kg, tenant_id)
        rejected = kg.rejected_pair_keys(tenant_id)

        plan = plan_person_merges(entities, support, rejected_keys=rejected)
        adjudicated_count = 0
        if include_llm and adjudicator is not None and plan.review:
            batch = list(plan.review[: max(1, max_llm_calls)])
            adjudicated_count = len(batch)
            kept = adjudicate_suggestions(batch, kg, adjudicator, limit=max(1, max_llm_calls))
            accepted_b = [
                s
                for s in kept
                if s.llm_same is True and (s.llm_confidence or 0.0) >= TIER_B_MIN_CONFIDENCE
            ]
            # Preserve human rejections against Tier-B LLM over-acceptance: hard vetoes already
            # enforced by cascade; re-plan with accepted Tier B edges.
            plan = plan_person_merges(
                entities,
                support,
                rejected_keys=rejected,
                accepted_tier_b=accepted_b,
            )
            # Drop from review any pair that was adjudicated and did not clear threshold.
            kept_pairs = {frozenset((s.alias_id, s.canonical_id)) for s in batch}
            accepted_pairs = {frozenset((s.alias_id, s.canonical_id)) for s in accepted_b}
            still_review = [
                s
                for s in plan.review
                if frozenset((s.alias_id, s.canonical_id)) not in (kept_pairs - accepted_pairs)
            ]
            plan = ResolutionPlan(
                actions=plan.actions,
                clusters=plan.clusters,
                review=tuple(still_review),
                person_node_count=plan.person_node_count,
                root_labels=plan.root_labels,
            )

        merged_count = 0
        if apply:
            by_id = {e.id: e for e in entities}
            # Refresh auto-managed canonical display names before folding aliases in.
            for cl in plan.clusters:
                root_n = by_id.get(cl.canonical_id)
                if root_n is None:
                    continue
                clean_disp = clean_person_name(root_n.normalized_value).display_name
                auto_ok = str(root_n.metadata.get("display_name_auto", True)).lower() != "false"
                if clean_disp and root_n.display_name != clean_disp and auto_ok:
                    kg.upsert_entities(
                        [
                            root_n.model_copy(
                                update={
                                    "display_name": clean_disp,
                                    "metadata": {**root_n.metadata, "display_name_auto": True},
                                }
                            )
                        ]
                    )
            for item in plan.actions:
                can_n, alias_n = by_id.get(item.canonical_id), by_id.get(item.alias_id)
                if can_n is not None and alias_n is not None:
                    pk = merge_adjudication_pair_key(
                        can_n.normalized_value, alias_n.normalized_value
                    )
                    if pk in rejected:
                        continue
                ok = kg.merge_entities(
                    tenant_id,
                    item.canonical_id,
                    item.alias_id,
                    method=item.method,
                    score=item.score,
                    actor=actor,
                )
                if ok:
                    merged_count += 1

        return ResolutionRunResult(
            applied=apply,
            person_node_count=plan.person_node_count,
            merged_count=merged_count if apply else len(plan.actions),
            clusters=plan.clusters,
            review=plan.review,
            adjudicated_count=adjudicated_count,
        )
    finally:
        _RUN_LOCK.release()


def unite_warnings(nodes: Sequence[KgEntity]) -> list[str]:
    """Soft warnings for a manual multi-select unite (never blocks a human steward).

    Flags PERSON pairs that the auto-matching cascade would not merge on its own (conflicting
    given names, surname differences, or partial/surname-only nodes), capped to a readable list.
    """
    from itertools import combinations

    persons = [n for n in nodes if n.entity_type == EntityType.PERSON]
    cas = PersonOcrCascade()
    warnings: list[str] = []
    mismatches: list[str] = []
    for a, b in combinations(persons, 2):
        if cas.score_pair(a, b) is not None:
            continue
        la = _display_label(a)
        lb = _display_label(b)
        mismatches.append(f"'{la}' vs '{lb}'")
        if len(mismatches) >= 4:
            break
    if mismatches:
        warnings.append(
            "Selected PERSON names differ to the auto-matcher (merge manually only if sure): "
            + "; ".join(mismatches)
        )
    return warnings


def auto_fold_exact_orgs(
    kg: KnowledgeGraphRepository,
    tenant_id: str,
    *,
    actor: str = "kg-auto-merge-worker",
    max_per_run: int = 200,
) -> int:
    """Fold obvious ORG duplicates (identical folded alphanumeric keys) reversibly (#1128).

    Uses repository ``merge_entities`` so lineage, alias folding and ``kg_entity_merge_log`` rows
    are written exactly like other merge passes and can be undone via split. Returns fold count.
    """
    pairs = plan_org_duplicate_folds(kg.list_entities(tenant_id))[: max(0, max_per_run)]
    folded = 0
    for survivor_id, alias_id in pairs:
        if survivor_id == alias_id:
            continue
        if kg.merge_entities(
            tenant_id, survivor_id, alias_id, method="auto_org_exact", score=1.0, actor=actor
        ):
            folded += 1
    return folded
