"""Self-scoped long-term memory management endpoints (ADR-0027, #997, #1255).

Mounted in ``main.py`` WITHOUT ``editor_writes`` (like per-user preferences): every operation is
restricted by the service to the authenticated caller's own principal ``(tenant_id, principal)``
via :func:`memory_principal` — ``user_id`` for named users (and user-bound tokens),
``token:<token_id>`` for user-less DB tokens so two machine tokens never share a pool, and
``tenant_id`` only for static/operator callers. Cross-user read/update/delete by memory id returns
404 (never 403, which would leak existence). Admins have NO endpoint that reads another user's
memory text: ``admin_router`` exposes only a count-only purge of a target user's pool.

``admin_router`` is mounted in ``main.py`` with ``prefix="/api/v1"`` and ``require_admin``.
"""

from __future__ import annotations

from typing import Annotated

from doktok_contracts.ports import AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import AuditEventType, Memory, MemoryRevision, MemorySource
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.memory.service import Mem0LongTermMemoryService, turn_key_for
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from doktok_api.dependencies import (
    AdminUser,
    Tenant,
    get_audit_repository,
    get_long_term_memory_service,
    get_memory_status_tracker,
    get_tenant_registry,
    memory_principal,
)

router = APIRouter(prefix="/api/v1/chat", tags=["memory"])
admin_router = APIRouter(prefix="/admin", tags=["memory"])

Registry = Annotated[TenantRegistry, Depends(get_tenant_registry)]
Audit = Annotated[AuditLogRepository, Depends(get_audit_repository)]


class MemoryCreateBody(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    category: str = "explicit"


class MemoryUpdateBody(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]


class TurnMemoryBody(BaseModel):
    question: Annotated[str, Field(min_length=1, max_length=4000)]
    answer: Annotated[str, Field(min_length=1, max_length=8000)]


def _turn_memories(
    http_request: Request, tenant: Tenant, body: TurnMemoryBody
) -> tuple[str, list[Memory]]:
    svc = get_long_term_memory_service(http_request)
    tk = turn_key_for(body.question, body.answer)
    if isinstance(svc, Mem0LongTermMemoryService):
        return tk, svc.turn_memories(tenant.tenant_id, memory_principal(tenant), tk)
    return tk, []


@router.get("/memories/status")
def memory_status(tenant: Tenant, http_request: Request) -> dict[str, object]:
    snap = get_memory_status_tracker(http_request).snapshot()
    return {
        **snap,
        "principal_scope": "user" if tenant.user_id else "tenant_token",
    }


class MemoryListPage(BaseModel):
    items: list[Memory]
    total: int
    limit: int
    offset: int


class MemoryDeletedCountView(BaseModel):
    deleted: int


@router.get("/memories", response_model=MemoryListPage)
def list_memories(
    tenant: Tenant,
    http_request: Request,
    q: Annotated[str | None, Query(max_length=200)] = None,
    category: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MemoryListPage:
    svc = get_long_term_memory_service(http_request)
    principal = memory_principal(tenant)
    if isinstance(svc, Mem0LongTermMemoryService):
        items, total = svc.list_memories_page(
            tenant.tenant_id,
            principal,
            query=q,
            category=category,
            limit=limit,
            offset=offset,
        )
    else:
        all_items = svc.list_memories(
            tenant.tenant_id,
            principal,
            query=q,
            category=category,
            limit=500,
        )
        total = len(all_items)
        items = all_items[offset : offset + limit]
    return MemoryListPage(items=items, total=total, limit=limit, offset=offset)


@router.get("/memories/{memory_id}", response_model=Memory)
def get_memory(memory_id: str, tenant: Tenant, http_request: Request) -> Memory:
    svc = get_long_term_memory_service(http_request)
    principal = memory_principal(tenant)
    if isinstance(svc, Mem0LongTermMemoryService):
        item = svc.get_memory(tenant.tenant_id, principal, memory_id)
    else:
        item = next(
            (
                m
                for m in svc.list_memories(tenant.tenant_id, principal, limit=500)
                if m.id == memory_id
            ),
            None,
        )
    if item is None:
        raise HTTPException(status_code=404, detail="memory not found")
    return item


@router.post("/memories", response_model=Memory, status_code=status.HTTP_201_CREATED)
def create_memory(body: MemoryCreateBody, tenant: Tenant, http_request: Request) -> Memory:
    svc = get_long_term_memory_service(http_request)
    try:
        return svc.add_explicit(
            tenant.tenant_id,
            memory_principal(tenant),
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
        updated = svc.update_memory(
            tenant.tenant_id, memory_principal(tenant), memory_id, body.text
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="memory not found")
    return updated


@router.get("/memories/{memory_id}/history", response_model=list[MemoryRevision])
def memory_history(memory_id: str, tenant: Tenant, http_request: Request) -> list[MemoryRevision]:
    svc = get_long_term_memory_service(http_request)
    history = svc.memory_history(tenant.tenant_id, memory_principal(tenant), memory_id)
    if history is None:
        raise HTTPException(status_code=404, detail="memory not found")
    return history


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: str, tenant: Tenant, http_request: Request) -> None:
    svc = get_long_term_memory_service(http_request)
    deleted = svc.delete_memory(tenant.tenant_id, memory_principal(tenant), memory_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="memory not found")
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"memory_id": memory_id, "deleted": True},
    )


