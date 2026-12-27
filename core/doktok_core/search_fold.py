"""Shared diacritic/umlaut folding and multilingual doc-term aliases (#1086).

``fold_search_text`` mirrors the IMMUTABLE SQL function ``doktok_fold`` in migration 0065 exactly
(same single-character lowercase translate table + ``ß -> ss`` pre-replace). Postgres indexes and
filters use ``doktok_fold``; Python query builders use ``fold_search_text`` so both sides fold
identically without relying on Postgres STABLE ``unaccent()`` inside generated/index expressions.

German umlaut query variants cover BOTH conventions (``ü -> ue`` like Elasticsearch
``german_normalization`` and ``ü -> u`` diacritic stripping) plus the original umlaut form.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

# Lowercase single-char -> single-char replacements (matches SQL translate($1, chars, repls)).
FOLD_MAP_DICT: dict[str, str] = {
    "ä": "a",
    "à": "a",
    "á": "a",
    "â": "a",
    "ã": "a",
    "å": "a",
    "ö": "o",
    "ò": "o",
    "ó": "o",
    "ô": "o",
    "õ": "o",
    "ø": "o",
    "ü": "u",
    "ù": "u",
    "ú": "u",
    "û": "u",
    "é": "e",
    "è": "e",
    "ê": "e",
    "ë": "e",
    "í": "i",
    "ì": "i",
    "î": "i",
    "ï": "i",
    "ñ": "n",
    "ç": "c",
    "ý": "y",
    "ÿ": "y",
    "ă": "a",
    "ș": "s",
    "ş": "s",
    "ț": "t",
    "ţ": "t",
}
_FOLD_TRANS = str.maketrans(FOLD_MAP_DICT)

_UMLAUT_UE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})


def fold_search_text(text: str) -> str:
    """Lowercase + ``ß->ss`` + single-char diacritic fold (parity with SQL ``doktok_fold``)."""
    return (text or "").lower().replace("ß", "ss").translate(_FOLD_TRANS)


def umlaut_ue_form(lower_word: str) -> str:
    """``führerschein -> fuehrerschein`` for already-lowercase input (German ue expansion)."""
    return lower_word.translate(_UMLAUT_UE)


def ue_to_u_form(lower_word: str) -> str:
    """``fuehrerschein -> fuhrerschein`` (also ae/oe) — safe inside OR variant groups only."""
    out: list[str] = []
    i = 0
    n = len(lower_word)
    while i < n:
        if i + 1 < n and lower_word[i] in "aou" and lower_word[i + 1] == "e":
            out.append(lower_word[i])
            i += 2
        else:
            out.append(lower_word[i])
            i += 1
    return "".join(out)


def query_umlaut_variants(word: str) -> list[str]:
    """Ordered deduped lowercase forms for query matching: original, ue-expanded, folded, ue->u."""
    lw = (word or "").strip().lower()
    if not lw:
        return []
    out: list[str] = []
    for v in (lw, umlaut_ue_form(lw), fold_search_text(lw), ue_to_u_form(lw)):
        if v and v not in out:
            out.append(v)
    return out


@dataclass(frozen=True)
class DocTermGroup:
    tokens: tuple[str, ...]  # canonical German/index keywords (umlaut + ue forms listed)
    phrases: tuple[str, ...]  # multilingual triggers matched folded on input query


DOC_TERM_GROUPS: tuple[DocTermGroup, ...] = (
    DocTermGroup(
        tokens=("Führerschein", "Fuehrerschein", "Fahrerlaubnis"),
        phrases=(
            "driver license",
            "drivers license",
            "driver's license",
            "driving license",
            "driving licence",
            "drivers licence",
            "permis de conducere",
            "führerschein",
            "fuehrerschein",
            "fuhrerschein",
            "fahrerlaubnis",
        ),
    ),
    DocTermGroup(
        tokens=("Reisepass", "Passport"),
        phrases=("passport", "reisepass", "pașaport", "pasaport"),
    ),
    DocTermGroup(
        tokens=("Personalausweis",),
        phrases=("id card", "identity card", "personalausweis", "carte de identitate", "buletin"),
    ),
    DocTermGroup(
        tokens=("Einbürgerung", "Einbuergerung"),
        phrases=(
            "naturalisation",
            "naturalization",
            "einbürgerung",
            "einburgerung",
            "einbuergerung",
            "cetățenie germană",
        ),
    ),
    DocTermGroup(
        tokens=("Geburtsurkunde",),
        phrases=("birth certificate", "geburtsurkunde", "certificat de naștere"),
    ),
    DocTermGroup(
        tokens=("Heiratsurkunde",),
        phrases=("marriage certificate", "heiratsurkunde", "certificat de căsătorie"),
    ),
    DocTermGroup(
        tokens=("Meldebescheinigung", "Anmeldung"),
        phrases=("registration certificate", "meldebescheinigung"),
    ),
    DocTermGroup(
        tokens=("Aufenthaltstitel", "Aufenthaltsgenehmigung"),
        phrases=("residence permit", "aufenthaltstitel", "aufenthaltsgenehmigung"),
    ),
)


def matched_doc_term_groups(terms: Sequence[str]) -> list[DocTermGroup]:
    """Groups triggered by any folded phrase in the input terms (deduped in group order)."""
    hay = fold_search_text(" | ".join(terms))
    out: list[DocTermGroup] = []
    for g in DOC_TERM_GROUPS:
        for ph in g.phrases:
            folded_ph = fold_search_text(ph)
            if folded_ph and re.search(rf"(?<!\w){re.escape(folded_ph)}(?!\w)", hay):
                out.append(g)
                break
    return out


def alias_token_folds(query: str) -> list[str]:
    """Folded single-word synonym tokens for matching stored entity token values."""
    out: list[str] = []
    for g in matched_doc_term_groups([query]):
        for tok in g.tokens:
            for v in query_umlaut_variants(tok):
                fv = fold_search_text(v)
                if fv and fv not in out:
                    out.append(fv)
            fv_direct = fold_search_text(tok)
            if fv_direct not in out:
                out.append(fv_direct)
    return out


def alias_covered_folded_words(query: str) -> set[str]:
    """Folded trigger words already represented by an alias group (excluded from strict AND)."""
    out: set[str] = set()
    for g in matched_doc_term_groups([query]):
        for ph in g.phrases:
            for w in re.findall(r"\w+", ph.lower()):
                out.add(fold_search_text(w))
    return out
