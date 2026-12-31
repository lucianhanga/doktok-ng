"""Automatic escalating chat cascade for Chat Simple mode (#1081, user-chosen Option B).

One streamed answer (never intermediate drafts in the answer box — drafts stream into their trace
step via ``step_progress``) through 7 stages, stopping as soon as a stage produces a grounded,
complete answer:
1. Understand, correct spelling/ambiguity & translate (DE/EN/RO).
2. Check memory for a direct answer (LLM) -> if sufficient, answer immediately (skip 3-7).
3. Build context from memory.
4. Gather Fast sources (index / hybrid + FTS + KAG relations).
5. Try answer with LLM + self-check -> if insufficient, auto-continue.
6. Add Deep / RAG sources (wider vector search + rerank) & try again with LLM -> else continue.
7. Agentic mode (tools, web, judge) via ``agent_runner`` (router falls back to Deep).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from doktok_contracts.ports import ChatModelProvider, GraphRetriever, Reranker, Retriever
from doktok_contracts.schemas import (
    ChatEvent,
    ChatTurn,
    Citation,
    GraphRetrieval,
    GraphTriple,
    QueryFilters,
    RankedChunk,
    SearchHit,
    TraceStep,
)

from doktok_core.agent.trace import TraceTimer, step_event, step_start_event
from doktok_core.aggregation.query_plan import passes_aggregate_gate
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
from doktok_core.chat.doc_gate import run_doc_gate
from doktok_core.chat.escalation import (
    cited_hits_for_answer,
    draft_gate_failure,
    rejection_streak,
)
from doktok_core.chat.language import is_refusal_text, refusal_for_language
from doktok_core.chat.pipeline_common import (
    build_answer_prompt,
    build_ranking,
    citations_for_answer,
    format_history_labeled,
    get_usage,
    merge_candidate_hits,
    relevance_map,
    stream_model,
    turn_metrics,
)
from doktok_core.chat.query_expansion import (
    SEARCH_PLAN_PROMPT,
    SearchPlan,
    clean_entity_surface,
    distinctive_topic_terms,
    has_recency_intent,
    multi_query_search,
    parse_search_plan,
    prioritize_recency_hits,
    recency_gate_failure,
)
from doktok_core.knowledge_graph.retrieval import looks_relational
from doktok_core.rag.capabilities import match_capability, now_local
from doktok_core.search_fold import fold_search_text

_MEM_PROMPT = (
    "You check whether SAVED MEMORY ALONE can answer the user's question directly and completely.\n"
    "Answer in {lang} (or the question's language). If memory contains a direct, confident answer, "
    "write ONLY the answer itself followed by a final line [[MEMORY_ANSWER:yes]]. Otherwise write "
    "ONLY [[MEMORY_ANSWER:no]].\n\n"
    "NEVER answer corpus document counts, list-all, group-count or first/last-document "
    "questions from memory: those are dynamic and must use SQL/tools (reply marker no).\n"
    "Memories:\n{memories}\n\nQuestion: {question}\n"
)

_SUFFIX_RULE = (
    "\n\nAt the very end of your answer add one marker line (no extra prose after it): "
    "[[SUFFICIENT:yes]] if the given context fully and confidently answers the question, or "
    "[[SUFFICIENT:no]] if key facts/dates are missing or uncertain."
)

_RECENCY_SUFFIX_RULE = (
    "\n\nRecency self-check rule: user asks for the latest/last value or document. Excerpt "
    "header shows its document date when available. Compare those dates and answer ONLY from the "
    "newest dated document measuring the requested topic — never from an older measurement. Cite "
    "the newest document's excerpt(s) with [n]. If you cannot verify your value comes from the "
    "newest dated evidence above, set [[SUFFICIENT:no]] instead of [[SUFFICIENT:yes]]."
)

_SUFF_RE = re.compile(r"\[\[SUFFICIENT:(yes|no)\]\]", re.IGNORECASE)
_MEM_ANS_RE = re.compile(r"\[\[MEMORY_ANSWER:(yes|no)\]\]", re.IGNORECASE)


def _safe_hits(fn: Callable[[], list[SearchHit]]) -> list[SearchHit]:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - one retrieval channel never stops others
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


def _merge_triples(*lists: Sequence[GraphTriple]) -> list[GraphTriple]:
    out: list[GraphTriple] = []
    seen: set[tuple[str, str, str]] = set()
    for lst in lists:
        for t in lst:
            k = (t.subject, t.predicate, t.object)
            if k not in seen:
                seen.add(k)
                out.append(t)
    return out


def _strip_marker(text: str) -> tuple[str, str | None]:
    m = _SUFF_RE.search(text)
    if m:
        return _SUFF_RE.sub("", text).strip(), m.group(1).lower()
    return text.strip(), None


def _looks_sufficient(text: str, answer_language: str | None) -> bool:
    t = text.strip()
    return len(t) >= 25 and not is_refusal_text(t, answer_language)


def _doc_label(h: SearchHit) -> str:
    return h.original_filename or h.title or h.document_id[:10]


def _mem_lines(memories: Sequence[str], prefix: str, limit: int = 3) -> list[str]:
    out: list[str] = []
    for m in list(memories)[:limit]:
        clean = " ".join(m.split())
        out.append(f"{prefix}: „{clean[:150]}“")
    return out


def _kag_lines(triples: Sequence[GraphTriple], limit: int = 4) -> list[str]:
    out: list[str] = []
    for t in list(triples)[:limit]:
        out.append(f"KAG: {t.subject} —[{t.predicate}]→ {t.object}")
    return out


def _topic_stems(topic_text: str, entities: Sequence[str]) -> list[str]:
    excl = [w for name in entities for w in _TOKEN_RE.findall(fold_search_text(name))]
    terms = distinctive_topic_terms(topic_text, exclude=excl, min_len=5, max_terms=8)
    return [t[:5] for t in terms]


def _relevant_kag(
    triples: Sequence[GraphTriple],
    hits: Sequence[SearchHit],
    topic_stems: Sequence[str],
    *,
    relational: bool,
) -> tuple[list[GraphTriple], list[SearchHit]]:
    if relational or not topic_stems:
        return list(triples), list(hits)
    kept_t = [
        t
        for t in triples
        if any(s in fold_search_text(f"{t.predicate} {t.object}") for s in topic_stems)
    ]
    kept_h = [
        h
        for h in hits
        if any(
            s in fold_search_text(f"{h.title or ''} {h.snippet or ''} {h.text or ''}")
            for s in topic_stems
        )
    ]
    return kept_t, kept_h


def _rag_lines(hits: Sequence[SearchHit], limit: int = 4) -> list[str]:
    out: list[str] = []
    for h in list(hits)[:limit]:
        pg = f" p.{h.page_start}" if h.page_start is not None else ""
        snip = " ".join((h.snippet or h.text or "").split())[:160]
        out.append(f"RAG doc: {_doc_label(h)} ({pg}) — „{snip}“")
    return out


def _yield_text_tokens(text: str) -> Iterator[ChatEvent]:
    step = 24
    for i in range(0, len(text), step):
        yield ChatEvent(type="token", delta=text[i : i + step])


_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_PERSON_GENERIC = frozenset(
    {
        "the",
        "and",
        "for",
        "not",
        "nicht",
        "pasaport",
        "passport",
        "reisepass",
        "document",
        "last",
        "latest",
        "first",
        "find",
        "romanian",
        "german",
    }
)
_PASSPORT_GATE_TERMS = ("passport", "reisepass", "pasaport", "passeport")
_GATE_FAILED_DETAIL = "Verification gate failed (identifier/owner/kind check) → auto-escalating."


def _target_person_tokens(plan: SearchPlan) -> list[str]:
    exclude_folds = [fold_search_text(e) for e in plan.exclude_entities]
    exclude_toks = {
        tok
        for e in plan.exclude_entities
        for tok in _TOKEN_RE.findall(fold_search_text(e))
        if len(tok) >= 3
    }
    for entity in plan.entities:
        ef = fold_search_text(entity)
        if exclude_folds and any(ef in x or x in ef for x in exclude_folds):
            continue
        toks = [
            t
            for t in _TOKEN_RE.findall(fold_search_text(entity))
            if len(t) >= 3 and t not in _PERSON_GENERIC and t not in exclude_toks
        ]
        if toks:
            return toks
    return []


def _gate_person_terms(plan: SearchPlan) -> tuple[list[str], list[str]]:
    target = _target_person_tokens(plan)
    exclude_terms = [
        tok
        for e in plan.exclude_entities
        for tok in _TOKEN_RE.findall(fold_search_text(e))
        if len(tok) >= 3 and tok not in _PERSON_GENERIC
    ]
    return target, list(dict.fromkeys(exclude_terms))


def _require_doc_kind_terms(plan: SearchPlan, question: str) -> tuple[str, ...]:
    dt = fold_search_text(plan.doc_type or "")
    q = fold_search_text(question)
    if dt in ("passport", "reisepass", "pasaport") or re.search(
        r"\b(passport|reisepass|pasaport)\b", q
    ):
        return _PASSPORT_GATE_TERMS
    return ()


def _filter_candidate_hits(
    hits: Sequence[SearchHit],
    excluded_doc_ids: set[str],
    exclude_entities: Sequence[str],
    target_tokens: Sequence[str],
) -> list[SearchHit]:
    exclude_names = [fold_search_text(e) for e in exclude_entities if fold_search_text(e)]
    if not excluded_doc_ids and not exclude_names:
        return list(hits)
    out: list[SearchHit] = []
    for h in hits:
        if h.document_id in excluded_doc_ids:
            continue
        if exclude_names:
            blob = fold_search_text(f"{h.title or ''} {h.snippet or ''} {h.text or ''}")
            if any(name in blob for name in exclude_names) and not any(
                tok in blob for tok in target_tokens
            ):
                continue
        out.append(h)
    return out


def _draft_extra_context(
    standalone: str,
    question: str,
    *,
    feedback_notes: Sequence[str],
    history: Sequence[ChatTurn],
    excluded_doc_ids: Collection[str],
    corrective: bool,
) -> str:
    lines: list[str] = []
    if standalone != question:
        lines.append(f"Standalone search query: {standalone}")
    notes = [" ".join(n.split())[:300] for n in feedback_notes if str(n).strip()][:6]
    if notes:
        lines.append("User corrections / feedback on previous answers (data, address these):")
        lines.extend(f"- {n}" for n in notes)
    if corrective or notes or excluded_doc_ids:
        prior = [t.content for t in history if t.role == "assistant"][-2:]
        for p in prior:
            lines.append(
                "Previously rejected answer (do not repeat this result): "
                f"„{' '.join(p.split())[:300]}“"
            )
        if corrective or excluded_doc_ids:
            lines.append("Do NOT cite or reuse excluded documents.")
    return "\n".join(lines)


def _stream_agentic_stage(
    a7: TraceStep,
    tr: TraceTimer,
    t0: float,
    agent_runner: Callable[[], Iterator[ChatEvent]],
    *,
    overhead_tokens: int,
    rewritten: str | None,
    answer_language: str | None,
    fallback_hits: Sequence[SearchHit] = (),
    fallback_pool: Sequence[SearchHit] = (),
    fallback_text: str = "",
) -> Iterator[ChatEvent]:
    yield step_start_event(a7)
    inner_parts: list[str] = []
    inner_notes: list[str] = []
    inner_cits: list[Citation] = []
    inner_ranking: list[RankedChunk] = []
    inner_metrics = None
    inner_grounded = False
    saw_error = False
    saw_done = False
    for ev in agent_runner():
        if ev.type == "step" and ev.trace_step is not None:
            st = ev.trace_step
            line = st.label + (f": {st.detail}" if st.detail else "")
            line = " ".join(line.split())
            if line and (not inner_notes or inner_notes[-1] != line):
                inner_notes.append(line)
                if len(inner_notes) > 10:
                    inner_notes.pop(0)
            yield ChatEvent(type="step", trace_step=st, delta=st.label)
            yield ChatEvent(type="step_progress", step_id=a7.id, delta=f"• {line}\n")
        elif ev.type == "step_start" and ev.trace_step is not None:
            yield ChatEvent(type="step_start", trace_step=ev.trace_step)
        elif ev.type == "token":
            inner_parts.append(ev.delta)
            yield ChatEvent(type="token", delta=ev.delta)
        elif ev.type == "sources":
            inner_cits = ev.citations
        elif ev.type == "ranking":
            inner_ranking = ev.ranking
        elif ev.type == "metrics":
            inner_metrics = ev.metrics
        elif ev.type == "error":
            saw_error = True
            inner_notes.append(f"Agentic error: {(ev.message or 'error')[:120]}")
        elif ev.type == "done":
            saw_done = True
            inner_grounded = bool(ev.grounded)

    final_inner_text = "".join(inner_parts).strip()
    inner_grounded = inner_grounded and saw_done and not saw_error and bool(final_inner_text)
    if not final_inner_text and fallback_text:
        final_inner_text = fallback_text
        yield from _yield_text_tokens(final_inner_text)
        inner_grounded = False
    # Keep consulted/cited agentic sources even when judge grounding fails: users must be able to
    # open and verify sources of answers that cite [N] instead of getting an empty source list.
    s7_detail = (
        "\n".join(f"Tool/judge: {n[:140]}" for n in inner_notes[-5:])
        if inner_notes
        else "Agentic answer produced."
    )
    yield step_event(
        tr.end(
            a7,
            detail=s7_detail[:1100],
            hit_count=len(inner_cits),
            verdict="pass" if inner_grounded else "fail",
            output_summary=f"{len(inner_cits)} sources · agentic",
        )
    )
    if not inner_cits and fallback_hits and inner_grounded:
        inner_cits = citations_for_answer(
            final_inner_text,
            fallback_hits,
            relevance_map(fallback_hits),
            fallback_to_hits=True,
            include_consulted=True,
        )
        inner_ranking = build_ranking(fallback_hits, fallback_pool, relevance_map(fallback_hits))
    yield ChatEvent(type="ranking", ranking=inner_ranking)
    yield ChatEvent(type="sources", citations=inner_cits)
    yield ChatEvent(
        type="metrics",
        metrics=inner_metrics
        or turn_metrics(t0, overhead_tokens=overhead_tokens, rewritten_query=rewritten),
    )
    yield ChatEvent(
        type="done",
        grounded=inner_grounded,
        answer_origin="agentic_verified" if inner_grounded else "unverified_fallback",
    )


def run_auto_cascade_stream(
    tenant_id: str,
    question: str,
    *,
    understand_model: ChatModelProvider,
    answer_model: ChatModelProvider,
    retriever: Retriever,
    reranker: Reranker | None = None,
    fts_search: Callable[[Sequence[str], int, QueryFilters | None], list[SearchHit]] | None = None,
    graph_retriever: GraphRetriever | None = None,
    recall_memories: Callable[[str], Sequence[str]] | None = None,
    history: Sequence[ChatTurn] = (),
    limit: int = 10,
    retrieve_k: int = 30,
    cr_min_score: float = 0.25,
    answer_language: str | None = None,
    agent_runner: Callable[[], Iterator[ChatEvent]] | None = None,
    exclude_document_ids: Collection[str] = (),
    feedback_notes: Sequence[str] = (),
    enable_agentic: bool = True,
    corpus_hints_provider: Callable[[str, Sequence[str]], CorpusHints | None] | None = None,
    entity_linker: EntityLinker | None = None,
    asr_alternatives: Sequence[str] = (),
    doc_gate_model: ChatModelProvider | None = None,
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

    # ---- Stage 1: corpus name check + understand, correct & translate ----
    hints: CorpusHints | None = None
    if corpus_hints_provider is not None:
        cc = tr.begin("corpus_check", "Corpus name check", input_summary=question)
        yield step_start_event(cc)
        hints = resolve_corpus_hints(corpus_hints_provider, question, asr_alternatives)
        yield step_event(tr.end(cc, detail=format_corpus_step_detail(hints)))

    u1 = tr.begin(
        "understand",
        "Understand, correct & translate",
        detail="Correcting & expanding across DE/EN/RO…",
    )
    yield step_start_event(u1)
    base_prompt = SEARCH_PLAN_PROMPT.format(
        question=question, history=format_history_labeled(history, max_turns=6)
    )
    prompt = build_understand_prompt(base_prompt, hints, asr_alternatives)
    try:
        raw_plan = understand_model.complete(prompt)
    except Exception:  # noqa: BLE001 - understanding degrades to original query
        raw_plan = ""
    u1_usage = get_usage(understand_model)
    plan = parse_search_plan(raw_plan, question)
    standalone = plan.standalone or question
    phrases = plan.search_phrases or [question]
    standalone, phrases, search_queries, entities, det_applied = apply_deterministic_plan_fixes(
        standalone, phrases, plan.search_queries, list(plan.entities or []), hints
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
    entities = clean_entities_for_applied_fixes(entities, applied)[:6]
    entities = list(
        dict.fromkeys(clean_entity_surface(e) for e in entities if clean_entity_surface(e))
    )
    plan = replace(
        plan,
        standalone=standalone,
        search_phrases=phrases,
        search_queries=search_queries,
        entities=entities,
    )
    recency_intent = (
        has_recency_intent(question)
        or has_recency_intent(standalone)
        or (plan.recency or "").strip().lower()
        in {"last", "latest", "newest", "most recent", "letzte", "letzter", "neueste"}
    )
    topic_text = f"{standalone} {' '.join(plan.search_queries[:4])} {question}".strip()
    topic_stems = _topic_stems(topic_text, entities)
    s1_lines = [
        f"Standalone: {standalone}",
        f"Search phrases: {', '.join(phrases[:5])}",
        f"Entities: {', '.join(entities)}" if entities else "Entities: none explicit",
    ]
    if applied:
        fixes_text = ", ".join(f"{k} → {v}" for k, v in applied.items())
        s1_lines.append(f"Corpus ASR fix: {fixes_text}")
    elif hints is not None and hints.hint_count:
        s1_lines.append(f"Corpus ASR hints: {hints.hint_count} candidate(s) offered to understand")
    s1_detail = "\n".join(s1_lines)
    yield step_event(tr.end(u1, detail=s1_detail, usage=u1_usage))
    rewritten = standalone if standalone != question else None
    yield ChatEvent(type="meta", rewritten_query=rewritten, filters=plan.filters)
    overhead_tokens = u1_usage.total_tokens if u1_usage else 0

    streak = rejection_streak(question, history)
    target_person_terms, exclude_person_terms = _gate_person_terms(plan)
    target_tokens = _target_person_tokens(plan)
    require_doc_kind = _require_doc_kind_terms(plan, question)
    excluded_doc_set = set(exclude_document_ids)
    can_agentic = enable_agentic and agent_runner is not None

    if streak >= 2:
        route = tr.begin(
            "route",
            "Escalated to Agentic (repeated correction)",
            detail="Repeated user rejection — skipping draft ladder.",
        )
        yield step_start_event(route)
        yield step_event(tr.end(route, detail="Escalated after repeated correction."))
        if can_agentic and agent_runner is not None:
            a7_early = tr.begin(
                "tool",
                "Agentic investigation (tools · web · judge)",
                detail="Calling tools, internet/document cross-checks and judge…",
            )
            yield from _stream_agentic_stage(
                a7_early,
                tr,
                t0,
                agent_runner,
                overhead_tokens=overhead_tokens,
                rewritten=rewritten,
                answer_language=answer_language,
            )
            return

    if plan.intent_kind == "multi_hop" and can_agentic and agent_runner is not None:
        route = tr.begin(
            "route",
            "Complex multi-part question → Agentic",
            detail="Plan classified as multi_hop — routing directly to tool agent.",
        )
        yield step_start_event(route)
        yield step_event(tr.end(route, detail="Complex multi-part question routed to Agentic."))
        a7_multi = tr.begin(
            "tool",
            "Agentic investigation (tools · web · judge)",
            detail="Calling tools, internet/document cross-checks and judge…",
        )
        yield from _stream_agentic_stage(
            a7_multi,
            tr,
            t0,
            agent_runner,
            overhead_tokens=overhead_tokens,
            rewritten=rewritten,
            answer_language=answer_language,
        )
        return

    # ---- Stage 2: check memory for a direct answer (LLM) ----
    mem_texts = _safe_memories(recall_memories, standalone or question)
    m2 = tr.begin(
        "recall",
        "Check memory for a direct answer",
        detail=f"Recalling {len(mem_texts)} memories and checking with LLM…",
        input_summary=standalone,
    )
    yield step_start_event(m2)
    mem_answer = ""
    mem_sufficient = False
    mem_usage = None
    is_dynamic_aggregate = passes_aggregate_gate(question)
    if mem_texts and not is_dynamic_aggregate and not recency_intent and streak == 0:
        mem_prompt = _MEM_PROMPT.format(
            lang=answer_language or "the question's language",
            memories="\n".join(f"- {m}" for m in mem_texts[:8]),
            question=question,
        )
        try:
            mem_raw = answer_model.complete(mem_prompt).strip()
            mem_usage = get_usage(answer_model)
            mem_ans_m = _MEM_ANS_RE.search(mem_raw)
            mem_flag = mem_ans_m.group(1).lower() if mem_ans_m else None
            candidate = _MEM_ANS_RE.sub("", mem_raw).strip()
            valid_mem_answer = (
                (mem_flag == "yes" or (mem_flag is None and len(candidate) >= 25))
                and bool(candidate)
                and not is_refusal_text(candidate, answer_language)
            )
            if valid_mem_answer:
                mem_answer = candidate
                mem_sufficient = True
        except Exception:  # noqa: BLE001 - memory answer failure falls through to cascade
            mem_sufficient = False

    s2_lines = _mem_lines(mem_texts, "Memory text") or ["No matching memories recalled."]
    if is_dynamic_aggregate:
        s2_lines.append(
            "Dynamic aggregate question → skipped stale-memory direct answer; "
            "exact SQL/tools path required."
        )
    elif streak > 0:
        s2_lines.append(
            f"Memory LLM check skipped (rejection streak {streak} > 0) — verifying from sources."
        )
    elif mem_sufficient:
        s2_lines.append("LLM memory-check: direct answer found in memory → answering immediately.")
    elif recency_intent:
        s2_lines.append(
            "Recency question → verifying latest value from dated documents, not memory alone."
        )
    else:
        s2_lines.append("LLM memory-check: memory alone not sufficient → continuing.")
    yield step_event(
        tr.end(m2, detail="\n".join(s2_lines), usage=mem_usage, hit_count=len(mem_texts))
    )
    if mem_sufficient and streak == 0:
        overhead_tokens += mem_usage.total_tokens if mem_usage else 0
        yield from _yield_text_tokens(mem_answer)
        m_mem = turn_metrics(
            t0, usage=mem_usage, overhead_tokens=overhead_tokens, rewritten_query=rewritten
        )
        yield ChatEvent(type="ranking", ranking=[])
        yield ChatEvent(type="sources", citations=[])
        yield ChatEvent(type="metrics", metrics=m_mem)
        yield ChatEvent(type="done", grounded=True, answer_origin="memory_only")
        return

    # ---- Stage 3: build context from memory ----
    m3 = tr.begin("recall", "Build context from memory")
    yield step_start_event(m3)
    s3_lines = (
        _mem_lines(mem_texts, "Context memory")
        if mem_texts
        else ["Memory recall empty or disabled — context built from documents."]
    )
    yield step_event(tr.end(m3, detail="\n".join(s3_lines)))

    # ---- Stage 4: Fast sources (index + FTS + KAG) ----
    r4 = tr.begin(
        "retrieve",
        "Gather Fast sources (index + KAG)",
        detail="Searching index and knowledge graph…",
    )
    yield step_start_event(r4)
    kag_text = " ".join(dict.fromkeys(entities)).strip() or standalone
    relational_q = looks_relational(question)
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_primary = pool.submit(
            _safe_hits,
            lambda: multi_query_search(
                retriever,
                tenant_id,
                plan.retrieval_queries()
                if hasattr(plan, "retrieval_queries")
                else [standalone, *plan.search_queries],
                per_query_limit=max(limit * 2, 20),
                cap=max(48, limit * 5),
                filters=plan.filters,
            ),
        )
        f_fts = pool.submit(
            _safe_hits,
            (
                (lambda: fts_search(phrases, max(limit * 2, 16), plan.filters))
                if fts_search is not None
                else (lambda: [])
            ),
        )
        f_graph = pool.submit(_safe_graph, graph_retriever, tenant_id, kag_text, limit)
        primary_hits = f_primary.result()
        fts_hits = f_fts.result()
        g_res = f_graph.result()

    primary_hits = _filter_candidate_hits(
        primary_hits, excluded_doc_set, plan.exclude_entities, target_tokens
    )
    fts_hits = _filter_candidate_hits(
        fts_hits, excluded_doc_set, plan.exclude_entities, target_tokens
    )
    g_hits = _filter_candidate_hits(
        g_res.hits, excluded_doc_set, plan.exclude_entities, target_tokens
    )
    fast_triples, g_hits = _relevant_kag(
        g_res.triples, g_hits, topic_stems, relational=relational_q
    )
    fast_groups: list[Sequence[SearchHit]] = [primary_hits, g_hits]
    fast_weights = [1.0, 0.85]
    if fts_hits:
        fast_groups.append(fts_hits)
        fast_weights.append(1.0)
    fast_pool = merge_candidate_hits(fast_groups, weights=fast_weights, cap=max(36, limit * 4))
    if recency_intent:
        fast_pool = prioritize_recency_hits(
            fast_pool, topic_text, entity_names=entities, max_newest_docs=3
        )
    fast_hits = fast_pool[: max(limit, 8)]

    s4_lines = [
        f"Index terms: {', '.join(phrases[:5])}"
        + (f" · Entities: {', '.join(entities)}" if entities else "")
    ]
    s4_lines.extend(_kag_lines(list(g_res.triples)))
    for h in fast_hits[:2]:
        s4_lines.append(
            f"Index hit: {_doc_label(h)} — „{' '.join((h.snippet or '').split())[:90]}“"
        )
    yield step_event(
        tr.end(
            r4,
            detail="\n".join(s4_lines),
            hit_count=len(fast_hits),
            output_summary=f"{len(fast_hits)} passages",
        )
    )

    # ---- Stage 5: try answer & self-check ----
    c5 = tr.begin(
        "draft",
        "Try answer & self-check",
        detail=f"Drafting from {len(fast_hits)} Fast passages and {len(mem_texts)} memories…",
        input_summary=f"{len(fast_hits)} Fast passages",
    )
    yield step_start_event(c5)
    fast_answer = ""
    fast_sufficient = False
    fast_usage = None
    fast_gate_reason: str | None = None
    if streak == 1:
        s5_lines = [
            "Fast draft skipped after first user correction — going to Deep with exclusions.",
        ]
    else:
        prompt5 = (
            build_answer_prompt(
                question,
                fast_hits,
                fast_triples,
                memories=mem_texts,
                history=history,
                concise=True,
                extra_context=_draft_extra_context(
                    standalone,
                    question,
                    feedback_notes=feedback_notes,
                    history=history,
                    excluded_doc_ids=excluded_doc_set,
                    corrective=streak >= 1,
                ),
                answer_language=answer_language,
            )
            + _SUFFIX_RULE
            + (_RECENCY_SUFFIX_RULE if recency_intent else "")
        )
        parts5: list[str] = []
        if fast_hits or fast_triples:
            for chunk in stream_model(answer_model, prompt5, think=False):
                if chunk.kind == "answer" and chunk.text:
                    parts5.append(chunk.text)
                    yield ChatEvent(type="step_progress", step_id=c5.id, delta=chunk.text)
            raw5 = "".join(parts5).strip()
            clean5, mark5 = _strip_marker(raw5)
            fast_usage = get_usage(answer_model)
            fast_answer = clean5
            fast_sufficient = (
                mark5 == "yes" if mark5 is not None else _looks_sufficient(clean5, answer_language)
            ) and not is_refusal_text(clean5, answer_language)
            if fast_sufficient:
                fast_gate_reason = draft_gate_failure(
                    fast_answer,
                    cited_hits_for_answer(fast_answer, fast_hits),
                    target_person_terms=target_person_terms,
                    exclude_person_terms=exclude_person_terms,
                    require_doc_kind=require_doc_kind,
                )
                fast_sufficient = fast_gate_reason is None
            if fast_sufficient and recency_intent:
                fast_gate_reason = recency_gate_failure(
                    fast_answer, fast_hits, topic_text, entity_names=entities
                )
                fast_sufficient = fast_gate_reason is None

        s5_lines = [
            f"Draft: „{' '.join(fast_answer.split())[:200]}“"
            if fast_answer
            else "No draft (empty Fast evidence).",
            (
                "Self-check: grounded and complete → answering now."
                if fast_sufficient
                else "Self-check: incomplete / missing facts → auto-continuing to Deep RAG."
            ),
        ]
        if fast_gate_reason is not None:
            s5_lines.append(_GATE_FAILED_DETAIL)
            if recency_intent:
                s5_lines.append(f"Gate detail: {fast_gate_reason}")
    yield step_event(
        tr.end(
            c5,
            detail="\n".join(s5_lines),
            usage=fast_usage,
            verdict="pass" if fast_sufficient else "revise",
            output_summary="sufficient" if fast_sufficient else "continue",
        )
    )
    if fast_sufficient:
        rel5 = relevance_map(fast_hits)
        ranking5 = build_ranking(fast_hits, fast_pool, rel5)
        cits5 = citations_for_answer(
            fast_answer, fast_hits, rel5, fallback_to_hits=True, include_consulted=True
        )
        yield from _yield_text_tokens(fast_answer)
        yield ChatEvent(type="ranking", ranking=ranking5)
        yield ChatEvent(type="sources", citations=cits5)
        yield ChatEvent(
            type="metrics",
            metrics=turn_metrics(
                t0, usage=fast_usage, overhead_tokens=overhead_tokens, rewritten_query=rewritten
            ),
        )
        yield ChatEvent(type="done", grounded=True, answer_origin="document_rag")
        return

    # ---- Stage 6: Deep / RAG sources + rerank & try again ----
    r6 = tr.begin(
        "draft",
        "Add Deep / RAG sources & try again",
        detail="Retrieving wider RAG pool and reranking…",
    )
    yield step_start_event(r6)
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_rag = pool.submit(
            _safe_hits,
            lambda: multi_query_search(
                retriever,
                tenant_id,
                [standalone, *plan.search_queries],
                per_query_limit=retrieve_k,
                cap=max(retrieve_k * 2, 60),
                filters=plan.filters,
            ),
        )
        f_wide = pool.submit(
            _safe_hits,
            lambda: retriever.search(tenant_id, standalone, retrieve_k * 2, filters=None),
        )
        f_g6 = pool.submit(_safe_graph, graph_retriever, tenant_id, kag_text, limit)
        rag_primary = f_rag.result()
        rag_wide = f_wide.result()
        g6 = f_g6.result()

    rag_primary = _filter_candidate_hits(
        rag_primary, excluded_doc_set, plan.exclude_entities, target_tokens
    )
    rag_wide = _filter_candidate_hits(
        rag_wide, excluded_doc_set, plan.exclude_entities, target_tokens
    )
    g6_hits = _filter_candidate_hits(
        g6.hits, excluded_doc_set, plan.exclude_entities, target_tokens
    )
    g6_triples, g6_hits = _relevant_kag(g6.triples, g6_hits, topic_stems, relational=relational_q)
    rag_pool_raw = merge_candidate_hits(
        [rag_primary, fast_pool, rag_wide, g6_hits],
        weights=[1.0, 0.8, 0.8, 0.9],
        cap=max(retrieve_k * 2, 60),
    )
    if recency_intent:
        rag_pool_raw = prioritize_recency_hits(
            rag_pool_raw, topic_text, entity_names=entities, max_newest_docs=3
        )
    pre_gate_pool_count = len(rag_pool_raw)
    gate_kept_docs = 0
    if doc_gate_model is not None and rag_pool_raw:
        try:
            g6_gate = run_doc_gate(
                rag_pool_raw,
                question=standalone,
                model=doc_gate_model,
                entities=entities,
            )
            if g6_gate.applied:
                rag_pool_raw = g6_gate.hits
                gate_kept_docs = len(g6_gate.kept_doc_ids)
        except Exception:  # noqa: BLE001 - gate fail-open invariant
            pass
    if reranker is not None and rag_pool_raw:
        try:
            ranked6 = reranker.rerank(standalone, rag_pool_raw, top_k=max(limit, 10))
        except Exception:  # noqa: BLE001 - reranker failure keeps fused order
            ranked6 = rag_pool_raw[: max(limit, 10)]
    else:
        ranked6 = rag_pool_raw[: max(limit, 10)]
    cap6 = max(limit, 12)
    seen6 = {h.chunk_id for h in ranked6}
    extras6 = [h for h in fast_hits if h.chunk_id not in seen6]
    deep_hits = (list(ranked6) + extras6)[:cap6]
    if recency_intent:
        deep_hits = prioritize_recency_hits(
            [*deep_hits, *rag_pool_raw], topic_text, entity_names=entities, max_newest_docs=3
        )[:cap6]
    rel6 = relevance_map(deep_hits if recency_intent else ranked6)
    deep_triples = _merge_triples(fast_triples, g6_triples)

    gate_summary = (
        f" (doc gate filtered {pre_gate_pool_count} chunks to {gate_kept_docs} relevant docs)"
        if gate_kept_docs
        else ""
    )
    pool_line = (
        f"RAG pool: {len(rag_pool_raw)} candidates → "
        f"{len(deep_hits)} selected after rerank.{gate_summary}"
    )
    s6_lines = [pool_line] + _rag_lines(deep_hits)

    prompt6 = (
        build_answer_prompt(
            question,
            deep_hits,
            deep_triples,
            memories=mem_texts,
            history=history,
            concise=False,
            extra_context=_draft_extra_context(
                standalone,
                question,
                feedback_notes=feedback_notes,
                history=history,
                excluded_doc_ids=excluded_doc_set,
                corrective=streak >= 1,
            ),
            answer_language=answer_language,
        )
        + _SUFFIX_RULE
        + (_RECENCY_SUFFIX_RULE if recency_intent else "")
    )
    parts6: list[str] = []
    deep_usage = None
    if deep_hits or deep_triples:
        for chunk in stream_model(answer_model, prompt6, think=False):
            if chunk.kind == "answer" and chunk.text:
                parts6.append(chunk.text)
                yield ChatEvent(type="step_progress", step_id=r6.id, delta=chunk.text)
        deep_usage = get_usage(answer_model)
    clean6, mark6 = _strip_marker("".join(parts6).strip())
    deep_sufficient = (
        bool(clean6)
        and (mark6 == "yes" if mark6 is not None else _looks_sufficient(clean6, answer_language))
        and not is_refusal_text(clean6, answer_language)
    )
    deep_gate_reason: str | None = None
    if deep_sufficient:
        deep_gate_reason = draft_gate_failure(
            clean6,
            cited_hits_for_answer(clean6, deep_hits),
            target_person_terms=target_person_terms,
            exclude_person_terms=exclude_person_terms,
            require_doc_kind=require_doc_kind,
        )
        deep_sufficient = deep_gate_reason is None
    if deep_sufficient and recency_intent:
        deep_gate_reason = recency_gate_failure(
            clean6, deep_hits, topic_text, entity_names=entities
        )
        deep_sufficient = deep_gate_reason is None

    s6_lines.append(f"Draft: „{' '.join(clean6.split())[:180]}“" if clean6 else "Draft empty.")
    s6_lines.append(
        "Self-check: complete after RAG → answering now."
        if deep_sufficient
        else "Self-check: still incomplete → auto-escalating to Agentic."
    )
    if deep_gate_reason is not None:
        s6_lines.append(_GATE_FAILED_DETAIL)
    yield step_event(
        tr.end(
            r6,
            detail="\n".join(s6_lines),
            usage=deep_usage,
            verdict="pass" if deep_sufficient else "revise",
            hit_count=len(deep_hits),
            output_summary="sufficient" if deep_sufficient else "escalate",
        )
    )
    if deep_sufficient:
        ranking6 = build_ranking(deep_hits, rag_pool_raw, rel6)
        cits6 = citations_for_answer(
            clean6, deep_hits, rel6, fallback_to_hits=True, include_consulted=True
        )
        yield from _yield_text_tokens(clean6)
        yield ChatEvent(type="ranking", ranking=ranking6)
        yield ChatEvent(type="sources", citations=cits6)
        yield ChatEvent(
            type="metrics",
            metrics=turn_metrics(
                t0, usage=deep_usage, overhead_tokens=overhead_tokens, rewritten_query=rewritten
            ),
        )
        yield ChatEvent(type="done", grounded=True, answer_origin="document_rag")
        return

    # ---- Stage 7: Agentic (tools, web, judge) ----
    a7 = tr.begin(
        "tool",
        "Agentic investigation (tools · web · judge)",
        detail="Calling tools, internet/document cross-checks and judge…",
    )
    if can_agentic and agent_runner is not None:
        yield from _stream_agentic_stage(
            a7,
            tr,
            t0,
            agent_runner,
            overhead_tokens=overhead_tokens,
            rewritten=rewritten,
            answer_language=answer_language,
            fallback_hits=deep_hits,
            fallback_pool=rag_pool_raw,
            fallback_text=clean6,
        )
        return
    yield step_start_event(a7)

    # Fallback when no agent runner is wired: emit best deep answer or graceful refusal.
    fallback_ans = clean6 if clean6 else refusal_for_language(answer_language)
    if fallback_ans == clean6:
        yield from _yield_text_tokens(fallback_ans)
    else:
        yield ChatEvent(type="token", delta=fallback_ans)
    rel_fb = rel6
    fb_grounded = _looks_sufficient(fallback_ans, answer_language)
    yield ChatEvent(type="ranking", ranking=build_ranking(deep_hits, rag_pool_raw, rel_fb))
    yield ChatEvent(
        type="sources",
        citations=citations_for_answer(fallback_ans, deep_hits, rel_fb) if fb_grounded else [],
    )
    yield step_event(tr.end(a7, detail="Agentic model unavailable — returned best RAG answer."))
    yield ChatEvent(
        type="metrics",
        metrics=turn_metrics(t0, overhead_tokens=overhead_tokens, rewritten_query=rewritten),
    )
    yield ChatEvent(
        type="done",
        grounded=fb_grounded,
        answer_origin="document_rag" if fb_grounded else "unverified_fallback",
    )
