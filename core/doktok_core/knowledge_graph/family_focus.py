"""Focus-list cross-referencing for family hints (#1148).

Pure, deterministic matching (no LLM): diacritic/umlaut-folded tokens, partial names (token
subsets and initials), and small edit-distance spelling variants. A hint pair qualifies when
at least one of its two people matches an entry on the user's focus list.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from doktok_contracts.schemas import EntityType, FamilyFocusPerson, KgEntity, KgSurnameGroup

from doktok_core.knowledge_graph.predicates import family_pair_key
from doktok_core.search_fold import fold_search_text

_TITLES = frozenset(
    {
        "dr",
        "med",
        "prof",
        "frau",
        "herr",
        "herrn",
        "mr",
        "mrs",
        "ms",
        "miss",
        "dipl",
        "ing",
        "mag",
        "dent",
        "jur",
    }
)


def fold_person_tokens(text: str) -> list[str]:
    """Lowercase, fold diacritics/umlauts, strip titles and non-alphanumeric separators."""
    folded = fold_search_text(text or "")
    return [t for t in re.findall(r"[a-z0-9]+", folded) if t and t not in _TITLES]


def _edit_within(a: str, b: str, limit: int) -> bool:
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            cur[j] = v
            if v < row_min:
                row_min = v
        if row_min > limit:
            return False
        prev = cur
    return prev[-1] <= limit


def _token_match(f: str, c: str) -> bool:
    if f == c:
        return True
    # Only a short initial in the FOCUS entry may prefix-match a full candidate token
    # (e.g. focus 'K' in 'K Aigner' -> 'Kirsten'). Never expand a full focus name like
    # 'Magdalena' to match an unrelated candidate initial like 'M' in 'M Alcock'.
    if len(f) == 1 and c.startswith(f):
        return True
    # Fuzzy spelling variants only on longer tokens (>=6 chars): catches OCR typos such as
    # 'Cotirlea'/'Cortirlea' without matching distinct short names like 'Hanga'/'Hanna'.
    m = min(len(f), len(c))
    if m < 6:
        return False
    limit = 2 if m >= 7 else 1
    return _edit_within(f, c, limit)


def _tokens_cover(f_tokens: Sequence[str], c_tokens: Sequence[str]) -> bool:
    """Every focus token matched by a distinct candidate token (exact pass before fuzzy)."""
    if not f_tokens or not c_tokens:
        return False
    remaining = list(c_tokens)
    for ft in sorted(f_tokens, key=len, reverse=True):
        found: int | None = None
        for exact in (True, False):
            for idx, ct in enumerate(remaining):
                if (exact and ft == ct) or (not exact and _token_match(ft, ct)):
                    found = idx
                    break
            if found is not None:
                break
        if found is None:
            return False
        remaining.pop(found)
    return True


def name_matches_focus(focus_label: str, candidate_labels: Sequence[str]) -> bool:
    """True when ``focus_label`` matches any candidate label by exact, partial or fuzzy tokens."""
    f_tokens = fold_person_tokens(focus_label)
    if not f_tokens:
        return False
    f_set = set(f_tokens)
    for label in candidate_labels:
        if not label or not label.strip():
            continue
        c_tokens = fold_person_tokens(label)
        if not c_tokens:
            continue
        c_set = set(c_tokens)
        if f_set == c_set or f_set.issubset(c_set):
            return True
        # Reverse partial subset (candidate tokens inside focus label) only with >=2 tokens
        # on the smaller candidate side — same guard as Duplicates token_subset (#1156 focus).
        if len(c_tokens) >= 2 and c_set.issubset(f_set):
            return True
        if _tokens_cover(f_tokens, c_tokens):
            return True
    return False


def focus_matches_entity(
    entry: FamilyFocusPerson,
    entity: KgEntity,
    resolved_ids: Sequence[str] = (),
) -> bool:
    """Match a focus entry to a candidate node by linked identity or by name variants."""
    if entity.entity_type != EntityType.PERSON:
        return False
    if entry.entity_id:
        # A linked focus entry matches ONLY its linked identity (or resolved canonical id) —
        # never fall back to fuzzy label matching against a different node (#1206).
        return entity.id == entry.entity_id or entity.id in resolved_ids
    return name_matches_focus(entry.label, [entity.display_name or "", entity.normalized_value])


def apply_focus_filter(
    groups: Sequence[KgSurnameGroup],
    focus: Sequence[FamilyFocusPerson],
    resolved_ids_by_focus: Mapping[str, Sequence[str]] | None = None,
) -> list[KgSurnameGroup]:
    """Keep only undecided pairs touching at least one focus person; drop empty groups."""
    if not focus:
        return [g.model_copy(deep=True) for g in groups]
    resolved_map = resolved_ids_by_focus or {}
    out: list[KgSurnameGroup] = []
    for g in groups:
        hidden = {family_pair_key(p[0], p[1]) for p in g.hidden_pairs if len(p) == 2}
        members = g.members
        kept: list[list[str]] = []
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                pk = family_pair_key(a.id, b.id)
                if pk in hidden:
                    continue
                pair_match = False
                for entry in focus:
                    rids = resolved_map.get(entry.id, ())
                    if focus_matches_entity(entry, a, rids) or focus_matches_entity(entry, b, rids):
                        pair_match = True
                        break
                if pair_match:
                    kept.append([a.id, b.id])
        if kept:
            out.append(g.model_copy(update={"focus_pairs": kept}))
    return out
