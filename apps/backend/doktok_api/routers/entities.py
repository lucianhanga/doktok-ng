"""Entity endpoints (brief section 22). Tenant-scoped, token-protected."""

from __future__ import annotations

from collections import deque
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from doktok_contracts.ports import (
    AuditLogRepository,
    DocumentRepository,
    EntityMergeAdjudicator,
    EntityRepository,
    KnowledgeGraphRepository,
)
from doktok_contracts.schemas import (
    AuditEventType,
    Document,
    EntitySummary,
    EntityType,
    FamilyFocusPerson,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    KgMergeSuggestion,
    KgNeighborhood,
    KgStats,
    KgSurnameGroup,
)
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.knowledge_graph.adjudication import adjudicate_suggestions
from doktok_core.knowledge_graph.entity_resolution import (
    merge_adjudication_pair_key,
    retarget_to_cluster_root,
)
from doktok_core.knowledge_graph.family_focus import apply_focus_filter
from doktok_core.knowledge_graph.predicates import canonical_edge_id, family_pair_key
from doktok_core.knowledge_graph.resolve import canonical_entity_id
from doktok_core.knowledge_graph.resolver import (
    AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE,
    AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE,
    ResolutionCluster,
    run_person_resolution,
    unite_warnings,
)
from doktok_core.security.roles import Role, role_at_least
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from doktok_api.dependencies import (
    Tenant,
    get_audit_repository,
    get_document_repository,
    get_entity_merge_adjudicator,
    get_entity_repository,
    get_knowledge_graph_repository,
    resolve_caller_role,
)
from doktok_api.kg_auto_merge_scheduler import get_or_create_scheduler

router = APIRouter(prefix="/api/v1/entities", tags=["entities"])

Repo = Annotated[EntityRepository, Depends(get_entity_repository)]
KgRepo = Annotated[KnowledgeGraphRepository, Depends(get_knowledge_graph_repository)]
Docs = Annotated[DocumentRepository, Depends(get_document_repository)]
Audit = Annotated[AuditLogRepository, Depends(get_audit_repository)]
OptAdjudicator = Annotated[EntityMergeAdjudicator | None, Depends(get_entity_merge_adjudicator)]


class MergeEntityBody(BaseModel):
    alias_id: Annotated[str, Field(min_length=1)]
    method: str = "manual"
    score: float | None = None


class SplitEntityResponse(BaseModel):
    status: str


