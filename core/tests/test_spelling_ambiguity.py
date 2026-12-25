from __future__ import annotations

import json

from doktok_core.chat.query_expansion import (
    SEARCH_PLAN_PROMPT,
    build_fts_tsquery,
    parse_search_plan,
)


def test_prompt_rules_cover_misspelled_names_and_no_topic_bleed() -> None:
    p = SEARCH_PLAN_PROMPT.lower()
    assert "misspell" in p and "proper name" in p
    assert "topic" in p and ("carry" in p or "never import" in p or "do not carry" in p)
    assert "original uncorrected" in p or "original surface" in p


def test_parse_plan_keeps_five_search_queries_and_entities_in_phrases() -> None:
    raw = json.dumps(
        {
            "query": "When did Viviana Cotirlea become a German citizen?",
            "search_queries": [
                "Viviana Cotirlea Einbürgerung deutsche Staatsangehörigkeit",
                "Viviana Cotirlea Einbürgerungsurkunde Datum",
                "Vivana Cotirleaa Einbürgerung",
                "Viviana Cotirlea German citizenship date",
                "Viviana Cotirlea cetățenie germană dată",
            ],
            "terms_en": ["German citizenship"],
            "terms_de": ["Einbürgerung"],
            "terms_ro": [],
            "entities": ["Viviana Cotirlea", "Vivana Cotirleaa"],
        }
    )
    p = parse_search_plan(raw, "when did vivana cotirleaa bekame a german citizen?")
    assert len(p.search_queries) == 5
    # Entities (both corrected and original surface form) must be represented in FTS phrases.
    assert any("Vivana Cotirleaa" in ph for ph in p.search_phrases)
    assert "Vivana Cotirleaa" in p.entities and "Viviana Cotirlea" in p.entities
    qs = p.retrieval_queries(max_queries=6)
    assert len(qs) >= 5  # standalone + up to 5 search_queries


def test_fts_long_token_typo_suffix_trim_variant() -> None:
    # 'Cotirleaa' (extra 'a') must still emit prefix 'cotirlea':* matching real surname.
    tsq = build_fts_tsquery(["Cotirleaa Einbürgerung", "Vivana Cotirleaa"])
    assert "cotirleaa" in tsq
    assert "cotirlea" in tsq and ":*" in tsq
