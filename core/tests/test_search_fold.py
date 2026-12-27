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


def test_build_fts_and_and_tsquery_driver_license_andersons() -> None:
    tsq = build_fts_tsquery(["Führerschein"])
    assert "fuehrerschein" in tsq and "fuhrerschein" in tsq

    and_q = build_and_tsquery(["Lucian driver license"])
    assert "lucian" in and_q and " & " in and_q
    # Strict AND uses alias group instead of English 'driver' & 'license'.
    assert "'driver'" not in and_q and "'license'" not in and_q
    assert "fuehrerschein" in and_q or "fuhrerschein" in and_q


def test_alias_token_folds_driver_license_maps_to_fuhrerschein() -> None:
    aliases = alias_token_folds("driver license")
    assert "fuhrerschein" in aliases and "fuehrerschein" in aliases
