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
from doktok_core.knowledge_graph.adjudication import adjudicate_suggestions
from doktok_core.knowledge_graph.entity_resolution import (
    METHOD_TOKEN_SET,
    METHOD_TOKEN_SUBSET,
    is_canonical,
    merge_adjudication_pair_key,
)
from doktok_core.knowledge_graph.hygiene import plan_org_duplicate_folds
from doktok_core.knowledge_graph.person_match import METHOD_OCR_TYPO, PersonOcrCascade
from doktok_core.knowledge_graph.person_name import (
    best_person_display_label,
    clean_person_name,
    entity_display_label,
)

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

    uf = _UF()
    for n in nodes:
        uf.find(n.id)

    tier_a_sugs: list[KgMergeSuggestion] = []
    subset_edges: list[KgMergeSuggestion] = []
    review_pool: list[KgMergeSuggestion] = []
    ntok = {n.id: len(clean_person_name(n.normalized_value).sort_key.split()) for n in nodes}

    for s in sugs:
        pk = merge_adjudication_pair_key(s.canonical_value, s.alias_value)
        if pk in rejected_keys:
            continue
        if s.method == METHOD_TOKEN_SET or (s.method == METHOD_OCR_TYPO and s.score >= 0.78):
            tier_a_sugs.append(s)
        elif s.method == METHOD_TOKEN_SUBSET:
            subset_edges.append(s)
        else:
            review_pool.append(s)

    # Unambiguous subset guard: smaller node id must have exactly ONE subset target neighbor.
    small_targets: dict[str, set[str]] = {}
    small_of: dict[int, tuple[str, str]] = {}
    for idx, s in enumerate(subset_edges):
        a_id, b_id = s.canonical_id, s.alias_id
        if a_id not in by_id or b_id not in by_id:
            continue
        smaller_id, larger_id = (a_id, b_id) if ntok[a_id] < ntok[b_id] else (b_id, a_id)
        if ntok[a_id] == ntok[b_id]:
            # Equal token count cannot be a proper subset (defensive).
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
        # Unambiguous when every subset target is a compatible variant of the same person (e.g.
        # 'viviana cornelia cotirlea' and its noisy 'vornolia' twin). If two targets conflict with
        # each other (two distinct middle names / identities), human/LLM review is required.
        compatible = all(
            other == larger_id or cas.score_pair(by_id[larger_id], by_id[other]) is not None
            for other in siblings
        )
        if compatible:
            tier_a_sugs.append(s)
        else:
            review_pool.append(s)

    node_best_tier_a: dict[str, tuple[float, str]] = {}
    for s in tier_a_sugs:
        if s.alias_id not in by_id or s.canonical_id not in by_id:
            continue
        uf.union(s.alias_id, s.canonical_id)
        for nid in (s.alias_id, s.canonical_id):
            prev = node_best_tier_a.get(nid)
            if prev is None or s.score > prev[0]:
                node_best_tier_a[nid] = (s.score, s.method)

    tier_b_touched: set[str] = set()
    node_tier_b_method: dict[str, tuple[float, str]] = {}
    for s in accepted_tier_b:
        if s.alias_id not in by_id or s.canonical_id not in by_id:
            continue
        pk = merge_adjudication_pair_key(s.canonical_value, s.alias_value)
        if pk in rejected_keys:
            continue
        uf.union(s.alias_id, s.canonical_id)
        tier_b_touched.update((s.alias_id, s.canonical_id))
        for nid in (s.alias_id, s.canonical_id):
            prev = node_tier_b_method.get(nid)
            lbl = f"{s.method}_llm"
            if prev is None or s.score > prev[0]:
                node_tier_b_method[nid] = (s.score, lbl)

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
        aliases = [m for m in members if m.id != root.id]
        actions_for_cluster: list[PlanMerge] = []
        for alias_n in sorted(aliases, key=lambda m: m.id):
            if alias_n.id in node_best_tier_a:
                score, method = node_best_tier_a[alias_n.id]
            else:
                score, method = node_tier_b_method.get(alias_n.id, (0.0, "adjudicated"))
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


def qualifies_for_auto_unite(
    cl: ResolutionCluster,
    *,
    min_docs_exclusive: int = AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE,
    min_share_exclusive: float = AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE,
) -> bool:
    """Group docs > min_docs_exclusive and suggested survivor share > min_share_exclusive."""
    total_docs = cluster_group_docs(cl)
    if total_docs <= min_docs_exclusive or total_docs <= 0 or not cl.alias_ids:
        return False
    return (cl.canonical_docs / total_docs) > min_share_exclusive


@dataclass(frozen=True)
class AutoUniteSummary:
    merged_groups: int
    merged_aliases: int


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
    candidates = [
        cl
        for cl in initial.clusters
        if qualifies_for_auto_unite(
            cl,
            min_docs_exclusive=min_docs_exclusive,
            min_share_exclusive=min_survivor_share_exclusive,
        )
    ][:max_groups_per_run]

    if on_progress is not None:
        on_progress(0, len(candidates))
    auto_groups = 0
    auto_aliases = 0
    for index, cl in enumerate(candidates):
        total_docs = cluster_group_docs(cl)
        share = cl.canonical_docs / total_docs if total_docs else 0.0
        member_entities = kg.get_entities(tenant_id, [cl.canonical_id, *cl.alias_ids])
        best_label = (
            best_person_display_label([entity_display_label(e) for e in member_entities])
            or cl.canonical_label
        )
        merged = _fold_auto_unite_cluster(
            kg, tenant_id, cl.canonical_id, list(cl.alias_ids), actor, best_label or None
        )
        if merged <= 0:
            if on_progress is not None:
                on_progress(index + 1, len(candidates))
            continue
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
                    f"{share * 100:.1f}% survivor > {round(min_survivor_share_exclusive * 100)}%)"
                ),
                details={
                    "method": "auto_unite",
                    "display_name": result_label,
                    "trigger": trigger,
                    "canonical_id": result.id if result else cl.canonical_id,
                    "canonical_label": result_label,
                    "alias_ids": list(cl.alias_ids),
                    "alias_labels": list(cl.alias_labels),
                    "total_docs": total_docs,
                    "canonical_docs": cl.canonical_docs,
                    "survivor_share": round(share, 4),
                    "min_docs_exclusive": min_docs_exclusive,
                    "min_survivor_share_exclusive": min_survivor_share_exclusive,
                    "merged_count": merged,
                    "reversible_via": "entity.split",
                },
            )
        if on_progress is not None:
            on_progress(index + 1, len(candidates))
    return AutoUniteSummary(merged_groups=auto_groups, merged_aliases=auto_aliases)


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
