from __future__ import annotations

from datetime import datetime

from doktok_contracts.media import LlmUsage
from doktok_core.agent.trace import (
    TraceTimer,
    step,
    step_event,
    step_progress_event,
    step_start_event,
)


def test_begin_and_end_share_id_and_carry_usage_tokens_and_duration() -> None:
    tr = TraceTimer()
    start = tr.begin(
        "retrieve",
        "Searching your documents",
        detail="ctx",
        role="researcher",
        input_summary="query: rent",
    )
    assert start.status == "running"
    assert start.id
    assert start.at is not None
    datetime.fromisoformat(start.at)
    assert start.input_summary == "query: rent"

    done = tr.end(
        start,
        status="done",
        output_summary="24 hits",
        usage=LlmUsage(prompt_tokens=120, answer_tokens=30, reasoning_tokens=10, estimated=True),
        hit_count=24,
    )
    assert done.id == start.id
    assert done.kind == "retrieve"
    assert done.role == "researcher"
    assert done.at == start.at
    assert done.status == "done"
    assert isinstance(done.duration_ms, int) and done.duration_ms >= 0
    assert done.input_tokens == 120
    assert done.output_tokens == 40  # answer + reasoning tokens
    assert done.tokens_estimated is True
    assert done.hit_count == 24
    assert done.output_summary == "24 hits"
    assert done.detail == "ctx"  # preserved from start when not overridden


def test_end_without_usage_leaves_tokens_none_and_clamps_summaries_to_600() -> None:
    tr = TraceTimer()
    start = tr.begin("compose", "Composing", input_summary="x" * 700)
    done = tr.end(start, output_summary="y" * 900)
    assert start.input_summary is not None and len(start.input_summary) <= 600
    assert done.input_summary is not None and len(done.input_summary) <= 600
    assert done.output_summary is not None and len(done.output_summary) <= 600
    assert done.input_tokens is None
    assert done.output_tokens is None


def test_end_failed_status_supported() -> None:
    tr = TraceTimer()
    start = tr.begin("tool", "Running tool")
    done = tr.end(start, status="failed", output_summary="timeout")
    assert done.status == "failed"
    assert done.id == start.id


def test_step_event_helpers_build_expected_chat_event_types() -> None:
    tr = TraceTimer()
    s = tr.begin("compose", "Composing the answer")
    se = step_start_event(s)
    assert se.type == "step_start"
    assert se.delta == "Composing the answer"
    assert se.trace_step is s

    de = step_event(tr.end(s))
    assert de.type == "step"
    assert de.trace_step is not None and de.trace_step.status == "done"

    pe = step_progress_event(s.id, "draft chunk")
    assert pe.type == "step_progress"
    assert pe.step_id == s.id
    assert pe.delta == "draft chunk"


def test_legacy_step_factory_assigns_id_and_done_default_status() -> None:
    s = step("plan", "Plan")
    assert s.id and s.status == "done"
