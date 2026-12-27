import random

from doktok_core.chat.query_expansion import build_and_tsquery, build_fts_tsquery
from doktok_core.entities.ner import is_plausible_person_surface
from doktok_core.knowledge_graph.person_name import clean_person_name
from doktok_core.spell_correction import levenshtein_bounded, select_spell_corrections


def _exact_lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def test_levenshtein_bounded_matches_exact_within_budget() -> None:
    rng = random.Random(42)
    alphabet = "abcdef"
    for _ in range(800):
        a = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 14)))
        b = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 14)))
        for k in (1, 2):
            exact = _exact_lev(a, b)
            got = levenshtein_bounded(a, b, k)
            if exact <= k:
                assert got == exact, (a, b, k, got, exact)
            else:
                assert got > k, (a, b, k, got, exact)


def test_select_spell_corrections_picks_frequent_near_spelling() -> None:
    cands = [
        ("fuhrerschein", 18),
        ("fuhrerscheins", 8),
        ("fuhrerschein-nr", 2),
        ("fuhreschein", 0),
    ]
    assert select_spell_corrections("fuhreschein", cands) == ["fuhrerschein"]


def test_select_spell_corrections_never_touches_well_attested_words() -> None:
    cands = [("fuhrerschein", 20), ("fuehrerschein", 12)]
    assert select_spell_corrections("fuhrerschein", cands) == []
    # Hyphenated / numeric / non-ascii words are not spell-corrected.
    assert select_spell_corrections("ab-cd-ef", cands) == []


def test_select_spell_corrections_person_typo_and_edit_budget() -> None:
    cands = [("cotirlea", 30), ("cotirleac", 1)]
    assert select_spell_corrections("cotirleaa", cands) == ["cotirlea"]
    # "luican" -> "lucian" is 2 Levenshtein ops on a 5-char word (budget is 1) -> no correction.
    assert select_spell_corrections("luican", [("lucian", 40)]) == []


def test_tsquery_spell_variants_are_added_as_or_not_replaced() -> None:
    sv = {"fuhreschein": ["fuhrerschein"]}
    tsq = build_fts_tsquery(["fuhreschein"], spell_variants=sv)
    assert "'fuhreschein'" in tsq and "'fuhrerschein'" in tsq and "|" in tsq
    and_q = build_and_tsquery(["fuhreschein"], spell_variants=sv)
    assert "'fuhreschein'" in and_q and "'fuhrerschein'" in and_q
    # Without spell_variants nothing changes (default behaviour preserved).
    assert "fuhrerschein" not in build_fts_tsquery(["fuhreschein"])


def test_is_plausible_person_surface_rejects_cjk_and_cyrillic() -> None:
    assert is_plausible_person_surface("玉惠") is False
    assert is_plausible_person_surface("Lucian Hanga") is True
    assert is_plausible_person_surface("Müller Grüßen") is True
    assert is_plausible_person_surface("Вивиана") is False
    assert is_plausible_person_surface("") is False


def test_clean_person_name_splits_interior_dots() -> None:
    clean = clean_person_name("Lucian.Cosmin Hanga")
    assert clean.words == ("Lucian", "Cosmin", "Hanga")
    assert clean.node_value == "Lucian Cosmin Hanga"
    assert clean.display_name == "Lucian Cosmin Hanga"
    assert clean.sort_key == "cosmin hanga lucian"

    noisy = clean_person_name("daniel..anga..")
    assert noisy.words == ("daniel", "anga")
    assert noisy.display_name == "Daniel Anga"
