"""Pure helpers for manual document vehicle links (#1156).

Curated manual predicates (OWNS/USES) are intentionally kept OUT of ``predicates.py``
(``PREDICATE_TYPE_PAIRS`` / ``ALLOWED_PREDICATES``) so LLM relation extractors never emit them.
"""

from __future__ import annotations

import re

from doktok_core.knowledge_graph.resolve import entity_resolution_key
from doktok_core.search_fold import fold_search_text

MANUAL_DOC_PREDICATES: dict[str, str] = {"OWNS": "owns", "USES": "uses"}

_ALNUM_GROUP_RE = re.compile(r"[A-Z]+|[0-9]+")
_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")


def plate_compact(plate: str) -> str:
    """Lowercase alphanumeric-only identity of a plate (``M-DH 2008E`` -> ``mdh2008e``)."""
    return re.sub(r"[^a-z0-9]+", "", fold_search_text(plate))


def _plate_groups(plate: str) -> list[str]:
    groups: list[str] = []
    for token in _NON_ALNUM_RE.split(fold_search_text(plate).upper()):
        if token:
            groups.extend(_ALNUM_GROUP_RE.findall(token))
    return groups


def normalize_plate_display(plate: str) -> str:
    """Clean uppercase single-spaced display grouping letters and digit runs sensibly."""
    return " ".join(_plate_groups(plate))


def _variants_for_groups(groups: list[str]) -> list[str]:
    if not groups:
        return []
    first_digit = next((i for i, g in enumerate(groups) if g[0].isdigit()), len(groups))
    pre = groups[:first_digit] or groups[:1]
    digits = [g for g in groups if g[0].isdigit()]
    num_s = "".join(digits)
    suf_groups = [g for g in groups[first_digit:] if not g[0].isdigit()]
    suf_s = "".join(suf_groups)
    clean = " ".join(groups)
    if not num_s:
        joined = "".join(groups)
        return list(dict.fromkeys([clean, joined]))

    head_sp = " ".join(pre)
    head_join = "".join(pre)
    tail_parts = [pre[-1] + num_s + suf_s]
    out = [
        clean,
        f"{head_sp} {num_s}{suf_s}".strip(),
        " ".join([*pre[:-1], pre[-1] + num_s, *([suf_s] if suf_s else [])]).strip(),
        " ".join([*pre[:-1], *tail_parts]).strip(),
        f"{head_join}{num_s}{suf_s}",
        f"{'-'.join(pre)} {num_s} {suf_s}".replace("  ", " ").strip(),
        f"{'-'.join(pre)} {num_s}{suf_s}".strip(),
        f"{head_sp} {num_s}-{suf_s}".rstrip("-").strip(),
    ]
    if pre[0] != head_join:
        out.append(f"{pre[0]}-{head_join[len(pre[0]) :]}{num_s}{suf_s}")
        out.append(f"{pre[0]}-{head_join[len(pre[0]) :]}{num_s} {suf_s}".strip())
    if suf_s:
        base_groups = groups[: len(groups) - len(suf_groups)]
        out.extend(_variants_for_groups(base_groups))
    return list(dict.fromkeys(v.strip() for v in out if v.strip()))


def plate_alias_variants(plate: str) -> list[str]:
    """Diverse surface spellings of a plate (spaced, joined, hyphenated, and no-E variants)."""
    return _variants_for_groups(_plate_groups(plate))


def plate_alias_pairs(plate: str) -> list[tuple[str, str]]:
    """``(alias_normalized_key, surface_variant)`` pairs for ``kg_entity_aliases`` rows."""
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for variant in plate_alias_variants(plate):
        for key in (
            variant,
            fold_search_text(variant),
            entity_resolution_key("VEHICLE", variant),
            plate_compact(variant),
        ):
            if key and key not in seen:
                seen.add(key)
                pairs.append((key, variant))
    return pairs


def plate_alias_keys(plate: str) -> list[str]:
    """All ``alias_normalized`` keys to persist so alias_map and dictionary linking both hit."""
    return [key for key, _surface in plate_alias_pairs(plate)]
