"""Pure detection, draft-verification, and correction helpers for heavy chat escalation (#1151).

All functions in this module are deterministic and make zero model or database calls. The draft
gate is deliberately conservative: it checks only explicitly cited spans, only fails on clear
identifier/owner/kind contradictions (or specific factual claims with no citation at all), and
returns ``None`` otherwise so ordinary grounded answers are not blocked.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from doktok_contracts.schemas import ChatTurn, SearchHit

from doktok_core.search_fold import fold_search_text

_REJECTION_PATTERNS = [
    r"\bthis is wrong\b",
    r"\bnot that\b",
    r"\bthis is the (?:german|romanian|english|french|italian|wrong|other)\b.{0,20}\bone\b",
    r"\bbelongs to\b.{1,60}\band not\b",
    r"\bnot the (?:romanian|german|english|french|italian|other|wrong)\b.{0,20}\bone\b",
    r"\banaly[sz]e again\b",
    r"\btry again\b",
    r"\bstill wrong\b",
    r"\bwrong (?:one|person|document|passport)\b",
    r"\bthis is not\b",
    r"\bthat(?:'s| is) not\b",
    r"\bnot\b.{1,30}\bi want\b",
    r"\bi want\b.{0,40}\bnot\b",
    r"\bfalsch\b",
    r"\bnicht\b.{1,40}\bsondern\b",
    r"\bgeh(?:[öo]|oe)rt nicht\b",
    r"\bdas ist nicht\b",
    r"\bgre[șs]it\b",
    r"\bnu asta\b",
    r"\bnu e al\b",
    r"\bnu apar[țt]ine\b",
    r"\b[îi]ncearc[ăa] din nou\b",
]
_REJECTION_RES = [re.compile(p, re.IGNORECASE) for p in _REJECTION_PATTERNS]

_CITED_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_NUM_TOKEN_RE = re.compile(r"(?<!\d)(?:\d[\s.\-]?){5,}\d(?!\d)")
_DATE_SEP_RE = re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{8}\b")
_MONTH_DATE_RE = re.compile(
    r"\b\d{1,2}\s+(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|mai|martie|ianuarie|"
    r"februarie|aprilie|iunie|iulie|septembrie|octombrie|noiembrie|decembrie)\b",
    re.IGNORECASE,
)
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)

_GENERIC_TARGET_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "der",
        "die",
        "das",
        "und",
        "not",
        "nicht",
        "pasaport",
        "passport",
        "reisepass",
        "document",
        "documents",
        "dokument",
        "last",
        "latest",
        "first",
        "find",
        "mrs",
        "prof",
        "herr",
        "frau",
    }
)


def is_rejection_feedback(text: str) -> bool:
    """Conservatively detect a user's rejection/correction of a previous answer (EN/DE/RO).

    Callers should apply automatic escalation when prior assistant history exists, so short
    phrases like ``"try again"`` in a first-turn prompt are not treated as corrections here.
    """
    t = (text or "").strip()
    if not t:
        return False
    return any(rx.search(t) for rx in _REJECTION_RES)


def rejection_streak(question: str, history: Sequence[ChatTurn]) -> int:
    """Return 1 + consecutive prior user rejection turns (skipping assistant replies), else 0.

    Returns 0 when ``question`` is not rejection feedback or ``history`` has no assistant turn.
    """
    if not is_rejection_feedback(question):
        return 0
    if not any(t.role == "assistant" for t in history):
        return 0
    count = 1
    for turn in reversed(history):
        if turn.role == "user":
            if is_rejection_feedback(turn.content):
                count += 1
            else:
                break
    return count


def cited_hit_numbers(answer_text: str) -> set[int]:
    out: set[int] = set()
    for grp in _CITED_RE.findall(answer_text or ""):
        for part in grp.split(","):
            try:
                out.add(int(part.strip()))
            except ValueError:
                continue
    return out


def cited_hits_for_answer(answer_text: str, hits: Sequence[SearchHit]) -> list[SearchHit]:
    """Map ``[n]`` markers using the exact 1-based ``hits[n - 1]`` prompt numbering."""
    out: list[SearchHit] = []
    for n in sorted(cited_hit_numbers(answer_text)):
        if 1 <= n <= len(hits):
            h = hits[n - 1]
            if all(existing.chunk_id != h.chunk_id for existing in out):
                out.append(h)
    return out


def _long_identifiers(text: str) -> list[str]:
    out: list[str] = []
    for match in _NUM_TOKEN_RE.findall(text or ""):
        compact = re.sub(r"\D", "", match)
        if len(compact) < 6:
            continue
        if _DATE_SEP_RE.fullmatch(match.strip()):
            continue
        if compact not in out:
            out.append(compact)
    return out


def _has_specific_facts(text: str, identifiers: Sequence[str]) -> bool:
    return bool(identifiers or _DATE_SEP_RE.search(text or "") or _MONTH_DATE_RE.search(text or ""))


def draft_gate_failure(
    answer_text: str,
    cited_hits: Sequence[SearchHit],
    *,
    target_person_terms: Sequence[str],
    exclude_person_terms: Sequence[str] = (),
    require_doc_kind: Sequence[str] = (),
) -> str | None:
    """Return a failure reason when a draft contradicts or lacks cited evidence, else ``None``.

    Checks run only against ``cited_hits`` (the caller maps ``[n]`` via prompt numbering):
    1. Long identifiers (>=6 digits after removing internal separators, excluding formatted dates)
       must appear in cited text digits. Specific factual numbers/dates with no cited source fail.
    2. When ``target_person_terms`` is given, ALL distinctive folded target tokens (given + surname)
       must appear as whole words in cited text; excluded person tokens must not appear as whole
       words unless all target tokens co-occur in that cited text.
    3. When ``require_doc_kind`` is given and the answer states specific dates/numbers, cited text
       must mention at least one folded document-kind term.
    """
    text = (answer_text or "").strip()
    cited_text = "\n".join((h.text or h.snippet or "") for h in cited_hits)
    cited_folded = fold_search_text(cited_text)
    cited_digits = re.sub(r"\D", "", cited_text)
    identifiers = _long_identifiers(text)

    def has_word(tok: str) -> bool:
        return re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", cited_folded) is not None

    if not text:
        return "empty draft"
    if not cited_hits and _has_specific_facts(text, identifiers):
        return "answer cites no valid sources"

    for ident in identifiers:
        if ident not in cited_digits:
            return "identifier not found verbatim in cited source"

    target_tokens = [
        tok
        for term in target_person_terms
        for tok in _TOKEN_RE.findall(fold_search_text(term))
        if len(tok) >= 3 and tok not in _GENERIC_TARGET_WORDS
    ]
    target_tokens = list(dict.fromkeys(target_tokens))
    target_matched = bool(target_tokens) and all(has_word(tok) for tok in target_tokens)
    if target_tokens and not target_matched:
        return "cited span is about a different person"

    excluded_tokens = [
        [
            tok
            for tok in _TOKEN_RE.findall(fold_search_text(term))
            if len(tok) >= 3 and tok not in _GENERIC_TARGET_WORDS
        ]
        for term in exclude_person_terms
    ]
    if not target_matched and any(
        toks and all(has_word(tok) for tok in toks) for toks in excluded_tokens
    ):
        return "cited span is about a different person"

    kind_terms = [
        fold_search_text(k).strip() for k in require_doc_kind if fold_search_text(k).strip()
    ]
    if (
        kind_terms
        and _has_specific_facts(text, identifiers)
        and not any(term in cited_folded for term in kind_terms)
    ):
        label = "passport" if "passport" in kind_terms else kind_terms[0]
        return f"cited span is not a {label} document"

    return None
