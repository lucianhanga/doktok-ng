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

from typing import Annotated, Any, Literal

from doktok_contracts.ports import AuditLogRepository, ChatThreadRepository, TenantRegistry
from doktok_contracts.schemas import AuditEventType, Memory, MemoryRevision, MemorySource
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.memory.service import (
    Mem0LongTermMemoryService,
    message_turn_key,
    principal_key,
    turn_key_for,
)
from doktok_core.security.roles import Role, role_at_least
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, model_validator

from doktok_api.dependencies import (
    AdminUser,
    Tenant,
    get_audit_repository,
    get_chat_thread_repository,
    get_long_term_memory_service,
    get_memory_status_tracker,
    get_tenant_registry,
    memory_principal,
    resolve_caller_role,
)

router = APIRouter(prefix="/api/v1/chat", tags=["memory"])
admin_router = APIRouter(prefix="/admin", tags=["memory"])

Registry = Annotated[TenantRegistry, Depends(get_tenant_registry)]
Audit = Annotated[AuditLogRepository, Depends(get_audit_repository)]
Threads = Annotated[ChatThreadRepository, Depends(get_chat_thread_repository)]


class MemoryCreateBody(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    category: str = "explicit"


class MemoryUpdateBody(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]


class TurnMemoryBody(BaseModel):
    question: str = Field(default="", max_length=4000)
    answer: str = Field(default="", max_length=8000)
    message_id: str | None = Field(default=None, max_length=128)
    thread_id: str | None = Field(default=None, max_length=128)
    explicit_memory_ids: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _require_target(self) -> TurnMemoryBody:
        has_msg = bool(self.message_id and self.message_id.strip())
        has_qa = bool(self.question.strip() and self.answer.strip())
        if not (has_msg or has_qa):
            raise ValueError("message_id or non-blank question and answer required")
        return self


class TurnStatusBody(BaseModel):
    message_id: str = Field(min_length=1, max_length=128)


class TurnRatingBody(BaseModel):
    message_id: str = Field(min_length=1, max_length=128)
    thread_id: str | None = Field(default=None, max_length=128)
    rating: Literal["good", "bad"] | None = None


class TurnRestoreBody(BaseModel):
    message_id: str = Field(min_length=1, max_length=128)
    previous_rating: Literal["good"] | None = None


class TurnStatusView(BaseModel):
    message_id: str
    items: list[MemorySource] = Field(default_factory=list)
    rating: str | None = None
    suppressed: bool = False
    learning_status: str | None = None
    answer_origin: str | None = None
    grounded: bool | None = None


def _thread_access_scope(http_request: Request, tenant: Tenant) -> tuple[str | None, bool]:
    """Same thread visibility scope as chat router's _thread_scope (no cross-router import)."""
    user_id = tenant.user_id if tenant.user_id else None
    is_admin = user_id is not None and role_at_least(
        resolve_caller_role(http_request, tenant), Role.ADMIN
    )
    return user_id, is_admin


def _store_scope(tenant: Tenant) -> str:
    return principal_key(tenant.tenant_id, memory_principal(tenant))


def _store_for_request(http_request: Request) -> Any | None:
    svc = get_long_term_memory_service(http_request)
    if isinstance(svc, Mem0LongTermMemoryService):
        return svc.memory_store()
    return None


def _message_item_sources(
    store: Any | None,
    tenant_id: str,
    scope: str,
    message_id: str,
    *,
    legacy_turn_key: str | None = None,
    legacy_thread_id: str | None = None,
) -> list[MemorySource]:
    if store is None:
        return []
    hits = store.turn_items_by_message(
        tenant_id,
        scope,
        message_id,
        legacy_turn_key=legacy_turn_key,
        legacy_thread_id=legacy_thread_id,
        limit=20,
    )
    out: list[MemorySource] = []
    for h in hits:
        text = str(h.payload.get("data") or "").strip()
        if text:
            out.append(MemorySource(id=h.id, text=text, score=h.score))
    return out


def _turn_status_view(
    http_request: Request,
    threads: ChatThreadRepository,
    tenant: Tenant,
    message_id: str,
) -> TurnStatusView:
    user_id, is_admin = _thread_access_scope(http_request, tenant)
    state = threads.get_message_learning_state(
        tenant.tenant_id, message_id, user_id=user_id, is_admin=is_admin
    )
    if state is None:
        raise HTTPException(status_code=404, detail="message not found")
    scope = _store_scope(tenant)
    store = _store_for_request(http_request)
    items = _message_item_sources(store, tenant.tenant_id, scope, message_id)
    feedback = (
        store.get_turn_feedback(tenant.tenant_id, scope, message_id)
        if store is not None
        else {"rating": None, "suppressed": False}
    )
    raw_rating = feedback.get("rating")
    return TurnStatusView(
        message_id=message_id,
        items=items,
        rating=raw_rating if isinstance(raw_rating, str) else None,
        suppressed=bool(feedback.get("suppressed")),
        learning_status=state.learning_status,
        answer_origin=state.answer_origin,
        grounded=state.grounded,
    )


def _forget_for_message(
    http_request: Request,
    tenant: Tenant,
    message_id: str,
    thread_id: str | None,
    explicit_memory_ids: list[str] | None,
) -> list[Memory]:
    svc = get_long_term_memory_service(http_request)
    scope = _store_scope(tenant)
    tk = message_turn_key(scope, message_id)
    deleted: list[Memory] = []
    if isinstance(svc, Mem0LongTermMemoryService):
        deleted = svc.forget_turn_for_message(
            tenant.tenant_id,
            memory_principal(tenant),
            message_id,
            thread_id,
            explicit_memory_ids,
        )
    get_memory_status_tracker(http_request).suppress_turn(tenant.tenant_id, tk)
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={
            "reason": "chat_not_good",
            "turn_key": tk,
            "message_id": message_id,
            "count": len(deleted),
        },
    )
    return deleted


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
def turn_saves(
    body: TurnMemoryBody, tenant: Tenant, http_request: Request, threads: Threads
) -> list[MemorySource]:
    """Saved memory items for this message (or legacy Q&A), scoped to caller principal."""
    if body.message_id:
        user_id, is_admin = _thread_access_scope(http_request, tenant)
        state = threads.get_message_learning_state(
            tenant.tenant_id, body.message_id, user_id=user_id, is_admin=is_admin
        )
        if state is None:
            return []
        scope = _store_scope(tenant)
        legacy_qa = bool(body.question.strip() and body.answer.strip())
        legacy_tk = turn_key_for(body.question, body.answer) if legacy_qa else None
        return _message_item_sources(
            _store_for_request(http_request),
            tenant.tenant_id,
            scope,
            body.message_id,
            legacy_turn_key=legacy_tk,
            legacy_thread_id=(state.thread_id or body.thread_id) if legacy_tk else None,
        )
    _, items = _turn_memories(http_request, tenant, body)
    return [MemorySource(id=m.id, text=m.text, score=m.score) for m in items]


