"""Hybrid search endpoint (brief section 17). Tenant-scoped, token-protected."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import date
from typing import Annotated, Any

from doktok_contracts.ports import Retriever
from doktok_contracts.schemas import QueryFilters, SearchHit, TenantContext
from doktok_storage_postgres import PostgresSearchHistoryRepository
from fastapi import APIRouter, Depends, Query

from doktok_api.dependencies import (
    Tenant,
    get_retriever,
    get_search_history_provider,
    history_principal,
)

logger = logging.getLogger("doktok.api.search")

router = APIRouter(prefix="/api/v1/search", tags=["search"])

Ret = Annotated[Retriever, Depends(get_retriever)]
HistoryProvider = Annotated[
    Callable[[], PostgresSearchHistoryRepository], Depends(get_search_history_provider)
]

# Keep aligned with the search history retention policy (#1203): only deliberate queries of at
# most 300 chars and known retrieval filter keys are persisted.
MAX_HISTORY_QUERY_CHARS = 300
KNOWN_SEARCH_FILTER_KEYS = frozenset({"category", "date_from", "date_to"})


def sanitize_search_filters(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only known search filter keys and bounded scalar values (no arbitrary JSON blobs)."""
    clean: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in KNOWN_SEARCH_FILTER_KEYS or value is None:
            continue
        if isinstance(value, date):
            clean[key] = value.isoformat()
        elif isinstance(value, str) and len(value) <= 200:
            clean[key] = value
    return clean


def _should_record(tenant: TenantContext, query: str, record: bool, incognito: bool) -> str | None:
    if not record or incognito or not query.strip() or len(query) > MAX_HISTORY_QUERY_CHARS:
        return None
    return history_principal(tenant)


@router.get("", response_model=list[SearchHit])
def search(
    tenant: Tenant,
    retriever: Ret,
    history_provider: HistoryProvider,
    q: Annotated[str, Query(min_length=1, max_length=500, description="search query")],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    record: Annotated[bool, Query(description="record executed search in user history")] = True,
    incognito: Annotated[bool, Query(description="never record this search in history")] = False,
    category: Annotated[str | None, Query(max_length=200)] = None,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
) -> list[SearchHit]:
    qf = QueryFilters(category=category, date_from=date_from, date_to=date_to)
    if qf.is_empty():
        hits = retriever.search(tenant.tenant_id, q, limit)
    else:
        hits = retriever.search(tenant.tenant_id, q, limit, filters=qf)

    principal = _should_record(tenant, q, record, incognito)
    if principal is not None:
        try:
            repo = history_provider()
            repo.record_search(
                tenant.tenant_id,
                principal,
                q,
                filters=sanitize_search_filters(qf.model_dump()),
                result_count=len(hits),
            )
        except Exception:  # noqa: BLE001 - history failure must never fail a search
            logger.warning(
                "search history recording failed; returning search results", exc_info=True
            )
    return hits
