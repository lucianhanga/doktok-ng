"""The multi-agent chat graph (ADR-0022 Phase 2c): planner -> gather -> merge -> researcher ->
critic -> finalize, with a bounded critic->researcher revise loop.

LangGraph owns only the topology + typed state. Source selection is deterministic (the existing
cheap gates, no extra LLM call); ``gather`` runs the chosen tools through the gateway; ``merge``
fuses their citations by cross-source RRF; ``researcher`` is the Phase-2b single-agent loop grounded
on the merged evidence; ``critic`` does one verify pass and can ask for a single revision. The model
and gateway are doktok ports, called directly - langgraph never sees them as its own abstractions.
"""

from __future__ import annotations

import operator
import time
from collections.abc import Iterator, Sequence
from typing import Annotated, Any, TypedDict, cast

from doktok_contracts.media import AgentMessage, LlmUsage
from doktok_contracts.ports import ToolCallingChatModel
from doktok_contracts.schemas import (
    ChatEvent,
    ChatTurn,
    Citation,
    RagAnswer,
    TraceStep,
    TurnMetrics,
)
from doktok_core.agent import evidence_block, merge_evidence
from doktok_core.agent.loop import run_agent_stream
from doktok_core.agent.trace import TraceTimer, step_event, step_progress_event, step_start_event
from doktok_core.aggregation.counting import parse_count_intent
from doktok_core.knowledge_graph.retrieval import looks_relational
from doktok_core.tools.base import ToolGateway, ToolResult, ToolSpec
from langgraph.graph import END, START, StateGraph
from langgraph.types import StreamWriter

_MAX_ATTEMPTS = 2
_RETRIEVE_LIMIT = 8

# Human-readable labels for tool names used in the retrieval progress step.
_SOURCE_LABELS: dict[str, str] = {
    "retrieve_passages": "passages",
    "graph_lookup": "knowledge graph",
    "count_documents": "document count",
}

_CRITIC_PROMPT = (
    "You are reviewing an assistant's answer about the user's documents against the evidence it "
    "was given. If the answer is supported by the evidence and addresses the question, reply with "
    "exactly OK. Otherwise reply 'REVISE: <one sentence on what to fix>'. Reply with nothing "
    "else.\n\nQuestion: {question}\n\nEvidence:\n{evidence}\n\nAnswer:\n{answer}"
)


class _State(TypedDict, total=False):
    question: str
    tenant_id: str
    history: list[ChatTurn]
    evidence: list[Citation]
    evidence_text: str
    answer: str
    citations: list[Citation]
    grounded: bool
    attempts: int
    critique: str
    trace: Annotated[list[TraceStep], operator.add]


def _plan(question: str) -> list[tuple[str, dict[str, object]]]:
    """Deterministically choose the retrieval sources (no LLM): always the hybrid passages, plus a
    graph lookup for relational questions and a document count for count questions."""
    plan: list[tuple[str, dict[str, object]]] = [
        ("retrieve_passages", {"query": question, "limit": _RETRIEVE_LIMIT})
    ]
    if looks_relational(question):
        plan.append(("graph_lookup", {"question": question}))
    count_intent = parse_count_intent(question)
    if count_intent is not None:
        plan.append(
            ("count_documents", {"entity": count_intent.entity, "doc_type": count_intent.doc_type})
        )
    return plan


def gather_evidence(
    tenant_id: str, question: str, gateway: ToolGateway, *, limit: int = _RETRIEVE_LIMIT
) -> tuple[list[Citation], str, list[str]]:
    """Run the deterministic source plan through the gateway and RRF-merge the citations. Returns
    ``(merged_citations, evidence_text, source_names)``. Shared by the graph's gather node and the
    retrieve-only endpoint, so 'Explore' shows exactly what the agent would ground on."""
    plan = _plan(question)
    results: list[ToolResult] = [gateway.invoke(tenant_id, name, args) for name, args in plan]
    evidence = merge_evidence([r.citations for r in results if r.ok], limit=limit)
    summaries = "\n\n".join(r.as_message() for r in results if r.ok and r.summary)
    return evidence, summaries, [name for name, _ in plan]