@router.post("/memories/turn-status", response_model=TurnStatusView)
def turn_status(
    body: TurnStatusBody, tenant: Tenant, http_request: Request, threads: Threads
) -> TurnStatusView:
    """Message-bound items, DB rating/suppression and learning/grounding status (404 if hidden)."""
    return _turn_status_view(http_request, threads, tenant, body.message_id)


@router.post("/memories/turn-rating", response_model=TurnStatusView)
def turn_rating(
    body: TurnRatingBody, tenant: Tenant, http_request: Request, threads: Threads
) -> TurnStatusView:
    """Set Good/None without deleting items or lifting suppression; Bad runs forget flow."""
    user_id, is_admin = _thread_access_scope(http_request, tenant)
    state = threads.get_message_learning_state(
        tenant.tenant_id, body.message_id, user_id=user_id, is_admin=is_admin
    )
    if state is None:
        raise HTTPException(status_code=404, detail="message not found")
    thread_id = state.thread_id or body.thread_id
    if body.rating == "bad":
        _forget_for_message(http_request, tenant, body.message_id, thread_id, None)
    else:
        store = _store_for_request(http_request)
        if store is not None:
            store.set_turn_rating(
                tenant.tenant_id,
                _store_scope(tenant),
                body.message_id,
                thread_id,
                body.rating,
            )
    return _turn_status_view(http_request, threads, tenant, body.message_id)


