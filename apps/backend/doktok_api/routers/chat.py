"""Chat endpoint (brief section 18). Semantic RAG by default, with a deterministic shortcut for
aggregation questions ("how much did I spend at X") answered from structured records (M6.3 #158).

Conversations can be persisted server-side (M6.4 #248): pass a ``thread_id`` and the history is
loaded from the DB and the turn is saved; without one, chat stays stateless (client-held history).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable, Collection, Generator, Iterator, Sequence
from contextlib import suppress
from datetime import date
from typing import Annotated, Any, cast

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
    TenantContext,
    TraceStep,
    TurnMetrics,
)
from doktok_core.aggregation import (
    count_answer,
    count_documents,
    parse_count_intent,
)
from doktok_core.aggregation.enumeration import (
    looks_like_enumeration,
    run_enumeration_llm,
)
from doktok_core.aggregation.format import format_aggregate_answer, relaxed_filter_assumption
from doktok_core.aggregation.query_executor import (
    AggregateResult,
    JudgeCallBudget,
    execute_aggregate,
)
from doktok_core.aggregation.query_plan import (
    has_valid_count_scope,
    passes_aggregate_gate_with_history,
    plan_document_aggregate,
)
from doktok_core.aggregation.scoped_plan import (
    CandidateScreenResult,
    looks_like_money_aggregation,
    normalize_money_direction,
    passes_scope_gate,
    plan_scoped_aggregate,
    run_scoped_aggregation,
    screen_and_verify_candidate_docs,
)
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.chat.agentic import AgenticBudget
from doktok_core.chat.agentic_pai import run_agentic_pai_stream
from doktok_core.chat.auto_cascade import run_auto_cascade_stream
from doktok_core.chat.corpus_asr import CorpusHints
from doktok_core.chat.deep import run_deep_stream
from doktok_core.chat.escalation import is_rejection_feedback, rejection_streak
from doktok_core.chat.language import detect_question_language, resolve_answer_language
from doktok_core.chat.pipeline_common import drain_answer, format_history_labeled
from doktok_core.chat.quick import run_quick_stream
from doktok_core.chat.summary import compact_history as compact_history
from doktok_core.chat.summary import prepare_context
from doktok_core.chat.title import generate_thread_title
from doktok_core.db_statement_timeout import statement_timeout_scope
from doktok_core.memory.service import (
    evaluate_turn_learning_eligibility,
    message_turn_key,
    parse_explicit_memory_request,
    principal_key,
    schedule_turn_learning,
    turn_key_for,
)
from doktok_core.security.roles import Role, role_at_least
from doktok_core.tools import ToolGateway
from doktok_core.tools.library import QueryDocumentsTool
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool

from doktok_api.dependencies import (
    Tenant,
    get_agentic_model_bundle,
    get_aggregate_query_runner,
    get_audit_repository,
    get_chat_context_limit,
    get_chat_model,
    get_chat_thread_repository,
    get_configured_graph_retriever,
    get_configured_reranker,
    get_doc_gate_model,
    get_document_repository,
    get_entity_repository,
    get_long_term_memory_service,
    get_memory_status_tracker,
    get_quick_model,
    get_record_repository,
    get_retriever,
    get_tool_registry,
    memory_principal,
    resolve_caller_role,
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


def _scoped_sql_runner(
    http_request: Request,
    timeout_ms: int = 15000,
) -> Callable[[str, Sequence[Any]], list[dict[str, Any]]]:
    """Parameterized read-only SQL runner applying ``statement_timeout`` before connection."""
    from psycopg.rows import dict_row

    from doktok_api.dependencies import _get_database

    def _run(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        # statement_timeout_scope MUST wrap Database.connection() entry (which reads contextvar).
        with statement_timeout_scope(timeout_ms), _get_database(http_request).connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            return [dict(r) for r in cur.execute(sql, tuple(params)).fetchall()]

    return _run


def _try_aggregation(
    question: str,
    http_request: Request,
    tenant_id: str,
    *,
    judge_budget: JudgeCallBudget | None = None,
) -> RagAnswer | None:
    """Scoped money aggregation shortcut (Phase 1), or None to fall back to normal chat/RAG.

    Fail closed: unmapped/unnarrowed/unresolved-direction plans NEVER fall back to unguarded
    sums. Money planner/screen model purpose stays ``get_chat_model`` (Wave 2 boundary).
    """
    if not looks_like_money_aggregation(question):
        return None
    try:
        model = get_chat_model(http_request)
        settings = http_request.app.state.settings
        stmt_timeout = int(getattr(settings, "chat_aggregate_statement_timeout_ms", 15000))
        budget = judge_budget or JudgeCallBudget(
            int(getattr(settings, "chat_aggregate_judge_max_calls", 12))
        )
        state = getattr(http_request, "state", None)
        history_text = (
            str(getattr(state, "scoped_money_history", "") or "") if state is not None else ""
        )
        plan = plan_scoped_aggregate(question, model, today=date.today(), history_text=history_text)
        if plan is None:
            return None
        plan = normalize_money_direction(plan, question)
        ok, reason = passes_scope_gate(plan)
        if not ok:
            logger.debug("money aggregation plan failed scope gate: %s", reason)
            return None
        candidate_doc_ids: list[str] | None = None
        screen_res: CandidateScreenResult | None = None
        if plan.topic_terms:
            screen_res = screen_and_verify_candidate_docs(
                plan,
                _scoped_sql_runner(http_request, stmt_timeout),
                model,
                tenant_id,
                judge_budget=budget,
                statement_timeout_ms=stmt_timeout,
            )
            if screen_res.truncated or not screen_res.verified_ids:
                return None
            candidate_doc_ids = screen_res.verified_ids
        return run_scoped_aggregation(
            plan,
            candidate_doc_ids,
            get_record_repository(http_request),
            tenant_id,
            get_document_repository(http_request),
            statement_timeout_ms=stmt_timeout,
            judge_budget=budget,
            screen_result=screen_res,
        )
    except Exception:  # noqa: BLE001 - routing is additive; never break chat (incl. timeout)
        logger.debug("scoped money aggregation failed; falling back to RAG", exc_info=True)
        return None


def _try_document_aggregate(
    question: str,
    http_request: Request,
    tenant_id: str,
    history: Sequence[ChatTurn] = (),
    answer_language: str = "en",
    *,
    judge_budget: JudgeCallBudget | None = None,
) -> RagAnswer | None:
    """Unified exact document aggregate shortcut (count/list/extremum/group_count).

    History-aware gate first; LLM only fills typed AggregatePlan slots, SQL does counting/sorting.
    ``count`` requires a non-generic scope and keeps exact 0 (incl. entity-filtered 0) as grounded.
    """
    if not passes_aggregate_gate_with_history(question, history):
        return None
    try:
        model = get_quick_model(http_request)
        plan = plan_document_aggregate(
            question, model, history=history, answer_language=answer_language
        )
        if plan is None or not plan.is_aggregate:
            return None
        if plan.operation == "count" and not has_valid_count_scope(plan):
            logger.debug("count plan rejected: no valid non-generic scope")
            return None
        settings = http_request.app.state.settings
        shared_budget = judge_budget or JudgeCallBudget(
            int(getattr(settings, "chat_aggregate_judge_max_calls", 12))
        )
        exec_kwargs: dict[str, Any] = {
            "judge": model.complete,
            "candidate_cap": int(getattr(settings, "chat_aggregate_candidate_cap", 400)),
            "judge_batch_size": int(getattr(settings, "chat_aggregate_judge_batch_size", 20)),
            "judge_max_calls": int(getattr(settings, "chat_aggregate_judge_max_calls", 12)),
            "statement_timeout_ms": int(
                getattr(settings, "chat_aggregate_statement_timeout_ms", 15000)
            ),
            "tenant_id": tenant_id,
            "judge_budget": shared_budget,
        }
        runner = get_aggregate_query_runner(http_request)

        def _has_hits(res: AggregateResult) -> bool:
            if res.total_count <= 0:
                return False
            return res.operation == "group_count" or bool(res.items)

        result = execute_aggregate(plan, runner, **exec_kwargs)
        if plan.operation != "count" and not _has_hits(result):
            if plan.date_from or plan.date_to:
                plan = plan.model_copy(update={"date_from": None, "date_to": None})
                result = execute_aggregate(plan, runner, **exec_kwargs)
                if _has_hits(result):
                    result.assumptions.append(
                        relaxed_filter_assumption("relax_date_note", answer_language)
                    )
            if not _has_hits(result) and (
                plan.category or plan.tags or plan.type_terms or plan.doc_type
            ):
                plan = plan.model_copy(
                    update={"category": None, "tags": [], "type_terms": [], "doc_type": None}
                )
                result = execute_aggregate(plan, runner, **exec_kwargs)
                if _has_hits(result):
                    result.assumptions.append(
                        relaxed_filter_assumption("relax_narrow_note", answer_language)
                    )
            if not _has_hits(result):
                return None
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
    *,
    judge_budget: JudgeCallBudget | None = None,
) -> RagAnswer | None:
    """Structured shortcuts: unified document aggregate first, then money SUM/record aggregation."""
    doc_agg = _try_document_aggregate(
        question,
        http_request,
        tenant_id,
        history,
        answer_language,
        judge_budget=judge_budget,
    )
    if doc_agg is not None:
        return doc_agg
    with suppress(Exception):
        http_request.state.scoped_money_history = format_history_labeled(history)
    return _try_aggregation(question, http_request, tenant_id, judge_budget=judge_budget)


def _structured_trace_steps(answer: RagAnswer) -> list[TraceStep]:
    custom_steps = getattr(answer, "steps", None)
    if custom_steps:
        return list(custom_steps)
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


def _resolve_question_and_mode(request: ChatRequest) -> tuple[str, str, bool, bool]:
    """Return ``(question, level, force_agentic, manual_heavy_budget)`` (#1151)."""
    question = request.question
    bang = False
    lstripped = question.lstrip()
    if lstripped.startswith("!"):
        remainder = lstripped[1:].strip()
        if not remainder:
            raise HTTPException(status_code=400, detail="Question after '!' must not be empty.")
        question = remainder
        bang = True
    force_agentic = request.force_agentic or bang
    level = "agentic" if force_agentic else normalize_chat_mode(request.agent_mode)
    manual_heavy = force_agentic or request.target_user_message_id is not None
    return question, level, force_agentic, manual_heavy


def _manual_agentic_budget(settings: Any) -> AgenticBudget:
    return AgenticBudget(
        max_tool_rounds=max(int(settings.chat_agentic_max_tool_rounds), 6),
        max_llm_calls=max(int(settings.chat_agentic_max_llm_calls), 18),
        max_wall_seconds=max(float(settings.chat_agentic_max_wall_seconds), 150.0),
    )


def _agentic_feedback_context(
    feedback_notes: Sequence[str], exclude_document_ids: Collection[str]
) -> str:
    lines = [f"- {' '.join(n.split())[:300]}" for n in feedback_notes if str(n).strip()][:6]
    out: list[str] = []
    if lines:
        out.append("User corrections on earlier answers (address these, do not repeat mistakes):")
        out.extend(lines)
    if exclude_document_ids:
        ids = ", ".join(sorted(set(exclude_document_ids))[:36])
        out.append(f"Do NOT cite or reuse excluded/rejected documents (document ids: {ids}).")
    return "\n".join(out)


def _recent_assistant_doc_ids(msgs: Sequence[ChatMessage], max_ids: int = 36) -> list[str]:
    assistant = [m for m in msgs if m.role == "assistant"][-3:]
    ids: list[str] = []
    for m in reversed(assistant):
        for c in m.citations:
            if c.document_id and c.document_id not in ids:
                ids.append(c.document_id)
                if len(ids) >= max_ids:
                    return ids
    return ids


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
    cached_texts: list[str] | None = None

    def _recall(query: str) -> list[str]:
        nonlocal cached_texts
        if cached_texts is None:
            found = svc.recall(
                tenant_id,
                user_id,
                query,
                limit=settings.chat_memory_recall_limit,
                min_score=settings.chat_memory_min_similarity,
            )
            cached_texts = [m.text for m in found]
            captured[:] = [MemorySource(id=m.id, text=m.text, score=m.score) for m in found]
        return list(cached_texts)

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
    *,
    source_message_id: str | None = None,
    turn_key: str | None = None,
    eligibility_ok: bool = True,
    learning_origin: str | None = None,
    status_writer: Callable[[str], None] | None = None,
) -> str | None:
    """Synchronous request-time handoff to ``schedule_turn_learning`` (no Request captured)."""
    tracker = get_memory_status_tracker(http_request)
    result = schedule_turn_learning(
        get_long_term_memory_service(http_request),
        tracker,
        tenant_id,
        user_id,
        question,
        answer,
        thread_id,
        source_message_id=source_message_id,
        turn_key=turn_key,
        eligibility_ok=eligibility_ok,
        learning_origin=learning_origin,
        status_writer=status_writer,
    )
    return result if isinstance(result, str) else None


