"""Level 1 Quick pipeline (#942, #944): multilingual understand, parallel search, 1 answer."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date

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
from doktok_core.chat.pipeline_common import (
    REFUSAL,
    build_answer_prompt,
    build_ranking,
    citations_for_answer,
    drain_answer,
    format_history_labeled,
    get_usage,
    merge_candidate_hits,
    parse_first_json,
    relevance_map,
    stream_model,
    turn_metrics,
)
from doktok_core.rag.capabilities import match_capability, now_local

_UNDERSTAND_PROMPT = """Prepare a document-search plan. Reply with ONLY a JSON object (no prose):
{{"query": string, "terms_en": [string], "terms_de": [string], "terms_ro": [string],
  "entities": [string], "category": string|null,
  "date_from": "YYYY-MM-DD"|null, "date_to": "YYYY-MM-DD"|null}}
Rules:
- query: standalone search query in the user's original language (resolve follow-up references from
  conversation context; keep names, numbers and dates exact). Do not translate `query` itself.
- terms_en / terms_de / terms_ro: up to 4 short phrases or key synonyms in English, German and
  Romanian respectively for lexical search (keep proper nouns unchanged where appropriate).
- entities: names of people, orgs, places or entities for knowledge-graph lookup (original
  surface forms plus obvious translated names if known), max 8 strings.
- category / date_from / date_to: ONLY when user explicitly restricts to a category or date
  range; otherwise null (never invent filters).
- No markdown fences, no explanation.

Conversation:
{history}

Latest user message: {question}

JSON:"""


@dataclass(frozen=True)
class QuickQueryPlan:
    standalone: str
    search_phrases: list[str]
    entities: list[str]
    filters: QueryFilters | None


def _clean_str_list(value: object, max_items: int, max_words: int = 12) -> list[str]:
    out: list[str] = []
    if not isinstance(value, list):
        return out
    for item in value:
        if not isinstance(item, str):
            continue
        s = " ".join(item.strip().split())
        if s and len(s.split()) <= max_words and s not in out:
            out.append(s)
        if len(out) >= max_items:
            break
    return out


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def parse_quick_understanding(raw: str, question: str) -> QuickQueryPlan:
    data = parse_first_json(raw)
    if not isinstance(data, dict):
        return QuickQueryPlan(question, [question], [], None)
    raw_q = data.get("query")
    standalone = (raw_q.strip() if isinstance(raw_q, str) else "") or question

    phrases: list[str] = [standalone]
    for key in ("terms_en", "terms_de", "terms_ro"):
        for t in _clean_str_list(data.get(key), max_items=4, max_words=8):
            if t not in phrases:
                phrases.append(t)
    phrases = phrases[:16]

    entities = _clean_str_list(data.get("entities"), max_items=8, max_words=8)
    raw_cat = data.get("category")
    category = raw_cat.strip() if isinstance(raw_cat, str) and raw_cat.strip() else None
    date_from = _parse_date(data.get("date_from"))
    date_to = _parse_date(data.get("date_to"))
    filters = (
        QueryFilters(category=category, date_from=date_from, date_to=date_to)
        if (category or date_from or date_to)
        else None
    )
    return QuickQueryPlan(standalone, phrases, entities, filters)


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

    u_s = tr.begin("understand", "Understanding & translating query", input_summary=question)
    yield step_start_event(u_s)
    try:
        raw = understand_model.complete(
            _UNDERSTAND_PROMPT.format(
                question=question, history=format_history_labeled(history, max_turns=4)
            )
        )
    except Exception:  # noqa: BLE001 - understanding degrades to original query
        raw = ""
    u_usage = get_usage(understand_model)
    plan = parse_quick_understanding(raw, question)
    yield step_event(
        tr.end(
            u_s,
            usage=u_usage,
            output_summary=f"Terms: {', '.join(plan.search_phrases[1:4]) or 'original'}",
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
            _safe_hits,
            lambda: retriever.search(
                tenant_id, plan.standalone, max(limit * 3, 24), filters=plan.filters
            ),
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
    weights: list[float] = [1.0, 0.9]
    if fts_hits:
        groups.append(fts_hits)
        weights.append(0.6)
    merged = merge_candidate_hits(groups, weights=weights, cap=max(36, limit * 4))
    hits = merged[:limit]
    triples = list(g_res.triples)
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
        yield ChatEvent(type="token", delta=REFUSAL)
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
        answer = REFUSAL
        yield ChatEvent(type="token", delta=answer)
    yield step_event(
        tr.end(c_s, usage=get_usage(answer_model), output_summary=f"{len(answer)} characters")
    )

    grounded = bool(answer) and REFUSAL not in answer
    cits = citations_for_answer(answer, hits, relevance, fallback_to_hits=grounded)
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
        )
    )
