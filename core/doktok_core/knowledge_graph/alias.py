"""Conservative containment-based entity alias folding (KAG alias-resolution tier, v1).

Folds surface variants of the same real-world entity into one canonical node, e.g.
``'M-net' -> 'M-net Telekommunikations GmbH'`` or
``'Finanzamt' / 'Finanzamt München' -> 'Finanzamt München für Körperschaften'``.

Safety contract (#1206):
  - PERSON prefix folding is OFF by default and never folds single-token or short given-name
    prefixes (no ``'Popescu'``/``'Ion'`` folded into a longer name).
  - Only canonical root nodes participate (never an already-merged non-root node or target).
  - Applying folds NEVER deletes ``kg_entities`` rows: folds go through reversible
    ``merge_entities`` (lineage-backed, undoable via ``split_entity``), respect rejected merge
    pairs and family dismissals, and only emit ``entity.auto_merged`` for folds actually applied.
"""

from __future__ import annotations

import logging

from doktok_contracts.ports import AuditLogRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import AliasFold, AuditEventType, EntityType, KgEntity

from doktok_core.audit.logger import record_activity
from doktok_core.knowledge_graph.entity_resolution import (
    is_ordinal_token,
    merge_adjudication_pair_key,
)
from doktok_core.knowledge_graph.person_match import PersonOcrCascade
from doktok_core.knowledge_graph.predicates import family_pair_key

logger = logging.getLogger("doktok.kag.alias")

MIN_ALIAS_CHARS = 3
MIN_ALIAS_TOKENS = 1


def alias_tokens(normalized_value: str) -> tuple[str, ...]:
    """Lowercased whitespace tokens; internal punctuation (e.g. hyphen in 'M-net') is preserved."""
    return tuple(normalized_value.lower().split())


def _is_root(entity: KgEntity) -> bool:
    return entity.canonical_id is None or entity.canonical_id == entity.id


def _person_prefix_allowed(alias: KgEntity, target: KgEntity, toks: tuple[str, ...]) -> bool:
    alpha_non_initial = [t for t in toks if t.isalpha() and len(t) >= 3]
    if len(alpha_non_initial) < 2:
        return False
    pair = PersonOcrCascade().score_pair(alias, target)
    return pair is not None


def compute_alias_folds(
    entities: list[KgEntity], *, include_person: bool = False
) -> list[AliasFold]:
    """Pure: decide canonical-root-only unique-longest token-prefix folds per entity_type.

    ``include_person`` defaults to False so PERSON names never prefix-fold in worker passes.
    Already-merged non-root nodes are excluded as both aliases and targets.
    """
    roots = [e for e in entities if _is_root(e)]
    by_type: dict[str, list[KgEntity]] = {}
    for entity in roots:
        if entity.entity_type == EntityType.PERSON and not include_person:
            continue
        by_type.setdefault(entity.entity_type.value, []).append(entity)

    folds: list[AliasFold] = []
    for etype, nodes in by_type.items():
        toks = {n.id: alias_tokens(n.normalized_value) for n in nodes}
        for alias in nodes:
            a_tok = toks[alias.id]
            if (
                len(a_tok) < MIN_ALIAS_TOKENS
                or len(alias.normalized_value.strip()) < MIN_ALIAS_CHARS
            ):
                continue
            supersets = [
                c
                for c in nodes
                if c.id != alias.id
                and len(toks[c.id]) > len(a_tok)
                and toks[c.id][: len(a_tok)] == a_tok
                and not is_ordinal_token(toks[c.id][len(a_tok)])
            ]
            if not supersets:
                continue
            max_len = max(len(toks[c.id]) for c in supersets)
            longest = [c for c in supersets if len(toks[c.id]) == max_len]
            if len(longest) != 1:
                continue  # ambiguous: two or more supersets tie at the longest length -> skip
            target = longest[0]
            if etype == EntityType.PERSON.value and not _person_prefix_allowed(
                alias, target, a_tok
            ):
                continue
            folds.append(
                AliasFold(
                    alias_id=alias.id,
                    alias_type=etype,
                    alias_normalized=alias.normalized_value,
                    canonical_id=target.id,
                )
            )
    return folds


def resolve_tenant_aliases(
    kg_repo: KnowledgeGraphRepository,
    tenant_id: str,
    *,
    audit: AuditLogRepository | None = None,
    actor: str = "kg-alias-worker",
    actor_kind: str = "worker",
    include_person: bool = False,
) -> int:
    """Run one reversible alias-folding pass for a tenant; return count actually merged.

    Never hard-deletes nodes: each eligible fold runs through ``merge_entities`` (reversible via
    ``split_entity``). Rejected merge pairs, family-dismissed pairs and non-root endpoints are
    skipped, and ``entity.auto_merged`` is emitted ONLY for folds that actually applied.
    """
    entities = kg_repo.list_entities(tenant_id)
    folds = compute_alias_folds(entities, include_person=include_person)
    if not folds:
        return 0

    by_id = {e.id: e for e in entities}
    rejected_fn = getattr(kg_repo, "rejected_pair_keys", None)
    rejected = set(rejected_fn(tenant_id)) if callable(rejected_fn) else set()
    dismissed_fn = getattr(kg_repo, "dismissed_family_pairs", None)
    family_dismissed = set(dismissed_fn(tenant_id)) if callable(dismissed_fn) else set()

    applied: list[AliasFold] = []
    for fold in folds:
        a_ent = by_id.get(fold.alias_id)
        c_ent = by_id.get(fold.canonical_id)
        if a_ent is None or c_ent is None or not (_is_root(a_ent) and _is_root(c_ent)):
            continue
        pk = merge_adjudication_pair_key(a_ent.normalized_value, c_ent.normalized_value)
        if pk in rejected or family_pair_key(a_ent.id, c_ent.id) in family_dismissed:
            continue
        if kg_repo.merge_entities(
            tenant_id,
            fold.canonical_id,
            fold.alias_id,
            method="alias_containment",
            score=None,
            actor=actor,
        ):
            applied.append(fold)

    if not applied:
        return 0
    logger.info("kag alias pass: folded %d entity alias(es) for tenant %s", len(applied), tenant_id)
    if audit is not None:
        label_by_id = {e.id: (e.display_name or e.normalized_value) for e in entities}
        for fold in applied:
            target_name = label_by_id.get(fold.canonical_id, fold.canonical_id)
            record_activity(
                audit,
                tenant_id,
                AuditEventType.ENTITY_AUTO_MERGED,
                actor=actor,
                actor_kind=actor_kind,
                record_kind="entity",
                record_id=fold.canonical_id,
                description=(
                    f'Auto-folded prefix alias "{fold.alias_normalized}" '
                    f'into "{target_name}" (unique token prefix)'
                ),
                details={
                    "method": "alias_containment",
                    "trigger": "worker_alias_pass",
                    "canonical_id": fold.canonical_id,
                    "canonical_label": target_name,
                    "alias_ids": [fold.alias_id],
                    "alias_labels": [fold.alias_normalized],
                    "alias_type": fold.alias_type,
                    "rule": "unique_longest_token_prefix",
                    "reversible_via": "entity.split",
                },
            )
    return len(applied)