def _store_for_service(service: Any) -> Any:
    getter = getattr(service, "memory_store", None)
    if callable(getter):
        try:
            return getter()
        except Exception:  # noqa: BLE001 - legacy test doubles without store accessor
            return None
    return None


def _post_persist_learning(
    http_request: Request,
    threads: ChatThreadRepository,
    tenant: TenantContext,
    *,
    thread_user_id: str | None,
    is_admin: bool,
    persisted: ChatMessage | None,
    thread_id: str | None,
    question: str,
    answer_text: str,
    grounded: bool,
    answer_origin: str | None,
    citations: list[Citation],
    explicit_text: str | None,
    saved_sources: list[MemorySource],
    learning_enabled: bool,
    incognito: bool,
    failed: bool = False,
    stopped: bool = False,
    is_retry: bool = False,
    answer_language: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Post-persist learning step; returns (message_id, learning_status, answer_origin).

    Background callbacks capture only ``threads`` and plain IDs/scope — never ``http_request``.
    ``_schedule_learning`` is called ONLY for fully eligible turns so scheduling spies count real
    learning submissions. ``learning_status`` is ``disabled``/``skipped``/``suppressed`` for
    immediate non-submission outcomes, or the latest ``status_writer`` state after submission.
    """
    if persisted is None:
        return None, None, answer_origin
    tenant_id = tenant.tenant_id
    message_id = persisted.id
    principal_user = memory_principal(tenant)
    store_scope = principal_key(tenant_id, principal_user)
    tk = message_turn_key(store_scope, message_id)

    svc = get_long_term_memory_service(http_request)
    store = _store_for_service(svc)

    if store is not None and saved_sources:
        try:
            store.link_turn_explicit_items(
                tenant_id,
                store_scope,
                [s.id for s in saved_sources],
                message_id,
                tk,
            )
        except Exception:  # noqa: BLE001 - explicit tag link is best-effort, never breaks answer
            logger.debug("link_turn_explicit_items failed", exc_info=True)

    if is_retry and store is not None:
        try:
            store.delete_turn_auto_items_atomic(
                tenant_id,
                store_scope,
                message_id=message_id,
                turn_key=tk,
            )
            store.set_turn_suppression(
                tenant_id,
                store_scope,
                message_id,
                False,
                thread_id=thread_id,
            )
        except Exception:  # noqa: BLE001
            logger.warning("manual retry memory cleanup failed", exc_info=True)
        try:
            tracker = get_memory_status_tracker(http_request)
            tracker.unsuppress_turn(tenant_id, tk)
            tracker.unsuppress_turn(tenant_id, turn_key_for(question, answer_text))
        except Exception:  # noqa: BLE001
            logger.debug("manual retry RAM unsuppress failed", exc_info=True)

    written: list[str] = []

    def _status_writer(status: str) -> None:
        written.append(status)
        try:
            threads.set_message_learning_status(
                tenant_id,
                message_id,
                status,
                user_id=thread_user_id,
                is_admin=is_admin,
            )
        except Exception:  # noqa: BLE001 - background status write must never crash worker
            logger.debug("set_message_learning_status failed", exc_info=True)

    db_suppressed = False
    if store is not None and hasattr(store, "is_message_turn_suppressed"):
        try:
            db_suppressed = bool(
                store.is_message_turn_suppressed(tenant_id, store_scope, message_id)
            )
        except Exception:  # noqa: BLE001
            logger.debug("pre-schedule DB suppression check failed", exc_info=True)

    elig, _reason = evaluate_turn_learning_eligibility(
        question,
        answer_text,
        learning_enabled=learning_enabled,
        incognito=incognito,
        explicit_text=explicit_text,
        message_id=message_id,
        failed=failed,
        stopped=stopped,
        grounded=grounded,
        answer_origin=answer_origin,
        citations=citations,
        lang=answer_language,
    )

    if db_suppressed:
        final_status = "suppressed"
        _status_writer(final_status)
        return message_id, final_status, answer_origin
    if not learning_enabled or incognito:
        final_status = "disabled"
        _status_writer(final_status)
        return message_id, final_status, answer_origin
    if explicit_text is not None or failed or stopped or not answer_text.strip() or not elig:
        final_status = "skipped"
        _status_writer(final_status)
        return message_id, final_status, answer_origin

    ret = _schedule_learning(
        http_request,
        tenant_id,
        principal_user,
        question,
        answer_text,
        thread_id,
        source_message_id=message_id,
        turn_key=tk,
        eligibility_ok=True,
        learning_origin=answer_origin,
        status_writer=_status_writer,
    )
    final_status = written[-1] if written else (ret or "pending")
    if not written:
        _status_writer(final_status)
    return message_id, final_status, answer_origin


class _ScopedSummaryThreads:
    """Delegate get_summary/update_summary with caller scope for summary.prepare_context."""

    def __init__(
        self,
        repo: ChatThreadRepository,
        user_id: str | None,
        is_admin: bool,
        *,
        persist: bool = True,
    ) -> None:
        self._repo = repo
        self._user_id = user_id
        self._is_admin = is_admin
        self._persist = persist

    def get_summary(self, tenant_id: str, thread_id: str) -> tuple[str, int]:
        return self._repo.get_summary(
            tenant_id,
            thread_id,
            user_id=self._user_id,
            is_admin=self._is_admin,
        )

    def update_summary(
        self, tenant_id: str, thread_id: str, summary: str, summary_through: int
    ) -> None:
        if self._persist:
            self._repo.update_summary(
                tenant_id,
                thread_id,
                summary,
                summary_through,
                user_id=self._user_id,
                is_admin=self._is_admin,
            )


def _history_for_level(
    level: str,
    http_request: Request,
    threads: Threads,
    tenant_id: str,
    thread_id: str,
    history: list[ChatTurn],
    *,
    user_id: str | None = None,
    is_admin: bool = False,
    persist_summary: bool = True,
) -> list[ChatTurn]:
    if not threads.thread_exists(tenant_id, thread_id, user_id=user_id, is_admin=is_admin):
        raise HTTPException(status_code=404, detail="thread not found")
    scoped_repo = cast(
        "ChatThreadRepository",
        _ScopedSummaryThreads(threads, user_id, is_admin, persist=persist_summary),
    )
    if level == "quick":
        # Fold overflow into the rolling thread summary (fast understand model) instead of silently
        # dropping everything older than the last 8 messages (#997). Previously Quick only READ the
        # summary, so Quick-only threads forgot earlier turns after ~5 exchanges.
        return prepare_context(
            scoped_repo,
            get_quick_model(http_request),
            tenant_id,
            thread_id,
            history,
            keep_recent=8,
        )
    return prepare_context(scoped_repo, get_chat_model(http_request), tenant_id, thread_id, history)


def _corpus_hints_provider_for(
    http_request: Request, request: ChatRequest, tenant_id: str
) -> tuple[Callable[[str, Sequence[str]], CorpusHints | None], list[str]]:
    clean_alts = list(request.asr_alternatives or [])

    def _provide(q: str, alts: Sequence[str]) -> CorpusHints | None:
        from doktok_storage_postgres.corpus_lexicon import lookup_corpus_hints_for_query

        from doktok_api.dependencies import _get_database

        return lookup_corpus_hints_for_query(
            _get_database(http_request),
            tenant_id,
            q,
            asr_alternatives=list(alts),
        )

    return _provide, clean_alts


def _entity_linker_for(
    http_request: Request, tenant_id: str
) -> Callable[[str, Sequence[str]], tuple[dict[str, str], dict[str, str]]]:
    def _link(q: str, entities: Sequence[str]) -> tuple[dict[str, str], dict[str, str]]:
        from doktok_storage_postgres.corpus_lexicon import lookup_entity_link_fixes

        from doktok_api.dependencies import _get_database

        return lookup_entity_link_fixes(_get_database(http_request), tenant_id, q, list(entities))

    return _link


def _deep_events(
    request: ChatRequest,
    http_request: Request,
    tenant_id: str,
    question: str,
    history: list[ChatTurn],
    recall_fn: Callable[[str], Sequence[str]] | None,
) -> Iterator[ChatEvent]:
    settings = http_request.app.state.settings
    hints_provider, clean_alts = _corpus_hints_provider_for(http_request, request, tenant_id)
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
        corpus_hints_provider=hints_provider,
        entity_linker=_entity_linker_for(http_request, tenant_id),
        asr_alternatives=clean_alts,
    )


def _level_events(
    level: str,
    request: ChatRequest,
    http_request: Request,
    tenant_id: str,
    question: str,
    history: list[ChatTurn],
    recall_fn: Callable[[str], Sequence[str]] | None,
    *,
    agentic_budget: AgenticBudget | None = None,
    exclude_document_ids: Collection[str] = (),
    feedback_notes: Sequence[str] = (),
    agentic_ran: list[bool] | None = None,
    judge_budget: JudgeCallBudget | None = None,
) -> Iterator[ChatEvent]:
    settings = http_request.app.state.settings
    hints_provider, clean_alts = _corpus_hints_provider_for(http_request, request, tenant_id)
    agentic_context = _agentic_feedback_context(feedback_notes, exclude_document_ids)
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
            corpus_hints_provider=hints_provider,
            entity_linker=_entity_linker_for(http_request, tenant_id),
            asr_alternatives=clean_alts,
        )
        return
    if level == "auto":
        settings = http_request.app.state.settings
        yield from run_auto_cascade_stream(
            tenant_id,
            question,
            understand_model=get_quick_model(http_request),
            answer_model=get_chat_model(http_request),
            doc_gate_model=get_doc_gate_model(http_request),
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
                request,
                http_request,
                tenant_id,
                question,
                history,
                recall_fn,
                budget=agentic_budget,
                extra_context=agentic_context,
                agentic_ran=agentic_ran,
                judge_budget=judge_budget,
            ),
            exclude_document_ids=exclude_document_ids,
            feedback_notes=feedback_notes,
            corpus_hints_provider=hints_provider,
            entity_linker=_entity_linker_for(http_request, tenant_id),
            asr_alternatives=clean_alts,
        )
        return
    if level == "agentic":
        yield from _agentic_events(
            request,
            http_request,
            tenant_id,
            question,
            history,
            recall_fn,
            budget=agentic_budget,
            extra_context=agentic_context,
            agentic_ran=agentic_ran,
            judge_budget=judge_budget,
        )
        return
    yield from _deep_events(request, http_request, tenant_id, question, history, recall_fn)


def _agentic_events(
    request: ChatRequest,
    http_request: Request,
    tenant_id: str,
    question: str,
    history: list[ChatTurn],
    recall_fn: Callable[[str], Sequence[str]] | None,
    *,
    budget: AgenticBudget | None = None,
    extra_context: str = "",
    agentic_ran: list[bool] | None = None,
    judge_budget: JudgeCallBudget | None = None,
) -> Iterator[ChatEvent]:
    settings = http_request.app.state.settings
    bundle = get_agentic_model_bundle(http_request)
    if bundle is not None:
        if agentic_ran is not None:
            agentic_ran.append(True)
        pai_model, pai_settings = bundle
        enable_web = bool(request.web_search) and not request.incognito
        enable_memory = _memory_read_enabled(request) and not request.incognito
        registry = get_tool_registry(
            http_request, enable_memory=enable_memory, enable_web=enable_web
        )
        tools = [t for n in registry.names() if (t := registry.get(n)) is not None]
        # One shared Tier-B judge budget per chat turn across shortcuts and query_documents (#1138).
        shared_judge_budget = judge_budget or JudgeCallBudget(
            int(settings.chat_aggregate_judge_max_calls)
        )
        for tool in tools:
            if isinstance(tool, QueryDocumentsTool):
                tool.judge_budget = shared_judge_budget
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
            context_limit=get_chat_context_limit(http_request),
            budget=budget
            or AgenticBudget(
                max_tool_rounds=settings.chat_agentic_max_tool_rounds,
                max_llm_calls=settings.chat_agentic_max_llm_calls,
                max_wall_seconds=settings.chat_agentic_max_wall_seconds,
            ),
            answer_language=resolve_answer_language(question, request.query_language),
            extra_context=extra_context,
        )
        return
    yield from _deep_events(request, http_request, tenant_id, question, history, recall_fn)


def _thread_scope(http_request: Request, tenant: TenantContext) -> tuple[str | None, bool]:
    """None user_id = user-less token (tenant-wide); named users isolated to their own threads."""
    user_id = tenant.user_id if tenant.user_id else None
    is_admin = user_id is not None and role_at_least(
        resolve_caller_role(http_request, tenant), Role.ADMIN
    )
    return user_id, is_admin


def _load_thread(
    threads: Threads,
    tenant_id: str,
    thread_id: str,
    question: str,
    *,
    user_id: str | None = None,
    is_admin: bool = False,
) -> list[ChatTurn]:
    """Validate thread visibility, load its history and persist the new user message.

    Raises 404 when the thread is not visible to the caller (never 403, avoiding existence leaks).
    """
    if not threads.thread_exists(tenant_id, thread_id, user_id=user_id, is_admin=is_admin):
        raise HTTPException(status_code=404, detail="thread not found")
    history = [
        ChatTurn(role=m.role, content=m.content)
        for m in threads.get_messages(tenant_id, thread_id, user_id=user_id, is_admin=is_admin)
    ]
    threads.append_message(
        tenant_id, thread_id, "user", question, user_id=user_id, is_admin=is_admin
    )
    return history


def _maybe_title_thread(
    http_request: Request,
    threads: Threads,
    tenant_id: str,
    thread_id: str,
    question: str,
    *,
    user_id: str | None = None,
    is_admin: bool = False,
) -> None:
    """On the first turn, summarize the question into a short auto title (ADR-0022). Best-effort:
    on empty/failed generation the truncated-question seed stays. Never raises."""
    title = generate_thread_title(get_chat_model(http_request), question)
    if title:
        threads.set_auto_title(tenant_id, thread_id, title, user_id=user_id, is_admin=is_admin)


# ---- Thread management (M6.4 #248) ----


@router.post("/threads", response_model=ChatThread)
def create_thread(tenant: Tenant, threads: Threads) -> ChatThread:
    return threads.create_thread(tenant.tenant_id, user_id=tenant.user_id or None)


@router.get("/threads", response_model=list[ChatThread])
def list_threads(tenant: Tenant, threads: Threads, http_request: Request) -> list[ChatThread]:
    user_id, is_admin = _thread_scope(http_request, tenant)
    return threads.list_threads(tenant.tenant_id, user_id=user_id, is_admin=is_admin)


@router.get("/threads/{thread_id}/messages", response_model=list[ChatMessage])
def thread_messages(
    thread_id: str, tenant: Tenant, threads: Threads, http_request: Request
) -> list[ChatMessage]:
    user_id, is_admin = _thread_scope(http_request, tenant)
    if not threads.thread_exists(tenant.tenant_id, thread_id, user_id=user_id, is_admin=is_admin):
        raise HTTPException(status_code=404, detail="thread not found")
    return threads.get_messages(tenant.tenant_id, thread_id, user_id=user_id, is_admin=is_admin)


@router.patch("/threads/{thread_id}", response_model=ChatThread)
def rename_thread(
    thread_id: str,
    body: ChatThreadUpdate,
    tenant: Tenant,
    threads: Threads,
    http_request: Request,
) -> ChatThread:
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="title must not be blank")
    user_id, is_admin = _thread_scope(http_request, tenant)
    updated = threads.update_title(
        tenant.tenant_id, thread_id, title, user_id=user_id, is_admin=is_admin
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="thread not found")
    return updated


@router.delete("/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: str, tenant: Tenant, threads: Threads, http_request: Request) -> None:
    user_id, is_admin = _thread_scope(http_request, tenant)
    if not threads.thread_exists(tenant.tenant_id, thread_id, user_id=user_id, is_admin=is_admin):
        if user_id is not None:
            raise HTTPException(status_code=404, detail="thread not found")
        return
    threads.delete_thread(tenant.tenant_id, thread_id, user_id=user_id, is_admin=is_admin)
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
    user_id, is_admin = _thread_scope(http_request, tenant)
    if not threads.thread_exists(tenant.tenant_id, thread_id, user_id=user_id, is_admin=is_admin):
        if user_id is not None:
            raise HTTPException(status_code=404, detail="thread not found")
        return
    threads.delete_messages_from(
        tenant.tenant_id, thread_id, message_id, user_id=user_id, is_admin=is_admin
    )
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
        question, level, force_agentic, manual_heavy = _resolve_question_and_mode(request)
        if request.target_user_message_id is not None:
            raise HTTPException(
                status_code=400,
                detail="target_user_message_id retries are supported on /chat/stream",
            )
        tenant_id = tenant.tenant_id
        user_id, is_admin = _thread_scope(http_request, tenant)
        history = request.history
        if request.thread_id and not request.incognito:
            history = _load_thread(
                threads,
                tenant_id,
                request.thread_id,
                question,
                user_id=user_id,
                is_admin=is_admin,
            )
            if not history:  # first turn: give the thread a short LLM title
                _maybe_title_thread(
                    http_request,
                    threads,
                    tenant_id,
                    request.thread_id,
                    question,
                    user_id=user_id,
                    is_admin=is_admin,
                )
        raw_history = list(history)
        if request.thread_id and not request.incognito:
            history = _history_for_level(
                level,
                http_request,
                threads,
                tenant_id,
                request.thread_id,
                history,
                user_id=user_id,
                is_admin=is_admin,
            )

        read_mem = _memory_read_enabled(request) and not request.incognito
        learning_toggle = _memory_write_enabled(request)
        explicit_text, saved_sources = _save_explicit_command(
            http_request,
            tenant_id,
            memory_principal(tenant),
            question,
            request.thread_id,
            incognito=request.incognito,
        )
        recalled: list[MemorySource] = []
        answer_language = _auto_answer_language(request, question)
        streak = rejection_streak(question, raw_history)
        has_prior_assistant = any(t.role == "assistant" for t in raw_history)
        bypass_structured = (
            level == "agentic" and (force_agentic or "agent_mode" in request.model_fields_set)
        ) or (has_prior_assistant and is_rejection_feedback(question))
        settings = http_request.app.state.settings
        turn_judge_budget = JudgeCallBudget(
            int(getattr(settings, "chat_aggregate_judge_max_calls", 12))
        )
        structured = (
            None
            if bypass_structured
            else _try_structured(
                question,
                http_request,
                tenant_id,
                history,
                answer_language,
                judge_budget=turn_judge_budget,
            )
        )
        structured_steps: list[TraceStep] | None = None
        agentic_ran: list[bool] = []
        agentic_budget = _manual_agentic_budget(settings) if manual_heavy else None
        exclude_ids: list[str] = []
        feedback_notes: list[str] = []
        if streak >= 1:
            feedback_notes.append(question)
            if request.thread_id and not request.incognito:
                exclude_ids = _recent_assistant_doc_ids(
                    threads.get_messages(
                        tenant_id, request.thread_id, user_id=user_id, is_admin=is_admin
                    )
                )
        pipeline_failed = False
        done_origin: str | None = None
        if structured is not None:
            structured_steps = _structured_trace_steps(structured)
            origin = "structured"
            answer = structured.model_copy(
                update={
                    "memories": recalled,
                    "saved_memories": saved_sources,
                    "answer_origin": origin,
                }
            )
        else:
            origin = None
            recall_fn = _recall_fn_for(
                http_request, tenant_id, memory_principal(tenant), read_mem, recalled
            )

            def _tracking_events(ev_iter: Iterator[ChatEvent]) -> Iterator[ChatEvent]:
                nonlocal pipeline_failed, done_origin
                for ev in ev_iter:
                    if ev.type == "error":
                        pipeline_failed = True
                    elif ev.type == "done" and ev.answer_origin is not None:
                        done_origin = ev.answer_origin
                    yield ev

            answer = drain_answer(
                _tracking_events(
                    _level_events(
                        level,
                        request,
                        http_request,
                        tenant_id,
                        question,
                        history,
                        recall_fn,
                        agentic_budget=agentic_budget,
                        exclude_document_ids=exclude_ids,
                        feedback_notes=feedback_notes,
                        agentic_ran=agentic_ran,
                        judge_budget=turn_judge_budget,
                    )
                )
            )
            origin = done_origin or (
                "document_rag" if (answer.grounded and answer.citations) else None
            )
            answer = answer.model_copy(
                update={
                    "memories": list(recalled),
                    "saved_memories": saved_sources,
                    "answer_origin": origin,
                }
            )
        effective_agent_mode = (
            "structured" if structured is not None else ("agentic" if agentic_ran else level)
        )
        persisted: ChatMessage | None = None
        if request.thread_id and not request.incognito:
            persisted = threads.append_message(
                tenant_id,
                request.thread_id,
                "assistant",
                answer.answer,
                citations=answer.citations,
                ranking=answer.ranking,
                metrics=answer.metrics,
                steps=structured_steps,
                memories=list(recalled),
                agent_mode=effective_agent_mode,
                grounded=answer.grounded,
                learning_status="pending" if learning_toggle else "disabled",
                answer_origin=origin,
                user_id=user_id,
                is_admin=is_admin,
            )
        msg_id, final_ls, final_origin = _post_persist_learning(
            http_request,
            threads,
            tenant,
            thread_user_id=user_id,
            is_admin=is_admin,
            persisted=persisted,
            thread_id=request.thread_id,
            question=question,
            answer_text=answer.answer,
            grounded=answer.grounded,
            answer_origin=origin,
            citations=list(answer.citations),
            explicit_text=explicit_text,
            saved_sources=saved_sources,
            learning_enabled=learning_toggle,
            incognito=request.incognito,
            failed=pipeline_failed,
            answer_language=answer_language,
        )
        return answer.model_copy(
            update={
                "message_id": msg_id,
                "learning_status": final_ls,
                "answer_origin": final_origin,
            }
        )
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
        question, level, force_agentic, manual_heavy = _resolve_question_and_mode(request)
        tenant_id = tenant.tenant_id
        user_id, is_admin = _thread_scope(http_request, tenant)
        is_retry = request.target_user_message_id is not None
        target_assistant_id: str | None = None
        raw_history: list[ChatTurn]
        feedback_notes: list[str] = []
        exclude_doc_ids: list[str] = []

        if is_retry:
            if not request.thread_id or request.incognito:
                raise HTTPException(
                    status_code=400,
                    detail="target_user_message_id requires thread_id and non-incognito chat",
                )
            if not threads.thread_exists(
                tenant_id, request.thread_id, user_id=user_id, is_admin=is_admin
            ):
                raise HTTPException(status_code=404, detail="thread not found")
            msgs = threads.get_messages(
                tenant_id, request.thread_id, user_id=user_id, is_admin=is_admin
            )
            idx = next(
                (
                    i
                    for i, m in enumerate(msgs)
                    if m.id == request.target_user_message_id and m.role == "user"
                ),
                None,
            )
            if idx is None:
                raise HTTPException(status_code=404, detail="target user message not found")
            question = msgs[idx].content
            raw_history = [ChatTurn(role=m.role, content=m.content) for m in msgs[:idx]]
            target_assistant_id = (
                msgs[idx + 1].id
                if idx + 1 < len(msgs) and msgs[idx + 1].role == "assistant"
                else None
            )
            feedback_notes = [
                " ".join(m.content.split())[:300]
                for m in msgs[:idx]
                if m.role == "user" and is_rejection_feedback(m.content)
            ][-6:]
            exclude_doc_ids = _recent_assistant_doc_ids(msgs[:idx])
            history = _history_for_level(
                level,
                http_request,
                threads,
                tenant_id,
                request.thread_id,
                raw_history,
                user_id=user_id,
                is_admin=is_admin,
                persist_summary=False,
            )
        else:
            history = request.history
            if request.thread_id and not request.incognito:
                history = _load_thread(
                    threads,
                    tenant_id,
                    request.thread_id,
                    question,
                    user_id=user_id,
                    is_admin=is_admin,
                )
                if not history:  # first turn: give the thread a short LLM title
                    _maybe_title_thread(
                        http_request,
                        threads,
                        tenant_id,
                        request.thread_id,
                        question,
                        user_id=user_id,
                        is_admin=is_admin,
                    )
            raw_history = list(history)
            streak = rejection_streak(question, raw_history)
            if streak >= 1:
                feedback_notes = [question]
                if request.thread_id and not request.incognito:
                    exclude_doc_ids = _recent_assistant_doc_ids(
                        threads.get_messages(
                            tenant_id, request.thread_id, user_id=user_id, is_admin=is_admin
                        )
                    )
            if request.thread_id and not request.incognito:
                history = _history_for_level(
                    level,
                    http_request,
                    threads,
                    tenant_id,
                    request.thread_id,
                    history,
                    user_id=user_id,
                    is_admin=is_admin,
                )

        prior_has_assistant = any(t.role == "assistant" for t in raw_history)
        streak = rejection_streak(question, raw_history)
        bypass_structured = (
            (level == "agentic" and (force_agentic or "agent_mode" in request.model_fields_set))
            or is_retry
            or (prior_has_assistant and is_rejection_feedback(question))
        )
        read_mem = _memory_read_enabled(request) and not request.incognito
        learning_toggle = _memory_write_enabled(request)
        explicit_text: str | None = None
        saved_sources: list[MemorySource] = []
        if not is_retry:
            explicit_text, saved_sources = _save_explicit_command(
                http_request,
                tenant_id,
                memory_principal(tenant),
                question,
                request.thread_id,
                incognito=request.incognito,
            )
        captured_memories: list[MemorySource] = []
        recall_fn = _recall_fn_for(
            http_request, tenant_id, memory_principal(tenant), read_mem, captured_memories
        )
        answer_language = _auto_answer_language(request, question)
        settings = http_request.app.state.settings
        turn_judge_budget = JudgeCallBudget(
            int(getattr(settings, "chat_aggregate_judge_max_calls", 12))
        )
        structured = (
            None
            if bypass_structured
            else _try_structured(
                question,
                http_request,
                tenant_id,
                history,
                answer_language,
                judge_budget=turn_judge_budget,
            )
        )
        agentic_budget = _manual_agentic_budget(settings) if manual_heavy else None
        meta_agent_mode = (
            "structured" if structured is not None else (level if level != "auto" else None)
        )

        def events() -> Generator[str, None, None]:
            try:
                parts: list[str] = []
                reason_parts: list[str] = []
                citations: list[Citation] = []
                ranking: list[RankedChunk] = []
                steps: list[TraceStep] = []
                metrics: TurnMetrics | None = None
                memory_event_sent = False
                grounded = False
                failed = False
                stream_done_origin: str | None = None
                agentic_ran: list[bool] = []
                if structured is not None:
                    yield _sse(ChatEvent(type="meta", agent_mode=meta_agent_mode))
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
                    parts.append(structured.answer)
                    citations = structured.citations
                    grounded = structured.grounded
                else:
                    try:
                        for event in _level_events(
                            level,
                            request,
                            http_request,
                            tenant_id,
                            question,
                            history,
                            recall_fn,
                            agentic_budget=agentic_budget,
                            exclude_document_ids=exclude_doc_ids,
                            feedback_notes=feedback_notes,
                            agentic_ran=agentic_ran,
                            judge_budget=turn_judge_budget,
                        ):
                            if event.type == "done":
                                grounded = event.grounded
                                if event.answer_origin is not None:
                                    stream_done_origin = event.answer_origin
                                continue
                            if event.type == "error":
                                failed = True
                            if not memory_event_sent and event.type in (
                                "token",
                                "reasoning",
                                "sources",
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
                            if (
                                event.type == "meta"
                                and event.agent_mode is None
                                and meta_agent_mode is not None
                            ):
                                event = event.model_copy(update={"agent_mode": meta_agent_mode})
                            # step_start/step_progress stream live only; each step is
                            # persisted once on its `step` completion.
                            yield _sse(event)
                    except Exception:  # noqa: BLE001 - mid-stream failure must close SSE cleanly
                        failed = True
                        logger.warning("chat stream pipeline failed mid-turn", exc_info=True)
                        yield _sse(
                            ChatEvent(
                                type="error",
                                message="The answer could not be completed (provider error).",
                            )
                        )

                effective_agent_mode = (
                    "structured"
                    if structured is not None
                    else ("agentic" if agentic_ran else level)
                )
                if not memory_event_sent:
                    yield _sse(
                        ChatEvent(
                            type="memory",
                            memories=list(captured_memories),
                            saved_memories=saved_sources,
                        )
                    )
                answer_text = "".join(parts).strip()
                origin = (
                    "structured"
                    if structured is not None
                    else (
                        stream_done_origin or ("document_rag" if (grounded and citations) else None)
                    )
                )
                # Persist BEFORE emitting final done so a disconnect right after done never loses
                # a completed answer; failed/aborted/empty retries never clobber the prior answer.
                persisted: ChatMessage | None = None
                if not failed and answer_text and request.thread_id and not request.incognito:
                    persist_kw: dict[str, Any] = {
                        "content": answer_text,
                        "reasoning": "".join(reason_parts).strip(),
                        "citations": citations,
                        "ranking": ranking,
                        "metrics": metrics,
                        "steps": steps,
                        "memories": list(captured_memories),
                        "agent_mode": effective_agent_mode,
                        "grounded": grounded,
                        "learning_status": "pending" if learning_toggle else "disabled",
                        "answer_origin": origin,
                        "user_id": user_id,
                        "is_admin": is_admin,
                    }
                    replaced: ChatMessage | None = None
                    if is_retry and target_assistant_id is not None:
                        replaced = threads.replace_message_with_version(
                            tenant_id,
                            request.thread_id,
                            target_assistant_id,
                            **persist_kw,
                        )
                    if replaced is not None:
                        persisted = replaced
                    else:
                        persisted = threads.append_message(
                            tenant_id, request.thread_id, "assistant", **persist_kw
                        )
                msg_id, final_ls, final_origin = _post_persist_learning(
                    http_request,
                    threads,
                    tenant,
                    thread_user_id=user_id,
                    is_admin=is_admin,
                    persisted=persisted,
                    thread_id=request.thread_id,
                    question=question,
                    answer_text=answer_text,
                    grounded=grounded,
                    answer_origin=origin,
                    citations=list(citations),
                    explicit_text=explicit_text,
                    saved_sources=saved_sources,
                    learning_enabled=learning_toggle,
                    incognito=request.incognito,
                    failed=failed or not bool(answer_text),
                    is_retry=is_retry,
                    answer_language=answer_language,
                )
                yield _sse(
                    ChatEvent(
                        type="done",
                        grounded=grounded if (not failed and answer_text) else False,
                        agent_mode=effective_agent_mode,
                        message_id=msg_id,
                        learning_status=final_ls,
                        answer_origin=final_origin,
                    )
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
