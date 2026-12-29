"""Level 1 Quick pipeline (#942, #944): multilingual understand, parallel search, 1 answer."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

from doktok_contracts.ports import ChatModelProvider, GraphRetriever, Retriever
from doktok_contracts.schemas import (
    ChatEvent,
    ChatTurn,
    GraphRetrieval,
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
    multi_query_search,
    parse_search_plan,
)
from doktok_core.rag.capabilities import match_capability, now_local

_UNDERSTAND_PROMPT = SEARCH_PLAN_PROMPT


@dataclass(frozen=True)
class QuickQueryPlan:
    standalone: str
    search_phrases: list[str]
    entities: list[str]
    filters: QueryFilters | None
    search_queries: list[str] = field(default_factory=list)

    def retrieval_queries(self, max_queries: int = 6) -> list[str]:
        out: list[str] = []
        for q in [self.standalone, *self.search_queries]:
            v = q.strip()
            if v and v not in out:
                out.append(v)
            if len(out) >= max_queries:
                break
        return out or [self.standalone]


def parse_quick_understanding(raw: str, question: str) -> QuickQueryPlan:
    p = parse_search_plan(raw, question)
    return QuickQueryPlan(
        standalone=p.standalone,
        search_phrases=p.search_phrases or [question],
        entities=p.entities,
        filters=p.filters,
        search_queries=p.search_queries,
    )


def _safe_hits(fn: Callable[[], list[SearchHit]]) -> list[SearchHit]:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - one failed retrieval channel never kills the others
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
    except Exception:  # noqa: BLE001 - memory recall best-effort
        return []


def run_quick_stream(
    tenant_id: str,
    question: str,
    *,
    understand_model: ChatModelProvider,
    answer_model: ChatModelProvider,
    retriever: Retriever,
    fts_search: Callable[[Sequence[str], int, QueryFilters | None], list[SearchHit]] | None = None,
    graph_retriever: GraphRetriever | None = None,
    recall_memories: Callable[[str], Sequence[str]] | None = None,
    history: Sequence[ChatTurn] = (),
    limit: int = 10,
    reasoning: bool | None = False,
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

    u_s = tr.begin("understand", "Understanding & translating query", input_summary=question)
    yield step_start_event(u_s)
    base_prompt = _UNDERSTAND_PROMPT.format(
        question=question, history=format_history_labeled(history, max_turns=4)
    )
    prompt = build_understand_prompt(base_prompt, hints, asr_alternatives)
    try:
        raw = understand_model.complete(prompt)
    except Exception:  # noqa: BLE001 - understanding degrades to original query
        raw = ""
    u_usage = get_usage(understand_model)
    plan = parse_quick_understanding(raw, question)
    det_s, det_ph, det_q, det_ent, det_applied = apply_deterministic_plan_fixes(
        plan.standalone, plan.search_phrases, plan.search_queries, list(plan.entities or []), hints
    )
    llm_applied = applied_hint_fixes(det_s, det_ent, hints)
    applied = {
        k: v for k, v in llm_applied.items() if not any(k in rk.split() for rk in det_applied)
    }
    applied.update(det_applied)
    tok_fix, prot_extra = resolve_entity_link(entity_linker, question, det_ent)
    prot_all = {**(hints.protected_exact if hints else {}), **prot_extra}
    if tok_fix or prot_all:
        det_s, det_ph, det_q, det_ent, link_applied = apply_post_llm_entity_fixes(
            det_s, det_ph, det_q, det_ent, tok_fix, prot_all, question
        )
        for k, v in link_applied.items():
            applied.setdefault(k, v)
    if applied:
        det_ent = clean_entities_for_applied_fixes(det_ent, applied)
    plan = replace(
        plan,
        standalone=det_s,
        search_phrases=det_ph,
        search_queries=det_q,
        entities=det_ent,
    )
    summary = f"Terms: {', '.join(plan.search_phrases[1:4]) or 'original'}"
    if applied:
        fixes_text = ", ".join(f"{k} → {v}" for k, v in applied.items())
        summary += f" (Corpus ASR fix: {fixes_text})"
    elif hints is not None and hints.hint_count:
        summary += (
            f" (Corpus ASR hints: {hints.hint_count})"
            if hints.hint_count
            else " (Corpus ASR hints: attested words)"
        )
    yield step_event(
        tr.end(
            u_s,
            usage=u_usage,
            output_summary=summary,
        )
    )

    rewritten = plan.standalone if plan.standalone != question else None
    yield ChatEvent(type="meta", rewritten_query=rewritten, filters=plan.filters)

    r_s = tr.begin(
        "retrieve", "Searching documents, graph and memory", input_summary=plan.standalone
    )
    yield step_start_event(r_s)
    kag_text = " ".join([plan.standalone, *plan.entities, *plan.search_phrases[:8]]).strip()

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_primary = pool.submit(
            multi_query_search,
            retriever,
            tenant_id,
            plan.retrieval_queries(),
            per_query_limit=max(limit * 2, 20),
            cap=max(48, limit * 5),
            filters=plan.filters,
        )
        f_fts = pool.submit(
            _safe_hits,
            (
                (lambda: fts_search(plan.search_phrases, max(limit * 2, 16), plan.filters))
                if fts_search is not None
                else (lambda: [])
            ),
        )
        f_graph = pool.submit(_safe_graph, graph_retriever, tenant_id, kag_text, limit)
        f_mem = pool.submit(_safe_memories, recall_memories, plan.standalone or question)

        primary = f_primary.result()
        fts_hits = f_fts.result()
        g_res = f_graph.result()
        memories = f_mem.result()

    groups: list[Sequence[SearchHit]] = [primary, g_res.hits]
    weights: list[float] = [1.0, 0.8]
    if fts_hits:
        groups.append(fts_hits)
        weights.append(1.0)
    merged = merge_candidate_hits(groups, weights=weights, cap=max(36, limit * 4))
    triples = list(g_res.triples)
    hits = ensure_graph_provenance_hits(merged[:limit], triples)
    relevance = relevance_map(hits)
    ranking = build_ranking(hits, merged, relevance)

    yield step_event(
        tr.end(
            r_s,
            hit_count=len(hits),
            output_summary=(
                f"{len(hits)} passages, {len(triples)} relations, {len(memories)} memories"
            ),
        )
    )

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
    extra = f"Standalone search query: {plan.standalone}" if plan.standalone != question else ""
    prompt = build_answer_prompt(
        question,
        hits,
        triples,
        memories=memories,
        history=history,
        concise=True,
        extra_context=extra,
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


def run_quick(
    tenant_id: str,
    question: str,
    *,
    understand_model: ChatModelProvider,
    answer_model: ChatModelProvider,
    retriever: Retriever,
    fts_search: Callable[[Sequence[str], int, QueryFilters | None], list[SearchHit]] | None = None,
    graph_retriever: GraphRetriever | None = None,
    recall_memories: Callable[[str], Sequence[str]] | None = None,
    history: Sequence[ChatTurn] = (),
    limit: int = 10,
    reasoning: bool | None = False,
    answer_language: str | None = None,
    corpus_hints_provider: Callable[[str, Sequence[str]], CorpusHints | None] | None = None,
    entity_linker: EntityLinker | None = None,
    asr_alternatives: Sequence[str] = (),
) -> RagAnswer:
    return drain_answer(
        run_quick_stream(
            tenant_id,
            question,
            understand_model=understand_model,
            answer_model=answer_model,
            retriever=retriever,
            fts_search=fts_search,
            graph_retriever=graph_retriever,
            recall_memories=recall_memories,
            history=history,
            limit=limit,
            reasoning=reasoning,
            answer_language=answer_language,
            corpus_hints_provider=corpus_hints_provider,
            entity_linker=entity_linker,
            asr_alternatives=asr_alternatives,
        )
    )