@router.post("/memories/restore-turn", response_model=list[Memory])
def restore_turn(body: TurnRestoreBody, tenant: Tenant, http_request: Request) -> list[Memory]:
    """Restore from caller's server journal only; 200 [] (no changes) when no journal matches."""
    svc = get_long_term_memory_service(http_request)
    restored: list[Memory] = []
    if isinstance(svc, Mem0LongTermMemoryService):
        restored = svc.restore_turn_for_message(
            tenant.tenant_id,
            memory_principal(tenant),
            body.message_id,
            previous_rating=body.previous_rating,
        )
    if restored:
        scope = _store_scope(tenant)
        tk = message_turn_key(scope, body.message_id)
        get_memory_status_tracker(http_request).unsuppress_turn(tenant.tenant_id, tk)
        record_activity(
            get_audit_repository(http_request),
            tenant.tenant_id,
            AuditEventType.CHAT_MEMORY_DELETED,
            actor=actor_identity(tenant),
            actor_kind="user",
            details={
                "reason": "chat_not_good_undo",
                "count": len(restored),
                "message_id": body.message_id,
            },
        )
    return restored


@router.post("/memories/forget-turn", response_model=list[Memory])
def forget_turn(
    body: TurnMemoryBody, tenant: Tenant, http_request: Request, threads: Threads
) -> list[Memory]:
    """Message-bound durable Not good (atomic) or legacy Q&A suppression/delete."""
    if body.message_id:
        user_id, is_admin = _thread_access_scope(http_request, tenant)
        state = threads.get_message_learning_state(
            tenant.tenant_id, body.message_id, user_id=user_id, is_admin=is_admin
        )
        if state is None:
            raise HTTPException(status_code=404, detail="message not found")
        return _forget_for_message(
            http_request,
            tenant,
            body.message_id,
            state.thread_id or body.thread_id,
            body.explicit_memory_ids,
        )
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
def unsuppress_turn(
    body: TurnMemoryBody, tenant: Tenant, http_request: Request, threads: Threads
) -> dict[str, bool]:
    """Clear DB suppression for message_id (and RAM mirror), or legacy RAM turn_key; no deletes."""
    tracker = get_memory_status_tracker(http_request)
    svc = get_long_term_memory_service(http_request)
    scope = _store_scope(tenant)
    if body.message_id:
        tk = message_turn_key(scope, body.message_id)
        user_id, is_admin = _thread_access_scope(http_request, tenant)
        state = threads.get_message_learning_state(
            tenant.tenant_id, body.message_id, user_id=user_id, is_admin=is_admin
        )
        tracker.unsuppress_turn(tenant.tenant_id, tk)
        if isinstance(svc, Mem0LongTermMemoryService):
            svc.tracker.unsuppress_turn(tenant.tenant_id, tk)
        if body.question.strip() and body.answer.strip():
            legacy_tk = turn_key_for(body.question, body.answer)
            tracker.unsuppress_turn(tenant.tenant_id, legacy_tk)
            if isinstance(svc, Mem0LongTermMemoryService):
                svc.tracker.unsuppress_turn(tenant.tenant_id, legacy_tk)
        if state is not None:
            store = _store_for_request(http_request)
            if store is not None:
                store.set_turn_suppression(
                    tenant.tenant_id,
                    scope,
                    body.message_id,
                    False,
                    thread_id=state.thread_id or body.thread_id,
                )
        return {"ok": True}

    tk = turn_key_for(body.question, body.answer)
    tracker.unsuppress_turn(tenant.tenant_id, tk)
    if isinstance(svc, Mem0LongTermMemoryService):
        svc.tracker.unsuppress_turn(tenant.tenant_id, tk)
    return {"ok": True}
