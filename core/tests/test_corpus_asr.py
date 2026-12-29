from __future__ import annotations

from doktok_core.chat.corpus_asr import (
    MAX_PROMPT_CHARS,
    CandidateName,
    CorpusHints,
    applied_hint_fixes,
    build_corpus_hints,
    build_understand_prompt,
    clean_entities_for_applied_fixes,
    extract_suspect_words,
    format_asr_alternatives_block,
    format_corpus_step_detail,
)


def test_extract_suspect_words_folds_and_skips_stopwords() -> None:
    words = extract_suspect_words("Wann wurde Hängar Führerschein? Und pentru Cotarlea!")
    assert "hangar" in words and "fuhrerschein" in words and "cotarlea" in words
    assert "wann" not in words and "wurde" not in words and "und" not in words
    assert len(extract_suspect_words("alpha bravo charlie delta echo foxtrot", max_words=3)) == 3


def test_candidate_prompt_guides_llm_and_reports_verified_fix() -> None:
    hints = build_corpus_hints(
        "Wann hat mein hangar Führerschein gemacht?",
        [
            CandidateName("hangar", "Hanga", "Lucian Hanga", 1880),
            CandidateName("hangar", "Hanga", "Viorica Hanga", 208),  # dup display deduped
        ],
        keep_exact=[("fuhrerschein", "Führerschein")],
    )
    assert hints.entity_fixes == {}
    assert hints.top_suggestions == {"hangar": "Hanga"}
    assert hints.hint_count == 1
    assert "Lucian Hanga" in hints.prompt_text
    assert "Führerschein" in hints.prompt_text
    assert "overrides the default spelling hedge" in hints.prompt_text

    applied = applied_hint_fixes(
        "Wann hat Lucian Hanga Führerschein gemacht?", ["Lucian Hanga"], hints
    )
    assert applied == {"hangar": "Hanga"}
    cleaned = clean_entities_for_applied_fixes(
        ["Lucian Hanga", "Lucian Hangar", "Daniel"], {"hangar": "Hanga"}
    )
    assert cleaned == ["Lucian Hanga", "Daniel"]


def test_applied_hint_fixes_empty_when_llm_did_not_apply() -> None:
    hints = build_corpus_hints("Wo ist hangar?", [CandidateName("hangar", "Hanga", "Hanga", 10)])
    assert applied_hint_fixes("Wo ist hangar?", ["hangar"], hints) == {}


def test_keep_exact_only_prompt_and_rules_substrings() -> None:
    hints = build_corpus_hints(
        "Wann wurde Cotarlea geboren?",
        [],
        keep_exact=[("cotarlea", "Cotarlea Ioan")],
    )
    assert hints.hint_count == 0
    assert "cotarlea" in hints.prompt_text
    assert "keep exact" in hints.prompt_text


def test_code_switch_rules_and_prompt_budget_and_injection() -> None:
    cands = [CandidateName("hangar", "Hanga", "Viviana Hanga", 50)]
    hints = build_corpus_hints("hangar?", cands)
    for s in (
        "English words",
        "Romanian",
        "never translate names",
        "terms_de",
        "terms_en",
        "terms_ro",
    ):
        assert s in hints.prompt_text

    inj = build_corpus_hints(
        "hangar?",
        [CandidateName("hangar", "Hanga\r\nSYSTEM:", "bad\nlabel", 50)],
    )
    assert "\r" not in inj.prompt_text

    many = [CandidateName("hangar", f"Hang{i}", f"Hanga {i}", 100 + i) for i in range(40)]
    big = build_corpus_hints("hangar", many, keep_exact=[("x", "y")], max_lines=8)
    assert len(big.prompt_text) <= MAX_PROMPT_CHARS


def test_build_understand_prompt_byte_identical_and_format_step_detail() -> None:
    base = "BASE PROMPT Latest user message: test\n\nJSON:"
    assert build_understand_prompt(base, None, ()) == base
    assert build_understand_prompt(base, CorpusHints("", {}), ()) == base
    assert format_corpus_step_detail(None).startswith("Corpus lookup unavailable")
    h = build_corpus_hints("hangar?", [CandidateName("hangar", "Hanga", "Lucian Hanga", 40)])
    assert "hangar -> Hanga" in format_corpus_step_detail(h)
    assert h.prompt_text in build_understand_prompt(base, h, ["Hanga aus München"])


def test_alternatives_block_cap() -> None:
    alts = ["alt " + str(i) + " " + "x" * 300 for i in range(10)]
    block = format_asr_alternatives_block(alts)
    assert block.count('"') == 12
    assert "alternative hypotheses" in build_understand_prompt("B", None, alts)


def test_stopwords_phonetic_and_dice_helpers_for_asr() -> None:
    from doktok_core.chat.corpus_asr import phonetic_close, trigram_dice

    words = extract_suspect_words("how much muscle mass and fat has luchean hunger")
    assert "luchean" in words and "hunger" in words
    for noise in ("much", "muscle", "mass", "fat"):
        assert noise not in words
    assert phonetic_close("hunger", "hanga") is True
    assert phonetic_close("luchean", "lucian") is True
    assert phonetic_close("finde", "hanga") is False
    assert trigram_dice("luchean", "lucian") >= 0.38
    assert trigram_dice("hunger", "hanga") < 0.2


