from doktok_core.knowledge_graph.entity_bridge import (
    EntityCandidate,
    bounded_mention_doc_weights,
    bridge_query_tokens,
    rank_entity_seeds,
    select_alias_feedback_surfaces,
)


def test_bridge_query_tokens_skips_stopwords_and_short_words() -> None:
    assert bridge_query_tokens("when did Lucian get the Führerschein?") == [
        "lucian",
        "fuhrerschein",
    ]
    assert bridge_query_tokens("Ion in München") == ["ion", "munchen"]
    assert bridge_query_tokens("what is the number of documents?") == []


def test_rank_entity_seeds_partial_given_name_links_full_person() -> None:
    tokens = bridge_query_tokens("Lucian driver license")
    cands = [
        EntityCandidate("e-lucian", "PERSON", "lucian cosmin hanga"),
        EntityCandidate("e-lucian", "PERSON", "lucian hanga"),
        EntityCandidate("e-other-lucian", "PERSON", "lucian popescu"),
        EntityCandidate("e-doc", "DOCUMENT_TYPE", "fuhrserschein license"),
    ]
    seeds = rank_entity_seeds(tokens, cands)
    ids = [eid for eid, _w in seeds]
    assert ids and "e-lucian" in ids
    assert "e-other-lucian" in ids
    # Weights normalized to <= 1 with top weight 1.0.
    assert max(w for _eid, w in seeds) == 1.0


def test_rank_entity_seeds_multi_token_prefers_full_name_and_diacritic_fold() -> None:
    tokens = bridge_query_tokens("Müller Lucian Hang")
    cands = [
        EntityCandidate("e1", "PERSON", "lucian cosmin hanga"),
        EntityCandidate("e2", "PERSON", "muller lucian"),
        EntityCandidate("e3", "PERSON", "lucian popescu"),
    ]
    seeds = rank_entity_seeds(tokens, cands)
    assert seeds[0][0] == "e2"


def test_rank_entity_seeds_uses_multiword_ocr_alias_and_rejects_gibberish() -> None:
    cands = [
        EntityCandidate("e1", "PERSON", "lucian cosmin hanga"),
        EntityCandidate("e1", "PERSON", "hanja lucian", True),
    ]
    seeds = rank_entity_seeds(["hanja", "lucian"], cands)
    assert seeds and seeds[0][0] == "e1"
    assert rank_entity_seeds(["zxqwvyrandom"], cands) == []


def test_rank_entity_seeds_caps_popular_token_candidates() -> None:
    cands = [EntityCandidate(f"e{i}", "PERSON", f"lucian family{i:02d}") for i in range(20)]
    seeds = rank_entity_seeds(["lucian"], cands, per_token_cap=5, max_seeds=8)
    assert len(seeds) <= 5


def test_select_alias_feedback_surfaces_adds_new_surface_variants() -> None:
    seeds = [("e1", 1.0), ("e2", 0.8)]
    canon = {"e1": "Lucian Hang", "e2": "Allianz AG"}
    aliases = {
        "e1": [
            "frau vivianacotirlea",
            "hanja lucian",
            "lucian hanga",
            "a very long noisy alias string with many words here",
        ],
        "e2": [],
    }
    out = select_alias_feedback_surfaces(seeds, canon, aliases, "Lucian Hang insurance")
    assert "Lucian Hang" not in out  # all words already standalone query words
    assert "lucian hanga" in out
    assert all("frau" not in s.lower() for s in out)
    # e2 canonical 'Allianz AG' has no consistent alias and words not in query -> included.
    assert "Allianz AG" in out


def test_select_alias_feedback_skips_truncated_or_unrelated_aliases() -> None:
    seeds = [("v1", 1.0)]
    canon = {"v1": "Viviana Cotirlea"}
    aliases = {"v1": ["viviana cor", "hanga hr", "frau vivianacotirlea", "cotirlea viviana"]}
    out = select_alias_feedback_surfaces(seeds, canon, aliases, "Viviana insurance")
    assert "viviana cor" not in out and "hanga hr" not in out
    assert "cotirlea viviana" in out
    # OCR 1-edit variant of canonical family word is accepted.
    out2 = select_alias_feedback_surfaces(
        [("l1", 1.0)], {"l1": "Lucian Hanga"}, {"l1": ["hanja lucian"]}, "Lucian driver"
    )
    assert "hanja lucian" in out2


def test_rank_entity_seeds_lowercase_generic_words_and_capitalized_names() -> None:
    # Generic lowercase common words should not seed weak multi-word partial matches.
    toks = bridge_query_tokens("license")
    cap = dict.fromkeys(toks, False)
    cands = [EntityCandidate("e1", "ORG", "driver license office gmbh")]
    assert rank_entity_seeds(toks, cands, capitalized=cap) == []

    # Capitalized given name in multi-word surface is linked, but surname-only substrings are not.
    toks2 = ["lucian", "driver"]
    cap2 = {"lucian": True, "driver": False}
    cands2 = [
        EntityCandidate("p1", "PERSON", "lucian cosmin hanga"),
        EntityCandidate("p2", "PERSON", "ghiga lucian"),
        EntityCandidate("j1", "JOB_TITLE", "driver"),
    ]
    seeds = rank_entity_seeds(toks2, cands2, capitalized=cap2)
    ids = [eid for eid, _w in seeds]
    assert "p1" in ids and "p2" not in ids and "j1" not in ids


def test_bounded_mention_doc_weights_caps_mention_frequency() -> None:
    rows = [
        {"cid": "e1", "document_id": "d1", "cnt": 500},
        {"cid": "e1", "document_id": "d2", "cnt": 2},
        {"cid": "e2", "document_id": "d3", "cnt": 1},
    ]
    out = bounded_mention_doc_weights(rows, {"e1": 1.0, "e2": 0.9})
    assert len(out) == 3
    assert out[0] == "d1"
