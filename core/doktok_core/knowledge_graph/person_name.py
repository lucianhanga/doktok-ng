"""Deterministic person-name cleaning for KG node identity, display names and alias keys (#968).

Pure domain logic — no LLM, no DB. Used by ``canonical_entity_id`` (PERSON), ``EntityGraphFeature``
and ``RelationExtractFeature`` so title/honorific variants ('frau viviana cotirlea', 'cotirlea,
viviana mrs', 'cotirlea/vivianamrs') mint the SAME clean node id directly at write time, and every
node gets a clean human-readable ``display_name`` (middle name(s) in parentheses, e.g.
``Viviana (Cornelia) Cotirlea``).

Joint two-person blobs ("X und Y", "X u. Y", "X & Y") are flagged ``is_joint=True`` so the graph
processors skip minting a fake single-person node for them (individual clean person mention rows in
the document still create/link their own nodes). Concatenated single-token names and OCR typos are
handled by the KAG-2 cascade (``entity_resolution.py``), not guessed blindly here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from doktok_core.entities.ner import normalize_entity_name

_SUBTOKEN_RE = re.compile(r"\w+")
_CONJUNCTION_RE = re.compile(r"\s+(?:und|u\.|si|și)\s+|\s*&\s*", re.IGNORECASE)
_SEPARATORS_RE = re.compile(r"[/,;:()\[\]{}@=+_\\|]")
_TITLE_TOKENS: frozenset[str] = frozenset(
    {
        "frau",
        "herr",
        "herrn",
        "fräulein",
        "fraulein",
        "mrs",
        "mr",
        "ms",
        "miss",
        "dr",
        "prof",
        "doamna",
        "domnul",
        "domn",
        "dl",
        "dra",
    }
)
# Academic/professional titles only stripped when enough other words remain for a full name.
_DEGREE_TOKENS: frozenset[str] = frozenset({"ing", "mag", "dipl", "jur", "med", "dent"})
_PARTICLES: frozenset[str] = frozenset(
    {
        "von",
        "van",
        "der",
        "den",
        "de",
        "la",
        "del",
        "della",
        "di",
        "da",
        "du",
        "zu",
        "zur",
        "le",
        "ten",
        "ter",
    }
)


@dataclass(frozen=True)
class CleanPersonName:
    words: tuple[str, ...]  # clean cased words, hyphenated words kept intact
    node_value: str  # natural-order clean words joined by spaces (casing preserved, hyphens split)
    sort_key: str  # sorted unique sub-token key (hyphens split, matching normalize_entity_name)
    display_name: str  # e.g. "Viviana (Cornelia) Cotirlea"
    given_name: str | None
    middle_names: tuple[str, ...]
    family_name: str | None
    is_joint: bool


def _cap_word(word: str) -> str:
    return "-".join(p[:1].upper() + p[1:].lower() for p in word.split("-") if p)


def _clean_words(text: str) -> tuple[list[str], bool]:
    """Tokenize a person surface, stripping titles and glued 'mrs' suffixes.

    Returns ``(words, is_joint)``. Comma-inverted 'Last, First [Middle]' is reordered to
    'First [Middle] Last' before other separators are replaced.
    """
    src = " ".join((text or "").split()).strip()
    if not src:
        return [], False

    joint_parts = [p for p in _CONJUNCTION_RE.split(src) if p.strip()]
    if len(joint_parts) >= 2:
        return [], True

    for sep in (",", "/"):
        if src.count(sep) == 1:
            left, right = src.split(sep, 1)
            if left.strip() and right.strip():
                src = f"{right} {left}"
                break

    src = _SEPARATORS_RE.sub(" ", src)
    raw_words = [w.strip(".-'’") for w in src.split() if w.strip(".-'’")]

    words: list[str] = []
    for w in raw_words:
        low = w.casefold()
        if low in _TITLE_TOKENS:
            continue
        if low.endswith("mrs") and len(low) > 4 and low[:-3].isalpha():
            w = w[:-3]
            low = w.casefold()
        if not w:
            continue
        words.append(w)

    if len(words) >= 3:
        words = [w for w in words if w.casefold() not in _DEGREE_TOKENS]
    return words, False


def clean_person_name(text: str, raw_text: str | None = None) -> CleanPersonName:
    """Clean a PERSON mention into canonical node key, parts and display name.

    ``raw_text`` supplies original casing for ``display_name``/name parts when available (falling
    back to ``text``). Word order follows the surface (or comma-inverted order); ``sort_key`` is
    order-independent.
    """
    source = raw_text if (raw_text and raw_text.strip()) else text
    words, is_joint = _clean_words(source)
    if not words and raw_text and raw_text.strip() and source != text:
        words, is_joint = _clean_words(text)
    if is_joint:
        return CleanPersonName((), "", "", "", None, (), None, True)

    sub_tokens = sorted({s for w in words for s in _SUBTOKEN_RE.findall(w.casefold())})
    sort_key = " ".join(sub_tokens) or normalize_entity_name(source)
    node_value = " ".join(sub for w in words for sub in w.split("-") if sub)

    given: str | None = None
    middles: list[str] = []
    family: str | None = None
    if len(words) >= 2:
        tail = len(words) - 1
        # Attach surname particles ('von', 'de la', 'van der') to the family name.
        particle_start = tail
        while particle_start - 1 >= 1 and words[particle_start - 1].casefold() in _PARTICLES:
            particle_start -= 1
        family_words = words[particle_start:]
        given = _cap_word(words[0])
        middles = [_cap_word(w) for w in words[1:particle_start]]
        family = " ".join(
            w.casefold() if w.casefold() in _PARTICLES else _cap_word(w) for w in family_words
        )

    if given and family:
        # 'Viviana-Cornelia' + middle-less display -> 'Viviana (Cornelia) ...'.
        given_parts = [p for p in given.split("-") if p]
        given_disp = given_parts[0]
        middles_disp = given_parts[1:] + middles
        mid_str = f" ({', '.join(middles_disp)})" if middles_disp else ""
        display = f"{given_disp}{mid_str} {family}"
    elif words:
        display = " ".join(_cap_word(w) for w in words)
    else:
        display = ""

    return CleanPersonName(
        tuple(words),
        node_value,
        sort_key,
        display,
        given,
        tuple(middles),
        family,
        False,
    )


def person_name_metadata(clean: CleanPersonName) -> dict[str, object]:
    """Metadata payload for a PERSON KG node from a cleaned name (includes auto-display flag)."""
    meta: dict[str, object] = {"display_name_auto": True}
    if clean.family_name and len(clean.words) >= 2:
        meta["family_name"] = clean.family_name
        meta["name_parse_confidence"] = 0.8 if clean.given_name else 0.6
    if clean.given_name:
        meta["given_name"] = clean.given_name
    if clean.middle_names:
        meta["middle_names"] = list(clean.middle_names)
    return meta