def build_chat_graph(
    model: ToolCallingChatModel, gateway: ToolGateway, tool_specs: Sequence[ToolSpec]
) -> object:
    """Compile the LangGraph chat graph closed over the per-turn model + gateway + tool specs.

    Nodes declare a LangGraph ``StreamWriter`` and emit custom ``{"sse": ChatEvent}`` payloads at
    the moment work starts/finishes (plus ``{"usage": LlmUsage}`` per LLM node for turn totals),
    so ``run_graph_stream`` can stream steps, reasoning, and draft chunks LIVE while nodes run.
    State ``trace`` lists still return the completed steps for graph-state compatibility (#922).
    """

    def send_sse(writer: StreamWriter, ev: ChatEvent) -> None:
        writer({"sse": ev})

    def emit_done(writer: StreamWriter, s: TraceStep, trace: list[TraceStep]) -> TraceStep:
        send_sse(writer, step_event(s))
        trace.append(s)
        return s

    def planner(state: _State, writer: StreamWriter) -> _State:
        tr = TraceTimer()
        trace: list[TraceStep] = []
        emit_done(writer, tr.end(tr.begin("stage", "Planning")), trace)
        sources = _plan(state["question"])
        source_detail = ", ".join(n for n, _ in sources)
        ps = tr.begin(
            "plan", "Planning the approach", role="planner", input_summary=state["question"]
        )
        send_sse(writer, step_start_event(ps))
        pdone = tr.end(
            ps,
            detail=source_detail,
            output_summary=f"Selected tools: {source_detail}",
        )
        emit_done(writer, pdone, trace)
        return {"attempts": 0, "trace": trace}

    def gather(state: _State, writer: StreamWriter) -> _State:
        tr = TraceTimer()
        trace: list[TraceStep] = []
        emit_done(writer, tr.end(tr.begin("stage", "Gathering evidence")), trace)
        rs = tr.begin("retrieval", "Gathering evidence", input_summary=state["question"])
        send_sse(writer, step_start_event(rs))
        evidence, summaries, names = gather_evidence(
            state.get("tenant_id", ""), state["question"], gateway
        )
        hit_count = len(evidence)
        source_label = ", ".join(_SOURCE_LABELS.get(n, n) for n in names)
        rdone = tr.end(
            rs,
            label=f"Retrieved {hit_count} citations",
            detail=f"Sources: {source_label}",
            output_summary=f"{hit_count} citations from {source_label}",
            hit_count=hit_count,
        )
        emit_done(writer, rdone, trace)
        return {
            "evidence": evidence,
            "evidence_text": summaries,
            "trace": trace,
        }

    def researcher(state: _State, writer: StreamWriter) -> _State:
        question = state["question"]
        block = evidence_block(state.get("evidence", []))
        parts = [p for p in (state.get("evidence_text", ""), block) if p]
        critique = state.get("critique", "")
        if critique:
            parts.append(f"A reviewer asked you to revise: {critique}")
        grounding = [ChatTurn(role="system", content="\n\n".join(parts))] if parts else []
        history = [*grounding, *state.get("history", [])]
        attempt_num = state.get("attempts", 0) + 1

        tr = TraceTimer()
        trace: list[TraceStep] = []
        emit_done(writer, tr.end(tr.begin("stage", "Researching")), trace)
        pack_summary = (
            f"Evidence pack ({len(state.get('evidence', []))} items), attempt {attempt_num}"
        )
        ds = tr.begin(
            "draft",
            f"Draft {attempt_num}",
            role="researcher",
            attempt=attempt_num,
            input_summary=pack_summary,
        )
        send_sse(writer, step_start_event(ds))

        draft_parts: list[str] = []
        inner_citations: list[Citation] = []
        inner_grounded = False
        node_usage: LlmUsage | None = None
        for ev in run_agent_stream(
            state.get("tenant_id", ""),
            question,
            model=model,
            gateway=gateway,
            tool_specs=tool_specs,
            history=history,
        ):
            if (ev.type in ("step_start", "step") and ev.trace_step is not None) or (
                ev.type == "reasoning" and ev.delta
            ):
                send_sse(writer, ev)
            elif ev.type == "token" and ev.delta:
                draft_parts.append(ev.delta)
                send_sse(writer, step_progress_event(ds.id, ev.delta))
            elif ev.type == "sources":
                inner_citations = ev.citations
            elif ev.type == "metrics" and ev.metrics:
                m = ev.metrics
                node_usage = LlmUsage(
                    prompt_tokens=m.prompt_tokens,
                    answer_tokens=m.answer_tokens,
                    reasoning_tokens=m.reasoning_tokens,
                    estimated=m.estimated,
                )
            elif ev.type == "done":
                inner_grounded = ev.grounded

        draft_text = (
            "".join(draft_parts).strip() or "I could not find enough evidence to answer that."
        )
        if node_usage is not None:
            writer({"usage": node_usage})
        ddone = tr.end(ds, output_summary=f"{len(draft_text)} characters drafted")
        emit_done(writer, ddone, trace)
        citations = inner_citations or state.get("evidence", [])
        grounded = inner_grounded or bool(draft_text)
        return {
            "answer": draft_text,
            "citations": citations,
            "grounded": grounded,
            "attempts": attempt_num,
            "trace": trace,
        }

    def critic(state: _State, writer: StreamWriter) -> _State:
        prompt = _CRITIC_PROMPT.format(
            question=state["question"],
            evidence=evidence_block(state.get("evidence", [])) or "(none)",
            answer=state.get("answer", ""),
        )
        tr = TraceTimer()
        trace: list[TraceStep] = []
        emit_done(writer, tr.end(tr.begin("stage", "Reviewing")), trace)
        cs = tr.begin(
            "critique",
            "Reviewing the draft",
            role="critic",
            input_summary="Draft + cited evidence check",
        )
        send_sse(writer, step_start_event(cs))

        c_usage: LlmUsage | None = None
        verdict_text = ""
        stream_fn = getattr(model, "stream_reply", None)
        if stream_fn is not None:
            try:
                vparts: list[str] = []
                for chunk in stream_fn([AgentMessage(role="user", content=prompt)], think=None):
                    if chunk.kind == "reasoning":
                        send_sse(writer, ChatEvent(type="reasoning", delta=chunk.text))
                    else:
                        vparts.append(chunk.text)
                verdict_text = "".join(vparts).strip()
                get_usage = getattr(model, "get_last_usage", None)
                if get_usage is not None:
                    c_usage = get_usage()
            except Exception:  # noqa: BLE001 - fall back to blocking tool-call turn below
                if not verdict_text:
                    verdict_text = ""

        if not verdict_text:
            turn = model.chat_with_tools([AgentMessage(role="user", content=prompt)], [])
            verdict_text = turn.text.strip()
            c_usage = turn.usage if turn.usage is not None else c_usage

        ok = verdict_text.upper().startswith("OK")
        critique = "" if ok else verdict_text.removeprefix("REVISE:").strip()
        attempts = state.get("attempts", 0)
        if ok:
            verdict_val = "pass"
        elif attempts >= _MAX_ATTEMPTS:
            verdict_val = "fail"
        else:
            verdict_val = "revise"
        critique_label = "Answer passes review" if ok else f"Needs revision: {critique[:80]}"
        cdone = tr.end(
            cs,
            label=critique_label,
            detail="",
            output_summary=critique or "Answer supported by the evidence",
            usage=c_usage,
        )
        emit_done(writer, cdone, trace)
        if c_usage is not None:
            writer({"usage": c_usage})

        vs = tr.begin("verification", "Verification complete", role="verifier")
        send_sse(writer, step_start_event(vs))
        vdone = tr.end(vs, verdict=verdict_val, output_summary=f"verdict: {verdict_val}")
        emit_done(writer, vdone, trace)
        return {"critique": critique, "trace": trace}

    def _route_after_critic(state: _State) -> str:
        if state.get("critique") and state.get("attempts", 0) < _MAX_ATTEMPTS:
            return "researcher"
        return END

    def finalize(state: _State, writer: StreamWriter) -> _State:
        tr = TraceTimer()
        trace: list[TraceStep] = []
        emit_done(writer, tr.end(tr.begin("stage", "Finalizing")), trace)
        fdone = tr.end(tr.begin("finalize", "Answer ready"), output_summary="Answer ready")
        emit_done(writer, fdone, trace)
        return {"trace": trace}

    graph = StateGraph(_State)
    graph.add_node("planner", planner)
    graph.add_node("gather", gather)
    graph.add_node("researcher", researcher)
    graph.add_node("critic", critic)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "planner")
    graph.add_edge("planner", "gather")
    graph.add_edge("gather", "researcher")
    graph.add_edge("researcher", "critic")
    graph.add_conditional_edges(
        "critic", _route_after_critic, {"researcher": "researcher", END: "finalize"}
    )
    graph.add_edge("finalize", END)
    return graph.compile()