@router.get("", response_model=list[EntitySummary])
def list_entities(
    tenant: Tenant,
    repo: Repo,
    entity_type: Annotated[EntityType | None, Query(alias="type")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[EntitySummary]:
    return repo.list_distinct(tenant.tenant_id, entity_type=entity_type, limit=limit, offset=offset)


@router.get("/documents", response_model=list[Document])
def documents_for_entity(
    tenant: Tenant,
    repo: Repo,
    entity_type: Annotated[EntityType, Query(alias="type")],
    value: Annotated[str, Query(min_length=1)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Document]:
    return repo.documents_for_entity(
        tenant.tenant_id, entity_type, value, limit=limit, offset=offset
    )


# Static paths (/nodes, /stats, /merge-suggestions) must be declared before the dynamic
# /{entity_id} routes so that FastAPI routes these paths unambiguously.


@router.get("/merge-suggestions", response_model=list[KgMergeSuggestion])
def list_merge_suggestions(
    request: Request,
    tenant: Tenant,
    kg: KgRepo,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    adjudicate: Annotated[bool, Query()] = False,
) -> list[KgMergeSuggestion]:
    """Return candidate entity merges, optionally enriched by the pipeline LLM adjudicator.

    Deterministic and side-effect-free by default (#1211): LLM adjudication only runs when the
    caller holds at least the ``editor`` role AND explicitly passes ``adjudicate=true``. Viewers
    always receive the deterministic suggestions with zero LLM calls and zero verdict writes.
    Falls back to the deterministic list when the adjudicator is unavailable (egress blocked,
    no settings, model error).
    """
    suggestions = kg.list_merge_suggestions(tenant.tenant_id, limit=limit)
    # Drop pairs the user has already rejected so they are not re-proposed (#530). Keyed on the
    # normalized, order-independent pair key, so a rejection survives a KG rebuild. Done before
    # adjudication so a rejected fuzzy pair does not even hit the LLM.
    rejected = kg.rejected_pair_keys(tenant.tenant_id)
    if rejected:
        suggestions = [
            s
            for s in suggestions
            if merge_adjudication_pair_key(s.canonical_value, s.alias_value) not in rejected
        ]
    if adjudicate and role_at_least(resolve_caller_role(request, tenant), Role.EDITOR):
        adjudicator = get_entity_merge_adjudicator(request)
        if adjudicator is not None:
            suggestions = adjudicate_suggestions(suggestions, kg, adjudicator, limit=limit)
    # Re-point one-hop chains at the terminal canonical AFTER adjudication (so a dropped fuzzy link
    # can't bridge a cluster): "hanja lucian" -> "lucian cosmin hanga", not "-> lucian hanga" (#566
    # follow-up).
    return retarget_to_cluster_root(suggestions)


class RejectMergeBody(BaseModel):
    canonical_value: Annotated[str, Field(min_length=1)]
    alias_value: Annotated[str, Field(min_length=1)]


@router.post("/merge-suggestions/reject", status_code=status.HTTP_204_NO_CONTENT)
def reject_merge_suggestion(
    body: RejectMergeBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> None:
    """Persist a rejected merge suggestion so it is never re-proposed (#530).

    Keyed on the normalized, order-independent pair of the two entity values, so the rejection
    matches the pair regardless of direction and survives a KG rebuild. Idempotent.
    """
    pair_key = merge_adjudication_pair_key(body.canonical_value, body.alias_value)
    kg.reject_merge(tenant.tenant_id, pair_key, actor=actor_identity(tenant))
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.ENTITY_MERGE_REJECTED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        description=f"merge rejected: {body.canonical_value} / {body.alias_value}",
        details={"canonical_value": body.canonical_value, "alias_value": body.alias_value},
    )


@router.get("/nodes", response_model=list[KgEntity])
def list_kg_nodes(
    tenant: Tenant,
    kg: KgRepo,
    entity_type: Annotated[EntityType | None, Query(alias="type")] = None,
    q: Annotated[str | None, Query(max_length=500)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    connected_only: Annotated[bool, Query()] = False,
) -> list[KgEntity]:
    return kg.list_entities_page(
        tenant.tenant_id,
        entity_type=entity_type,
        query=q,
        limit=limit,
        offset=offset,
        connected_only=connected_only,
    )


@router.get("/stats", response_model=KgStats)
def kg_stats(tenant: Tenant, kg: KgRepo) -> KgStats:
    return KgStats(
        entity_count=kg.entity_count(tenant.tenant_id),
        edge_count=kg.edge_count(tenant.tenant_id),
        by_type=kg.entity_type_counts(tenant.tenant_id),
    )


# Human-confirmed family link: a symmetric hint, so we store one edge in a canonical (sorted)
# direction, making a re-confirm in either direction idempotent on the same edge id.
_FAMILY_PREDICATE = "RELATED_TO"
_MANUAL_PROVENANCE_DOC = "manual"


@router.get("/family-suggestions", response_model=list[KgSurnameGroup])
def list_family_suggestions(
    tenant: Tenant,
    kg: KgRepo,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[KgSurnameGroup]:
    """Canonical PERSON nodes that share a parsed surname (#532) - a WEAK "possible family" hint,
    not a fact. The UI must render it as distinct from evidence-backed edges; only an explicit
    confirm asserts a relationship.

    When the user's focus person list (#1148) is non-empty, only hints touching at least one
    focus person (by linked canonical id, spelling variants, or partial name) are returned.
    """
    tid = tenant.tenant_id
    focus = kg.list_family_focus(tid)
    if not focus:
        return kg.list_shared_surname_groups(tid, limit=limit)
    resolved: dict[str, list[str]] = {}
    for entry in focus:
        if entry.entity_id:
            ent = kg.get_entity(tid, entry.entity_id)
            if ent is not None:
                resolved[entry.id] = [ent.id]
    groups = kg.list_shared_surname_groups(tid, limit=500)
    return apply_focus_filter(groups, focus, resolved)[:limit]


class FamilyFocusBody(BaseModel):
    label: Annotated[str, Field(min_length=1, max_length=120)]
    entity_id: str | None = None


@router.get("/family-focus", response_model=list[FamilyFocusPerson])
def list_family_focus_entries(
    tenant: Tenant,
    kg: KgRepo,
) -> list[FamilyFocusPerson]:
    """The tenant's family-hints focus person list (#1148)."""
    return kg.list_family_focus(tenant.tenant_id)


@router.post(
    "/family-focus",
    response_model=FamilyFocusPerson,
    status_code=status.HTTP_201_CREATED,
)
def add_family_focus_entry(
    body: FamilyFocusBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> FamilyFocusPerson:
    """Add a person (linked KG node or free-text name) to the focus list; idempotent by label."""
    tid = tenant.tenant_id
    clean = body.label.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="label must not be blank")
    entity_id = body.entity_id or None
    if entity_id is not None:
        node = kg.get_entity(tid, entity_id)
        if node is None:
            raise HTTPException(status_code=404, detail="entity not found")
        if node.entity_type != EntityType.PERSON:
            raise HTTPException(status_code=400, detail="focus entity must be PERSON")
        entity_id = node.id
    entry = kg.add_family_focus(tid, clean, entity_id=entity_id, actor=actor_identity(tenant))
    record_activity(
        audit,
        tid,
        AuditEventType.ENTITY_FAMILY_FOCUS_ADDED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=entry.id,
        description=f'Added "{entry.label}" to family focus list',
        details={"focus_id": entry.id, "entity_id": entry.entity_id},
    )
    return entry


@router.delete("/family-focus/{focus_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_family_focus_entry(
    focus_id: str,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> None:
    """Remove an entry from the focus list (#1148)."""
    tid = tenant.tenant_id
    removed = kg.remove_family_focus(tid, focus_id)
    if not removed:
        raise HTTPException(status_code=404, detail="focus entry not found")
    record_activity(
        audit,
        tid,
        AuditEventType.ENTITY_FAMILY_FOCUS_REMOVED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=focus_id,
        description="Removed entry from family focus list",
        details={"focus_id": focus_id},
    )


class ConfirmFamilyBody(BaseModel):
    src_id: Annotated[str, Field(min_length=1)]
    dst_id: Annotated[str, Field(min_length=1)]


@router.post(
    "/family-suggestions/confirm",
    response_model=KgEdge,
    status_code=status.HTTP_201_CREATED,
)
def confirm_family(
    body: ConfirmFamilyBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> KgEdge:
    """Confirm a shared-surname pair as family: assert a manual-provenance ``RELATED_TO`` edge
    between the two PERSON nodes (#532). Mirrors the merge-queue philosophy - the weak hint only
    becomes a fact when a human confirms it. Never auto-created; never influences entity MERGE.
    """
    tid = tenant.tenant_id
    if body.src_id == body.dst_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="cannot relate an entity to itself"
        )
    src = kg.get_entity(tid, body.src_id)
    dst = kg.get_entity(tid, body.dst_id)
    if src is None or dst is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="entity not found")
    if src.entity_type != EntityType.PERSON or dst.entity_type != EntityType.PERSON:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="both entities must be PERSON"
        )
    # Canonicalize direction so (A,B) and (B,A) map to one edge (a family link is symmetric).
    a_id, b_id = sorted((src.id, dst.id))
    edge_id = canonical_edge_id(tid, a_id, _FAMILY_PREDICATE, b_id)
    edge = KgEdge(
        id=edge_id,
        tenant_id=tid,
        src_entity_id=a_id,
        predicate=_FAMILY_PREDICATE,
        dst_entity_id=b_id,
        metadata={"source": "manual_family"},
    )
    provenance = [
        KgEdgeProvenance(
            id=uuid4().hex,
            tenant_id=tid,
            edge_id=edge_id,
            document_id=_MANUAL_PROVENANCE_DOC,
            chunk_id=None,
            evidence=f"manual: confirmed possible family (shared surname) - "
            f"{src.normalized_value} / {dst.normalized_value}",
        )
    ]
    kg.add_edges([edge], provenance)
    record_activity(
        audit,
        tid,
        AuditEventType.ENTITY_RELATED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=edge_id,
        description=f'"{src.normalized_value}" related to "{dst.normalized_value}" (family)',
        details={"src_id": a_id, "dst_id": b_id, "predicate": _FAMILY_PREDICATE},
    )
    stored = kg.edges_for_entity(tid, a_id)
    for candidate in stored:
        if candidate.id == edge_id:
            return candidate
    return edge


class DismissFamilyBody(BaseModel):
    src_id: Annotated[str, Field(min_length=1)]
    dst_id: Annotated[str, Field(min_length=1)]


@router.post("/family-suggestions/dismiss", status_code=status.HTTP_204_NO_CONTENT)
def dismiss_family(
    body: DismissFamilyBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> None:
    """Dismiss a shared-surname pair as "not family" so it is never re-offered (#609). Keyed on the
    order-independent id pair, so it matches regardless of direction and survives a KG rebuild.
    Idempotent; asserts nothing in the graph (unlike confirm)."""
    if body.src_id == body.dst_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="cannot dismiss an entity against itself",
        )
    key = family_pair_key(body.src_id, body.dst_id)
    kg.dismiss_family_pair(tenant.tenant_id, key, actor=actor_identity(tenant))
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.ENTITY_FAMILY_DISMISSED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        description="dismissed shared-surname pair (not family)",
        details={"pair_key": key},
    )


class ResolutionPreviewBody(BaseModel):
    use_llm: Annotated[bool, Field(description="Also LLM-adjudicate Tier-B fuzzy candidates")] = (
        False
    )
    max_llm_calls: Annotated[int, Field(ge=1, le=500)] = 200


class ResolutionClusterOut(BaseModel):
    canonical_id: str
    canonical_label: str
    canonical_value: str
    alias_ids: list[str]
    alias_labels: list[str]
    methods: list[str]
    tier: str
    canonical_docs: int = 0
    alias_docs: list[int] = Field(default_factory=list)
    alias_values: list[str] = Field(default_factory=list)


class ResolutionReportOut(BaseModel):
    applied: bool
    person_node_count: int
    merge_count: int
    clusters: list[ResolutionClusterOut]
    review: list[KgMergeSuggestion]
    adjudicated_count: int
    auto_merged_groups: int = 0
    auto_merged_aliases: int = 0


def _cluster_out(cl: ResolutionCluster) -> ResolutionClusterOut:
    return ResolutionClusterOut(
        canonical_id=cl.canonical_id,
        canonical_label=cl.canonical_label,
        canonical_value=cl.canonical_value,
        alias_ids=list(cl.alias_ids),
        alias_labels=list(cl.alias_labels),
        methods=list(cl.methods),
        tier=cl.tier,
        canonical_docs=cl.canonical_docs,
        alias_docs=list(cl.alias_docs),
        alias_values=list(cl.alias_values),
    )


@router.post("/resolution/preview", response_model=ResolutionReportOut)
def preview_person_resolution(
    body: ResolutionPreviewBody,
    tenant: Tenant,
    kg: KgRepo,
    adjudicator: OptAdjudicator,
) -> ResolutionReportOut:
    """Dry-run the tiered PERSON merge planner (no writes; optional Tier-B LLM adjudication)."""
    try:
        res = run_person_resolution(
            kg,
            tenant.tenant_id,
            apply=False,
            adjudicator=adjudicator if body.use_llm else None,
            include_llm=body.use_llm,
            max_llm_calls=body.max_llm_calls,
        )
    except RuntimeError as exc:
        if "kg_resolution_busy" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="an entity resolution run is already in progress",
            ) from exc
        raise
    return ResolutionReportOut(
        applied=False,
        person_node_count=res.person_node_count,
        merge_count=res.merged_count,
        clusters=[_cluster_out(c) for c in res.clusters],
        review=list(res.review),
        adjudicated_count=res.adjudicated_count,
    )


class ResolutionAutoMergeBody(BaseModel):
    min_docs_exclusive: Annotated[int, Field(ge=0, le=1000)] = AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE
    min_survivor_share_exclusive: Annotated[float, Field(gt=0, lt=1)] = (
        AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE
    )
    max_groups_per_run: Annotated[int, Field(ge=1, le=200)] = 100


class ResolutionStatusOut(BaseModel):
    running: bool
    run_phase: str | None
    run_progress: float
    run_started_at: datetime | None
    next_run_at: datetime | None
    server_time: datetime
    interval_seconds: float
    guard_active: bool
    last_duration_ms: int | None
    last_finished_at: datetime | None
    last_scheduled_finished_at: datetime | None
    last_merged_groups: int
    last_merged_aliases: int
    last_trigger: str | None
    last_error: str | None
    enabled: bool


def _iso_from_epoch(ts: float | None) -> datetime | None:
    return datetime.fromtimestamp(ts, UTC) if ts is not None else None


@router.get("/resolution/status", response_model=ResolutionStatusOut)
def get_resolution_status(request: Request, tenant: Tenant) -> ResolutionStatusOut:
    """Live schedule/progress snapshot for the auto-merge hairline indicator (#1064)."""
    snap = get_or_create_scheduler(request.app).snapshot(tenant.tenant_id)
    return ResolutionStatusOut(
        running=bool(snap["running"]),
        run_phase=snap["run_phase"],
        run_progress=float(snap["run_progress"]),
        run_started_at=_iso_from_epoch(snap["run_started_at"]),
        next_run_at=_iso_from_epoch(snap["next_run_at"]),
        server_time=_iso_from_epoch(snap["server_time"]) or datetime.now(UTC),
        interval_seconds=float(snap["interval_seconds"]),
        guard_active=bool(snap["guard_active"]),
        last_duration_ms=snap["last_duration_ms"],
        last_finished_at=_iso_from_epoch(snap["last_finished_at"]),
        last_scheduled_finished_at=_iso_from_epoch(snap["last_scheduled_finished_at"]),
        last_merged_groups=int(snap["last_merged_groups"]),
        last_merged_aliases=int(snap["last_merged_aliases"]),
        last_trigger=snap["last_trigger"],
        last_error=snap["last_error"],
        enabled=bool(snap["enabled"]),
    )


@router.post("/resolution/auto-merge", response_model=ResolutionReportOut)
def auto_merge_duplicate_groups(
    body: ResolutionAutoMergeBody,
    request: Request,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> ResolutionReportOut:
    """Auto-unite high-confidence PERSON duplicate groups without showing them in the inbox.

    Rule (defaults, R2 #1066): group docs >= 4 (> 3) AND survivor share > 70%. Uses the pure Tier-A
    planner for selection and transactional ``unite_entities`` for folding (aliases stay searchable,
    lineage-backed and undoable via split). Each merged group writes one ``entity.auto_merged``
    audit event; response returns the remaining (unmerged) groups.
    """
    tid = tenant.tenant_id
    scheduler = get_or_create_scheduler(request.app)
    try:
        summary = scheduler.run_tracked(
            tid,
            trigger="duplicates_inbox",
            actor=actor_identity(tenant),
            actor_kind="user",
            min_docs_exclusive=body.min_docs_exclusive,
            min_survivor_share_exclusive=body.min_survivor_share_exclusive,
            max_groups_per_run=body.max_groups_per_run,
            kg=kg,
            audit=audit,
        )
    except RuntimeError as exc:
        if "kg_resolution_busy" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="an entity resolution run is already in progress",
            ) from exc
        raise

    try:
        remaining = run_person_resolution(kg, tid, apply=False)
    except RuntimeError as exc:
        if "kg_resolution_busy" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="an entity resolution run is already in progress",
            ) from exc
        raise

    return ResolutionReportOut(
        applied=True,
        person_node_count=remaining.person_node_count,
        merge_count=remaining.merged_count,
        clusters=[_cluster_out(c) for c in remaining.clusters],
        review=list(remaining.review),
        adjudicated_count=remaining.adjudicated_count,
        auto_merged_groups=summary.merged_groups,
        auto_merged_aliases=summary.merged_aliases,
    )


@router.post("/resolution/run", response_model=ResolutionReportOut)
def run_person_resolution_endpoint(
    body: ResolutionPreviewBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
    adjudicator: OptAdjudicator,
) -> ResolutionReportOut:
    """Apply the planned PERSON merges (logged + lineage-backed, undoable via split)."""
    try:
        res = run_person_resolution(
            kg,
            tenant.tenant_id,
            apply=True,
            adjudicator=adjudicator if body.use_llm else None,
            include_llm=body.use_llm,
            max_llm_calls=body.max_llm_calls,
        )
    except RuntimeError as exc:
        if "kg_resolution_busy" in str(exc):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="an entity resolution run is already in progress",
            ) from exc
        raise
    if res.merged_count:
        record_activity(
            audit,
            tenant.tenant_id,
            AuditEventType.ENTITY_MERGED,
            actor=actor_identity(tenant),
            actor_kind="user",
            record_kind="entity",
            description=(
                f"person resolution folded {res.merged_count} node(s) into "
                f"{len(res.clusters)} canonical cluster(s)"
            ),
            details={
                "merge_count": res.merged_count,
                "cluster_count": len(res.clusters),
                "use_llm": body.use_llm,
                "actor_source": "kg-auto-resolver",
            },
        )
    return ResolutionReportOut(
        applied=True,
        person_node_count=res.person_node_count,
        merge_count=res.merged_count,
        clusters=[_cluster_out(c) for c in res.clusters],
        review=list(res.review),
        adjudicated_count=res.adjudicated_count,
    )


