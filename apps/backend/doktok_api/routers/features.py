"""Tenant-wide feature ledger (for document-list badges). Tenant-scoped, read-only."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from doktok_contracts.ports import DocumentRepository, FeatureRepository
from doktok_contracts.schemas import Document, DocumentFeature, DocumentStatus, FeatureStatus
from doktok_core.features.catalog import FEATURE_CATALOG, FEATURE_DEPENDENCIES, FEATURE_GROUPS
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from doktok_api.dependencies import Tenant, get_document_repository, get_feature_repository

router = APIRouter(prefix="/api/v1/features", tags=["features"])


_PREREQUISITES: dict[str, list[str]] = {}
for _feature, _prerequisite in FEATURE_DEPENDENCIES:
    _PREREQUISITES.setdefault(_feature, []).append(_prerequisite)


def _has_actionable_features(rows: list[DocumentFeature]) -> bool:
    by_name = {row.feature: row for row in rows}

    def actionable(name: str, seen: frozenset[str]) -> bool:
        row = by_name.get(name)
        if row is None:
            return True  # legacy/partial ledgers have no failure evidence for this prerequisite
        if row.status is FeatureStatus.DONE:
            return True
        if row.status is FeatureStatus.RUNNING:
            return True
        if row.status is FeatureStatus.FAILED:
            return row.attempts < row.max_attempts
        if row.status is not FeatureStatus.PENDING or name in seen:
            return False
        return all(
            actionable(prerequisite, seen | {name}) for prerequisite in _PREREQUISITES.get(name, [])
        )

    return any(
        row.status is not FeatureStatus.DONE and actionable(row.feature, frozenset())
        for row in rows
    )


Repo = Annotated[FeatureRepository, Depends(get_feature_repository)]


class FeatureCatalogEntry(BaseModel):
    """A reprocessable feature, for the UI's reprocess dropdown."""

    name: str
    version: int
    label: str
    description: str


class FeatureGroupEntry(BaseModel):
    """A logical feature group for badge aggregation and group reprocess actions."""

    id: str
    label: str
    badge_members: list[str]
    # The full set reset on a group reprocess - wider than badge_members when re-extraction
    # auto-invalidates downstream features (Entities also rebuilds entity_graph + relations). The UI
    # uses this so a per-document group reprocess chains the same features as the all-docs action.
    reprocess_set: list[str]


@router.get("/groups", response_model=list[FeatureGroupEntry])
def feature_groups(tenant: Tenant) -> list[FeatureGroupEntry]:
    """The KG-related feature groups for badge aggregation and group reprocess actions.

    The frontend derives two things from this response:
    - which feature names to collapse into each group badge
    - which group ids to pass to POST /api/v1/documents/features/group/{group}/reprocess-all
    No hardcoding of group structure in the UI.
    """
    _ = tenant  # auth-gated; the group definitions are the same for every tenant
    return [
        FeatureGroupEntry(
            id=g.id,
            label=g.label,
            badge_members=list(g.badge_members),
            reprocess_set=list(g.reprocess_set),
        )
        for g in FEATURE_GROUPS
    ]


@router.get("/catalog", response_model=list[FeatureCatalogEntry])
def feature_catalog(tenant: Tenant) -> list[FeatureCatalogEntry]:
    """The features that can be reprocessed on demand (have a reconciler processor)."""
    _ = tenant  # auth-gated; the catalog itself is the same for every tenant
    return [
        FeatureCatalogEntry(
            name=spec.name, version=spec.version, label=spec.label, description=spec.description
        )
        for spec in FEATURE_CATALOG
    ]


@router.get("", response_model=list[DocumentFeature])
def list_features(
    tenant: Tenant,
    repo: Repo,
    document_ids: Annotated[str | None, Query()] = None,
) -> list[DocumentFeature]:
    """Feature-ledger rows the UI groups by document for badges.

    Pass ``document_ids`` (comma-separated) to scope the result to the documents currently on screen
    - the badge view must cover exactly those, and an unscoped tenant query is row-capped, which can
    drop the newest documents' badges once a tenant has many documents. Without it, returns the
    (capped) tenant-wide ledger for backward compatibility.
    """
    if document_ids is not None:
        ids = [d for d in (s.strip() for s in document_ids.split(",")) if d]
        return repo.list_for_documents(tenant.tenant_id, ids)
    return repo.list_for_tenant(tenant.tenant_id)


