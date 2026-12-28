"""Deterministic person-name cleaning for KG node identity, display names and alias keys (#968).

Pure domain logic — no LLM, no DB. Used by ``canonical_entity_id`` (PERSON), ``EntityGraphFeature``
and ``RelationExtractFeature`` so title/honorific variants ('frau viviana cotirlea', 'cotirlea,
viviana mrs', 'cotirlea/vivianamrs') mint the SAME clean node id directly at write time, and every
node gets a clean human-readable ``display_name`` (middle name(s) in parentheses, e.g.
``Viviana Cornelia Cotirlea`` — plain spaces, no parentheses, #1061).

Joint two-person blobs ("X und Y", "X u. Y", "X & Y") are flagged ``is_joint=True`` so the graph
processors skip minting a fake single-person node for them (individual clean person mention rows in
the document still create/link their own nodes). Concatenated single-token names and OCR typos are
handled by the KAG-2 cascade (``entity_resolution.py``), not guessed blindly here.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from doktok_core.entities.ner import normalize_entity_name

_SUBTOKEN_RE = re.compile(r"\w+")
_CONJUNCTION_RE = re.compile(r"\s+(?:und|u\.|si|și)\s+|\s*&\s*", re.IGNORECASE)
_SEPARATORS_RE = re.compile(r"[/,;:()\[\]{}@=+_\\|]")
# Split glued interior dots between letters ("lucian.cosmin" -> "lucian cosmin",
# "daniel..anga" -> "daniel anga") without touching spaced initials ("J. R.") or decimals.
_INTERIOR_DOT_RE = re.compile(r"(?<=[^\W\d_])\.+(?=[^\W\d_])")
# Split title dots ("dr.med." -> "dr med") without breaking initials ("J. R.").
_TITLE_DOT_RE = re.compile(
    r"\b(dr|prof|med|mag|dipl|jur|dent|phil|rer|univ|frau|herr)\.\s*(?=[a-zA-ZÄÖÜäöü])",
    re.IGNORECASE,
)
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
    display_name: str  # e.g. "Viviana Cornelia Cotirlea" (plain spaces)
    given_name: str | None
    middle_names: tuple[str, ...]
    family_name: str | None
    is_joint: bool


def _cap_word(word: str) -> str:
    return "-".join(p[:1].upper() + p[1:].lower() for p in word.split("-") if p)


_SPACED_LETTER_TOKEN = re.compile(r"^[^\W\d_]$")


def collapse_ocr_spaced_letters(text: str) -> str:
    """Collapse OCR letter-spaced runs ('H a n g a' -> 'Hanga') while keeping initials ('J R').

    Sub-runs split at an uppercase token following a lowercase one ('l u c i a n H a n g a').
    Two-letter runs are left alone because they are typically initials.
    """
    toks = (text or "").split()
    out: list[str] = []
    i = 0
    n = len(toks)
    while i < n:
        if _SPACED_LETTER_TOKEN.match(toks[i]):
            j = i
            while j < n and _SPACED_LETTER_TOKEN.match(toks[j]):
                j += 1
            run = toks[i:j]
            k = 0
            m = len(run)
            while k < m:
                e = k + 1
                while e < m:
                    if run[e][:1].isupper() and run[e - 1][:1].islower():
                        break
                    e += 1
                sub = run[k:e]
                if len(sub) >= 3:
                    joined = "".join(sub)
                    out.append(_cap_word(joined))
                else:
                    out.extend(sub)
                k = e
            i = j
        else:
            out.append(toks[i])
            i += 1
    return " ".join(out)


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

    src = collapse_ocr_spaced_letters(src)

    for sep in (",", "/"):
        if src.count(sep) == 1:
            left, right = src.split(sep, 1)
            if left.strip() and right.strip():
                src = f"{right} {left}"
                break

    for _ in range(3):
        nxt = _TITLE_DOT_RE.sub(lambda m: m.group(1) + " ", src)
        if nxt == src:
            break
        src = nxt
    src = _INTERIOR_DOT_RE.sub(" ", src)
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

    non_degree = [w for w in words if w.casefold() not in _DEGREE_TOKENS]
    if non_degree:
        words = non_degree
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
        # Never assert a 1-letter junk surname from OCR fragments like 'H a n g a' -> 'A' (#1128).
        if len(re.findall(r"[^\W\d_]", family)) < 2 or family.casefold() in _TITLE_TOKENS:
            family = None

    if given and family:
        # Plain spaces everywhere in display (user preference #1061), incl. hyphenated given parts.
        disp_words = [sub for part in [given, *middles] for sub in part.split("-") if sub]
        display = " ".join([*disp_words, family])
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


_RAW_HONORIFIC_RE = re.compile(
    r"^(?:dr|prof|frau|herr|mrs|mr|ms|mag|dipl)\b|^dr\.|^prof\.", re.IGNORECASE
)
_LABEL_TITLE_SET = frozenset(set(_TITLE_TOKENS) | set(_DEGREE_TOKENS) | {"hon", "med"})


def plain_label(text: str) -> str:
    """Normalize a display label to plain spaces (no parentheses or middle-name commas)."""
    out = (text or "").replace("(", " ").replace(")", " ").replace(",", " ")
    return re.sub(r"\s+", " ", out).strip()


def person_junk_penalty(n: object) -> int:
    """Readability penalty: honorific residue, digits, long glued tokens."""
    nv = str(getattr(n, "normalized_value", "") or "")
    clean = clean_person_name(nv)
    penalty = 0
    for t in clean.sort_key.split():
        if any(ch.isdigit() for ch in t):
            penalty += 3
        elif not t.isalpha() and len(t) > 1:
            penalty += 1
    for w in clean.words:
        if len(w) >= 14 and "-" not in w:
            penalty += 2  # unsegmented concatenation
    if "@" in nv:
        penalty += 3
    if _RAW_HONORIFIC_RE.match(nv.strip()):
        penalty += 3  # raw value still carries title prefix (e.g. 'dr.med....')
    return penalty


def label_cleanliness_key(label: str) -> tuple[int, int, str]:
    """Lower is a more human-readable display label (no titles/glued blobs/digits)."""
    words = [w for w in plain_label(label).split() if w]
    pen = 0
    for w in words:
        low = w.strip(".-'’").casefold()
        if low in _LABEL_TITLE_SET:
            pen += 5
        if "." in w.strip("."):
            pen += 4  # glued dotted tokens like 'dr.med.grigore...'
        if any(ch.isdigit() for ch in w):
            pen += 3
        if len(w) >= 14 and "-" not in w:
            pen += 4
    return (pen, -len(words), plain_label(label).casefold())


def best_person_display_label(labels: list[str]) -> str:
    """Pick the most human-readable label from candidate surfaces in plain spaces."""
    cands = [plain_label(x) for x in labels if x and plain_label(x)]
    if not cands:
        return ""
    best = min(cands, key=label_cleanliness_key)
    return plain_label(best)


def entity_display_label(e: object) -> str:
    nv = str(getattr(e, "normalized_value", "") or "")
    disp = getattr(e, "display_name", None)
    clean = clean_person_name(nv)
    if clean.display_name and len(clean.words) >= 2:
        return plain_label(clean.display_name)
    return plain_label(str(disp or clean.display_name or nv))


def _fold_alpha_tokens(text: str) -> list[str]:
    norm = unicodedata.normalize("NFKD", (text or "").casefold())
    folded = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return re.findall(r"[a-z]+", folded)


def clean_person_label_text(label: str | None) -> str:
    """Clean a display label (OCR spaces collapsed, titles/parens stripped) to plain words."""
    if not label:
        return ""
    s = str(label).replace("(", " ").replace(")", " ")
    clean = clean_person_name(s, s)
    if clean.display_name:
        return plain_label(clean.display_name)
    return plain_label(s)


def _eligible_person_candidates(normalized_value: str) -> tuple[CleanPersonName, str]:
    """Canonical clean base from node identity + its canonical sort_key (eligibility gate)."""
    base = clean_person_name(normalized_value, normalized_value)
    return base, base.sort_key


def choose_auto_person_display(
    existing_display: str | None,
    votes_raw: object,
    incoming_display: str | None,
    normalized_value: str,
) -> tuple[str | None, dict[str, int]]:
    """Choose auto person display label (#1142, fixes #1128 label scoring).

    Rules:
    1. Eligible labels ONLY — after cleaning, a label's ``clean_person_name.sort_key`` must EQUAL
       canonical ``normalized_value``'s clean ``sort_key``. OCR spelling typos (Cortirlea vs
       Cotirlea, Gfegor vs Gregor) can NEVER compete with or override canonical spelling.
    2. Among eligible labels (casing variants, same clean tokens), rank by:
       (a) same natural word order as canonical node value first (never pick 'Cotarlea Magdalena'),
       (b) highest frequency votes, (c) cleanliness penalty, (d) deterministic label string.
    """
    base, want_key = _eligible_person_candidates(normalized_value)
    base_disp = clean_person_label_text(base.display_name or base.node_value)
    base_norm_order = " ".join(_fold_alpha_tokens(base.node_value))

    eligible_votes: dict[str, int] = {}

    def _accum(label: str | None, weight: int = 1) -> None:
        if not label:
            return
        lbl = clean_person_label_text(label)
        if not lbl or clean_person_name(lbl, lbl).sort_key != want_key:
            return  # spelling/token-set mismatch — never a display candidate
        eligible_votes[lbl] = eligible_votes.get(lbl, 0) + weight

    if isinstance(votes_raw, dict):
        for k, v in votes_raw.items():
            if isinstance(k, str) and k and isinstance(v, (int, float)) and v > 0:
                _accum(k, int(v))
    _accum(incoming_display, 1)
    _accum(existing_display, 0)  # credit 0 — added via setdefault below if missing and eligible
    if existing_display:
        ex_lbl = clean_person_label_text(existing_display)
        if ex_lbl and clean_person_name(ex_lbl, ex_lbl).sort_key == want_key:
            eligible_votes.setdefault(ex_lbl, 1)
    if base_disp:
        eligible_votes.setdefault(base_disp, 1)

    # Bound vote map to top 12 AFTER eligibility filtering.
    top = sorted(eligible_votes.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
    votes = dict(top)

    def _rank(lbl: str) -> tuple[int, int, int, str]:
        c = clean_person_name(lbl, lbl)
        lbl_order = " ".join(_fold_alpha_tokens(" ".join(c.words)))
        order_pen = 0 if lbl_order == base_norm_order else 1
        pen = label_cleanliness_key(lbl)[0]
        return (order_pen, -votes[lbl], pen, lbl)

    if not votes:
        return (base_disp or None), ({base_disp: 1} if base_disp else {})
    best = min(votes.keys(), key=_rank)
    return best, votes