def run_graph_stream(
    tenant_id: str,
    question: str,
    *,
    model: ToolCallingChatModel,
    gateway: ToolGateway,
    tool_specs: Sequence[ToolSpec],
    history: Sequence[ChatTurn] = (),
) -> Iterator[ChatEvent]:
    """Stream graph progress LIVE via custom events, then metrics/token/sources/done.

    ``stream_mode=["custom", "updates"]`` yields ``(mode, payload)`` tuples: custom payloads carry
    step_start / step / step_progress / reasoning events and per-node LLM usage; updates carry final
    node state (answer/citations/grounded) without re-emitting its trace list (#922).
    """
    bound = _TenantGateway(gateway, tenant_id)
    compiled: Any = build_chat_graph(model, cast(ToolGateway, bound), tool_specs)
    t0 = time.monotonic()
    p_tok = a_tok = r_tok = 0
    any_est = False
    state: dict[str, Any] = {}
    for stream_kind, payload in compiled.stream(
        {"question": question, "history": list(history), "tenant_id": tenant_id, "attempts": 0},
        stream_mode=["custom", "updates"],
    ):
        if stream_kind == "custom" and isinstance(payload, dict):
            ev = payload.get("sse")
            if isinstance(ev, ChatEvent):
                yield ev
            u = payload.get("usage")
            if isinstance(u, LlmUsage):
                p_tok += u.prompt_tokens
                a_tok += u.answer_tokens
                r_tok += u.reasoning_tokens
                any_est = any_est or u.estimated
        elif stream_kind == "updates" and isinstance(payload, dict):
            for delta in payload.values():
                if isinstance(delta, dict):
                    state.update({k: v for k, v in delta.items() if k != "trace"})

    yield ChatEvent(
        type="metrics",
        metrics=TurnMetrics(
            prompt_tokens=p_tok,
            answer_tokens=a_tok,
            reasoning_tokens=r_tok,
            total_ms=round((time.monotonic() - t0) * 1000),
            estimated=any_est,
        ),
    )
    yield ChatEvent(type="token", delta=state.get("answer", ""))
    yield ChatEvent(type="sources", citations=state.get("citations") or state.get("evidence") or [])
    yield ChatEvent(type="done", grounded=bool(state.get("grounded")))