class FeatureStageState(BaseModel):
    """One stage's ledger state within an in-flight document."""

    feature: str
    status: str


class InflightDocument(BaseModel):
    """A document still moving through the stage ledger (status ``processing``), with the
    per-stage states that drive the overview's granular progress bar (#848)."""

    document_id: str
    filename: str
    title: str | None
    created_at: datetime
    processing_started_at: datetime | None = None
    features: list[FeatureStageState]


def _processing_started_at(rows: list[DocumentFeature]) -> datetime | None:
    """Earliest actual claim time inside the current run batch (#920).

    ``run_started_at`` is set at seed/reset time and left untouched by claims, so rows in the latest
    batch (5s window covers one multi-feature reset loop) exclude untouched prior-run DONE rows.
    Within that batch, non-null ``last_attempt_at`` exists only on rows claimed after the reset.
    """
    if not rows:
        return None
    latest_batch = max((r.run_started_at or r.created_at).timestamp() for r in rows)
    candidates = [
        t
        for r in rows
        if (t := r.last_attempt_at) is not None
        and (r.run_started_at or r.created_at).timestamp() >= latest_batch - 5.0
    ]
    return min(candidates, key=lambda d: d.timestamp(), default=None)


DocRepo = Annotated[DocumentRepository, Depends(get_document_repository)]


@router.get("/inflight", response_model=list[InflightDocument])
def inflight_documents(tenant: Tenant, docs: DocRepo, repo: Repo) -> list[InflightDocument]:
    """Documents still being processed, plus each stage's ledger state.

    "Still being processed" = status ``processing`` OR any stage row with actionable work:
    extract activates the document long before enrichment finishes, and the row must stay in the
    overview until the whole ledger is done (#848, user report 2026-10-25). Terminal-only and
    permanently blocked documents surface under Needs attention instead.
    """
    now = datetime.now(UTC)
    by_id: dict[str, InflightDocument] = {}

    def emit(doc: Document, rows: list[DocumentFeature]) -> None:
        by_id[doc.id] = InflightDocument(
            document_id=doc.id,
            filename=doc.original_filename,
            title=doc.title,
            created_at=doc.created_at,
            # Individual processing start (earliest actual feature claim in the current run
            # batch), never queue creation time or a prior run's untouched stages (#920).
            processing_started_at=_processing_started_at(rows),
            features=[
                FeatureStageState(feature=row.feature, status=row.status.value) for row in rows
            ],
        )

    proc_docs = docs.list_processing(tenant.tenant_id, older_than=now)
    open_ids = set(repo.documents_with_open_features(tenant.tenant_id))
    proc_ids = {d.id for d in proc_docs}
    missing_open_ids = [doc_id for doc_id in sorted(open_ids) if doc_id not in proc_ids]
    extra_docs = docs.get_many(tenant.tenant_id, missing_open_ids) if missing_open_ids else []
    extra_by_id = {
        d.id: d
        for d in extra_docs
        if d.status in (DocumentStatus.PROCESSING, DocumentStatus.ACTIVE)
    }

    # Two batched lookups instead of per-document list_for_document / get N+1 round-trips.
    all_doc_ids = [d.id for d in proc_docs] + list(extra_by_id.keys())
    rows_by_doc: dict[str, list[DocumentFeature]] = {}
    for row in repo.list_for_documents(tenant.tenant_id, all_doc_ids):
        rows_by_doc.setdefault(row.document_id, []).append(row)

    for doc in proc_docs:
        rows = rows_by_doc.get(doc.id, [])
        # A processing document with no ledger rows is still in pre-intake work.
        if rows and not _has_actionable_features(rows):
            continue
        emit(doc, rows)
    for doc_id, candidate in extra_by_id.items():
        if doc_id in by_id:
            continue
        rows = rows_by_doc.get(doc_id, [])
        if _has_actionable_features(rows):
            emit(candidate, rows)
    return sorted(by_id.values(), key=lambda d: d.created_at)
