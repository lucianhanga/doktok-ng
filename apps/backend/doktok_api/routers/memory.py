"""Self-scoped long-term memory management endpoints (ADR-0027, #997).

Mounted in ``main.py`` WITHOUT ``editor_writes`` (like per-user preferences): every operation is
restricted by the service to the authenticated caller's own principal ``(tenant_id, user_id)`` —
a ``viewer`` manages only their own memories and can never read or delete another user's memories.
Token-only callers without ``user_id`` share the tenant-token scope (backward compatible with
static bearer-token deployments).
"""

from __future__ import annotations

from typing import Annotated

from doktok_contracts.schemas import AuditEventType, Memory, MemoryRevision
from doktok_core.audit.logger import actor_identity, record_activity
from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from doktok_api.dependencies import (
    Tenant,
    get_audit_repository,
    get_long_term_memory_service,
    get_memory_status_tracker,
)

router = APIRouter(prefix="/api/v1/chat", tags=["memory"])


class MemoryCreateBody(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    category: str = "explicit"


class MemoryUpdateBody(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]


@router.get("/memories/status")
def memory_status(tenant: Tenant, http_request: Request) -> dict[str, object]:
    snap = get_memory_status_tracker(http_request).snapshot()
    return {
        **snap,
        "principal_scope": "user" if tenant.user_id else "tenant_token",
    }


@router.get("/memories", response_model=list[Memory])
def list_memories(
    tenant: Tenant,
    http_request: Request,
    q: Annotated[str | None, Query(max_length=200)] = None,
    category: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[Memory]:
    svc = get_long_term_memory_service(http_request)
    return svc.list_memories(
        tenant.tenant_id,
        tenant.user_id,
        query=q,
        category=category,
        limit=limit,
    )


@router.post("/memories", response_model=Memory, status_code=status.HTTP_201_CREATED)
def create_memory(body: MemoryCreateBody, tenant: Tenant, http_request: Request) -> Memory:
    svc = get_long_term_memory_service(http_request)
    try:
        return svc.add_explicit(
            tenant.tenant_id,
            tenant.user_id,
            body.text,
            category=body.category,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/memories/{memory_id}", response_model=Memory)
def update_memory(
    memory_id: str, body: MemoryUpdateBody, tenant: Tenant, http_request: Request
) -> Memory:
    svc = get_long_term_memory_service(http_request)
    try:
        updated = svc.update_memory(tenant.tenant_id, tenant.user_id, memory_id, body.text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="memory not found")
    return updated


@router.get("/memories/{memory_id}/history", response_model=list[MemoryRevision])
def memory_history(memory_id: str, tenant: Tenant, http_request: Request) -> list[MemoryRevision]:
    svc = get_long_term_memory_service(http_request)
    history = svc.memory_history(tenant.tenant_id, tenant.user_id, memory_id)
    if history is None:
        raise HTTPException(status_code=404, detail="memory not found")
    return history


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: str, tenant: Tenant, http_request: Request) -> None:
    svc = get_long_term_memory_service(http_request)
    deleted = svc.delete_memory(tenant.tenant_id, tenant.user_id, memory_id)
    # Idempotent 204 (matches legacy contract + REST semantics); audit who attempted/performed it.
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"memory_id": memory_id, "deleted": deleted},
    )


@router.delete("/memories", status_code=204)
def forget_all_memories(tenant: Tenant, http_request: Request) -> None:
    svc = get_long_term_memory_service(http_request)
    count = svc.forget_all(tenant.tenant_id, tenant.user_id)
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"all": True, "deleted_count": count},
    )
