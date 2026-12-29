from __future__ import annotations

from doktok_contracts.schemas import SearchHit
from doktok_core.chat.pipeline_common import build_answer_prompt


def _hit() -> SearchHit:
    return SearchHit(
        document_id="d1",
        chunk_id="c1",
        original_filename="doc.pdf",
        page_start=1,
        snippet="value",
        text="value",
        score=0.9,
    )


def test_brevity_rule_present_in_both_modes() -> None:
    p_fast = build_answer_prompt("when was it?", [_hit()], [], concise=True)
    p_deep = build_answer_prompt("when was it?", [_hit()], [], concise=False)
    assert "Length rule:" in p_fast and "Length rule:" in p_deep
    assert "date only" in p_fast and "date only" in p_deep
    assert "Do NOT list or table all metrics" in p_deep
