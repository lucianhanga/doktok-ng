"""Corpus-learned query spelling correction (pure noisy-channel scorer, no LLM/dict) (#1087).

Given a rare or absent query word and ``pg_trgm`` candidate tokens from ``document_entities``
(each with its distinct document frequency ``dc``), suggest 1-2 attested corpus spellings to add
as OR variants alongside the original query word. Never replaces the original term and never
touches well-attested corpus words (``doc_count >= min_docs``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence

_WORD_SAFE = re.compile(r"^[a-z]{4,24}$")


def levenshtein_bounded(a: str, b: str, max_dist: int) -> int:
    """Edit distance between ``a`` and ``b`` capped at ``max_dist + 1`` (early cutoff)."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i] + [0] * len(b)
        row_min = i
        lo = max(1, i - max_dist)
        hi = min(len(b), i + max_dist)
        if lo > 1:
            cur[lo - 1] = max_dist + 1
        for j in range(lo, hi + 1):
            cost = 0 if ca == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if cur[j] < row_min:
                row_min = cur[j]
        for j in range(hi + 1, len(b) + 1):
            cur[j] = max_dist + 1
        if row_min > max_dist:
            return max_dist + 1
        prev = cur
    return prev[len(b)]


def max_edit_for_word(word: str) -> int:
    """Classic noisy-channel edit budget: 1 edit for 4-7 char words, 2 for 8+ char words."""
    return 1 if len(word) <= 7 else 2


def select_spell_corrections(
    word: str,
    candidates: Sequence[tuple[str, int]],
    *,
    min_docs: int = 3,
    max_out: int = 2,
) -> list[str]:
    """Pick up to ``max_out`` frequent corpus spellings within bounded edit distance of ``word``.

    ``candidates`` is ``[(candidate_folded_token, document_count)]`` (ideally including ``word``
    itself when present). Returns ``[]`` when ``word`` is already attested in ``>= min_docs``
    documents or when no frequent candidate is close enough.
    """
    w = (word or "").strip().lower()
    if not _WORD_SAFE.fullmatch(w):
        return []
    freqs = {c.lower(): dc for c, dc in candidates if c}
    if freqs.get(w, 0) >= min_docs:
        return []

    max_edit = max_edit_for_word(w)
    scored: list[tuple[float, int, str]] = []
    seen: set[str] = set()
    for cand, dc in candidates:
        c = (cand or "").strip().lower()
        if c in seen or c == w or dc < min_docs:
            continue
        seen.add(c)
        if not _WORD_SAFE.fullmatch(c):
            continue
        if abs(len(c) - len(w)) > max_edit:
            continue
        d = levenshtein_bounded(w, c, max_edit)
        if d == 0 or d > max_edit:
            continue
        if d / max(len(w), len(c)) > 0.25:
            continue
        # Log-frequency prior vs edit penalty: 1 edit needs dc>=3, 2 edits need dc>=10.
        score = math.log(dc + 1) - 1.2 * d
        if score <= 0:
            continue
        scored.append((score, dc, c))

    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    if not scored:
        return []
    best_score = scored[0][0]
    out = [c for s, _dc, c in scored if s >= best_score - 1.0][:max_out]
    return out
