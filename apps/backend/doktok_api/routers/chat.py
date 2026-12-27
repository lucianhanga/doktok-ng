"""Chat endpoint (brief section 18). Semantic RAG by default, with a deterministic shortcut for
aggregation questions ("how much did I spend at X") answered from structured records (M6.3 #158).

Conversations can be persisted server-side (M6.4 #248): pass a ``thread_id`` and the history is
loaded from the DB and the turn is saved; without one, chat stays stateless (client-held history).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Generator, Iterator, Sequence
from contextlib import suppress
from typing import Annotated

from doktok_contracts.ports import ChatThreadRepository
from doktok_contracts.schemas import (
    AuditEventType,
    ChatEvent,
    ChatMessage,
    ChatRequest,
    ChatThread,
    ChatThreadUpdate,
    ChatTurn,
    Citation,
    MemorySource,
    QueryFilters,
    RagAnswer,
    RankedChunk,
    RetrieveResponse,
    SearchHit,
    TraceStep,
    TurnMetrics,
)
from doktok_core.aggregation import (
    aggregation_answer,
    count_answer,
    count_documents,
    looks_like_aggregation,
    parse_count_intent,
    route_to_intent,
)
from doktok_core.aggregation.enumeration import (
    looks_like_enumeration,
    run_enumeration_llm,
)
from doktok_core.aggregation.format import format_aggregate_answer
from doktok_core.aggregation.query_executor import execute_aggregate
from doktok_core.aggregation.query_plan import (
    passes_aggregate_gate,
    plan_document_aggregate,
)
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.chat.agentic import AgenticBudget
from doktok_core.chat.agentic_pai import run_agentic_pai_stream
from doktok_core.chat.auto_cascade import run_auto_cascade_stream
from doktok_core.chat.deep import run_deep_stream
from doktok_core.chat.language import detect_question_language, resolve_answer_language
from doktok_core.chat.pipeline_common import drain_answer
from doktok_core.chat.quick import run_quick_stream
from doktok_core.chat.summary import compact_history as compact_history
from doktok_core.chat.summary import prepare_context
from doktok_core.chat.title import generate_thread_title
from doktok_core.memory.service import parse_explicit_memory_request, schedule_turn_learning
from doktok_core.tools import ToolGateway
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool

from doktok_api.dependencies import (
    Tenant,
    get_agentic_model_bundle,
    get_aggregate_query_runner,
    get_audit_repository,
    get_chat_model,
    get_chat_thread_repository,
    get_configured_graph_retriever,
    get_configured_reranker,
    get_document_repository,
    get_entity_repository,
    get_long_term_memory_service,
    get_memory_status_tracker,
    get_quick_model,
    get_record_repository,
    get_retriever,
    get_tool_registry,
)
from doktok_api.orchestration import gather_evidence

logger = logging.getLogger("doktok.api.chat")

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])

Threads = Annotated[ChatThreadRepository, Depends(get_chat_thread_repository)]


def _try_llm_enumeration(question: str, http_request: Request, tenant_id: str) -> RagAnswer | None:
    """Phase 1 exact type/enumeration count & list via fast slot-fill model + exact SQL (#957)."""
    if http_request is None or not looks_like_enumeration(question):
        return None
    try:
        return run_enumeration_llm(
            tenant_id,
            question,
            model=get_quick_model(http_request),
            documents=get_document_repository(http_request),
            entities=get_entity_repository(http_request),
        )
    except Exception:  # noqa: BLE001 - enumeration is additive; fall back to legacy paths
        logger.debug("LLM enumeration failed; falling back to legacy count", exc_info=True)
        return None


def _try_count(question: str, http_request: Request, tenant_id: str) -> RagAnswer | None:
    """Deterministic document-count answer via exact SQL COUNT, or None to fall back. Tried before
    aggregation so a document count is never miscounted as transactions (ADR-0022, #957)."""
    enum_ans = _try_llm_enumeration(question, http_request, tenant_id)
    if enum_ans is not None:
        return enum_ans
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


def _try_document_aggregate(
    question: str,
    http_request: Request,
    tenant_id: str,
    history: Sequence[ChatTurn] = (),
    answer_language: str = "en",
) -> RagAnswer | None:
    """Unified exact document aggregate shortcut (count/list/extremum/group_count).

    Cheap multilingual gate first; LLM only fills typed AggregatePlan slots (with recent history),
    SQL does all counting/sorting/pagination. Returns None on non-match or failure so callers fall
    back to money aggregation and then semantic RAG. Exact 0 is a grounded answer.
    """
    if not passes_aggregate_gate(question):
        return None
    try:
        model = get_quick_model(http_request)
        plan = plan_document_aggregate(
            question, model, history=history, answer_language=answer_language
        )
        if plan is None or not plan.is_aggregate:
            return None
        settings = http_request.app.state.settings
        result = execute_aggregate(
            plan,
            get_aggregate_query_runner(http_request),
            judge=model.complete,
            candidate_cap=int(getattr(settings, "chat_aggregate_candidate_cap", 400)),
            judge_batch_size=int(getattr(settings, "chat_aggregate_judge_batch_size", 20)),
            judge_max_calls=int(getattr(settings, "chat_aggregate_judge_max_calls", 12)),
            tenant_id=tenant_id,
        )
        return format_aggregate_answer(plan, result, answer_language)
    except Exception:  # noqa: BLE001 - routing is additive; never break chat
        logger.debug("document aggregate routing failed; falling back", exc_info=True)
        return None


def _try_structured(
    question: str,
    http_request: Request,
    tenant_id: str,
    history: Sequence[ChatTurn] = (),
    answer_language: str = "en",
) -> RagAnswer | None:
    """Structured shortcuts: unified document aggregate first, then money SUM/record aggregation."""
    doc_agg = _try_document_aggregate(question, http_request, tenant_id, history, answer_language)
    if doc_agg is not None:
        return doc_agg
    return _try_aggregation(question, http_request, tenant_id)


def _structured_trace_steps(answer: RagAnswer) -> list[TraceStep]:
    return [
        TraceStep(
            kind="count",
            label="Exact document query (SQL)",
            detail=answer.answer[:300],
            status="done",
            hit_count=len(answer.citations),
            output_summary=answer.answer[:400],
        )
    ]


def normalize_chat_mode(agent_mode: str) -> str:
    """Canonical level for a chat mode request; legacy values map to their nearest level."""
    if agent_mode == "auto":
        return "auto"
    if agent_mode == "quick":
        return "quick"
    if agent_mode in ("agentic", "agent", "multi"):
        return "agentic"
    return "deep"


def _auto_answer_language(request: ChatRequest, question: str) -> str:
    """Answer language for auto-cascade: voice hint wins, else detect typed text (#1083)."""
    if request.query_language is not None:
        return resolve_answer_language(question, request.query_language) or "en"
    return detect_question_language(question) or "en"


def _fts_search_fn(
    http_request: Request, tenant_id: str
) -> Callable[[Sequence[str], int, QueryFilters | None], list[SearchHit]] | None:
    retr = get_retriever(http_request)
    fts = getattr(retr, "fts_or_search", None)
    if callable(fts):

        def _run(
            phrases: Sequence[str], limit: int, filters: QueryFilters | None
        ) -> list[SearchHit]:
            return list(fts(tenant_id, phrases, limit, filters=filters))

        return _run
    return None


def _memory_read_enabled(request: ChatRequest) -> bool:
    return bool(request.memory_read if request.memory_read is not None else request.remember)


def _memory_write_enabled(request: ChatRequest) -> bool:
    return bool(request.memory_write if request.memory_write is not None else request.remember)


def _recall_fn_for(
    http_request: Request,
    tenant_id: str,
    user_id: str | None,
    enabled: bool,
    captured: list[MemorySource],
) -> Callable[[str], list[str]] | None:
    if not enabled:
        return None
    settings = http_request.app.state.settings
    svc = get_long_term_memory_service(http_request)

    def _recall(query: str) -> list[str]:
        found = svc.recall(
            tenant_id,
            user_id,
            query,
            limit=settings.chat_memory_recall_limit,
            min_score=settings.chat_memory_min_similarity,
        )
        captured[:] = [MemorySource(id=m.id, text=m.text, score=m.score) for m in found]
        return [m.text for m in found]

    return _recall


def _save_explicit_command(
    http_request: Request,
    tenant_id: str,
    user_id: str | None,
    question: str,
    thread_id: str | None,
    *,
    incognito: bool,
) -> tuple[str | None, list[MemorySource]]:
    """Save a direct 'Remember this: ...' command synchronously (no extraction LLM needed).

    Explicit user request is honored even when background auto-learning is toggled off — only
    Incognito suppresses it. Returns (explicit_text, saved_sources).
    """
    explicit_text = parse_explicit_memory_request(question)
    if not explicit_text or incognito:
        return explicit_text, []
    svc = get_long_term_memory_service(http_request)
    try:
        saved = svc.add_explicit(
            tenant_id, user_id, explicit_text, category="explicit", thread_id=thread_id
        )
        return explicit_text, [MemorySource(id=saved.id, text=saved.text, score=1.0)]
    except Exception as exc:  # noqa: BLE001 - surface via status tracker; never block chat answer
        get_memory_status_tracker(http_request).record_error(str(exc))
        logger.warning("explicit memory save failed: %s", exc)
        return explicit_text, []


def _schedule_learning(
    http_request: Request,
    tenant_id: str,
    user_id: str | None,
    question: str,
    answer: str,
    thread_id: str | None,
) -> None:
    tracker = get_memory_status_tracker(http_request)
    schedule_turn_learning(
        get_long_term_memory_service(http_request),
        tracker,
        tenant_id,
        user_id,
        question,
        answer,
        thread_id,
    )


def _history_for_level(
    level: str,
    http_request: Request,
    threads: Threads,
    tenant_id: str,
    thread_id: str,
    history: list[ChatTurn],
) -> list[ChatTurn]:
    if level == "quick":
        # Fold overflow into the rolling thread summary (fast understand model) instead of silently
        # dropping everything older than the last 8 messages (#997). Previously Quick only READ the
        # summary, so Quick-only threads forgot earlier turns after ~5 exchanges.
        return prepare_context(
            threads,
            get_quick_model(http_request),
            tenant_id,
            thread_id,
            history,
            keep_recent=8,
        )
    return prepare_context(threads, get_chat_model(http_request), tenant_id, thread_id, history)


def _deep_events(
    request: ChatRequest,
    http_request: Request,
    tenant_id: str,
    question: str,
    history: list[ChatTurn],
    recall_fn: Callable[[str], Sequence[str]] | None,
) -> Iterator[ChatEvent]:
    settings = http_request.app.state.settings
    yield from run_deep_stream(
        tenant_id,
        question,
        understand_model=get_quick_model(http_request),
        answer_model=get_chat_model(http_request),
        retriever=get_retriever(http_request),
        reranker=get_configured_reranker(http_request),
        fts_search=_fts_search_fn(http_request, tenant_id),
        graph_retriever=get_configured_graph_retriever(http_request),
        recall_memories=recall_fn,
        history=history,
        limit=settings.chat_deep_top_k,
        reasoning=(request.reasoning if request.reasoning is not None else True),
        retrieve_k=settings.chat_deep_retrieve_k,
        cr_min_score=settings.chat_deep_cr_min_score,
        answer_language=resolve_answer_language(question, request.query_language),
    )


def _level_events(
    level: str,
    request: ChatRequest,
    http_request: Request,
    tenant_id: str,
    question: str,
    history: list[ChatTurn],
    recall_fn: Callable[[str], Sequence[str]] | None,
) -> Iterator[ChatEvent]:
    settings = http_request.app.state.settings
    if level == "quick":
        quick_model = get_quick_model(http_request)
        yield from run_quick_stream(
            tenant_id,
            question,
            understand_model=quick_model,
            answer_model=quick_model,
            retriever=get_retriever(http_request),
            fts_search=_fts_search_fn(http_request, tenant_id),
            graph_retriever=get_configured_graph_retriever(http_request),
            recall_memories=recall_fn,
            history=history,
            limit=settings.chat_quick_top_k,
            reasoning=request.reasoning,
            answer_language=resolve_answer_language(question, request.query_language),
        )
        return
    if level == "auto":
        settings = http_request.app.state.settings
        yield from run_auto_cascade_stream(
            tenant_id,
            question,
            understand_model=get_quick_model(http_request),
            answer_model=get_chat_model(http_request),
            retriever=get_retriever(http_request),
            reranker=get_configured_reranker(http_request),
            fts_search=_fts_search_fn(http_request, tenant_id),
            graph_retriever=get_configured_graph_retriever(http_request),
            recall_memories=recall_fn,
            history=history,
            limit=settings.chat_quick_top_k,
            retrieve_k=settings.chat_deep_retrieve_k,
            cr_min_score=settings.chat_deep_cr_min_score,
            answer_language=_auto_answer_language(request, question),
            agent_runner=lambda: _agentic_events(
                request, http_request, tenant_id, question, history, recall_fn
            ),
        )
        return
    if level == "agentic":
        yield from _agentic_events(request, http_request, tenant_id, question, history, recall_fn)
        return
    yield from _deep_events(request, http_request, tenant_id, question, history, recall_fn)


def _agentic_events(
    request: ChatRequest,
    http_request: Request,
    tenant_id: str,
    question: str,
    history: list[ChatTurn],
    recall_fn: Callable[[str], Sequence[str]] | None,
) -> Iterator[ChatEvent]:
    settings = http_request.app.state.settings
    bundle = get_agentic_model_bundle(http_request)
    if bundle is not None:
        pai_model, pai_settings = bundle
        registry = get_tool_registry(
            http_request, enable_memory=_memory_read_enabled(request), enable_web=True
        )
        tools = [t for n in registry.names() if (t := registry.get(n)) is not None]
        memories = list(recall_fn(question)) if recall_fn is not None else []
        yield from run_agentic_pai_stream(
            tenant_id,
            question,
            model=pai_model,
            model_settings=pai_settings,
            judge_model=get_chat_model(http_request),
            tools=tools,
            tool_gateway=ToolGateway(registry),
            memories=memories,
            history=history,
            reasoning=request.reasoning,
            context_limit=settings.chat_num_ctx,
            budget=AgenticBudget(
                max_tool_rounds=settings.chat_agentic_max_tool_rounds,
                max_llm_calls=settings.chat_agentic_max_llm_calls,
                max_wall_seconds=settings.chat_agentic_max_wall_seconds,
            ),
            answer_language=resolve_answer_language(question, request.query_language),
        )
        return
    yield from _deep_events(request, http_request, tenant_id, question, history, recall_fn)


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
    threads: Threads,
) -> RagAnswer:
    _acquire_chat_slot(http_request)  # F-14: 429 instead of queueing behind zombie generations
    try:
        question = request.question
        tenant_id = tenant.tenant_id
        level = normalize_chat_mode(request.agent_mode)
        history = request.history
        if request.thread_id and not request.incognito:
            history = _load_thread(threads, tenant_id, request.thread_id, question)
            if not history:  # first turn: give the thread a short LLM title
                _maybe_title_thread(http_request, threads, tenant_id, request.thread_id, question)
            history = _history_for_level(
                level, http_request, threads, tenant_id, request.thread_id, history
            )

        read_mem = _memory_read_enabled(request) and not request.incognito
        write_mem = _memory_write_enabled(request) and not request.incognito
        explicit_text, saved_sources = _save_explicit_command(
            http_request,
            tenant_id,
            tenant.user_id,
            question,
            request.thread_id,
            incognito=request.incognito,
        )
        recalled: list[MemorySource] = []
        answer_language = _auto_answer_language(request, question)
        structured = _try_structured(question, http_request, tenant_id, history, answer_language)
        structured_steps: list[TraceStep] | None = None
        if structured is not None:
            structured_steps = _structured_trace_steps(structured)
            answer = structured.model_copy(
                update={"memories": recalled, "saved_memories": saved_sources}
            )
        else:
            recall_fn = _recall_fn_for(http_request, tenant_id, tenant.user_id, read_mem, recalled)
            answer = drain_answer(
                _level_events(level, request, http_request, tenant_id, question, history, recall_fn)
            )
            answer = answer.model_copy(
                update={"memories": list(recalled), "saved_memories": saved_sources}
            )
        if write_mem and not request.incognito and explicit_text is None and answer.answer:
            _schedule_learning(
                http_request,
                tenant_id,
                tenant.user_id,
                question,
                answer.answer,
                request.thread_id,
            )
        if request.thread_id and not request.incognito:
            threads.append_message(
                tenant_id,
                request.thread_id,
                "assistant",
                answer.answer,
                citations=answer.citations,
                ranking=answer.ranking,
                metrics=answer.metrics,
                steps=structured_steps,
                memories=list(recalled),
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
    threads: Threads,
) -> StreamingResponse:
    """Streaming chat: SSE of level pipeline events (Quick / Deep / Agentic) plus deterministic
    structured shortcut. Holds the generation slot for the stream lifetime and
    persists assistant turns once with completed steps only."""
    _acquire_chat_slot(http_request)
    try:
        question = request.question
        tenant_id = tenant.tenant_id
        level = normalize_chat_mode(request.agent_mode)
        history = request.history
        if request.thread_id and not request.incognito:
            history = _load_thread(threads, tenant_id, request.thread_id, question)
            if not history:  # first turn: give the thread a short LLM title
                _maybe_title_thread(http_request, threads, tenant_id, request.thread_id, question)
            history = _history_for_level(
                level, http_request, threads, tenant_id, request.thread_id, history
            )
        read_mem = _memory_read_enabled(request) and not request.incognito
        write_mem = _memory_write_enabled(request) and not request.incognito
        explicit_text, saved_sources = _save_explicit_command(
            http_request,
            tenant_id,
            tenant.user_id,
            question,
            request.thread_id,
            incognito=request.incognito,
        )
        captured_memories: list[MemorySource] = []
        recall_fn = _recall_fn_for(
            http_request, tenant_id, tenant.user_id, read_mem, captured_memories
        )
        answer_language = _auto_answer_language(request, question)
        structured = _try_structured(question, http_request, tenant_id, history, answer_language)

        def events() -> Generator[str, None, None]:
            try:
                parts: list[str] = []
                reason_parts: list[str] = []
                citations: list[Citation] = []
                ranking: list[RankedChunk] = []
                steps: list[TraceStep] = []
                metrics: TurnMetrics | None = None
                memory_event_sent = False
                if structured is not None:
                    yield _sse(ChatEvent(type="meta"))
                    memory_event_sent = True
                    yield _sse(
                        ChatEvent(
                            type="memory",
                            memories=list(captured_memories),
                            saved_memories=saved_sources,
                        )
                    )
                    for st in _structured_trace_steps(structured):
                        steps.append(st)
                        yield _sse(ChatEvent(type="step", trace_step=st, delta=st.label))
                    yield _sse(ChatEvent(type="token", delta=structured.answer))
                    yield _sse(ChatEvent(type="sources", citations=structured.citations))
                    yield _sse(ChatEvent(type="done", grounded=structured.grounded))
                    parts.append(structured.answer)
                    citations = structured.citations
                else:
                    try:
                        for event in _level_events(
                            level, request, http_request, tenant_id, question, history, recall_fn
                        ):
                            if not memory_event_sent and event.type in (
                                "token",
                                "reasoning",
                                "sources",
                                "done",
                            ):
                                memory_event_sent = True
                                yield _sse(
                                    ChatEvent(
                                        type="memory",
                                        memories=list(captured_memories),
                                        saved_memories=saved_sources,
                                    )
                                )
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
                            # step_start/step_progress stream live only; each step is
                            # persisted once on its `step` completion.
                            yield _sse(event)
                    except Exception:  # noqa: BLE001 - mid-stream failure must close SSE cleanly
                        logger.warning("chat stream pipeline failed mid-turn", exc_info=True)
                        yield _sse(
                            ChatEvent(
                                type="error",
                                message="The answer could not be completed (provider error).",
                            )
                        )
                        yield _sse(ChatEvent(type="done", grounded=False))
                if not memory_event_sent:
                    memory_event_sent = True
                    yield _sse(
                        ChatEvent(
                            type="memory",
                            memories=list(captured_memories),
                            saved_memories=saved_sources,
                        )
                    )
                answer_text = "".join(parts).strip()
                if write_mem and not request.incognito and explicit_text is None and answer_text:
                    _schedule_learning(
                        http_request,
                        tenant_id,
                        tenant.user_id,
                        question,
                        answer_text,
                        request.thread_id,
                    )
                if request.thread_id and not request.incognito and answer_text:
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
                        memories=list(captured_memories),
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
