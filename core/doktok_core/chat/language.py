"""Question/answer language resolution and localized refusals (voice & multilingual chat).

Answers in the language the user asked in (``de`` German, ``en`` English, ``ro`` Romanian) even
when document excerpts or graph relations are in another language. Refusal sentences are localized
too, and ``is_refusal_text`` recognizes every supported refusal wording so ``grounded`` and source
filtering never misclassify a German or Romanian abstention as a grounded answer.
"""

from __future__ import annotations

from langdetect import DetectorFactory, LangDetectException, detect_langs

DetectorFactory.seed = 0  # deterministic langdetect probabilities

SUPPORTED_LANGS = ("de", "en", "ro")

LANG_NAMES: dict[str, str] = {
    "de": "German",
    "en": "English",
    "ro": "Romanian",
}

# Kept in sync with pipeline_common.REFUSAL (asserted equal in unit tests).
DEFAULT_REFUSAL = "I could not find enough evidence in the indexed documents to answer that."

REFUSAL_BY_LANG: dict[str, str] = {
    "en": DEFAULT_REFUSAL,
    "de": (
        "Ich konnte in den indizierten Dokumenten keine ausreichenden Belege finden, "
        "um das zu beantworten."
    ),
    "ro": (
        "Nu am găsit suficiente dovezi în documentele indexate "
        "pentru a răspunde la această întrebare."
    ),
}


def normalize_lang_code(raw: str | None) -> str | None:
    """Map a BCP-47 tag or ISO code (``de-DE``, ``DE``, ``ro-RO``) to ``de``/``en``/``ro``."""
    if not raw:
        return None
    code = raw.strip().casefold()[:2]
    return code if code in SUPPORTED_LANGS else None


def refusal_for_language(lang: str | None) -> str:
    return REFUSAL_BY_LANG.get(lang or "en", DEFAULT_REFUSAL)


def is_refusal_text(text: str, lang: str | None = None) -> bool:
    """True for empty answers or any known refusal wording (default or localized)."""
    s = (text or "").strip()
    if not s:
        return True
    if lang and refusal_for_language(lang) in s:
        return True
    return any(r in s for r in REFUSAL_BY_LANG.values())


def detect_question_language(text: str) -> str | None:
    """Best match among ``de``/``en``/``ro`` for ``text`` (probability >= 0.45), or None."""
    sample = (text or "").strip()
    if len(sample) < 6:
        return None
    try:
        candidates = detect_langs(sample)
    except LangDetectException:
        return None
    for cand in candidates:
        code = normalize_lang_code(cand.lang)
        if code and cand.prob >= 0.45:
            return code
    return None


def resolve_answer_language(question: str, query_language: str | None) -> str | None:
    """Language code to force for answers when a voice/language hint was supplied.

    ``query_language=None`` returns ``None`` (legacy behavior unchanged). A valid tag
    (``de-DE``) wins over text detection; otherwise text picks among de/en/ro (fallback ``en``).
    """
    if query_language is None:
        return None
    hint = normalize_lang_code(query_language)
    if hint:
        return hint
    return detect_question_language(question) or "en"