def run_graph(
    tenant_id: str,
    question: str,
    *,
    model: ToolCallingChatModel,
    gateway: ToolGateway,
    tool_specs: Sequence[ToolSpec],
    history: Sequence[ChatTurn] = (),
) -> RagAnswer:
    """Non-streaming: drain ``run_graph_stream`` into a RagAnswer (the JSON endpoint)."""
    answer_parts: list[str] = []
    citations: list[Citation] = []
    grounded = False
    metrics: TurnMetrics | None = None
    for event in run_graph_stream(
        tenant_id, question, model=model, gateway=gateway, tool_specs=tool_specs, history=history
    ):
        if event.type == "token":
            answer_parts.append(event.delta)
        elif event.type == "sources":
            citations = event.citations
        elif event.type == "metrics":
            metrics = event.metrics
        elif event.type == "done":
            grounded = event.grounded
    answer = "".join(answer_parts).strip()
    return RagAnswer(
        answer=answer or "I could not find enough evidence to answer that.",
        citations=citations,
        grounded=grounded,
        metrics=metrics,
    )


class _TenantGateway:
    """Binds a tenant id to a ToolGateway so the graph nodes can call ``invoke(name, args)`` without
    threading the tenant through LangGraph state into every node."""

    def __init__(self, gateway: ToolGateway, tenant_id: str) -> None:
        self._gateway = gateway
        self._tenant_id = tenant_id

    def invoke(self, _tenant: str, name: str, raw_args: dict[str, object]) -> ToolResult:
        return self._gateway.invoke(self._tenant_id, name, raw_args)