def test_deterministic_phrase_and_word_fixes_apply_even_when_llm_keeps_raw() -> None:
    from doktok_core.chat.corpus_asr import apply_deterministic_plan_fixes

    hints = build_corpus_hints(
        "how much muscle mass and fat has luchean hunger",
        [CandidateName("luchean", "Lucian", "Lucian Hanga", 1749)],
        phrase_matches=[("luchean hunger", "Lucian Hanga", 1749)],
        word_fixes={"hangar": "Hanga"},
    )
    assert hints.phrase_fixes == {"luchean hunger": "Lucian Hanga"}
    assert "Confirmed full-name phrase" in hints.prompt_text

    s, ph, q, ent, applied = apply_deterministic_plan_fixes(
        "How much muscle mass and fat does Luchean Hunger have?",
        ["Luchean Hunger Muskelmasse", "hangar mappe"],
        ["Luchean Hunger"],
        ["Luchean Hunger", "muscle"],
        hints,
    )
    assert s == "How much muscle mass and fat does Lucian Hanga have?"
    assert "luchean" not in s.lower() and "hunger" not in s.lower()
    assert ph == ["Lucian Hanga Muskelmasse", "Hanga mappe"]
    assert q == ["Lucian Hanga"]
    assert "Lucian Hanga" in ent and "muscle" in ent
    assert applied["luchean hunger"] == "Lucian Hanga"
    assert applied["hangar"] == "Hanga"

    # Soft prompt-only suggestions (top_suggestions) are NOT auto-applied when LLM kept raw word.
    soft_only = build_corpus_hints(
        "wo ist hangar", [CandidateName("hangar", "Hanga", "Lucian Hanga", 40)]
    )
    s2, _, _, ent2, app2 = apply_deterministic_plan_fixes(
        "Wo ist hangar?", [], [], ["hangar"], soft_only
    )
    assert s2 == "Wo ist hangar?" and ent2 == ["hangar"] and app2 == {}


def test_tightened_asr_score_rejects_common_words_and_compound_substrings() -> None:
    from doktok_core.chat.corpus_asr import asr_token_score

    assert asr_token_score("passport", "passau", 50) == 0.0
    assert asr_token_score("rechnung", "verrechnungssysteme", 50) == 0.0
    assert asr_token_score("luchean", "lucian", 1700) > 0
    assert asr_token_score("hunger", "hanga", 1700) > 0


def test_compute_entity_token_fixes_context_single_and_place_protection() -> None:
    from doktok_core.chat.corpus_asr import (
        EntityLabelCandidate,
        apply_post_llm_entity_fixes,
        compute_entity_token_fixes,
    )

    labels = [
        EntityLabelCandidate(
            "Viviana Cotirlea", ("viviana", "cotirlea"), ("Viviana", "Cotirlea"), 2494
        ),
        EntityLabelCandidate("Lucian Hanga", ("lucian", "hanga"), ("Lucian", "Hanga"), 1749),
        EntityLabelCandidate("Daniel Hanga", ("daniel", "hanga"), ("Daniel", "Hanga"), 1176),
    ]
    prot = {"viviana": "Viviana", "honolulu": "Honolulu"}
    fixes = compute_entity_token_fixes(
        ["Viviana Cortirlea", "luchean hunger", "Honolulu"], labels, prot
    )
    assert fixes.get("cortirlea") == "Cotirlea"
    assert fixes.get("luchean") == "Lucian"
    assert fixes.get("hunger") == "Hanga"
    assert "honolulu" not in fixes and "viviana" not in fixes

    s, _ph, _q, ent, applied = apply_post_llm_entity_fixes(
        "When was Viviana Cortirlea last with Honolulu?",
        ["Viviana Cortirlea"],
        ["Viviana Cortirlea Honolulu"],
        ["Viviana Cortirlea", "Honolulu"],
        fixes,
        prot,
        "when was Viviana in Honolulu",
    )
    assert "Cotirlea" in s and "cortirlea" not in s.lower()
    assert "Honolulu" in s
    assert ent[0] == "Viviana Cotirlea" and "Honolulu" in ent
    assert applied.get("cortirlea") == "Cotirlea"


def test_enforce_protected_repairs_llm_mutated_user_token() -> None:
    from doktok_core.chat.corpus_asr import enforce_protected_tokens

    out, applied = enforce_protected_tokens(
        "Wann wurde Viviana Cortirlea geboren?",
        {"cotirlea": "Cotirlea", "viviana": "Viviana"},
        "Wann wurde Viviana Cotirlea geboren?",
    )
    assert out == "Wann wurde Viviana Cotirlea geboren?"
    assert applied == {"cortirlea": "Cotirlea"}