@router.delete("/memories", status_code=204)
def forget_all_memories(tenant: Tenant, http_request: Request) -> None:
    svc = get_long_term_memory_service(http_request)
    count = svc.forget_all(tenant.tenant_id, memory_principal(tenant))
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"all": True, "deleted_count": count, "scope": "self_clear"},
    )


@admin_router.delete("/users/{user_id}/memories", response_model=MemoryDeletedCountView)
def admin_purge_user_memories(
    user_id: str,
    caller: AdminUser,
    http_request: Request,
    registry: Registry,
    audit: Audit,
) -> MemoryDeletedCountView:
    """Purge a target user's personal memory pool (scope_user_id for their ``user_id`` principal)
    without ever reading or returning memory text. Audit carries ids and count only (#1255)."""
    user = registry.get_user(caller.tenant_id, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such user")
    svc = get_long_term_memory_service(http_request)
    deleted = svc.forget_all(caller.tenant_id, user.id)
    record_activity(
        audit,
        caller.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(caller),
        actor_kind="user",
        phase="admin",
        record_kind="user",
        record_id=user.id,
        description=f"Purged {deleted} memories for target user {user.id}",
        details={
            "target_user_id": user.id,
            "deleted_count": deleted,
            "scope": "memory_purge",
        },
    )
    return MemoryDeletedCountView(deleted=deleted)


@router.post("/memories/turn-saves", response_model=list[MemorySource])
def turn_saves(body: TurnMemoryBody, tenant: Tenant, http_request: Request) -> list[MemorySource]:
    """Memory items learned from this specific Q&A turn (explicit + background auto-learn)."""
    _, items = _turn_memories(http_request, tenant, body)
    return [MemorySource(id=m.id, text=m.text, score=m.score) for m in items]


@router.post("/memories/forget-turn", response_model=list[Memory])
def forget_turn(body: TurnMemoryBody, tenant: Tenant, http_request: Request) -> list[Memory]:
    """Suppress this turn's pending background learning and delete its saved auto memories."""
    tk, items = _turn_memories(http_request, tenant, body)
    get_memory_status_tracker(http_request).suppress_turn(tenant.tenant_id, tk)
    svc = get_long_term_memory_service(http_request)
    if isinstance(svc, Mem0LongTermMemoryService):
        svc.tracker.suppress_turn(tenant.tenant_id, tk)
    deleted: list[Memory] = []
    for m in items:
        if svc.delete_memory(tenant.tenant_id, memory_principal(tenant), m.id):
            deleted.append(m)
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"reason": "chat_not_good", "turn_key": tk, "count": len(deleted)},
    )
    return deleted


@router.post("/memories/unsuppress-turn")
def unsuppress_turn(body: TurnMemoryBody, tenant: Tenant, http_request: Request) -> dict[str, bool]:
    tk = turn_key_for(body.question, body.answer)
    get_memory_status_tracker(http_request).unsuppress_turn(tenant.tenant_id, tk)
    svc = get_long_term_memory_service(http_request)
    if isinstance(svc, Mem0LongTermMemoryService):
        svc.tracker.unsuppress_turn(tenant.tenant_id, tk)
    return {"ok": True}
