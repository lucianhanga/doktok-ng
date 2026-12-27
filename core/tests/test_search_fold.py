from doktok_core.chat.query_expansion import build_and_tsquery, build_fts_tsquery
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