class UniteEntitiesBody(BaseModel):
    canonical_id: Annotated[str, Field(min_length=1)]
    alias_ids: Annotated[list[str], Field(min_length=1, max_length=49)]
    display_name: Annotated[str | None, Field(max_length=200)] = None


class UniteEntitiesResponse(BaseModel):
    canonical: KgEntity
    merged_count: int
    skipped: int
    warnings: list[str]


class BulkMergeDecisionItem(BaseModel):
    canonical_id: Annotated[str, Field(min_length=1)]
    alias_id: Annotated[str, Field(min_length=1)]
    action: Literal["approve", "reject"]
    method: str = "manual"
    score: float | None = None
    canonical_value: str | None = None
    alias_value: str | None = None


class BulkMergeDecisionsBody(BaseModel):
    decisions: Annotated[list[BulkMergeDecisionItem], Field(min_length=1, max_length=100)]


class BulkMergeDecisionsResponse(BaseModel):
    approved: int
    rejected: int
    skipped: int


@router.post("/merge-suggestions/bulk", response_model=BulkMergeDecisionsResponse)
def bulk_merge_decisions(
    body: BulkMergeDecisionsBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> BulkMergeDecisionsResponse:
    """Approve or reject up to 100 merge suggestions in one call (#973)."""
    tid = tenant.tenant_id
    actor = actor_identity(tenant)
    approved = rejected = skipped = 0
    for item in body.decisions:
        if item.action == "approve":
            ok = kg.merge_entities(
                tid,
                item.canonical_id,
                item.alias_id,
                method=item.method,
                score=item.score,
                actor=actor,
            )
            if ok:
                approved += 1
            else:
                skipped += 1
        else:
            c_val = item.canonical_value
            a_val = item.alias_value
            if not c_val or not a_val:
                cn = kg.get_entity(tid, item.canonical_id)
                an = kg.get_entity(tid, item.alias_id)
                c_val = c_val or (cn.normalized_value if cn else None)
                a_val = a_val or (an.normalized_value if an else None)
            if not c_val or not a_val:
                skipped += 1
                continue
            pair_key = merge_adjudication_pair_key(c_val, a_val)
            kg.reject_merge(tid, pair_key, actor=actor)
            rejected += 1

    record_activity(
        audit,
        tid,
        AuditEventType.ENTITY_MERGED,
        actor=actor,
        actor_kind="user",
        record_kind="entity",
        description=(
            f"bulk merge review: {approved} approved, {rejected} rejected, {skipped} skipped"
        ),
        details={"approved": approved, "rejected": rejected, "skipped": skipped},
    )
    return BulkMergeDecisionsResponse(approved=approved, rejected=rejected, skipped=skipped)


@router.post("/unite", response_model=UniteEntitiesResponse)
def unite_entities(
    body: UniteEntitiesBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> UniteEntitiesResponse:
    """Manually unite selected nodes into a chosen surviving canonical node (#973).

    Ids are resolved through any prior merge chains to their surviving roots; all must share
    one ``entity_type`` and belong to the caller's tenant. Runs in one transaction on Postgres.
    """
    tid = tenant.tenant_id
    can_root = kg.get_entity(tid, body.canonical_id)
    if can_root is None:
        raise HTTPException(status_code=404, detail="canonical entity not found")

    other_ids: list[str] = []
    seen: set[str] = {can_root.id}
    for aid in body.alias_ids:
        node = kg.get_entity(tid, aid)
        if node is None:
            raise HTTPException(status_code=404, detail=f"entity not found: {aid}")
        if node.id not in seen:
            seen.add(node.id)
            other_ids.append(node.id)

    if not other_ids:
        raise HTTPException(
            status_code=400,
            detail="selection resolves to a single canonical node (nothing to unite)",
        )

    other_nodes = kg.get_entities(tid, other_ids)
    by_id = {n.id: n for n in other_nodes}
    resolved_others: list[KgEntity] = []
    for oid in other_ids:
        n = by_id.get(oid) or kg.get_entity(tid, oid)
        if n is not None:
            resolved_others.append(n)
    for n in resolved_others:
        if n.entity_type != can_root.entity_type:
            raise HTTPException(
                status_code=400,
                detail="all entities in a unite operation must have the same entity_type",
            )
    if len(resolved_others) + 1 > 50:
        raise HTTPException(status_code=400, detail="at most 50 nodes can be united at once")

    all_nodes = [can_root, *resolved_others]
    warnings = unite_warnings(all_nodes)
    actor = actor_identity(tenant)

    from doktok_core.knowledge_graph.person_name import (
        best_person_display_label,
        entity_display_label,
    )

    explicit_name = (body.display_name or "").strip()
    # Custom name respected verbatim; else pick cleanest plain-space label (#1061).
    final_name = (
        explicit_name
        if explicit_name
        else best_person_display_label([entity_display_label(e) for e in all_nodes]) or None
    )

    unite_fn = getattr(kg, "unite_entities", None)
    if callable(unite_fn):
        merged_count = int(
            unite_fn(
                tid,
                can_root.id,
                [n.id for n in resolved_others],
                display_name=final_name,
                actor=actor,
            )
        )
    else:
        merged_count = sum(
            1
            for n in resolved_others
            if kg.merge_entities(tid, can_root.id, n.id, method="manual_unite", actor=actor)
        )
        rename_fn = getattr(kg, "rename_entity", None)
        if final_name and callable(rename_fn):
            rename_fn(tid, can_root.id, final_name)

    result = kg.get_entity(tid, can_root.id) or can_root
    record_activity(
        audit,
        tid,
        AuditEventType.ENTITY_MERGED,
        actor=actor,
        actor_kind="user",
        record_kind="entity",
        record_id=result.id,
        description=f'united {len(resolved_others)} record(s) into "{result.normalized_value}"',
        details={
            "canonical_id": result.id,
            "alias_ids": [n.id for n in resolved_others],
            "method": "manual_unite",
            "display_name": result.display_name,
            "merged_count": merged_count,
        },
    )
    return UniteEntitiesResponse(
        canonical=result,
        merged_count=merged_count,
        skipped=max(0, len(resolved_others) - merged_count),
        warnings=warnings,
    )


class KgPathBetweenResponse(BaseModel):
    found: bool
    src_id: str
    dst_id: str
    max_hops: int
    path_node_ids: list[str]
    edges: list[KgEdge]
    nodes: list[KgEntity]


def _ordered_path_node_ids(src_id: str, dst_id: str, edges: list[KgEdge]) -> list[str]:
    """Order `edges` into an undirected node chain src_id -> ... -> dst_id (BFS shortest chain)."""
    adj: dict[str, list[str]] = {}
    for e in edges:
        adj.setdefault(e.src_entity_id, []).append(e.dst_entity_id)
        adj.setdefault(e.dst_entity_id, []).append(e.src_entity_id)
    if src_id not in adj:
        return []
    prev: dict[str, str | None] = {src_id: None}
    q: deque[str] = deque([src_id])
    while q:
        cur = q.popleft()
        if cur == dst_id:
            chain: list[str] = []
            node: str | None = cur
            while node is not None:
                chain.append(node)
                node = prev[node]
            return list(reversed(chain))
        for nxt in adj.get(cur, []):
            if nxt not in prev:
                prev[nxt] = cur
                q.append(nxt)
    return []


@router.get("/path-between", response_model=KgPathBetweenResponse)
def get_kg_path_between(
    tenant: Tenant,
    kg: KgRepo,
    src_id: Annotated[str, Query(min_length=1)],
    dst_id: Annotated[str, Query(min_length=1)],
    max_hops: Annotated[int, Query(ge=1, le=6)] = 4,
) -> KgPathBetweenResponse:
    """Shortest undirected path between two entities (for Flow-view path tracing, #991)."""
    src = kg.get_entity(tenant.tenant_id, src_id)
    dst = kg.get_entity(tenant.tenant_id, dst_id)
    if src is None or dst is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="entity not found")
    if src.id == dst.id:
        return KgPathBetweenResponse(
            found=True,
            src_id=src.id,
            dst_id=dst.id,
            max_hops=max_hops,
            path_node_ids=[src.id],
            edges=[],
            nodes=[src],
        )
    edges, _ = kg.path_between(
        tenant.tenant_id, src.id, dst.id, max_hops=max_hops, edge_limit=max_hops + 2
    )
    chain = _ordered_path_node_ids(src.id, dst.id, edges)
    if not chain:
        return KgPathBetweenResponse(
            found=False,
            src_id=src.id,
            dst_id=dst.id,
            max_hops=max_hops,
            path_node_ids=[],
            edges=[],
            nodes=[],
        )
    node_ids = set(chain)
    for e in edges:
        node_ids.add(e.src_entity_id)
        node_ids.add(e.dst_entity_id)
    nodes = kg.get_entities(tenant.tenant_id, sorted(node_ids))
    return KgPathBetweenResponse(
        found=True,
        src_id=src.id,
        dst_id=dst.id,
        max_hops=max_hops,
        path_node_ids=chain,
        edges=edges,
        nodes=nodes,
    )


@router.get("/{entity_id}", response_model=KgEntity)
def get_kg_entity(tenant: Tenant, kg: KgRepo, entity_id: str) -> KgEntity:
    node = kg.get_entity(tenant.tenant_id, entity_id)
    if node is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="entity not found")
    return node


