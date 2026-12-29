"""Pure entity-to-document bridge ranking and graph-to-text alias selection (#1087).

Given content tokens from a query and candidate KG surfaces (canonical ``kg_entities``
``normalized_value`` / ``display_name``, folded), pick a small, high-confidence set of canonical
entity ids and clean surface spellings. Retrieval then uses:
1. ``kg_entity_mentions`` to softly boost documents mentioning those canonical entities.
2. Clean canonical/alias surfaces as extra OR lexical groups (graph -> text alias feedback).

No LLM calls, no hard filters, and no static multilingual doc-term synonym tables.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from doktok_core.search_fold import fold_search_text

_WORD_RE = re.compile(r"\w+", re.UNICODE)

_BRIDGE_ENTITY_TYPES = frozenset({"PERSON", "ORG", "GPE", "LOCATION"})

_HONORIFIC_PREFIXES = frozenset(
    {"frau", "herr", "herrn", "dr", "prof", "mr", "mrs", "ms", "miss", "fraulein"}
)

_BRIDGE_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "was",
        "were",
        "are",
        "that",
        "this",
        "have",
        "has",
        "had",
        "not",
        "but",
        "when",
        "what",
        "who",
        "how",
        "why",
        "which",
        "where",
        "about",
        "into",
        "your",
        "you",
        "our",
        "their",
        "his",
        "her",
        "its",
        "been",
        "will",
        "would",
        "could",
        "should",
        "can",
        "does",
        "did",
        "all",
        "any",
        "each",
        "many",
        "much",
        "number",
        "count",
        "documents",
        "document",
        "files",
        "file",
        "list",
        "show",
        "tell",
        "give",
        "find",
        "search",
        "der",
        "die",
        "das",
        "ein",
        "eine",
        "einen",
        "einem",
        "einer",
        "eines",
        "und",
        "oder",
        "mit",
        "von",
        "vom",
        "zum",
        "zur",
        "im",
        "am",
        "auf",
        "aus",
        "fur",
        "bei",
        "nach",
        "uber",
        "unter",
        "ist",
        "sind",
        "war",
        "wurde",
        "wurden",
        "wann",
        "wie",
        "wer",
        "welche",
        "welcher",
        "welches",
        "nicht",
        "auch",
        "als",
        "ich",
        "wir",
        "sie",
        "er",
        "es",
        "den",
        "dem",
        "des",
        "din",
        "pentru",
        "care",
        "este",
        "sunt",
        "sau",
        "dar",
        "cum",
        "cand",
        "unde",
        "cati",
        "cate",
        "cateva",
        "documente",
        "documentul",
        "acte",
        "actele",
        "sa",
        "se",
        "in",
        "pe",
        "la",
        "cu",
        "de",
        "un",
        "o",
        "ai",
        "al",
        "ale",
        "lui",
        "ei",
        "lor",
        "get",
        "got",
        "bekam",
        "werde",
        "bekame",
        "became",
        "finde",
        "finden",
        "findet",
        "suche",
        "suchen",
        "zeig",
        "zeige",
        "zeigen",
        "bitte",
        "eintrag",
        "eintrage",
        "letzte",
        "letzter",
        "letztes",
        "letzten",
        "neueste",
        "neuesten",
        "zuletzt",
        "latest",
        "last",
        "newest",
    }
)


def bridge_query_token_info(text: str, *, max_tokens: int = 8) -> list[tuple[str, bool]]:
    """``[(folded_token, is_capitalized_in_raw)]`` for non-stopword query tokens."""
    out: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for m in _WORD_RE.finditer(text or ""):
        raw = m.group(0)
        lw = raw.lower()
        if lw in _BRIDGE_STOPWORDS:
            continue
        if len(raw) < 4 and not (len(raw) == 3 and raw[:1].isupper() and lw.isalpha()):
            continue
        ft = fold_search_text(lw)
        if len(ft) < 3 or ft in _BRIDGE_STOPWORDS or ft in seen:
            continue
        seen.add(ft)
        out.append((ft, raw[:1].isupper()))
        if len(out) >= max_tokens:
            break
    return out


def bridge_query_tokens(text: str, *, max_tokens: int = 8) -> list[str]:
    """Folded content tokens for entity seed lookup (stopwords and very short tokens dropped)."""
    return [t for t, _cap in bridge_query_token_info(text, max_tokens=max_tokens)]


@dataclass(frozen=True)
class EntityCandidate:
    entity_id: str  # resolved canonical entity id
    entity_type: str
    surface: str  # folded canonical surface (normalized_value or display_name)
    is_alias: bool = False


def _surface_words(surface: str) -> list[str]:
    return [w for w in re.findall(r"\w+", surface) if w]


def _token_match_quality(token: str, words: Sequence[str]) -> float:
    """How well one folded query token matches folded surface ``words`` (0..1)."""
    if not words or len(words) > 5:
        return 0.0
    if words[0] == token and len(words) == 1:
        return 1.0
    if token in words:
        return 0.78 if words[0] == token else 0.62
    return 0.0


def rank_entity_seeds(
    tokens: Sequence[str],
    candidates: Sequence[EntityCandidate],
    *,
    capitalized: Mapping[str, bool] | None = None,
    per_token_cap: int = 5,
    max_seeds: int = 8,
) -> list[tuple[str, float]]:
    """Rank canonical entities for the query tokens and return ``[(entity_id, weight)]``.

    Caps candidates per token (popular names), weights capitalized tokens higher than generic
    lowercase words, rewards multi-token coverage, and applies an absolute + relative cutoff so
    weak partial-name or common-noun noise is dropped.
    """
    uniq_tokens = list(dict.fromkeys(tokens))
    if not uniq_tokens or not candidates:
        return []

    # entity_id -> token -> best effective quality
    best_by_entity: dict[str, dict[str, float]] = {}
    for c in candidates:
        if c.entity_type.upper() not in _BRIDGE_ENTITY_TYPES:
            continue
        words = _surface_words(c.surface)
        for tok in uniq_tokens:
            q = _token_match_quality(tok, words)
            if q <= 0.0:
                continue
            if c.is_alias:
                q *= 0.85
            if capitalized is not None and not capitalized.get(tok, False):
                q *= 0.85 if q >= 0.84 else 0.65
            prev = best_by_entity.setdefault(c.entity_id, {}).get(tok, 0.0)
            if q > prev:
                best_by_entity[c.entity_id][tok] = q

    surviving: dict[str, set[str]] = {}
    for tok in uniq_tokens:
        scored: list[tuple[float, int, str]] = []
        for eid, tmap in best_by_entity.items():
            if tok not in tmap:
                continue
            cov_bonus = min(len(tmap), 4) * 0.03
            scored.append((tmap[tok] + cov_bonus, len(tmap), eid))
        scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
        for _s, _n, eid in scored[:per_token_cap]:
            surviving.setdefault(eid, set()).add(tok)

    min_abs = 0.85 if len(uniq_tokens) == 1 else 0.70
    totals: list[tuple[float, int, str]] = []
    for eid, kept_tokens in surviving.items():
        tmap = best_by_entity[eid]
        if not kept_tokens:
            continue
        cov = len(kept_tokens)
        score = sum(tmap[t] for t in kept_tokens) + 0.25 * max(0, cov - 1)
        if score >= min_abs:
            totals.append((score, cov, eid))

    if not totals:
        return []
    totals.sort(key=lambda x: (-x[0], -x[1], x[2]))
    top_score = totals[0][0]
    top = [t for t in totals[:max_seeds] if t[0] >= 0.55 * top_score]
    if not top:
        return []
    out: list[tuple[str, float]] = []
    for score, _cov, eid in top:
        w = min(1.0, max(0.35, score / top_score))
        out.append((eid, round(w, 4)))
    return out


def _clean_surface_ok(s: str, words: Sequence[str]) -> bool:
    if not s or len(s) > 45 or not (2 <= len(words) <= 4):
        return False
    if not any(w.isalpha() for w in words):
        return False
    folded_words = [fold_search_text(w) for w in words]
    if folded_words[0] in _HONORIFIC_PREFIXES:
        return False
    # Glued OCR blobs without spaces inside a name token (e.g. 'vivianacotirlea').
    if any(len(w) >= 14 and w.isalpha() for w in words):
        return False
    non_alnum = sum(1 for ch in s if not ch.isalnum() and ch != " ")
    return non_alnum / max(len(s), 1) <= 0.12


def _edit_at_most_one(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b, strict=True) if x != y) <= 1
    if len(a) > len(b):
        a, b = b, a
    i = j = diff = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
        else:
            diff += 1
            j += 1
            if diff > 1:
                return False
    return True


def _alias_consistent_with_canon(words: Sequence[str], canon_folded_words: set[str]) -> bool:
    if not canon_folded_words:
        return True
    for w in words:
        fw = fold_search_text(w)
        if len(fw) < 3 or not fw.isalpha():
            return False
        if fw not in canon_folded_words and not any(
            _edit_at_most_one(fw, cw) for cw in canon_folded_words
        ):
            return False
    return True


def select_alias_feedback_surfaces(
    seeds: Sequence[tuple[str, float]],
    canonical_surfaces: Mapping[str, str],
    alias_surfaces: Mapping[str, Sequence[str]],
    query_text: str,
    *,
    max_phrases: int = 4,
) -> list[str]:
    """Pick clean surface phrases of top linked entities to add to OR lexical search.

    Uses only the top 4 seeds, at most one canonical surface and one clean alias per seed, and
    skips any phrase whose words are all already standalone query words. Keeps OR additions few
    and high precision.
    """
    query_folded_words = set(_surface_words(fold_search_text(query_text)))
    chosen_folded: set[str] = set()
    out: list[str] = []

    def _try_add(raw: str) -> bool:
        s = " ".join((raw or "").strip().split())
        words = _surface_words(s)
        if not _clean_surface_ok(s, words):
            return False
        folded_words = [fold_search_text(w) for w in words]
        fkey = " ".join(folded_words)
        if fkey in chosen_folded or set(folded_words).issubset(query_folded_words):
            return False
        chosen_folded.add(fkey)
        out.append(s)
        return True

    for eid, _w in seeds[:4]:
        if len(out) >= max_phrases:
            break
        canon = canonical_surfaces.get(eid, "")
        if canon:
            _try_add(canon)
        if len(out) >= max_phrases:
            break
        canon_folded = {
            fold_search_text(w) for w in _surface_words(canonical_surfaces.get(eid, ""))
        }
        candidates: list[tuple[int, str]] = []
        seen: set[str] = set()
        for surf in alias_surfaces.get(eid, ()):
            s = " ".join((surf or "").strip().split())
            fkey = fold_search_text(s)
            if not s or fkey in seen or fkey in chosen_folded:
                continue
            seen.add(fkey)
            words = _surface_words(s)
            if not _clean_surface_ok(s, words):
                continue
            if not _alias_consistent_with_canon(words, canon_folded):
                continue
            penalty = sum(1 for w in words if fold_search_text(w) in query_folded_words)
            candidates.append((penalty * 10 + len(s), s))
        candidates.sort()
        for _score, s in candidates:
            if _try_add(s):
                break

    return out[: max(1, min(max_phrases, 6))]


def bounded_mention_doc_weights(
    rows: Sequence[Mapping[str, object]],
    seed_weights: Mapping[str, float],
    *,
    max_docs: int = 18,
) -> list[str]:
    """Aggregate ``(cid, document_id, cnt)`` rows into top document ids with bounded weights."""
    scores: dict[str, float] = {}
    for r in rows:
        cid = str(r.get("cid") or "")
        doc_id = str(r.get("document_id") or "")
        if not cid or not doc_id:
            continue
        w = seed_weights.get(cid)
        if w is None:
            continue
        cnt = max(1, int(str(r.get("cnt") or 1)))
        scores[doc_id] = scores.get(doc_id, 0.0) + w * math.sqrt(min(cnt, 5))
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:max_docs]
    return [doc_id for doc_id, _s in ordered]
