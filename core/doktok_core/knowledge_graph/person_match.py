"""OCR-aware PERSON entity matching cascade (#969, KAG-2).

Pure, deterministic domain logic over PERSON ``KgEntity`` nodes. Complements (does not mutate)
the legacy ``MatchCascade`` so non-PERSON types and legacy cascade unit contracts stay unchanged.

Signals (in priority order on expanded clean token sets):
  - ``token_set`` (1.0): identical clean token sets after title cleanup and concatenation
    segmentation (``frau viviana cotirlea`` == ``viviana cotirlea``; ``vivianacotirlea`` segments to
    ``viviana`` + ``cotirlea`` against the tenant's person-token vocabulary).
  - ``token_subset`` (0.85): proper subset with >= 2 tokens on the smaller side and no multi-person
    soup extras (``viviana cotirlea`` < ``viviana cornelia cotirlea``).
  - ``ocr_typo`` (0.82): 1:1 token alignment with exactly ONE differing token pair within weighted
    distance <= 1.0 (``l/i/1`` and ``o/0`` confusions cost 0.5, ``rn->m`` ligature costs 1.0, normal
    edit 1.0, transposition 0.8). Cross-first-character pairs require >= 2 other exact shared tokens
    so ``gruber``/``huber`` never match on one shared given name.
  - ``ocr_near`` (0.66): Tier-B review/adjudication signal (NEVER deterministic auto-merge): shared
    exact tokens >= 2 including a tenant surname anchor, plus one leftover pair with length >= 6 and
    weighted distance <= 2.05 (catches ``vornolia`` ~ ``cornelia``). Also served by ``fuzzy_trgm``
    trigram >= threshold when anchor/conflict guards pass.

Hard conflict vetoes (apply before every non-exact stage):
  - Bare / single-token surnames (after segmentation expansion) never match anything except an
    exact token-set twin.
  - Ordinal/numeral-only differences (``München II`` vs ``München``).
  - Both differing tokens are frequent tenant given names and are not near-typos of each other
    (``viviana`` vs ``magdalena``, ``lucian`` vs ``daniel`` — surname sharing never overrides this).
  - More than 2 unmatched tokens per side, or subset extras forming a given+surname pair of another
    person (``lucian`` + ``hanga`` extra over ``viviana cotirlea``).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from doktok_contracts.schemas import EntityType, KgEntity, KgMergeSuggestion

from doktok_core.knowledge_graph.entity_resolution import (
    METHOD_FUZZY_TRGM,
    METHOD_TOKEN_SET,
    METHOD_TOKEN_SUBSET,
    SUGGESTION_THRESHOLD,
    is_canonical,
    trigram_set,
    trigram_similarity,
)
from doktok_core.knowledge_graph.person_name import CleanPersonName, clean_person_name

METHOD_OCR_TYPO = "ocr_typo"
METHOD_OCR_NEAR = "ocr_near"

OCR_TYPO_SCORE = 0.82
OCR_NEAR_SCORE = 0.66

_GROUP_LI = frozenset({"l", "i", "1"})
_GROUP_O = frozenset({"o", "0"})


def _sub_cost(ca: str, cb: str) -> float:
    if ca == cb:
        return 0.0
    if ca in _GROUP_LI and cb in _GROUP_LI:
        return 0.5
    if ca in _GROUP_O and cb in _GROUP_O:
        return 0.5
    return 1.0


def weighted_ocr_token_distance(a: str, b: str) -> float:
    """Levenshtein/Damerau weighted cost with OCR character/ligature confusions.

    Supports 2-char -> 1-char ``rn``/``m`` ligature substitutions (cost 1.0), adjacent
    transpositions (cost 0.8), ``l/i/1`` and ``o/0`` swaps (cost 0.5). Pure DP, no deps.
    """
    a_l = a.casefold()
    b_l = b.casefold()
    n, m = len(a_l), len(b_l)
    if a_l == b_l:
        return 0.0
    if n == 0:
        return float(m)
    if m == 0:
        return float(n)
    d = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = float(i)
    for j in range(m + 1):
        d[0][j] = float(j)
    for i in range(1, n + 1):
        ai = a_l[i - 1]
        for j in range(1, m + 1):
            best = min(
                d[i - 1][j] + 1.0,  # deletion
                d[i][j - 1] + 1.0,  # insertion
                d[i - 1][j - 1] + _sub_cost(ai, b_l[j - 1]),
            )
            if i >= 2 and j >= 2 and a_l[i - 1] == b_l[j - 2] and a_l[i - 2] == b_l[j - 1]:
                best = min(best, d[i - 2][j - 2] + 0.8)
            if i >= 2 and a_l[i - 2 : i] == "rn" and b_l[j - 1] == "m":
                best = min(best, d[i - 2][j - 1] + 1.0)
            if j >= 2 and a_l[i - 1] == "m" and b_l[j - 2 : j] == "rn":
                best = min(best, d[i - 1][j - 2] + 1.0)
            d[i][j] = best
    return round(d[n][m], 4)


@dataclass(frozen=True)
class PersonVocab:
    freq: Mapping[str, int]
    given_freq: Mapping[str, int]
    surname_freq: Mapping[str, int]


def build_person_vocab(
    cleans: Sequence[CleanPersonName], entities: Sequence[KgEntity]
) -> PersonVocab:
    freq: Counter[str] = Counter()
    given_freq: Counter[str] = Counter()
    surname_freq: Counter[str] = Counter()
    for clean, e in zip(cleans, entities, strict=True):
        for t in set(clean.sort_key.split()):
            if t.isalpha() and len(t) >= 2:
                freq[t] += 1
        gn = (clean.given_name or "").split("-")[0].casefold()
        if gn.isalpha() and len(gn) >= 2:
            given_freq[gn] += 1
        meta_gn = str(e.metadata.get("given_name") or "").split("-")[0].casefold()
        if meta_gn.isalpha() and len(meta_gn) >= 2:
            given_freq[meta_gn] += 1
        fam = clean.family_name or ""
        fam_parts = fam.casefold().split()
        if fam_parts and fam_parts[-1].isalpha() and len(fam_parts[-1]) >= 2:
            surname_freq[fam_parts[-1]] += 1
        meta_fam = str(e.metadata.get("family_name") or "").casefold().split()
        if meta_fam and meta_fam[-1].isalpha() and len(meta_fam[-1]) >= 2:
            surname_freq[meta_fam[-1]] += 1
    return PersonVocab(dict(freq), dict(given_freq), dict(surname_freq))


def segment_person_compact(
    compact: str, freq: Mapping[str, int], *, max_segments: int = 4
) -> tuple[str, ...] | None:
    """Best segmentation of a glued lowercase alpha name into 2..4 known person tokens.

    Only splits strings whose segments are all present in ``freq`` (learned from clean multi-token
    names). DP prefers fewer segments, then higher-frequency segments. Returns None if no clean
    segmentation into >= 2 known tokens exists.
    """
    s = compact.casefold()
    n = len(s)
    if n < 6 or n > 36 or not s.isalpha():
        return None
    # best[j] = (cost, parts) minimizing cost; inf if unreachable.
    best_cost = [float("inf")] * (n + 1)
    best_parts: list[tuple[str, ...] | None] = [None] * (n + 1)
    best_cost[0] = 0.0
    for j in range(1, n + 1):
        for i in range(max(0, j - 14), j - 2):
            piece = s[i:j]
            if piece == s:  # never segment the whole token into itself (1-piece no-op)
                continue
            f = freq.get(piece, 0)
            if f <= 0:
                continue
            prev_parts = best_parts[i]
            if best_cost[i] == float("inf") or (i != 0 and prev_parts is None):
                continue
            parts = () if prev_parts is None else prev_parts
            if len(parts) >= max_segments:
                continue
            cost = best_cost[i] + 1.0 - min(f, 20) * 0.015
            if cost < best_cost[j] - 1e-9:
                best_cost[j] = cost
                best_parts[j] = parts + (piece,)
    final_parts = best_parts[n]
    if final_parts is None or not (2 <= len(final_parts) <= max_segments):
        return None
    return final_parts


@dataclass(frozen=True)
class _PNode:
    entity: KgEntity
    clean: CleanPersonName
    tokens: frozenset[str]  # expanded clean sub-token set
    grams: frozenset[str]
    rare_count: int


def _expand_tokens(tokens: set[str], freq: Mapping[str, int]) -> tuple[set[str], bool]:
    out = set(tokens)
    expanded_any = False
    for t in list(tokens):
        if len(t) < 7 or not t.isalpha() or freq.get(t, 0) > 1:
            continue
        segs = segment_person_compact(t, freq)
        if segs is None and t.startswith("frau") and len(t) > 8:
            rest = segment_person_compact(t[4:], freq)
            if rest is not None:
                segs = rest
        if segs is not None:
            out.discard(t)
            out.update(segs)
            expanded_any = True
    return out, expanded_any


def _min_cost_pairing(diff_a: frozenset[str], diff_b: frozenset[str]) -> list[tuple[str, str]]:
    """Greedy smallest-distance pairing (equal small sets; deterministic tie-break)."""
    remaining_b = set(diff_b)
    pairs: list[tuple[str, str]] = []
    for x in sorted(diff_a):
        if not remaining_b:
            break
        y = min(remaining_b, key=lambda cand: (weighted_ocr_token_distance(x, cand), cand))
        remaining_b.remove(y)
        pairs.append((x, y))
    return pairs


def _is_surname_anchor(token: str, vocab: PersonVocab) -> bool:
    return vocab.surname_freq.get(token, 0) >= 1 and vocab.surname_freq.get(
        token, 0
    ) >= vocab.given_freq.get(token, 0)


def _hard_conflict_veto(ta: frozenset[str], tb: frozenset[str], vocab: PersonVocab) -> bool:
    """True when pair must NEVER merge on PERSON identity grounds."""
    if min(len(ta), len(tb)) < 2:
        return True
    diff_a = ta - tb
    diff_b = tb - ta
    if len(diff_a) > 2 or len(diff_b) > 2:
        return True
    if len(diff_a) == len(diff_b) and diff_a:
        for x, y in _min_cost_pairing(diff_a, diff_b):
            # Two established given names that are not near-typo variants of each other.
            if (
                vocab.given_freq.get(x, 0) >= 3
                and vocab.given_freq.get(y, 0) >= 3
                and weighted_ocr_token_distance(x, y) > 1.0
            ):
                return True
            # Two established surname tokens that differ by leading character / more than 1 edit
            # ('gruber' vs 'huber') — never bridge on given name alone.
            if (
                x != y
                and vocab.surname_freq.get(x, 0) >= 2
                and vocab.surname_freq.get(y, 0) >= 2
                and (x[0] != y[0] or weighted_ocr_token_distance(x, y) > 1.0)
            ):
                return True
    # Subset soup guard: extras forming another person's given+surname tokens (len 2+).
    if not diff_a or not diff_b:
        extra = diff_a or diff_b
        if len(extra) > 2:
            return True
        if len(extra) == 2:
            a_tok, b_tok = sorted(extra)
            pair_is_given_plus_surname = (
                vocab.given_freq.get(a_tok, 0) >= 3 and vocab.surname_freq.get(b_tok, 0) >= 3
            ) or (vocab.given_freq.get(b_tok, 0) >= 3 and vocab.surname_freq.get(a_tok, 0) >= 3)
            if pair_is_given_plus_surname:
                return True
    # Ordinal / numeral-only token difference guard.
    diff_all = diff_a | diff_b
    shared_tok = ta & tb
    if diff_all and shared_tok:
        ord_tokens = {t for t in diff_all if t.isdigit() or t in _ROMAN_NUM}
        if ord_tokens and ord_tokens == diff_all:
            return True
    return False


_ROMAN_NUM: frozenset[str] = frozenset(
    {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii", "xiii", "xiv", "xv"}
)


def _score_person_pair(
    ta: frozenset[str],
    tb: frozenset[str],
    na_clean: CleanPersonName,
    nb_clean: CleanPersonName,
    na_val: str,
    nb_val: str,
    vocab: PersonVocab,
    fuzzy_threshold: float,
) -> tuple[str, float] | None:
    if _hard_conflict_veto(ta, tb, vocab):
        return None
    if ta == tb:
        return METHOD_TOKEN_SET, 1.0
    shared = ta & tb
    rest_a, rest_b = ta - tb, tb - ta
    smaller, larger = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(smaller) >= 2 and smaller < larger:
        return METHOD_TOKEN_SUBSET, 0.85
    has_anchor = any(_is_surname_anchor(s, vocab) for s in shared)
    if len(rest_a) == 1 and len(rest_b) == 1 and len(ta) == len(tb):
        x = next(iter(rest_a))
        y = next(iter(rest_b))
        d = weighted_ocr_token_distance(x, y)
        min_len = min(len(x), len(y))
        same_or_anchored = x[0] == y[0] or (len(shared) >= 2 and has_anchor)
        if min_len >= 4 and d <= 1.0 and same_or_anchored:
            return METHOD_OCR_TYPO, OCR_TYPO_SCORE
        if min_len >= 6 and d <= 2.05 and len(shared) >= 2 and has_anchor:
            return METHOD_OCR_NEAR, OCR_NEAR_SCORE
    elif rest_a and rest_b and min(len(ta), len(tb)) >= 2 and has_anchor:
        # Unequal cardinality with one typo pair plus pure middle-name extras on one side only
        # ('vivianna cotirlea' -> 'viviana cornelia cotirlea').
        best_pair: tuple[float, str, str] | None = None
        for x in sorted(rest_a):
            for y in sorted(rest_b):
                d = weighted_ocr_token_distance(x, y)
                if min(len(x), len(y)) >= 4 and d <= 1.0 and (x[0] == y[0] or len(shared) >= 2):
                    cand = (d, x, y)
                    if best_pair is None or cand < best_pair:
                        best_pair = cand
        if best_pair is not None:
            _, bx, by = best_pair
            # All unmatched leftovers besides the typo pair must sit on ONE side (subset extras).
            left_after = rest_a - {bx}
            right_after = rest_b - {by}
            extra_count = len((rest_a | rest_b) - {bx, by})
            if not (left_after and right_after) and extra_count <= 2:
                return METHOD_OCR_TYPO, 0.78
    sim = trigram_similarity(na_clean.node_value or na_val, nb_clean.node_value or nb_val)
    if sim >= fuzzy_threshold and any(_is_surname_anchor(s, vocab) for s in shared):
        return METHOD_FUZZY_TRGM, sim
    return None


def _pair_token_context(
    a: KgEntity, b: KgEntity
) -> tuple[CleanPersonName, CleanPersonName, frozenset[str], frozenset[str], PersonVocab]:
    cleans = [clean_person_name(a.normalized_value), clean_person_name(b.normalized_value)]
    vocab = build_person_vocab(cleans, [a, b])
    ta = frozenset(_expand_tokens(set(cleans[0].sort_key.split()), vocab.freq)[0])
    tb = frozenset(_expand_tokens(set(cleans[1].sort_key.split()), vocab.freq)[0])
    return cleans[0], cleans[1], ta, tb, vocab


def _is_digit_ocr_confusable(x: str, y: str) -> bool:
    """Same-length token pair differing ONLY by digit/letter OCR confusions (1/l, 1/i, 0/o)."""
    if x == y or len(x) != len(y):
        return False
    confusable_sets = (frozenset({"l", "1"}), frozenset({"i", "1"}), frozenset({"o", "0"}))
    for cx, cy in zip(x.casefold(), y.casefold(), strict=True):
        if cx != cy and not any({cx, cy} <= grp for grp in confusable_sets):
            return False
    return True


def _family_tokens(clean: CleanPersonName) -> set[str]:
    return {t for t in (clean.family_name or "").casefold().replace("-", " ").split() if t}


def qualifies_for_tier_a_auto_unite(a: KgEntity, b: KgEntity, method: str, score: float) -> bool:
    """Pure: may this suggestion be auto-united deterministically (Tier A), or go to review?

    Keeps ``score_pair`` review recall intact while keeping auto-unite high-precision (#1206):
      - ``token_set`` (score 1.0): exact expanded clean token sets -> safe.
      - ``token_subset`` (0.85): proper subset on the smaller side with NO short initial tokens
        (``len(tok) <= 2``); unambiguous-target guard is enforced by the planner.
      - ``ocr_typo`` at score 0.82 ONLY (the unequal-cardinality 0.78 branch is review-only):
        either a pure digit/letter OCR-confusable substitution (``corne1ia``/``cornelia``) or a
        surname-position token difference (``Cotirlea``/``Cortirlea``). Given-name-position
        edit-distance-1 differences (``alexandru``/``alexandra`` etc.) go to review instead.
    """
    _ca, _cb, ta, tb, _vocab = _pair_token_context(a, b)
    if method == METHOD_TOKEN_SET:
        return score >= 0.99 and ta == tb
    if method == METHOD_TOKEN_SUBSET:
        smaller, larger = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        if len(smaller) < 2 or not smaller < larger:
            return False
        return not any(len(t) <= 2 for t in smaller)
    if method == METHOD_OCR_TYPO:
        if score < 0.80:
            return False
        rest_a, rest_b = ta - tb, tb - ta
        if len(rest_a) != 1 or len(rest_b) != 1:
            return False
        x = next(iter(rest_a))
        y = next(iter(rest_b))
        if min(len(x), len(y)) < 4:
            return False
        if _is_digit_ocr_confusable(x, y):
            return True
        fam_a, fam_b = _family_tokens(_ca), _family_tokens(_cb)
        return (x in fam_a and y in fam_b) or (y in fam_a and x in fam_b)
    return False


class PersonOcrCascade:
    """Blocked PERSON candidate generator over canonical KgEntity nodes (#969)."""

    def score_pair(
        self, a: KgEntity, b: KgEntity, *, threshold: float = SUGGESTION_THRESHOLD
    ) -> tuple[str, float] | None:
        if (
            a.tenant_id != b.tenant_id
            or a.entity_type != EntityType.PERSON
            or b.entity_type != EntityType.PERSON
            or a.id == b.id
        ):
            return None
        ca, cb, ta, tb, vocab = _pair_token_context(a, b)
        return _score_person_pair(
            ta, tb, ca, cb, a.normalized_value, b.normalized_value, vocab, threshold
        )

    def propose(
        self,
        entities: Sequence[KgEntity],
        *,
        threshold: float = SUGGESTION_THRESHOLD,
        limit: int = 100,
    ) -> list[KgMergeSuggestion]:
        canonicals = [e for e in entities if e.entity_type == EntityType.PERSON and is_canonical(e)]
        if len(canonicals) < 2:
            return []
        cleans = [clean_person_name(e.normalized_value) for e in canonicals]
        base_vocab = build_person_vocab(cleans, canonicals)

        pnodes: list[_PNode] = []
        for e, c in zip(canonicals, cleans, strict=True):
            raw_tokens = set(c.sort_key.split())
            tokens, was_expanded = _expand_tokens(raw_tokens, base_vocab.freq)
            rare = sum(1 for t in tokens if base_vocab.freq.get(t, 0) <= 1)
            grams = trigram_set(c.node_value or e.normalized_value)
            pnodes.append(_PNode(e, c, frozenset(tokens), grams, rare + (0 if was_expanded else 0)))
        vocab = base_vocab
        # Block on exact shared tokens (posting cap) + informative trigram overlap counts.
        pair_overlap: Counter[tuple[int, int]] = Counter()
        token_postings: dict[str, list[int]] = defaultdict(list)
        for idx, pn in enumerate(pnodes):
            for t in pn.tokens:
                if len(t) >= 3:
                    token_postings[t].append(idx)
        for posting in token_postings.values():
            if len(posting) > 120:
                continue
            for i, left in enumerate(posting):
                for right in posting[i + 1 :]:
                    pair_overlap[(left, right)] += 2  # exact shared token weighs 2

        gram_postings: dict[str, list[int]] = defaultdict(list)
        for idx, pn in enumerate(pnodes):
            for g in pn.grams:
                gram_postings[g].append(idx)
        for gram, posting in gram_postings.items():
            if len(posting) > 45 or gram.strip() == "":
                continue
            for i, left in enumerate(posting):
                for right in posting[i + 1 :]:
                    pair_overlap[(left, right)] += 1

        suggestions: list[KgMergeSuggestion] = []
        for (left, right), overlap in pair_overlap.items():
            if overlap < 5:
                continue
            a_node = pnodes[left]
            b_node = pnodes[right]
            decision = _score_person_pair(
                a_node.tokens,
                b_node.tokens,
                a_node.clean,
                b_node.clean,
                a_node.entity.normalized_value,
                b_node.entity.normalized_value,
                vocab,
                threshold,
            )
            if decision is None:
                continue
            method, score = decision
            # Direction (#1061): readability-first (same junk penalty as groups), never raw length.
            from doktok_core.knowledge_graph.person_name import person_junk_penalty

            ka = (person_junk_penalty(a_node.entity), -len(a_node.clean.words), a_node.entity.id)
            kb = (person_junk_penalty(b_node.entity), -len(b_node.clean.words), b_node.entity.id)
            if ka <= kb:
                canon_n, alias_n = a_node.entity, b_node.entity
            else:
                canon_n, alias_n = b_node.entity, a_node.entity
            suggestions.append(
                KgMergeSuggestion(
                    tenant_id=canon_n.tenant_id,
                    entity_type=EntityType.PERSON,
                    canonical_id=canon_n.id,
                    canonical_value=canon_n.normalized_value,
                    alias_id=alias_n.id,
                    alias_value=alias_n.normalized_value,
                    method=method,
                    score=score,
                )
            )
        suggestions.sort(key=lambda s: (-s.score, s.canonical_id, s.alias_id))
        return suggestions[:limit]


def propose_all_merges(
    entities: Sequence[KgEntity],
    *,
    threshold: float = SUGGESTION_THRESHOLD,
    limit: int = 50,
) -> list[KgMergeSuggestion]:
    """Unified merge suggestions: OCR-aware PERSON + legacy non-PERSON cascades (#969).

    Shared by Postgres and InMemory repositories so both produce the exact same candidate list
    instead of Postgres pre-filtering by SQL pg_trgm alone and hiding sub-0.6 structural candidates.
    """
    from doktok_core.knowledge_graph.entity_resolution import (
        MatchCascade,
        TokenSetStage,
        TokenSubsetStage,
        TokenTypoStage,
        TrigramStage,
    )

    pool_limit = max(limit * 4, 100)
    person_sugs = PersonOcrCascade().propose(entities, threshold=threshold, limit=pool_limit)
    other_entities = [e for e in entities if e.entity_type != EntityType.PERSON]
    cascade = MatchCascade(
        stages=(
            TokenSetStage(),
            TokenSubsetStage(),
            TokenTypoStage(),
            TrigramStage(threshold=threshold),
        )
    )
    other_sugs = cascade.propose(other_entities, limit=pool_limit)
    combined = sorted(
        [*person_sugs, *other_sugs], key=lambda s: (-s.score, s.canonical_id, s.alias_id)
    )
    return combined[:limit]
