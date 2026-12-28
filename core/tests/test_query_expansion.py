from __future__ import annotations

from doktok_contracts.schemas import QueryFilters, SearchHit
from doktok_core.chat.query_expansion import (
    ascii_fold,
    build_anchor_tsquery,
    build_fts_tsquery,
    multi_query_search,
    parse_search_plan,
)


def test_ascii_fold_matches_ocr_umlautless_forms() -> None:
    assert ascii_fold("Einbürgerung") == "einburgerung"
    assert ascii_fold("Staatsangehörigkeit") == "staatsangehorigkeit"
    assert ascii_fold("Grüßen") == "grussen"
    assert ascii_fold("München") == "munchen"


def test_build_fts_tsquery_and_groups_prefix_and_fold_no_exact_phrase() -> None:
    tsq = build_fts_tsquery(
        [
            "when did Viviana Cotirlea become a German citizen?",
            "Viviana Cotirlea Einbürgerung",
            "Einbürgerung",
        ]
    )
    assert "<->" not in tsq and '"' not in tsq
    assert " | " in tsq and "&" in tsq
    # Umlaut-bearing token must also emit its ASCII-folded OCR variant.
    assert "einbürgerung" in tsq and "einburgerung" in tsq
    # Prefix operator on long tokens for German compounds (Einbürgerungsurkunde / Einburgerung).
    assert ":*" in tsq
    # Stopwords like 'when', 'did', 'a' must not appear as lexemes.
    assert "'when'" not in tsq and "'did'" not in tsq
    # SQL/tsquery-safe: no single-quote breakout beyond quoted lexemes.
    assert tsq.count("'") % 2 == 0
    assert build_fts_tsquery(["the and when"]) == ""


def test_parse_search_plan_queries_and_fallback_language_queries() -> None:
    import json

    raw = json.dumps(
        {
            "query": "When did Viviana Cotirlea become a German citizen?",
            "search_queries": [
                "Viviana Cotirlea Einbürgerung Datum deutsche Staatsangehörigkeit",
                "Viviana Cotirlea German citizenship date",
                "Viviana Cotirlea cetățenie germană data",
            ],
            "terms_en": ["German citizenship"],
            "terms_de": ["Einbürgerung"],
            "terms_ro": [],
            "entities": ["Viviana Cotirlea"],
        }
    )
    p = parse_search_plan(raw, "when viviana cotirlea bekame a german citizen?")
    assert p.standalone.startswith("When did Viviana Cotirlea")
    assert any("Einbürgerung" in q for q in p.search_queries)
    assert len(p.search_queries) == 3

    # Fallback when model omits search_queries: derive per-language keyword queries from terms_*.
    raw2 = json.dumps(
        {
            "query": "When did Viviana become a citizen?",
            "terms_de": ["Einbürgerung", "deutsche Staatsangehörigkeit"],
            "terms_en": ["German citizenship"],
            "entities": ["Viviana"],
        }
    )
    p2 = parse_search_plan(raw2, "fallback question")
    assert len(p2.search_queries) >= 2
    assert any("Einbürgerung" in q for q in p2.search_queries)
    assert p2.filters is None


def _hit(cid: str, doc: str) -> SearchHit:
    return SearchHit(chunk_id=cid, document_id=doc, snippet=cid, text=cid, score=0.01)


class _LangRetriever:
    def __init__(self) -> None:
        self.seen: list[str] = []

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        self.seen.append(query)
        if "Einbürgerung" in query:
            return [_hit("target", "docGerman"), _hit("de2", "docDe2")]
        return [_hit(f"en{i}", f"docEn{i}") for i in range(limit)]


def test_multi_query_search_surfaces_language_specific_hits() -> None:
    r = _LangRetriever()
    out = multi_query_search(
        r,
        "t1",
        ["When did X become a citizen?", "X Einbürgerung deutsche Staatsangehörigkeit"],
        per_query_limit=20,
        cap=40,
    )
    assert any(h.chunk_id == "target" for h in out)
    assert len(r.seen) == 2


def test_parse_search_plan_enrichment_fields_and_exclude_entities() -> None:
    import json

    raw = json.dumps(
        {
            "query": "Find the last Romanian passport of Viviana Cotirlea, not Magdalena",
            "entities": ["Viviana Cotirlea", "Magdalena Cotirlea"],
            "exclude_entities": ["Magdalena Cotirlea"],
            "intent_kind": "document_lookup",
            "doc_type": "passport",
            "country_or_issuer": "Romanian",
            "recency": "last",
        }
    )
    p = parse_search_plan(raw, "fallback")
    assert p.intent_kind == "document_lookup"
    assert p.exclude_entities == ["Magdalena Cotirlea"]
    assert "Magdalena Cotirlea" not in p.entities
    assert p.entities == ["Viviana Cotirlea"]
    assert p.doc_type == "passport" and p.country_or_issuer == "Romanian" and p.recency == "last"

    legacy = parse_search_plan("{}", "fallback")
    assert legacy.intent_kind == "fact_qa" and legacy.exclude_entities == []
    assert legacy.doc_type is None and legacy.country_or_issuer is None and legacy.recency is None

    bad_intent = parse_search_plan('{"intent_kind": "nonsense"}', "fallback")
    assert bad_intent.intent_kind == "fact_qa"


def test_search_plan_prompt_forbids_negated_entities_in_positive_terms() -> None:
    from doktok_core.chat.query_expansion import SEARCH_PLAN_PROMPT

    rendered = SEARCH_PLAN_PROMPT.format(question="passport Viviana not Magdalena", history="")
    assert "exclude_entities" in rendered and "intent_kind" in rendered
    assert "multi_hop" in rendered and "NEVER" in rendered


def test_build_anchor_tsquery_is_or_only_folded_and_camel_split() -> None:
    tsq = build_anchor_tsquery(
        ["Für StefanMihai DanielDennis Führerschein", "Stefan"], max_anchors=8
    )
    assert "&" not in tsq
    parts = tsq.split(" | ")
    assert "'stefan':*" in parts
    assert "'mihai':*" in parts
    assert "'daniel':*" in parts
    assert "'dennis':*" in parts
    assert "'fuhrerschein':*" in parts
    assert "'für'" not in tsq and "'fur'" not in tsq
    assert len(build_anchor_tsquery(["alpha", "beta", "gamma"], max_anchors=2).split(" | ")) == 2
    assert build_anchor_tsquery(["der", "die", "das"]) == ""
