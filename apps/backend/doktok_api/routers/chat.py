"""Chat endpoint (brief section 18). Semantic RAG by default, with a deterministic shortcut for
aggregation questions ("how much did I spend at X") answered from structured records (M6.3 #158).

Conversations can be persisted server-side (M6.4 #248): pass a ``thread_id`` and the history is
loaded from the DB and the turn is saved; without one, chat stays stateless (client-held history).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Generator
from contextlib import suppress
from typing import Annotated

from doktok_contracts.ports import ChatThreadRepository, RagAnswerer, ToolCallingChatModel
from doktok_contracts.schemas import (
    AuditEventType,
    ChatEvent,
    ChatMessage,
    ChatRequest,
    ChatThread,
    ChatThreadUpdate,
    ChatTurn,
    Citation,
    Memory,
    RagAnswer,
    RankedChunk,
    RetrieveResponse,
    TraceStep,
    TurnMetrics,
)
from doktok_core.agent import run_agent, run_agent_stream
from doktok_core.agent.trace import step, step_event
from doktok_core.aggregation import (
    aggregation_answer,
    count_answer,
    count_documents,
    looks_like_aggregation,
    parse_count_intent,
    route_to_intent,
)
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.chat.memory import recall_context, remember_turn
from doktok_core.chat.summary import prepare_context
from doktok_core.chat.title import generate_thread_title
from doktok_core.tools import ToolGateway
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool

from doktok_api.dependencies import (
    Tenant,
    get_audit_repository,
    get_chat_model,
    get_chat_thread_repository,
    get_document_repository,
    get_embedding_provider,
    get_entity_repository,
    get_memory_repository,
    get_rag_answerer,
    get_record_repository,
    get_tool_registry,
)
from doktok_api.orchestration import gather_evidence, run_graph, run_graph_stream

logger = logging.getLogger("doktok.api.chat")

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])

Answerer = Annotated[RagAnswerer, Depends(get_rag_answerer)]
Threads = Annotated[ChatThreadRepository, Depends(get_chat_thread_repository)]


def _try_count(question: str, http_request: Request, tenant_id: str) -> RagAnswer | None:
    """Deterministic document-count answer ("how many m-net invoices") via exact SQL COUNT, or None
    to fall back. Tried before aggregation so a document count is never miscounted as transactions
    (ADR-0022). Best-effort: any failure returns None so chat always degrades to RAG."""
    intent = parse_count_intent(question)
    if intent is None:
        return None
    try:
        documents = get_document_repository(http_request)
        report = count_documents(
            tenant_id, intent, documents=documents, entities=get_entity_repository(http_request)
        )
        return count_answer(report, documents, tenant_id)  # None when nothing matched -> RAG
    except Exception:  # noqa: BLE001 - routing is additive; never break chat
        logger.debug("count routing failed; falling back to RAG", exc_info=True)
        return None


def _try_aggregation(question: str, http_request: Request, tenant_id: str) -> RagAnswer | None:
    """Deterministic beyond-RAG answer for a total/count question, or None to fall back to RAG.

    Best-effort: any failure (model, records, or even dependency resolution) returns None so the
    chat endpoint always degrades to semantic RAG rather than erroring.
    """
    if not looks_like_aggregation(question):
        return None
    try:
        intent = route_to_intent(question, get_chat_model(http_request))
        if intent is None:
            return None
        result = get_record_repository(http_request).aggregate(tenant_id, intent)
        if result.count == 0:  # not actually an aggregation hit; let RAG try
            return None
        return aggregation_answer(intent, result, get_document_repository(http_request), tenant_id)
    except Exception:  # noqa: BLE001 - routing is additive; never break chat
        logger.debug("aggregation routing failed; falling back to RAG", exc_info=True)
        return None


def _try_structured(question: str, http_request: Request, tenant_id: str) -> RagAnswer | None:
    """The deterministic shortcuts, in precedence order: a document count first (most specific),
    then record aggregation. None means neither matched - the caller falls back to semantic RAG."""
    return _try_count(question, http_request, tenant_id) or _try_aggregation(
        question, http_request, tenant_id
    )


def _agent_model(http_request: Request) -> ToolCallingChatModel | None:
    """The configured chat model if it supports tool-calling, else None (-> classic fallback)."""
    model = get_chat_model(http_request)
    return model if isinstance(model, ToolCallingChatModel) else None


def _recall_memories(
    http_request: Request, tenant_id: str, question: str, history: list[ChatTurn]
) -> list[ChatTurn]:
    """Prepend relevant long-term memories to the turn's history (ADR-0022). No-op when nothing is
    recalled; never raises (memory is best-effort)."""
    memories = recall_context(
        get_memory_repository(http_request),
        get_embedding_provider(http_request),
        tenant_id,
        question,
    )
    return [*memories, *history]


def _remember_turn(
    http_request: Request, tenant_id: str, question: str, answer: str, thread_id: str | None
) -> None:
    """Store a memory for a completed turn (ADR-0022). Best-effort."""
    remember_turn(
        get_memory_repository(http_request),
        get_embedding_provider(http_request),
        tenant_id,
        question,
        answer,
        thread_id=thread_id,
    )


def _load_thread(threads: Threads, tenant_id: str, thread_id: str, question: str) -> list[ChatTurn]:
    """Validate the thread, load its history as turns, and persist the new user message.

    Raises 404 if the thread does not belong to the tenant. The returned history is the prior turns
    (the just-appended user message is not included - that is this turn's ``question``).
    """
    if not threads.thread_exists(tenant_id, thread_id):
        raise HTTPException(status_code=404, detail="thread not found")
    history = [
        ChatTurn(role=m.role, content=m.content) for m in threads.get_messages(tenant_id, thread_id)
    ]
    threads.append_message(tenant_id, thread_id, "user", question)
    return history


def _maybe_title_thread(
    http_request: Request, threads: Threads, tenant_id: str, thread_id: str, question: str
) -> None:
    """On the first turn, summarize the question into a short auto title (ADR-0022). Best-effort:
    on empty/failed generation the truncated-question seed stays. Never raises."""
    title = generate_thread_title(get_chat_model(http_request), question)
    if title:
        threads.set_auto_title(tenant_id, thread_id, title)


# ---- Thread management (M6.4 #248) ----


@router.post("/threads", response_model=ChatThread)
def create_thread(tenant: Tenant, threads: Threads) -> ChatThread:
    return threads.create_thread(tenant.tenant_id)


@router.get("/threads", response_model=list[ChatThread])
def list_threads(tenant: Tenant, threads: Threads) -> list[ChatThread]:
    return threads.list_threads(tenant.tenant_id)


@router.get("/threads/{thread_id}/messages", response_model=list[ChatMessage])
def thread_messages(thread_id: str, tenant: Tenant, threads: Threads) -> list[ChatMessage]:
    if not threads.thread_exists(tenant.tenant_id, thread_id):
        raise HTTPException(status_code=404, detail="thread not found")
    return threads.get_messages(tenant.tenant_id, thread_id)


@router.patch("/threads/{thread_id}", response_model=ChatThread)
def rename_thread(
    thread_id: str, body: ChatThreadUpdate, tenant: Tenant, threads: Threads
) -> ChatThread:
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="title must not be blank")
    updated = threads.update_title(tenant.tenant_id, thread_id, title)
    if updated is None:
        raise HTTPException(status_code=404, detail="thread not found")
    return updated


@router.delete("/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: str, tenant: Tenant, threads: Threads, http_request: Request) -> None:
    threads.delete_thread(tenant.tenant_id, thread_id)
    # F-21 (#635): deleting a conversation erases user data - record who did it.
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_THREAD_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"thread_id": thread_id},
    )


@router.delete("/threads/{thread_id}/messages/{message_id}/after", status_code=204)
def truncate_thread(
    thread_id: str, message_id: str, tenant: Tenant, threads: Threads, http_request: Request
) -> None:
    """Delete a message and everything after it (truncate the conversation) - used when a question
    is deleted or edited. Idempotent: a missing message simply removes nothing."""
    threads.delete_messages_from(tenant.tenant_id, thread_id, message_id)
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_THREAD_TRUNCATED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"thread_id": thread_id, "message_id": message_id},
    )


# ---- Chat ----


@router.post("", response_model=RagAnswer)
def chat(
    request: ChatRequest,
    http_request: Request,
    tenant: Tenant,
    answerer: Answerer,
    threads: Threads,
) -> RagAnswer:
    _acquire_chat_slot(http_request)  # F-14: 429 instead of queueing behind zombie generations
    try:
        question = request.question
        limit = max(1, min(request.limit, 20))
        tenant_id = tenant.tenant_id
        history = request.history
        if request.thread_id:
            history = _load_thread(threads, tenant_id, request.thread_id, question)
            if not history:  # first turn: give the thread a short LLM title
                _maybe_title_thread(http_request, threads, tenant_id, request.thread_id, question)
            # Rolling-summary STM (ADR-0022 Phase 3): fold older turns into a persisted
            # summary so long threads stay within the context window. No-op for short threads.
            history = prepare_context(
                threads, get_chat_model(http_request), tenant_id, request.thread_id, history
            )
        if request.remember:
            history = _recall_memories(http_request, tenant_id, question, history)

        agent = _agent_model(http_request) if request.agent_mode in ("agent", "multi") else None
        if agent is not None:
            registry = get_tool_registry(http_request)
            gateway, specs = ToolGateway(registry), registry.specs()
            if request.agent_mode == "multi":
                answer = run_graph(
                    tenant_id,
                    question,
                    model=agent,
                    gateway=gateway,
                    tool_specs=specs,
                    history=history,
                )
            else:
                answer = run_agent(
                    tenant_id,
                    question,
                    model=agent,
                    gateway=gateway,
                    tool_specs=specs,
                    history=history,
                    context_limit=http_request.app.state.settings.chat_num_ctx,
                )
        else:
            structured = _try_structured(question, http_request, tenant_id)
            answer = (
                structured
                if structured is not None
                else answerer.answer_thread(tenant_id, history, question, limit)
            )
        if request.remember and answer.answer:
            _remember_turn(http_request, tenant_id, question, answer.answer, request.thread_id)
        if request.thread_id:
            threads.append_message(
                tenant_id,
                request.thread_id,
                "assistant",
                answer.answer,
                citations=answer.citations,
                ranking=answer.ranking,
                metrics=answer.metrics,
            )
        return answer
    finally:
        http_request.app.state.chat_semaphore.release()


def _sse(event: ChatEvent) -> str:
    return f"event: {event.type}\ndata: {json.dumps(event.model_dump())}\n\n"


def _acquire_chat_slot(http_request: Request) -> None:
    """Take a generation slot, or 429 (#626, F-14). The model fleet is small, so a burst of
    chat/stream requests must fail fast (Retry-After) instead of queueing behind each other -
    and an abandoned stream must not hold its slot (released when the stream ends/aborts)."""
    if not http_request.app.state.chat_semaphore.acquire(blocking=False):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="the model is busy - too many concurrent generations; retry shortly",
            headers={"Retry-After": "5"},
        )


async def stream_with_disconnect_guard(
    events: Generator[str, None, None], http_request: Request
) -> AsyncIterator[str]:
    """Yield an SSE sync-generator's events, stopping when the client disconnects (#626, F-14).

    Abandoned streams used to keep generating server-side (zombie generations). Breaking here
    drops our references to the generator; the explicit ``close()`` then runs its finally blocks,
    which exits the provider's ``httpx.stream`` context and aborts the model generation. A
    generator blocked mid-read cannot be closed (ValueError) - that residual zombie window stays
    bounded by the provider's read timeout.
    """
    try:
        async for chunk in iterate_in_threadpool(events):
            if await http_request.is_disconnected():
                break
            yield chunk
    finally:
        with suppress(ValueError):
            events.close()


@router.post("/stream")
def chat_stream(
    request: ChatRequest,
    http_request: Request,
    tenant: Tenant,
    answerer: Answerer,
    threads: Threads,
) -> StreamingResponse:
    """Streaming chat (M6.4, ADR-0018 Phase 3): SSE of meta/reasoning/token/sources/done. Mirrors
    the JSON endpoint, including the aggregation shortcut and optional thread persistence. The
    generation slot is held for the whole stream and released in the generator's finally (#626,
    F-14); the disconnect guard aborts abandoned generations."""
    _acquire_chat_slot(http_request)
    try:
        question = request.question
        limit = max(1, min(request.limit, 20))
        tenant_id = tenant.tenant_id
        # Validate + persist the user turn synchronously so a bad thread_id 404s before streaming.
        history = request.history
        if request.thread_id:
            history = _load_thread(threads, tenant_id, request.thread_id, question)
            if not history:  # first turn: give the thread a short LLM title
                _maybe_title_thread(http_request, threads, tenant_id, request.thread_id, question)
            # Rolling-summary STM (ADR-0022 Phase 3): fold older turns into a persisted
            # summary so long threads stay within the context window. No-op for short threads.
            history = prepare_context(
                threads, get_chat_model(http_request), tenant_id, request.thread_id, history
            )
        if request.remember:
            history = _recall_memories(http_request, tenant_id, question, history)

        def events() -> Generator[str, None, None]:
            try:
                parts: list[str] = []
                reason_parts: list[str] = []
                citations: list[Citation] = []
                ranking: list[RankedChunk] = []
                steps: list[TraceStep] = []
                metrics: TurnMetrics | None = None
                agent = (
                    _agent_model(http_request) if request.agent_mode in ("agent", "multi") else None
                )
                structured = (
                    None
                    if agent is not None
                    else _try_structured(question, http_request, tenant_id)
                )
                if agent is not None:
                    registry = get_tool_registry(http_request)
                    gateway, specs = ToolGateway(registry), registry.specs()
                    yield _sse(ChatEvent(type="meta"))
                    if request.remember:
                        recall = step("recall", "Recalling memories from past chats")
                        steps.append(recall)
                        yield _sse(step_event(recall))
                    if request.agent_mode == "multi":
                        agent_events = run_graph_stream(
                            tenant_id,
                            question,
                            model=agent,
                            gateway=gateway,
                            tool_specs=specs,
                            history=history,
                        )
                    else:
                        agent_events = run_agent_stream(
                            tenant_id,
                            question,
                            model=agent,
                            gateway=gateway,
                            tool_specs=specs,
                            history=history,
                            context_limit=http_request.app.state.settings.chat_num_ctx,
                        )
                    for event in agent_events:
                        if event.type == "token":
                            parts.append(event.delta)
                        elif event.type == "reasoning":
                            reason_parts.append(event.delta)
                        elif event.type == "sources":
                            citations = event.citations
                        elif event.type == "ranking":
                            ranking = event.ranking
                        elif event.type == "metrics":
                            metrics = event.metrics
                        elif event.type == "step":
                            steps.append(
                                event.trace_step or TraceStep(kind="step", label=event.delta)
                            )
                        # step_start and step_progress are forwarded live but never persisted
                        # into `steps` (each logical step is stored once on its completion).
                        yield _sse(event)
                elif structured is not None:
                    yield _sse(ChatEvent(type="meta"))
                    yield _sse(ChatEvent(type="token", delta=structured.answer))
                    yield _sse(ChatEvent(type="sources", citations=structured.citations))
                    yield _sse(ChatEvent(type="done", grounded=structured.grounded))
                    parts.append(structured.answer)
                    citations = structured.citations
                else:
                    for event in answerer.answer_thread_stream(
                        tenant_id, history, question, limit, reasoning=request.reasoning
                    ):
                        if event.type == "token":
                            parts.append(event.delta)
                        elif event.type == "reasoning":
                            reason_parts.append(event.delta)
                        elif event.type == "sources":
                            citations = event.citations
                        elif event.type == "ranking":
                            ranking = event.ranking
                        elif event.type == "metrics":
                            metrics = event.metrics
                        elif event.type == "step":
                            steps.append(
                                event.trace_step or TraceStep(kind="step", label=event.delta)
                            )
                        yield _sse(event)
                answer_text = "".join(parts).strip()
                if request.remember and answer_text:
                    _remember_turn(
                        http_request, tenant_id, question, answer_text, request.thread_id
                    )
                if request.thread_id and answer_text:
                    threads.append_message(
                        tenant_id,
                        request.thread_id,
                        "assistant",
                        answer_text,
                        reasoning="".join(reason_parts).strip(),
                        citations=citations,
                        ranking=ranking,
                        metrics=metrics,
                        steps=steps,
                    )
            finally:
                http_request.app.state.chat_semaphore.release()

        return StreamingResponse(
            stream_with_disconnect_guard(events(), http_request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    except Exception:
        http_request.app.state.chat_semaphore.release()
        raise


@router.post("/retrieve", response_model=RetrieveResponse)
def chat_retrieve(request: ChatRequest, http_request: Request, tenant: Tenant) -> RetrieveResponse:
    """Retrieval Explorer (ADR-0022): run retrieval (hybrid + graph/count per the deterministic
    plan) WITHOUT generating an answer, returning the fused, source-kind-labelled evidence so the
    user can inspect what the agent would ground on. Best-effort: failures return empty."""
    try:
        citations, _text, _names = gather_evidence(
            tenant.tenant_id, request.question, ToolGateway(get_tool_registry(http_request))
        )
    except Exception:  # noqa: BLE001 - explorer is read-only; never error the UI
        logger.debug("retrieval explorer failed", exc_info=True)
        citations = []
    return RetrieveResponse(query=request.question, citations=citations)


# ---- Long-term memory management (ADR-0022): inspect + prune what DokTok remembers ----


@router.get("/memories", response_model=list[Memory])
def list_memories(tenant: Tenant, http_request: Request) -> list[Memory]:
    return get_memory_repository(http_request).list_memories(tenant.tenant_id)


@router.delete("/memories", status_code=204)
def forget_all_memories(tenant: Tenant, http_request: Request) -> None:
    get_memory_repository(http_request).forget_all(tenant.tenant_id)
    # F-21 (#635): forgetting memories erases user data - record who did it.
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"all": True},
    )


@router.delete("/memories/{memory_id}", status_code=204)
def delete_memory(memory_id: str, tenant: Tenant, http_request: Request) -> None:
    get_memory_repository(http_request).delete_memory(tenant.tenant_id, memory_id)
    record_activity(
        get_audit_repository(http_request),
        tenant.tenant_id,
        AuditEventType.CHAT_MEMORY_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        details={"memory_id": memory_id},
    )
