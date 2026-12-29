"""Guard the simple self-contained animated chat-steps HTML + glossary (offline, no network)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = ROOT / "docs" / "architecture" / "chat-pipelines-animated.html"


def test_animated_chat_html_is_fully_offline_and_self_contained() -> None:
    text = HTML.read_text(encoding="utf-8")
    assert text.rstrip().endswith("</html>")
    for forbidden in (
        "<script src=",
        'src="http://',
        "src='http://",
        'href="http://',
        "href='http://",
        "@import",
        "url(http",
        "fetch(",
        "XMLHttpRequest",
        "new WebSocket(",
    ):
        assert forbidden not in text, f"External/network dependency found: {forbidden}"


def test_animated_chat_html_has_inline_svg_steps_and_glossary_coverage() -> None:
    text = HTML.read_text(encoding="utf-8")
    assert "<svg " in text, "Expected inline SVG overview strip"
    assert "<details" in text or 'createElement("details")' in text, "Expected glossary accordions"
    # Core pipeline modes and real step labels from chat TraceSteps
    for required in (
        "Corpus name check",
        "Understand, correct & translate",
        "Check memory for a direct answer",
        "Gather Fast sources (index + KAG)",
        "Try answer & self-check",
        "Add Deep / RAG sources & try again",
        "Agentic investigation (tools · web · judge)",
        "Understanding & translating query",
        "Ranking passages by relevance",
        "Quote-grounded judge",
        "VOICE_SILENCE_AUTOSTOP_MS",
        "Reciprocal Rank Fusion",
        "HNSW",
        "tsvector",
        "Levenshtein",
        "pg_trgm",
        "RrfPassthroughReranker",
        "Cross-encoder",
        "Pydantic AI",
        "CRAG-lite",
        "272K",
    ):
        assert required in text, f"Missing required term/label in animated guide: {required}"
    # Links to sibling docs are relative only.
    assert 'href="chat-with-documents.md"' in text
    assert 'href="chat-with-documents.html"' in text