@router.get("/{entity_id}/neighborhood", response_model=KgNeighborhood)
def get_kg_neighborhood(
    tenant: Tenant,
    kg: KgRepo,
    entity_id: str,
    hops: Annotated[int, Query(ge=1, le=3)] = 1,
    edge_limit: Annotated[int, Query(ge=1, le=2000)] = 250,
) -> KgNeighborhood:
    focus = kg.get_entity(tenant.tenant_id, entity_id)
    if focus is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="entity not found")
    # Seed traversal with the resolved canonical root id (entity_id may be a merged alias id, #989).
    edges, _ = kg.neighborhood(tenant.tenant_id, [focus.id], hops=hops, edge_limit=edge_limit)
    if not edges:
        return KgNeighborhood(focus=focus, nodes=[focus], edges=[])
    node_ids: set[str] = {focus.id}
    for edge in edges:
        node_ids.add(edge.src_entity_id)
        node_ids.add(edge.dst_entity_id)
    nodes = kg.get_entities(tenant.tenant_id, list(node_ids))
    return KgNeighborhood(focus=focus, nodes=nodes, edges=edges)


@router.get("/{entity_id}/documents", response_model=list[Document])
def documents_for_kg_entity(
    entity_id: str,
    tenant: Tenant,
    kg: KgRepo,
    docs: Docs,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Document]:
    """Documents containing a KG entity, resolved through its mentions (not by value).

    A merged/folded entity's documents mentioned an ALIAS surface form, not the canonical value, so
    a value-based lookup misses them. Going through ``kg_entity_mentions`` (which point at the
    canonical node) returns every document behind the node, aliases included. Paged (#628, F-18):
    mentions are fetched bounded and the documents are batch-loaded in ONE query - no N+1 for hot
    entities with thousands of mentions.
    """
    # Dedup document ids preserving mention order. Mentions may repeat a document, so fetch a bit
    # wider than the page to fill it (bounded either way).
    seen: set[str] = set()
    ordered_ids: list[str] = []
    for mention in kg.mentions_for_entity(
        tenant.tenant_id, entity_id, limit=max(limit * 4, 50), offset=offset
    ):
        if mention.document_id not in seen:
            seen.add(mention.document_id)
            ordered_ids.append(mention.document_id)
        if len(ordered_ids) >= limit:
            break
    by_id = {d.id: d for d in docs.get_many(tenant.tenant_id, ordered_ids)}
    return [by_id[i] for i in ordered_ids if i in by_id]


