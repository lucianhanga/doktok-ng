from __future__ import annotations

import json

from doktok_contracts.schemas import SearchHit
from doktok_core.chat.pipeline_common import format_context, merge_candidate_hits
from doktok_core.chat.query_expansion import (
    build_and_tsquery,
    build_fts_tsquery,
    clean_entity_surface,
    has_recency_intent,
    parse_search_plan,
    prioritize_recency_hits,
    recency_gate_failure,
)


def _hit(
    doc: str,
    cid: str,
    text: str,
    *,
    doc_date: str | None = None,
    title: str | None = None,
    score: float = 0.02,
) -> SearchHit:
    return SearchHit(
        document_id=doc,
        chunk_id=cid,
        original_filename=f"{doc}.pdf",
        title=title,
        snippet=text[:200],
        text=text,
        score=score,
        document_date=doc_date,
    )


def test_tsquery_drops_search_filler_and_recency_and_keeps_short_surname() -> None:
    tsq = build_fts_tsquery(["Finde Lucian Hanga den letzten Eintrag zur Muskelmasse."])
    assert "'lucian'" in tsq and "'hanga'" in tsq and "muskelmasse" in tsq
    for filler in ("finde", "letzten", "eintrag"):
        assert f"'{filler}'" not in tsq

    and_ts = build_and_tsquery(["Finde Lucian Hanga den letzten Eintrag zur Muskelmasse."])
    assert "'lucian'" in and_ts and "'hanga'" in and_ts and "muskelmasse" in and_ts
    assert "letzten" not in and_ts and "eintrag" not in and_ts

    # Capitalized short surname wins over longer lowercase generic words within group budget.
    short_ts = build_fts_tsquery(
        ["Müller wissenschaftlichkeit dokumentation information"], max_words_per_group=3
    )
    assert "müller" in short_ts and "muller" in short_ts


def test_has_recency_intent_multilingual_and_last_name_guard() -> None:
    for q in (
        "finde Lucian Hangar letzte Muskelmasse",
        "letzter Messwert",
        "letztes Ergebnis",
        "neueste Messung",
        "zuletzt gemessen",
        "aktuellster Wert",
        "what is the latest muscle mass",
        "most recent measurement",
        "newest record",
        "my last passport",
    ):
        assert has_recency_intent(q), q
    assert not has_recency_intent("what is her last name")
    assert not has_recency_intent("Körperzusammensetzung und Muskelwerte")


def test_clean_entity_surface_and_parse_plan_possessive() -> None:
    assert clean_entity_surface("Lucian Hangas") == "Lucian Hanga"
    assert clean_entity_surface("Lucian Hanga's") == "Lucian Hanga"
    assert clean_entity_surface("Lucian Hanga’s") == "Lucian Hanga"
    assert clean_entity_surface("Hans Müller") == "Hans Müller"
    assert clean_entity_surface("Ion") == "Ion"

    raw = json.dumps({"query": "q", "entities": ["Lucian Hangas", "Müller ’s"]})
    plan = parse_search_plan(raw, "q")
    assert "Lucian Hanga" in plan.entities
    assert all("’" not in e for e in plan.entities)


def test_prioritize_recency_hits_promotes_newest_topic_doc_not_unrelated_new_doc() -> None:
    hits = [
        _hit("old", "c-old", "Skelettmuskelmasse 27,91 kg", doc_date="2025-08-25"),
        _hit("unrelated", "c-unrel", "Rechnung Strom Abschlag", doc_date="2027-01-10"),
        _hit("new", "c-new", "Skelettmuskelmasse: 29.47kg gemessen", doc_date="2026-11-23"),
        _hit("new", "c-new-hdr", "seca mBCA Name:Hanga,Lucian 23.Nov.2026", doc_date="2026-11-23"),
    ]
    out = prioritize_recency_hits(
        hits, "Finde Lucian Hanga letzte Muskelmasse", entity_names=["Lucian Hanga"]
    )
    assert out[0].document_id == "new"
    assert out[0].chunk_id == "c-new"
    # Unrelated newer doc is not promoted ahead of old topic doc.
    assert [h.document_id for h in out[:3]] == ["new", "new", "old"]


def test_recency_gate_failure_blocks_stale_citation_and_passes_newest() -> None:
    pool = [
        _hit("new", "c-new", "Skelettmuskelmasse 29.47 kg", doc_date="2026-11-23"),
        _hit("old", "c-old", "Skelettmuskelmasse 27.91 kg", doc_date="2025-08-25"),
    ]
    assert recency_gate_failure("27,91 kg [2]", pool, "letzte Muskelmasse", entity_names=["Hanga"])
    assert recency_gate_failure("27,91 kg", pool, "letzte Muskelmasse") is not None
    assert recency_gate_failure("29,47 kg [1]", pool, "letzte Muskelmasse") is None
    undated = [_hit("u", "cu", "kein Datum")]
    assert recency_gate_failure("27,91 kg [1]", undated, "letzte Muskelmasse") is None


def test_merge_candidate_hits_diversifies_and_format_context_shows_date() -> None:
    groups = [
        [
            _hit("d1", "c1", "t1", doc_date="2026-01-01", score=0.05),
            _hit("d1", "c2", "t2", doc_date="2026-01-01", score=0.04),
            _hit("d1", "c3", "t3", doc_date="2026-01-01", score=0.03),
        ],
        [_hit("d2", "x1", "u1"), _hit("d3", "y1", "v1")],
    ]
    merged = merge_candidate_hits(groups, cap=3, per_doc=2)
    assert len(merged) == 3
    assert merged[0].document_id != merged[1].document_id
    ctx = format_context(merged)
    assert "document date 2026-01-01" in ctx
    undated_ctx = format_context([_hit("d4", "z1", "plain")])
    assert "document date" not in undated_ctx
