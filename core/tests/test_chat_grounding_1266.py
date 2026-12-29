"""Tests for #1266: agentic sources survive ungrounded judge verdict and quote check fixes."""

from __future__ import annotations

from collections.abc import Iterator

from doktok_contracts.schemas import ChatEvent, Citation, TraceStep
from doktok_core.agent.trace import TraceTimer
from doktok_core.chat.agentic_pai import (
    _judge_evidence_corpus,
    _judge_prompt,
    _judge_sources_text,
    _quote_supported,
)
from doktok_core.chat.auto_cascade import _stream_agentic_stage


def _cit(idx: int, doc_id: str) -> Citation:
    return Citation(
        index=idx,
        document_id=doc_id,
        chunk_id=f"{doc_id}-c{idx}",
        title="BahnTicket",
        original_filename="ticket.pdf",
        snippet="München Hbf ab 14:20 · Heidelberg Hbf an 17:16",
        page_start=1,
        page_end=1,
        source_kind="passage",
        cited=True,
    )


def test_quote_supported_allows_ellipsis_and_quotes_but_rejects_fabricated() -> None:
    corpus = (
        "[12] (ticket.pdf, p.1): Zugverbindung München Hbf ab 14:20 Uhr, "
        "umsteigen Stuttgart Hbf an 16:19 Uhr, weiter Stuttgart Hbf ab 16:35 Uhr, "
        "Ankunft Heidelberg Hbf an 17:16 Uhr."
    )
    assert _quote_supported("München Hbf … ab 14:20", corpus) is True
    assert _quote_supported("„ab 14:20“ … „Heidelberg Hbf an 17:16“", corpus) is True
    assert _quote_supported("ab 14:20 ... an 17:16", corpus) is True
    assert _quote_supported("Heidelberg ab 23:59", corpus) is False
    assert _quote_supported("ab 14:20 … Heidelberg ab 23:59", corpus) is False
    assert _quote_supported("", corpus) is False


def test_quote_corpus_is_exact_text_shown_to_judge() -> None:
    cits = [_cit(1, "d1"), _cit(12, "d12")]
    evidence = {1: cits[0].snippet, 12: "Umstieg Stuttgart Hbf ab 16:35 Uhr Richtung Heidelberg"}
    facts = ["Stuttgart Hbf ab 16:35 Uhr"]
    prompt = _judge_prompt("Wann Abfahrt?", "Abfahrt 16:35 [12]", cits, facts, evidence)
    sources_text = _judge_sources_text(
        sorted(cits, key=lambda c: (c.index != 12, c.index)), evidence
    )
    assert sources_text in prompt
    assert "Exact tool facts:\n- Stuttgart Hbf ab 16:35 Uhr" in prompt
    corpus = _judge_evidence_corpus(sorted(cits, key=lambda c: c.index), facts, evidence)
    assert "Umstieg Stuttgart Hbf ab 16:35 Uhr" in corpus


def test_stage7_real_chatevents_keep_citations_on_ungrounded() -> None:
    a7 = TraceStep(kind="tool", label="Agentic", status="running")
    tr = TraceTimer()
    cite = _cit(12, "doc-train-12")

    def fake_runner() -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="Daniel fährt um 14:20 ab [12].")
        yield ChatEvent(type="sources", citations=[cite])
        yield ChatEvent(type="done", grounded=False)

    emitted = list(
        _stream_agentic_stage(
            a7, tr, 0.0, fake_runner, overhead_tokens=0, rewritten=None, answer_language="de"
        )
    )
    src_events = [e for e in emitted if e.type == "sources"]
    done_events = [e for e in emitted if e.type == "done"]
    assert src_events and src_events[-1].citations == [cite]
    assert done_events and done_events[-1].grounded is False