@router.post("/{canonical_id}/merge", response_model=KgEntity)
def merge_entity(
    canonical_id: str,
    body: MergeEntityBody,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> KgEntity:
    """Fold ``body.alias_id`` into ``canonical_id``.

    Returns 400 when the two ids are identical; 404 when either node is unknown for the tenant;
    409 when the merge is refused (e.g. cross entity_type). Re-merging a pair that already shares
    the same canonical root is a 200 no-op and does NOT write a duplicate ``entity.merged`` audit.
    """
    if canonical_id == body.alias_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="cannot merge an entity into itself",
        )
    canonical = kg.get_entity(tenant.tenant_id, canonical_id)
    if canonical is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="canonical entity not found"
        )
    alias = kg.get_entity(tenant.tenant_id, body.alias_id)
    if alias is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="alias entity not found")
    ok = kg.merge_entities(
        tenant.tenant_id,
        canonical_id,
        body.alias_id,
        method=body.method,
        score=body.score,
        actor=actor_identity(tenant),
    )
    if not ok:
        if alias.id == canonical.id:
            return canonical
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="merge was not applied (incompatible entity types or conflicting merge)",
        )
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.ENTITY_MERGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=canonical_id,
        # Human-readable: entity NAMES in the description; the ids live in details (row detail).
        description=f'"{alias.normalized_value}" merged into "{canonical.normalized_value}"',
        details={"canonical_id": canonical_id, "alias_id": body.alias_id, "method": body.method},
    )
    result = kg.get_entity(tenant.tenant_id, canonical_id)
    if result is None:
        # Canonical existed before merge_entities; this path should not be reachable.
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="unexpected: canonical node missing after merge",
        )
    return result


