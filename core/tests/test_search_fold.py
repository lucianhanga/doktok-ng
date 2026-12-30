from doktok_contracts.schemas import DocumentEntity, EntityType
from doktok_core.chat.query_expansion import build_and_tsquery, build_fts_tsquery
from doktok_core.entities.inmemory import InMemoryEntityRepository
from doktok_core.search_fold import alias_token_folds, fold_search_text, query_umlaut_variants


def test_fold_search_text_handles_umlauts_german_sz_and_romanian() -> None:
    assert fold_search_text("Grüßen") == "grussen"
    assert fold_search_text("Führerschein") == "fuhrerschein"
    assert fold_search_text("Fuehrerschein") == "fuehrerschein"
    assert fold_search_text("Șofer Țară ă") == "sofer tara a"
    assert fold_search_text("Fuhrerschein") == "fuhrerschein"


def test_umlaut_variants_cover_original_ue_and_u_forms() -> None:
    v = query_umlaut_variants("Führerschein")
    assert "führerschein" in v and "fuehrerschein" in v and "fuhrerschein" in v
    # User typed Fuehrerschein must still reach a u-only index lexeme.
    v2 = query_umlaut_variants("Fuehrerschein")
    assert "fuehrerschein" in v2 and "fuhrerschein" in v2


def test_tsquery_umlaut_variants_and_generic_and_query() -> None:
    tsq = build_fts_tsquery(["Führerschein"])
    assert "fuehrerschein" in tsq and "fuhrerschein" in tsq

    and_q = build_and_tsquery(["Lucian Müller Reisepass"])
    assert "lucian" in and_q and "muller" in and_q and " & " in and_q
    assert "reisepass" in and_q


def test_static_doc_term_groups_removed_from_retrieval_tsquery() -> None:
    # Static DOC_TERM_GROUPS stay only for suggest_tokens autocomplete, never retrieval (#1087).
    tsq = build_fts_tsquery(["driver license"])
    assert "fuehrerschein" not in tsq and "fuhrerschein" not in tsq
    assert "'driver'" in tsq and "'license'" in tsq
    and_q = build_and_tsquery(["Lucian driver license"])
    assert "'driver'" in and_q and "'license'" in and_q and "lucian" in and_q
    assert "fuehrerschein" not in and_q


def test_alias_token_folds_kept_only_for_token_suggestions() -> None:
    aliases = alias_token_folds("driver license")
    assert "fuhrerschein" in aliases and "fuehrerschein" in aliases


def _ent(eid: str, doc_id: str, value: str, tenant: str = "t1") -> DocumentEntity:
    return DocumentEntity(
        id=eid,
        tenant_id=tenant,
        document_id=doc_id,
        version_id="",
        entity_text=value,
        entity_type=EntityType.CUSTOM_TOKEN,
        normalized_value=value,
        frequency=1,
    )


def test_inmemory_suggest_substring_high_doc_count_not_crowded_out() -> None:
    repo = InMemoryEntityRepository()
    ents = []
    n = 0
    for value, count, dp in [
        ("Hanga", 400, "h"),
        ("angaben", 8, "a1"),
        ("angabe", 6, "a2"),
        ("angabenzumzahlungsempfanger", 2, "a3"),
        ("angabedatum", 5, "a4"),
        ("angabenummer", 4, "a5"),
        ("angabeleistung", 3, "a6"),
    ]:
        for i in range(count):
            n += 1
            ents.append(_ent(f"e{n}", f"{dp}-{i}", value))
    repo.add_entities(ents)
    out = repo.suggest_tokens("t1", "anga", limit=10)
    values = [s.value for s in out]
    assert values[0] == "Hanga", values
    assert out[0].document_count == 400
    assert "angaben" in values and "angabe" in values


def test_inmemory_suggest_selected_and_literal_wildcards() -> None:
    repo = InMemoryEntityRepository()
    repo.add_entities(
        [
            _ent("1", "d1", "lucian"),
            _ent("2", "d2", "lucian"),
            _ent("3", "d1", "Hanga"),
            _ent("4", "d3", "Hanga"),
            _ent("5", "d1", "a_ng"),
            _ent("6", "d2", "abng"),
            _ent("7", "d2", "100%ab"),
        ]
    )
    narrowed = repo.suggest_tokens("t1", "anga", selected=["lucian"])
    nmap = {s.value: s.document_count for s in narrowed}
    assert nmap.get("Hanga") == 1
    assert "lucian" not in nmap
    assert [s.value for s in repo.suggest_tokens("t1", "_ng")] == ["a_ng"]
    assert [s.value for s in repo.suggest_tokens("t1", "%ab")] == ["100%ab"]
