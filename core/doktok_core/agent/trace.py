"""Reusable chronological activity-trace steps for chat (ADR-0022).

A single mechanism emitted by BOTH the single-agent loop and the multi-agent graph, so the UI
renders one consistent trace ("understanding → searching → knowledge graph → composing"). Each step
is a typed ``TraceStep`` (kind + human label); ``step_event`` wraps it as a ``ChatEvent`` (carrying
the label in ``delta`` too, for any legacy delta-only consumer).
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

from doktok_contracts.media import LlmUsage
from doktok_contracts.schemas import ChatEvent, TraceStep

_SUMMARY_LIMIT = 600


def _clamp(text: str) -> str:
    return (text or "").strip()[:_SUMMARY_LIMIT]


def _now() -> str:
    """ISO-8601 UTC timestamp for a trace step (the moment it is emitted)."""
    return datetime.now(UTC).isoformat()


# Tool name -> (kind, human label). Kind drives the per-step icon/colour in the UI.
_TOOL_TRACE: dict[str, tuple[str, str]] = {
    "retrieve_passages": ("retrieve", "Searching your documents"),
    "graph_lookup": ("graph", "Looking up the knowledge graph"),
    "count_documents": ("count", "Counting matching documents"),
    "aggregate_transactions": ("aggregate", "Adding up transactions"),
    "corpus_stats": ("stats", "Reading corpus statistics"),
    "list_categories": ("categories", "Listing categories"),
}


def _format_args(args: Mapping[str, object]) -> str:
    """Compact one-line summary of tool arguments for the activity trace (values truncated)."""
    parts: list[str] = []
    for key, value in args.items():
        text = str(value).strip()
        if not text:
            continue
        if len(text) > 40:
            text = text[:39] + "…"
        parts.append(f"{key}: {text}")
    return " · ".join(parts)


def tool_step(name: str, args: Mapping[str, object] | None = None) -> TraceStep:
    """The trace step for a tool call, with a human label per tool (fallback: ``Using <name>``).

    When ``args`` are given, a compact summary is put in ``detail`` so the activity timeline shows
    what each tool was called with (ToolIO parity with personalAI).
    """
    kind, label = _TOOL_TRACE.get(name, ("tool", f"Using {name}"))
    return TraceStep(kind=kind, label=label, detail=_format_args(args) if args else "", at=_now())


def step(
    kind: str,
    label: str,
    detail: str = "",
    *,
    role: str | None = None,
    verdict: str | None = None,
    attempt: int | None = None,
) -> TraceStep:
    """Create a typed trace step with an ISO-8601 UTC timestamp.

    ``role``/``verdict``/``attempt`` are the multi-agent enrichment fields (Phase 1 #495).
    Keyword-only; omit for single-agent steps to keep backward compatibility.
    """
    return TraceStep(
        kind=kind,
        label=label,
        detail=detail,
        at=_now(),
        role=role,
        verdict=verdict,
        attempt=attempt,
        id=uuid.uuid4().hex[:12],
    )


def step_event(trace_step: TraceStep) -> ChatEvent:
    return ChatEvent(type="step", delta=trace_step.label, trace_step=trace_step)


def step_start_event(trace_step: TraceStep) -> ChatEvent:
    """Live running-step announcement (`step_start`) — replaced by its `step` completion by `id`."""
    return ChatEvent(type="step_start", delta=trace_step.label, trace_step=trace_step)


def step_progress_event(step_id: str, delta: str) -> ChatEvent:
    """Streamed text chunk for a running step body (`step_progress`), keyed by step id."""
    return ChatEvent(type="step_progress", step_id=step_id, delta=delta)


class TraceTimer:
    """Per-run monotonic timer + id factory for live step lifecycles (#922).

    `begin` produces the `running` TraceStep (emitted via `step_start_event`); `end` produces the
    matching `done`/`failed` completion TraceStep (emitted via `step_event` as `type="step"`).
    """

    def __init__(self) -> None:
        self._t0: dict[str, float] = {}

    def begin(
        self,
        kind: str,
        label: str,
        *,
        detail: str = "",
        role: str | None = None,
        attempt: int | None = None,
        input_summary: str = "",
    ) -> TraceStep:
        sid = uuid.uuid4().hex[:12]
        self._t0[sid] = time.monotonic()
        return TraceStep(
            kind=kind,
            label=label,
            detail=detail,
            at=_now(),
            role=role,
            attempt=attempt,
            id=sid,
            status="running",
            input_summary=_clamp(input_summary),
        )

    def end(
        self,
        start: TraceStep,
        *,
        label: str | None = None,
        detail: str | None = None,
        status: str = "done",
        output_summary: str = "",
        usage: LlmUsage | None = None,
        hit_count: int | None = None,
        verdict: str | None = None,
    ) -> TraceStep:
        t0 = self._t0.pop(start.id, None)
        duration_ms = round((time.monotonic() - t0) * 1000) if t0 is not None else None
        return TraceStep(
            kind=start.kind,
            label=label if label is not None else start.label,
            detail=start.detail if detail is None else detail,
            at=start.at,
            role=start.role,
            verdict=verdict if verdict is not None else start.verdict,
            attempt=start.attempt,
            id=start.id,
            status=status,
            duration_ms=duration_ms,
            input_tokens=usage.prompt_tokens if usage is not None else None,
            output_tokens=(usage.answer_tokens + usage.reasoning_tokens)
            if usage is not None
            else None,
            tokens_estimated=usage.estimated if usage is not None else False,
            hit_count=hit_count,
            input_summary=start.input_summary,
            output_summary=_clamp(output_summary),
        )