@router.post("/{alias_id}/split", response_model=SplitEntityResponse)
def split_entity(
    alias_id: str,
    tenant: Tenant,
    kg: KgRepo,
    audit: Audit,
) -> SplitEntityResponse:
    """Undo a merge: promote ``alias_id`` back to its own canonical node.

    Returns 404 when ``alias_id`` is unknown or is not currently a merged alias.
    One ``entity.split`` audit event is written on success.
    """
    node = kg.get_entity(tenant.tenant_id, alias_id)  # capture the name before it changes
    ok = kg.split_entity(tenant.tenant_id, alias_id, actor=actor_identity(tenant))
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="entity is not a merged alias or does not exist",
        )
    name = node.normalized_value if node else alias_id
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.ENTITY_SPLIT,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=alias_id,
        description=f'"{name}" split from its canonical',
        details={"alias_id": alias_id},
    )
    return SplitEntityResponse(status="split")


class DecomposePart(BaseModel):
    value: Annotated[str, Field(min_length=1)]
    entity_type: EntityType


class DecomposeBody(BaseModel):
    part_a: DecomposePart  # keeps the fused node's documents + edges (same type as the source)
    part_b: DecomposePart
    predicate: Annotated[str, Field(min_length=1)] = "RELATED_TO"


@router.post("/{entity_id}/decompose", response_model=KgEntity)
def decompose_entity(
    entity_id: str, body: DecomposeBody, tenant: Tenant, kg: KgRepo, audit: Audit
) -> KgEntity:
    """Split one fused entity into two nodes + an edge (e.g. "Muenchen 222" -> "Muenchen" + "222").

    Option A: part A (same type as the source) absorbs the fused node's document mentions and edges;
    the fused node is folded into part A; part B is created/reused; a directed edge part A ->
    part B is added with the fused mention's documents as provenance. Reuses existing nodes.
    """
    fused = kg.get_entity(tenant.tenant_id, entity_id)
    if fused is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="entity not found")
    if body.part_a.entity_type != fused.entity_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="part A must keep the source entity type (it absorbs the documents/edges)",
        )
    tid = tenant.tenant_id
    a_id = canonical_entity_id(tid, body.part_a.entity_type.value, body.part_a.value)
    b_id = canonical_entity_id(tid, body.part_b.entity_type.value, body.part_b.value)
    if a_id == b_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="the two parts must differ"
        )
    # Create-or-reuse the two parts.
    kg.upsert_entities(
        [
            KgEntity(
                id=a_id,
                tenant_id=tid,
                entity_type=body.part_a.entity_type,
                normalized_value=body.part_a.value,
            ),
            KgEntity(
                id=b_id,
                tenant_id=tid,
                entity_type=body.part_b.entity_type,
                normalized_value=body.part_b.value,
            ),
        ]
    )
    # Fold the fused node into part A (re-points its mentions + edges), unless A IS the fused node.
    document_ids = list({m.document_id for m in kg.mentions_for_entity(tid, entity_id)})
    if a_id != entity_id:
        kg.merge_entities(tid, a_id, entity_id, method="split", actor=actor_identity(tenant))
    # Link the two parts, using the fused mention's documents as edge provenance.
    edge_id = canonical_edge_id(tid, a_id, body.predicate, b_id)
    edge = KgEdge(
        id=edge_id, tenant_id=tid, src_entity_id=a_id, predicate=body.predicate, dst_entity_id=b_id
    )
    provenance = [
        KgEdgeProvenance(
            id=uuid4().hex,
            tenant_id=tid,
            edge_id=edge_id,
            document_id=document_id,
            chunk_id=None,
            evidence=fused.normalized_value[:250],
        )
        for document_id in document_ids
    ]
    kg.add_edges([edge], provenance)
    record_activity(
        audit,
        tid,
        AuditEventType.ENTITY_SPLIT,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=a_id,
        description=(
            f'"{fused.normalized_value}" split into "{body.part_a.value}" + "{body.part_b.value}"'
        ),
        details={
            "source": fused.normalized_value,
            "part_a": body.part_a.value,
            "part_b": body.part_b.value,
            "predicate": body.predicate,
        },
    )
    part_a = kg.get_entity(tid, a_id)
    if part_a is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="part A missing after split"
        )
    return part_a


class RenameEntityBody(BaseModel):
    # Empty/blank clears the override (revert to the normalized value).
    display_name: str = ""


@router.post("/{entity_id}/rename", response_model=KgEntity)
def rename_entity(
    entity_id: str, body: RenameEntityBody, tenant: Tenant, kg: KgRepo, audit: Audit
) -> KgEntity:
    """Set a display-name override on an entity (fix an OCR'd name) - id and edges unchanged.

    Blank ``display_name`` clears the override. 404 when the entity is unknown for the tenant.
    """
    before = kg.get_entity(tenant.tenant_id, entity_id)
    if before is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="entity not found")
    kg.rename_entity(tenant.tenant_id, entity_id, body.display_name)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.ENTITY_RENAMED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=entity_id,
        description=f'"{before.normalized_value}" renamed to "{body.display_name.strip()}"'
        if body.display_name.strip()
        else f'"{before.normalized_value}" rename cleared',
        details={"entity_id": entity_id, "display_name": body.display_name},
    )
    updated = kg.get_entity(tenant.tenant_id, entity_id)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="unexpected: entity missing after rename",
        )
    return updated
