"""Overview stats endpoint. Tenant-scoped, read-only."""

from __future__ import annotations

from typing import Annotated

from doktok_contracts.ports import StatsRepository
from doktok_contracts.schemas import StatsSummary
from doktok_core.caching import BoundedTtlCache
from doktok_core.features.catalog import FEATURE_DEPENDENCIES
from doktok_core.ingestion.layout import FilesystemLayout
from fastapi import APIRouter, Depends, Request

from doktok_api.dependencies import Tenant, get_stats_repository

router = APIRouter(prefix="/api/v1/stats", tags=["stats"])

Repo = Annotated[StatsRepository, Depends(get_stats_repository)]

# DB summary aggregates (entity distinct counts, stage queues) move slowly and are expensive over
# hundreds of thousands of entity rows; cache per tenant briefly and coalesce concurrent callers so
# 5s polling across browser tabs never piles up overlapping heavy queries. pending_ingest (folder
# scan) stays fresh on every response.
STATS_CACHE_TTL_SECONDS = 10.0


def _cache_for(request: Request) -> BoundedTtlCache[StatsSummary]:
    cache = getattr(request.app.state, "stats_summary_cache", None)
    if cache is None:
        cache = BoundedTtlCache[StatsSummary](STATS_CACHE_TTL_SECONDS, max_entries=64)
        request.app.state.stats_summary_cache = cache
    return cache


@router.get("", response_model=StatsSummary)
def stats(request: Request, tenant: Tenant, repo: Repo) -> StatsSummary:
    cache = _cache_for(request)
    summary = cache.get_or_compute(
        tenant.tenant_id,
        lambda: repo.summary(tenant.tenant_id, dependencies=FEATURE_DEPENDENCIES),
    )
    files_root = request.app.state.settings.files_root
    pending_ingest = FilesystemLayout(files_root, tenant.tenant_id).pending_ingest_count()
    return summary.model_copy(update={"pending_ingest": pending_ingest})
