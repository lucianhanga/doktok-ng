"""Level 2 Deep pipeline (#942, #945): rewrite, RAG+KAG, rerank, CRAG-lite retry."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from doktok_contracts.ports import ChatModelProvider, GraphRetriever, Reranker, Retriever
from doktok_contracts.schemas import (
    ChatEvent,
    ChatTurn,
    GraphRetrieval,
    GraphTriple,
    QueryFilters,
    RagAnswer,
    SearchHit,
)

from doktok_core.agent.trace import TraceTimer, step_event, step_start_event
from doktok_core.chat.corpus_asr import (
    CorpusHints,
    EntityLinker,
    applied_hint_fixes,
    apply_deterministic_plan_fixes,
    apply_post_llm_entity_fixes,
    build_understand_prompt,
    clean_entities_for_applied_fixes,
    format_corpus_step_detail,
    resolve_corpus_hints,
    resolve_entity_link,
)
from doktok_core.chat.language import is_refusal_text, refusal_for_language
from doktok_core.chat.pipeline_common import (
    build_answer_prompt,
    build_ranking,
    citations_for_answer,
    drain_answer,
    ensure_graph_provenance_hits,
    format_history_labeled,
    get_usage,
    merge_candidate_hits,
    relevance_map,
    stream_model,
    turn_metrics,
)
from doktok_core.chat.query_expansion import (
    SEARCH_PLAN_PROMPT,
    clean_entity_surface,
    has_recency_intent,
    multi_query_search,
    parse_search_plan,
    prioritize_recency_hits,
)
from doktok_core.rag.capabilities import match_capability, now_local

_FOLLOWUP_RE = re.compile(
    r"(\b(it|that|this|they|he|she|then|also|what about|the same|davon|damit)\b"
    r"|și ce|\bceea\b|\bacesta\b|\baceasta\b|\brespectiv\b|\bdespre el\b|\bdespre ea\b)",
    re.IGNORECASE,
)

_REWRITE_PROMPT = SEARCH_PLAN_PROMPT


def needs_query_rewrite(question: str, history: Sequence[ChatTurn]) -> bool:
    user_turns = [t for t in history if t.role == "user"]
    q = question.strip()
    if not user_turns or not q:
        return False
    if len(user_turns) < 2 and len(q) >= 12 and not _FOLLOWUP_RE.search(q):
        return False
    if len(q) < 35:
        return True
    return bool(_FOLLOWUP_RE.search(q))


def _safe_hits(fn: Callable[[], list[SearchHit]]) -> list[SearchHit]:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - one failed channel never kills other channels
        return []


def _safe_graph(
    graph: GraphRetriever | None, tenant_id: str, text: str, limit: int
) -> GraphRetrieval:
    if graph is None:
        return GraphRetrieval()
    try:
        return graph.retrieve(tenant_id, text, limit=limit)
    except Exception:  # noqa: BLE001 - KAG is additive
        return GraphRetrieval()


def _safe_memories(fn: Callable[[str], Sequence[str]] | None, q: str) -> list[str]:
    if fn is None:
        return []
    try:
        return [str(m).strip() for m in fn(q) if str(m).strip()]
    except Exception:  # noqa: BLE001 - memory best-effort
        return []


def _weak_evidence(
    pool: Sequence[SearchHit], hits: Sequence[SearchHit], cr_min_score: float, has_triples: bool
) -> bool:
    if not pool or not hits:
        return True
    scores = [h.rerank_score for h in hits if h.rerank_score is not None]
    if scores:
        return max(scores) < 0.3
    vecs = [h.vector_score for h in pool[: max(len(hits), 8)] if h.vector_score is not None]
    if vecs and not has_triples:
        return max(vecs) < cr_min_score
    return False


def _merge_triples(*lists: Sequence[GraphTriple]) -> list[GraphTriple]:
    out: list[GraphTriple] = []
    seen: set[tuple[str, str, str, str | None]] = set()
    for lst in lists:
        for t in lst:
            k = (t.subject, t.predicate, t.object, t.chunk_id)
            if k not in seen:
                seen.add(k)
                out.append(t)
    return out


def run_deep_stream(
    tenant_id: str,
    question: str,
    *,
    understand_model: ChatModelProvider,
    answer_model: ChatModelProvider,
    retriever: Retriever,
    reranker: Reranker,
    fts_search: Callable[[Sequence[str], int, QueryFilters | None], list[SearchHit]] | None = None,
    graph_retriever: GraphRetriever | None = None,
    recall_memories: Callable[[str], Sequence[str]] | None = None,
    history: Sequence[ChatTurn] = (),
    limit: int = 10,
    reasoning: bool | None = None,
    retrieve_k: int = 30,
    cr_min_score: float = 0.25,
    answer_language: str | None = None,
    corpus_hints_provider: Callable[[str, Sequence[str]], CorpusHints | None] | None = None,
    entity_linker: EntityLinker | None = None,
    asr_alternatives: Sequence[str] = (),
) -> Iterator[ChatEvent]:
    question = question.strip()
    t0 = time.monotonic()
    tr = TraceTimer()

    direct = match_capability(question)
    if direct is not None:
        yield ChatEvent(type="meta")
        yield ChatEvent(type="token", delta=direct.answer(now_local()))
        yield ChatEvent(type="sources", citations=[])
        yield ChatEvent(type="done", grounded=True)
        return

    hints: CorpusHints | None = None
    if corpus_hints_provider is not None:
        cc = tr.begin("corpus_check", "Corpus name check", input_summary=question)
        yield step_start_event(cc)
        hints = resolve_corpus_hints(corpus_hints_provider, question, asr_alternatives)
        yield step_event(tr.end(cc, detail=format_corpus_step_detail(hints)))

    u_s = tr.begin("understand", "Understanding your question", input_summary=question)
    yield step_start_event(u_s)
    do_rewrite = needs_query_rewrite(question, history)
    base_prompt = _REWRITE_PROMPT.format(
        question=question, history=format_history_labeled(history, max_turns=6)
    )
    prompt = build_understand_prompt(base_prompt, hints, asr_alternatives)
    try:
        raw = understand_model.complete(prompt)
    except Exception:  # noqa: BLE001 - degrade to original query
        raw = ""
    u_usage = get_usage(understand_model)
    plan = parse_search_plan(raw, question)
    raw_standalone = plan.standalone or question
    standalone, phrases, search_queries, entities, det_applied = apply_deterministic_plan_fixes(
        raw_standalone,
        plan.search_phrases or [question],
        plan.search_queries,
        list(plan.entities or []),
        hints,
    )
    llm_applied = applied_hint_fixes(standalone, entities, hints)
    applied = {
        k: v for k, v in llm_applied.items() if not any(k in rk.split() for rk in det_applied)
    }
    applied.update(det_applied)
    tok_fix, prot_extra = resolve_entity_link(entity_linker, question, entities)
    prot_all = {**(hints.protected_exact if hints else {}), **prot_extra}
    if tok_fix or prot_all:
        standalone, phrases, search_queries, entities, link_applied = apply_post_llm_entity_fixes(
            standalone, phrases, search_queries, entities, tok_fix, prot_all, question
        )
        for k, v in link_applied.items():
            applied.setdefault(k, v)
    if applied:
        entities = clean_entities_for_applied_fixes(entities, applied)
    plan = replace(
        plan,
        standalone=standalone,
        search_phrases=phrases,
        search_queries=search_queries,
        entities=entities,
    )
    standalone = standalone if (do_rewrite or applied) else question
    phrases = plan.search_phrases or [question]
    filters = plan.filters
    clean_entities = [e for e in dict.fromkeys(clean_entity_surface(x) for x in plan.entities) if e]
    recency_intent = has_recency_intent(question) or has_recency_intent(standalone)
    topic_text = f"{standalone} {' '.join(plan.search_queries[:4])}"
    graph_seed = " ".join(clean_entities).strip() or standalone
    summary = (
        f"Standalone query: {standalone}"
        if standalone != question
        else "Self-contained question — multilingual terms added for search"
    )
    if applied:
        fixes_text = ", ".join(f"{k} → {v}" for k, v in applied.items())
        summary += f" (Corpus ASR fix: {fixes_text})"
    elif hints is not None and hints.hint_count:
        summary += (
            f" (Corpus ASR hints: {hints.hint_count})"
            if hints.hint_count
            else " (Corpus ASR hints: attested words)"
        )
    yield step_event(tr.end(u_s, usage=u_usage, output_summary=summary))
    rewritten = standalone if standalone != question else None
    yield ChatEvent(type="meta", rewritten_query=rewritten, filters=filters)

    r_s = tr.begin("retrieve", "Searching documents and knowledge graph", input_summary=standalone)
    yield step_start_event(r_s)

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_primary = pool.submit(
            lambda: multi_query_search(
                retriever,
                tenant_id,
                [standalone, *plan.search_queries],
                per_query_limit=retrieve_k,
                cap=max(retrieve_k * 2, 60),
                filters=filters,
            )
        )
        f_fts = pool.submit(
            _safe_hits,
            (
                (lambda: fts_search(phrases, max(limit * 2, 16), filters))
                if fts_search is not None
                else (lambda: [])
            ),
        )
        f_graph = pool.submit(
            _safe_graph,
            graph_retriever,
            tenant_id,
            graph_seed,
            limit,
        )
        f_mem = pool.submit(_safe_memories, recall_memories, standalone or question)
        primary = f_primary.result()
        fts_hits = f_fts.result()
        g_res = f_graph.result()
        memories = f_mem.result()

    groups: list[Sequence[SearchHit]] = [primary, g_res.hits]
    weights: list[float] = [1.0, 0.9]
    if fts_hits:
        groups.append(fts_hits)
        weights.append(1.0)
    merged_pool = merge_candidate_hits(groups, weights=weights, cap=max(retrieve_k * 2, 60))
    if recency_intent:
        merged_pool = prioritize_recency_hits(merged_pool, topic_text, entity_names=clean_entities)
    triples = list(g_res.triples)

    yield step_event(
        tr.end(r_s, hit_count=len(merged_pool), output_summary=f"{len(merged_pool)} candidates")
    )

    def _rerank(pool_hits: list[SearchHit]) -> list[SearchHit]:
        if not pool_hits:
            return []
        try:
            return reranker.rerank(standalone, pool_hits, top_k=limit)
        except Exception:  # noqa: BLE001 - reranker failure keeps candidate order
            return pool_hits[:limit]

    rr_s = tr.begin(
        "rerank", "Ranking passages by relevance", input_summary=f"{len(merged_pool)} candidates"
    )
    yield step_start_event(rr_s)
    hits = _rerank(merged_pool)
    relevance = relevance_map(hits)
    ranking = build_ranking(hits, merged_pool, relevance)
    yield step_event(
        tr.end(rr_s, hit_count=len(hits), output_summary=f"{len(hits)} passages selected")
    )

    if _weak_evidence(merged_pool, hits, cr_min_score, bool(triples)):
        b_s = tr.begin(
            "retrieve", "Broadening search (weak initial matches)", input_summary=standalone
        )
        yield step_start_event(b_s)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_wide = pool.submit(
                _safe_hits,
                lambda: retriever.search(tenant_id, standalone, retrieve_k * 2, filters=None),
            )
            f_g2 = pool.submit(_safe_graph, graph_retriever, tenant_id, graph_seed, limit)
            wide_hits = f_wide.result()
            g2 = f_g2.result()
        groups2: list[Sequence[SearchHit]] = [merged_pool, wide_hits, g2.hits]
        merged_pool = merge_candidate_hits(
            groups2, weights=[0.8, 1.0, 0.9], cap=max(retrieve_k * 2, 60)
        )
        triples = _merge_triples(triples, g2.triples)
        hits = _rerank(merged_pool)
        relevance = relevance_map(hits)
        ranking = build_ranking(hits, merged_pool, relevance)
        yield step_event(
            tr.end(
                b_s, hit_count=len(hits), output_summary=f"{len(hits)} passages after broadening"
            )
        )

    hits = ensure_graph_provenance_hits(hits, triples)
    relevance = relevance_map(hits)
    ranking = build_ranking(hits, merged_pool, relevance)
    overhead_tokens = u_usage.total_tokens if u_usage else 0
    if not hits and not triples:
        yield ChatEvent(type="token", delta=refusal_for_language(answer_language))
        yield ChatEvent(type="ranking", ranking=ranking)
        yield ChatEvent(type="sources", citations=[])
        yield ChatEvent(
            type="metrics",
            metrics=turn_metrics(
                t0,
                overhead_tokens=overhead_tokens,
                estimated=u_usage.estimated if u_usage else True,
                rewritten_query=rewritten,
            ),
        )
        yield ChatEvent(type="done", grounded=False)
        return

    c_s = tr.begin("compose", "Composing the answer", input_summary=f"{len(hits)} passages")
    yield step_start_event(c_s)
    prompt = build_answer_prompt(
        question,
        hits,
        triples,
        memories=memories,
        history=history,
        concise=False,
        answer_language=answer_language,
    )
    compose_start = time.monotonic()
    first_ts: float | None = None
    parts: list[str] = []
    for chunk in stream_model(answer_model, prompt, think=reasoning):
        if chunk.kind == "reasoning":
            yield ChatEvent(type="reasoning", delta=chunk.text)
        else:
            if first_ts is None:
                first_ts = time.monotonic()
            parts.append(chunk.text)
            yield ChatEvent(type="token", delta=chunk.text)
    end_ts = time.monotonic()
    answer = "".join(parts).strip()
    if not answer:
        answer = refusal_for_language(answer_language)
        yield ChatEvent(type="token", delta=answer)
    yield step_event(
        tr.end(c_s, usage=get_usage(answer_model), output_summary=f"{len(answer)} characters")
    )

    grounded = bool(answer) and not is_refusal_text(answer, answer_language)
    cits = citations_for_answer(
        answer, hits, relevance, fallback_to_hits=grounded, include_consulted=True
    )
    m = turn_metrics(
        t0,
        usage=get_usage(answer_model),
        overhead_tokens=overhead_tokens,
        reasoning_ms=round(((first_ts or end_ts) - compose_start) * 1000),
        answer_ms=round((end_ts - (first_ts or end_ts)) * 1000),
        rewritten_query=rewritten,
    )
    m.reused_previous_results = rewritten is not None
    yield ChatEvent(type="ranking", ranking=ranking)
    yield ChatEvent(type="sources", citations=cits if grounded else [])
    yield ChatEvent(type="metrics", metrics=m)
    yield ChatEvent(type="done", grounded=grounded)


def run_deep(
    tenant_id: str,
    question: str,
    *,
    understand_model: ChatModelProvider,
    answer_model: ChatModelProvider,
    retriever: Retriever,
    reranker: Reranker,
    fts_search: Callable[[Sequence[str], int, QueryFilters | None], list[SearchHit]] | None = None,
    graph_retriever: GraphRetriever | None = None,
    recall_memories: Callable[[str], Sequence[str]] | None = None,
    history: Sequence[ChatTurn] = (),
    limit: int = 10,
    reasoning: bool | None = None,
    retrieve_k: int = 30,
    cr_min_score: float = 0.25,
    answer_language: str | None = None,
    corpus_hints_provider: Callable[[str, Sequence[str]], CorpusHints | None] | None = None,
    entity_linker: EntityLinker | None = None,
    asr_alternatives: Sequence[str] = (),
) -> RagAnswer:
    return drain_answer(
        run_deep_stream(
            tenant_id,
            question,
            understand_model=understand_model,
            answer_model=answer_model,
            retriever=retriever,
            reranker=reranker,
            fts_search=fts_search,
            graph_retriever=graph_retriever,
            recall_memories=recall_memories,
            history=history,
            limit=limit,
            reasoning=reasoning,
            answer_language=answer_language,
            retrieve_k=retrieve_k,
            cr_min_score=cr_min_score,
            corpus_hints_provider=corpus_hints_provider,
            entity_linker=entity_linker,
            asr_alternatives=asr_alternatives,
        )
    )
