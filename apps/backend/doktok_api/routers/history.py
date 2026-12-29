"""Per-user search & activity history (#1203), plus admin per-user oversight.

Own history (``/api/v1/me/history*``) requires an authenticated named user (``require_user`` -> 403
for non-user tokens) and scopes every query by ``(tenant_id, principal)`` so cross-user access is
impossible by construction. Admin per-user history (``/api/v1/admin/users/{user_id}/history*``) uses
the exact ``require_admin`` guard and tenant scoping of ``routers/admin.py`` and returns only search
history, ``document.viewed`` metadata, and chat thread metadata/counts (never message bodies or
memory text).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any

from doktok_contracts.ports import AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import AuditEventType, TenantContext
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_storage_postgres import PostgresSearchHistoryRepository
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator

from doktok_api.dependencies import (
    AdminUser,
    AuthenticatedUser,
    get_audit_repository,
    get_search_history_repository,
    get_tenant_registry,
)

router = APIRouter(prefix="/api/v1", tags=["history"])

HistoryRepo = Annotated[PostgresSearchHistoryRepository, Depends(get_search_history_repository)]
Registry = Annotated[TenantRegistry, Depends(get_tenant_registry)]
Audit = Annotated[AuditLogRepository, Depends(get_audit_repository)]


class SearchHistoryView(BaseModel):
    id: str
    query: str
    filters: dict[str, Any] = Field(default_factory=dict)
    result_count: int | None = None
    created_at: datetime


class RecentDocumentView(BaseModel):
    id: str
    document_id: str
    title: str
    doc_filename: str | None = None
    occurred_at: datetime


class RecentThreadView(BaseModel):
    id: str
    title: str
    updated_at: datetime
    message_count: int


class HistoryView(BaseModel):
    searches: list[SearchHistoryView]
    recent_documents: list[RecentDocumentView]
    recent_threads: list[RecentThreadView]


class DeletedCountView(BaseModel):
    deleted: int


class RestoreSearchItem(BaseModel):
    query: str
    filters: dict[str, Any] | None = None
    result_count: int | None = Field(default=None, ge=0)
    created_at: datetime | None = None

    @field_validator("query")
    @classmethod
    def _validate_query(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed or len(trimmed) > 300:
            raise ValueError("query must be non-empty and at most 300 characters")
        return trimmed

    @field_validator("filters")
    @classmethod
    def _validate_filters(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if len(encoded) > 4000:
                raise ValueError("filters must serialize to at most 4000 characters")
        return value


class RestoreSearchesBody(BaseModel):
    items: list[RestoreSearchItem] = Field(min_length=1, max_length=250)


class RestoredCountView(BaseModel):
    restored: int


def _build_history(
    repo: PostgresSearchHistoryRepository,
    tenant_id: str,
    principal: str,
    *,
    limit: int,
    offset: int,
    thread_user_id: str | None = None,
) -> HistoryView:
    return HistoryView(
        searches=[
            SearchHistoryView(
                id=r.id,
                query=r.query,
                filters=r.filters,
                result_count=r.result_count,
                created_at=r.created_at,
            )
            for r in repo.list_searches(tenant_id, principal, limit=limit, offset=offset)
        ],
        recent_documents=[
            RecentDocumentView(
                id=r.id,
                document_id=r.document_id,
                title=r.title,
                doc_filename=r.doc_filename,
                occurred_at=r.occurred_at,
            )
            for r in repo.recent_documents(tenant_id, principal, limit=limit, offset=offset)
        ],
        recent_threads=[
            RecentThreadView(
                id=t.id,
                title=t.title,
                updated_at=t.updated_at,
                message_count=t.message_count,
            )
            for t in repo.recent_threads(
                tenant_id, thread_user_id or principal, limit=limit, offset=offset
            )
        ],
    )


@router.get("/me/history", response_model=HistoryView)
def my_history(
    caller: AuthenticatedUser,
    repo: HistoryRepo,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> HistoryView:
    principal = caller.user_id
    assert principal is not None
    return _build_history(repo, caller.tenant_id, principal, limit=limit, offset=offset)


@router.delete("/me/history/searches/{search_id}", response_model=DeletedCountView)
def delete_my_search(
    search_id: str, caller: AuthenticatedUser, repo: HistoryRepo
) -> DeletedCountView:
    assert caller.user_id is not None
    if not repo.delete_search(caller.tenant_id, caller.user_id, search_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="search history entry not found"
        )
    return DeletedCountView(deleted=1)


@router.delete("/me/history/searches", response_model=DeletedCountView)
def clear_my_searches(caller: AuthenticatedUser, repo: HistoryRepo) -> DeletedCountView:
    assert caller.user_id is not None
    deleted = repo.clear_searches(caller.tenant_id, caller.user_id)
    return DeletedCountView(deleted=deleted)


@router.post("/me/history/searches/restore", response_model=RestoredCountView)
def restore_my_searches(
    body: RestoreSearchesBody, caller: AuthenticatedUser, repo: HistoryRepo
) -> RestoredCountView:
    assert caller.user_id is not None
    for item in body.items:
        repo.record_search(
            caller.tenant_id,
            caller.user_id,
            item.query,
            filters=item.filters,
            result_count=item.result_count,
        )
    return RestoredCountView(restored=len(body.items))


def _target_user_id(tenant_id: str, user_id: str, registry: TenantRegistry) -> str:
    user = registry.get_user(tenant_id, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such user")
    return user.id


def _audit_history_purge(
    audit: AuditLogRepository,
    caller: TenantContext,
    target_user_id: str,
    deleted: int,
) -> None:
    record_activity(
        audit,
        caller.tenant_id,
        AuditEventType.USER_HISTORY_CLEARED,
        actor=actor_identity(caller),
        actor_kind="user",
        phase="admin",
        severity="info",
        record_kind="user",
        record_id=target_user_id,
        description=f"Cleared {deleted} search history entries for target user {target_user_id}",
        details={"target_user_id": target_user_id, "deleted_count": deleted},
    )


@router.get("/admin/users/{user_id}/history", response_model=HistoryView)
def admin_user_history(
    user_id: str,
    caller: AdminUser,
    repo: HistoryRepo,
    registry: Registry,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> HistoryView:
    target_id = _target_user_id(caller.tenant_id, user_id, registry)
    return _build_history(
        repo, caller.tenant_id, target_id, limit=limit, offset=offset, thread_user_id=target_id
    )


@router.delete("/admin/users/{user_id}/history/searches", response_model=DeletedCountView)
def admin_clear_user_searches(
    user_id: str,
    caller: AdminUser,
    repo: HistoryRepo,
    registry: Registry,
    audit: Audit,
) -> DeletedCountView:
    target_id = _target_user_id(caller.tenant_id, user_id, registry)
    deleted = repo.clear_searches(caller.tenant_id, target_id)
    _audit_history_purge(audit, caller, target_id, deleted)
    return DeletedCountView(deleted=deleted)


@router.delete(
    "/admin/users/{user_id}/history/searches/{search_id}", response_model=DeletedCountView
)
def admin_delete_user_search(
    user_id: str,
    search_id: str,
    caller: AdminUser,
    repo: HistoryRepo,
    registry: Registry,
    audit: Audit,
) -> DeletedCountView:
    target_id = _target_user_id(caller.tenant_id, user_id, registry)
    if not repo.delete_search(caller.tenant_id, target_id, search_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="search history entry not found"
        )
    _audit_history_purge(audit, caller, target_id, 1)
    return DeletedCountView(deleted=1)
