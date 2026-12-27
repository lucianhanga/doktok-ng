"""Step A KG hygiene (#1128): employment evidence rules and obvious ORG duplicate keys.

Pure, deterministic functions (no DB, no LLM) shared by relation extraction, auto-merge and the
one-time cleanup CLI. All helpers are conservative: when evidence is ambiguous, drop or keep
separate rather than asserting a wrong link.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from doktok_contracts.schemas import EntityType, KgEntity

from doktok_core.knowledge_graph.person_name import label_cleanliness_key, plain_label

# Explicit employment statements (DE / EN / RO). Proximity on an invoice letterhead never matches.
_EMPLOYMENT_RE = re.compile(
    r"\barbeitet\s+(?:bei|als|für)\b|\barbeitgeber\b|\bangestellt\b|\bmitarbeiter(?:in)?\s+(?:von|bei)\b"
    r"|\bemployed\s+by\b|\bemployer\b|\bemployment\b|\bworks?\s+(?:at|for)\b|\bposition\s*:?\s+\w+.*\bat\b"
    r"|\bangajat\s+(?:la|de)\b|\bangajator\b|\bsalariat\s+(?:la|al)\b|\blucreaz[ăa]\s+la\b",
    re.IGNORECASE,
)

_CUSTOMER_RE = re.compile(
    r"\bkunde\b|\bkundin\b|\bkundennummer\b|\bkunden-nr\b|\bcustomer\b|\bclient\b|\bclientului\b",
    re.IGNORECASE,
)

# Medical/patient context cues — patient invoices are never employer relations.
_PATIENT_RE = re.compile(
    r"\bpatient(?:in)?\b|\barzt(?:praxis)?\b|\bklinik\b|\bpraxis\b|\blabor\b",
    re.IGNORECASE,
)


def is_employment_evidence(evidence: str) -> bool:
    return bool(_EMPLOYMENT_RE.search(evidence or ""))


def is_customer_evidence(evidence: str) -> bool:
    return bool(_CUSTOMER_RE.search(evidence or ""))


def employment_evidence_verdict(evidence: str) -> str | None:
    """Decide what an extracted EMPLOYED_BY claim's evidence supports:
    - ``"EMPLOYED_BY"``: explicit employment cue present (and not clearly patient context).
    - ``"CUSTOMER_OF"``: explicit customer cue present and no employment cue.
    - ``None``: neither (patient letterhead proximity, unrelated snippet) -> drop.
    """
    ev = evidence or ""
    if is_employment_evidence(ev) and not _PATIENT_RE.search(ev):
        return "EMPLOYED_BY"
    if is_customer_evidence(ev):
        return "CUSTOMER_OF"
    return None


def fold_org_text(text: str) -> str:
    """Diacritic-folded alphanumeric-only key for ORG comparison."""
    norm = unicodedata.normalize("NFKD", (text or "").replace("ß", "ss").casefold())
    folded = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", folded)


def org_merge_key(value: str) -> str | None:
    """Conservative key identifying *obvious* ORG duplicates ignoring spaces/punctuation/case.

    Only returns a key for non-numeric strings of at least 6 alphanumeric chars, so short
    abbreviations or codes never merge accidentally.
    """
    k = fold_org_text(value)
    if len(k) < 6 or k.isdigit():
        return None
    return k


def plan_org_duplicate_folds(
    entities: list[KgEntity],
) -> list[tuple[str, str]]:
    """Plan ``(survivor_id, alias_id)`` pairs for canonical ORG nodes sharing an ``org_merge_key``.

    Survivor choice: cleanest human-readable label first, then shorter normalized_value, then
    deterministic id order. Already-merged aliases are skipped.
    """
    groups: dict[str, list[KgEntity]] = defaultdict(list)
    for e in entities:
        if e.entity_type != EntityType.ORG:
            continue
        if e.canonical_id is not None and e.canonical_id != e.id:
            continue
        k = org_merge_key(e.normalized_value) or org_merge_key(e.display_name or "")
        if k:
            groups[k].append(e)

    pairs: list[tuple[str, str]] = []
    for key in sorted(groups):
        members = groups[key]
        if len(members) < 2:
            continue
        ordered = sorted(
            members,
            key=lambda e: (
                label_cleanliness_key(plain_label(e.display_name or e.normalized_value)),
                len(e.normalized_value or ""),
                e.normalized_value,
                e.id,
            ),
        )
        survivor = ordered[0].id
        for alias in ordered[1:]:
            if alias.id != survivor:
                pairs.append((survivor, alias.id))
    return pairs
