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
