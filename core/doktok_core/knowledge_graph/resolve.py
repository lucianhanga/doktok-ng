"""Deterministic cross-document entity resolution (KAG Phase 1).

The canonical node id is a pure function of ``(tenant_id, entity_type, normalized_value)``, computed
as a uuid5 over that triple. So two documents mentioning the same normalized entity map to the SAME
node deterministically, with no cross-document clustering and no global state - resolution is
per-document-decomposable and idempotent, which is what lets it run as a reconciler processor.

DEFERRED (Phase 2): the pgvector-fuzzy tier that would merge surface variants ("IBM" / "I.B.M." /
"International Business Machines") via entity embeddings + cosine threshold + connected-components
clustering. It is intentionally NOT implemented here - Phase 1 is deterministic exact-key only.
``FUZZY_RESOLUTION_ENABLED`` is the off switch; flipping it on is a Phase-2 task, not a config knob.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from doktok_contracts.schemas import EntityType

from doktok_core.entities.ner import normalize_entity_name
from doktok_core.knowledge_graph.person_name import clean_person_name

# Stable namespace for KAG canonical-entity ids. NEVER change this: it is baked into every stored
# node id, so altering it would orphan the entire graph. Derived once from a fixed DNS-style label.
KG_ENTITY_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "knowledge-graph.entities.doktok")
# Legacy alias kept for internal use (not re-exported).
_KG_ENTITY_NAMESPACE = KG_ENTITY_NAMESPACE

# Unit separator: an in-band-safe delimiter between the key parts so values containing common
# punctuation cannot collide (e.g. "a|b" + "c" vs "a" + "b|c").
KG_KEY_SEP = "\x1f"
# Legacy alias kept for internal use (not re-exported).
_SEP = KG_KEY_SEP

# Entity types that become canonical knowledge-graph nodes. CUSTOM_TOKEN (lexical keyword tokens,
# ~200/document) is excluded: those are search keywords, not real-world entities, and would bloat
# the node store without graph value. The deprecated regex types are excluded too (no longer
# extracted; see migration 0030). This leaves the genuine entities: PERSON/ORG/GPE/LOCATION/etc.
_EXCLUDED_NODE_TYPES: frozenset[EntityType] = frozenset(
    {
        EntityType.CUSTOM_TOKEN,
        EntityType.DATE,
        EntityType.MONEY,
        EntityType.DOCUMENT_ID,
        EntityType.INVOICE_ID,
        EntityType.CONTRACT_ID,
    }
)

KG_NODE_TYPES: tuple[str, ...] = tuple(t.value for t in EntityType if t not in _EXCLUDED_NODE_TYPES)

# Phase-2 flag, deliberately off. See module docstring.
FUZZY_RESOLUTION_ENABLED = False


def entity_resolution_key(entity_type: str, normalized_value: str) -> str:
    """The canonical resolution/alias key for ``(entity_type, surface)`` (#968).

    PERSON surfaces are first cleaned of honorifics (``frau``/``mrs``/glued ``mrs``) and inverted
    punctuation so ``'frau viviana cotirlea'`` and ``'cotirlea, viviana mrs'`` share one key
    (``'cotirlea viviana'``). Non-PERSON types keep the ``#508`` token-sort key unchanged.
    """
    if entity_type == EntityType.PERSON.value:
        key = clean_person_name(normalized_value).sort_key
        return key or normalize_entity_name(normalized_value)
    return normalize_entity_name(normalized_value)


def canonical_entity_id(tenant_id: str, entity_type: str, normalized_value: str) -> str:
    """The deterministic canonical node id for a normalized entity (uuid5 hex).

    Pure function of the triple: identical inputs always yield the same id, across documents and
    across re-runs. ``tenant_id`` is part of the key, so tenants never share node ids.

    PERSON ids derive from ``entity_resolution_key`` (title-stripped token-sort key, #968), so
    honorific/word-order/punctuation variants of a person collapse to ONE node at write time.
    Non-PERSON ids use the ``#508`` token-sort key unchanged. Legacy variant nodes left over from
    pre-#968 ids are collapsed by KAG-2/KAG-3 merge passes or pruned once orphaned and edge-free.
    """
    vkey = entity_resolution_key(entity_type, normalized_value)
    key = f"{tenant_id}{_SEP}{entity_type}{_SEP}{vkey}"
    return uuid.uuid5(_KG_ENTITY_NAMESPACE, key).hex


def resolve_canonical_node_id(
    aliases: Mapping[tuple[str, str], str],
    tenant_id: str,
    entity_type: str,
    value: str,
) -> str:
    """Resolve a surface mention to its canonical KG node id, consulting alias mappings (#968).

    Checks the canonical resolution key first, then the legacy raw-value key (alias rows written
    before #968 were keyed by raw ``normalized_value``), then falls back to the deterministic node
    id. Shared by ``EntityGraphFeature`` and ``RelationExtractFeature`` so mention links and edge
    endpoints never disagree on the node a surface resolves to.
    """
    rkey = entity_resolution_key(entity_type, value)
    return (
        aliases.get((entity_type, rkey))
        or aliases.get((entity_type, value))
        or canonical_entity_id(tenant_id, entity_type, value)
    )
