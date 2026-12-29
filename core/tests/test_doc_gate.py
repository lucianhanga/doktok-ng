import time

from doktok_contracts.schemas import SearchHit
from doktok_core.chat.doc_gate import (
    apply_doc_gate,
    build_doc_gate_prompt,
    group_doc_candidates,
    parse_doc_gate_selection,
    run_doc_gate,
)


def _hit(
    doc: str,
    chunk: str,
    text: str,
    title: str = "",
    summary: str = "",
    score: float = 0.02,
) -> SearchHit:
    return SearchHit(
        document_id=doc,
        chunk_id=chunk,
        original_filename=f"{doc}.pdf",
        title=title or f"Title {doc}",
        summary=summary or f"Summary {doc}",
        snippet=text[:60],
        text=text,
        score=score,
    )


def _pool(n_docs: int, chunks_per_doc: int = 3) -> list[SearchHit]:
    out: list[SearchHit] = []
    for d in range(1, n_docs + 1):
        for c in range(1, chunks_per_doc + 1):
            out.append(_hit(f"doc{d}", f"c{d}-{c}", f"body text d{d} c{c}"))
    return out


class FakeModel:
    def __init__(self, response: str = "", delay_s: float = 0.0, raises: bool = False) -> None:
        self.response = response
        self.delay_s = delay_s
        self.raises = raises
        self.calls = 0
        self.last_prompt = ""

    def complete(self, prompt: str) -> str:
        self.calls += 1
        self.last_prompt = prompt
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.raises:
            raise RuntimeError("boom")
        return self.response


def test_group_doc_candidates_groups_and_orders_by_rrf_and_keeps_top2_chunks() -> None:
    pool = [
        _hit("b", "b1", "b first"),
        _hit("a", "a1", "a first"),
        _hit("b", "b2", "b second"),
        _hit("a", "a2", "a second"),
        _hit("a", "a3", "a third"),
        _hit("c", "c1", "c first"),
    ]
    cards = group_doc_candidates(pool, max_candidates=2)
    assert len(cards) == 2
    assert [c.document_id for c in cards] == ["b", "a"]
    assert [h.chunk_id for h in cards[1].hits] == ["a1", "a2"]  # capped to best 2 chunks


def test_prompt_uses_integer_ids_and_includes_metadata_entities_and_rules() -> None:
    cards = group_doc_candidates(
        [
            _hit(
                "uuid-111",
                "c1",
                "Skelettmuskelmasse: 29.47kg",
                title="Körperzusammensetzung",
                summary="29,47 kg am 23.11.2026",
            ),
            _hit("uuid-222", "c2", "other"),
        ]
    )
    p = build_doc_gate_prompt(
        "letzte Muskelmasse nicht Viviana", cards, entities=["Lucian Hanga"], keep_docs=10
    )
    assert "letzte Muskelmasse nicht Viviana" in p
    assert "Lucian Hanga" in p
    assert "Körperzusammensetzung" in p
    assert "Skelettmuskelmasse: 29.47kg" in p
    assert "at most 10" in p and "letzte" in p
    # Prompt identifies candidates by compact integer ids rather than long hex UUIDs.
    assert "uuid-111" not in p and "[id=1]" in p and "[id=2]" in p


def test_parse_selection_maps_ids_sorts_scores_dedupes_and_handles_bad_json() -> None:
    cards = group_doc_candidates(_pool(5))
    raw = (
        'prefix {"docs":[{"id":3,"score":0.4},{"id":1,"score":0.95},'
        '{"id":3,"score":0.9},{"id":99,"score":1}]} suffix'
    )
    sel = parse_doc_gate_selection(raw, cards)
    assert sel is not None
    assert sel[0][0] == "doc1" and sel[0][1] == 0.95
    assert [d for d, _ in sel] == ["doc1", "doc3"]

    bare = parse_doc_gate_selection('["2", 4]', cards)
    assert bare is not None and [d for d, _ in bare] == ["doc2", "doc4"]

    assert parse_doc_gate_selection("not json at all", cards) is None
    assert parse_doc_gate_selection('{"wrong": []}', cards) is None
    assert parse_doc_gate_selection('{"docs": []}', cards) == []


def test_apply_doc_gate_filters_and_preserves_chunk_order_without_mutation() -> None:
    pool = _pool(4, chunks_per_doc=4)
    original_ids = [h.chunk_id for h in pool]
    out = apply_doc_gate(pool, ["doc3", "doc1"], max_chunks_per_doc=2)
    assert [h.chunk_id for h in out] == ["c3-1", "c3-2", "c1-1", "c1-2"]
    assert [h.chunk_id for h in pool] == original_ids


def test_run_doc_gate_skips_llm_when_pool_already_small() -> None:
    pool = _pool(8)  # 8 docs <= keep_docs=12
    m = FakeModel('{"docs":[{"id":1,"score":1}]}')
    res = run_doc_gate(pool, question="frage", model=m)
    assert res.applied is False and m.calls == 0
    assert res.hits == pool


def test_run_doc_gate_happy_path_filters_pool_by_doc_selection() -> None:
    pool = _pool(20, chunks_per_doc=4)
    # 24 docs capped to 24 candidates -> pool has 20 docs > keep_docs=12 so gate runs.
    m = FakeModel('{"docs":[{"id":20,"score":0.99},{"id":5,"score":0.8}]}')
    res = run_doc_gate(pool, question="frage", model=m, keep_docs=12, max_chunks_per_doc=2)
    assert res.applied is True and m.calls == 1
    assert res.kept_doc_ids == ["doc20", "doc5"]
    assert [h.chunk_id for h in res.hits] == ["c20-1", "c20-2", "c5-1", "c5-2"]


def test_run_doc_gate_fails_open_on_timeout_error_malformed_and_empty_selection() -> None:
    pool = _pool(18)

    slow = FakeModel('{"docs":[{"id":1}]}', delay_s=0.5)
    t0 = time.monotonic()
    r1 = run_doc_gate(pool, question="q", model=slow, timeout_seconds=0.05)
    assert time.monotonic() - t0 < 0.35
    assert r1.applied is False and r1.hits == pool

    r2 = run_doc_gate(pool, question="q", model=FakeModel(raises=True))
    assert r2.applied is False and r2.hits == pool

    r3 = run_doc_gate(pool, question="q", model=FakeModel("garbage not json"))
    assert r3.applied is False and r3.hits == pool

    r4 = run_doc_gate(pool, question="q", model=FakeModel('{"docs":[]}'))
    assert r4.applied is False and r4.hits == pool
