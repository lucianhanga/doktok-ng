from __future__ import annotations

from typing import Any

from doktok_retrieval_hybrid.retriever import _fuse, _fuse_fts


def _row(cid: str, rank: float = 1.0, dist: float = 0.2) -> dict[str, Any]:
    return {
        "chunk_id": cid,
        "document_id": f"doc-{cid}",
        "page_start": 1,
        "page_end": 1,
        "text": f"text of {cid}",
        "original_filename": f"{cid}.pdf",
        "title": cid,
        "rank": rank,
        "distance": dist,
    }


def test_fuse_mention_only_rows_never_crowd_out_top_vector_or_text_hits() -> None:
    vector_rows = [_row(f"v{i}") for i in range(1, 15)]
    text_rows = [_row(f"t{i}", rank=0.5 / i) for i in range(1, 15)]
    # Also link v3 (vector rank 3) as top mention doc so multi-channel hits rise.
    mention_rows = [_row("v3")] + [_row(f"m{i}") for i in range(1, 19)]

    fused = _fuse(vector_rows, text_rows, limit=10, mention_rows=mention_rows)
    ids = [h.chunk_id for h in fused]
    assert "t1" in ids, f"top lexical hit crowded out by mention-only rows: {ids}"
    assert "v1" in ids, f"top vector hit crowded out by mention-only rows: {ids}"
    # Mention-only rows alone cannot outscore rank-1 single-channel vector/text hits.
    pure_mention_ranks = [ids.index(f"m{i}") for i in (1, 2, 3) if f"m{i}" in ids]
    assert len(pure_mention_ranks) <= 2  # at most bottom of top-10 slots
    # Multi-channel document (vector + mention) gets boosted into top ranks.
    assert "v3" in ids[:3]
    for h in fused:
        if h.chunk_id.startswith("v"):
            assert h.vector_score is not None
        if h.chunk_id.startswith("t"):
            assert h.text_score is not None


def test_fuse_fts_mention_rows_do_not_displace_top_lexical_hits() -> None:
    text_rows = [_row(f"t{i}", rank=0.4 / i) for i in range(1, 15)]
    mention_rows = [_row("t4")] + [_row(f"m{i}") for i in range(1, 19)]
    out = _fuse_fts(text_rows, mention_rows, limit=10)
    ids = [h.chunk_id for h in out]
    assert "t1" in ids and "t2" in ids
    assert "t4" in ids[:4]  # lexical + mention boost lifts t4
    # All top 10 slots are not consumed by mention-only rows.
    m_only = [c for c in ids if c.startswith("m")]
    assert len(m_only) <= 3
