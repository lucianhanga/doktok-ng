"""LLM adjudication layer over deterministic entity merge suggestions (#510).

Takes the output of the deterministic cascade (``list_merge_suggestions``) and filters it through
an LLM adjudicator that judges whether fuzzy-matched pairs are truly the same real-world entity:

- ``token_set`` (certain), ``token_subset`` (#533) and ``token_typo`` (#534) are SKIPPED - these
  structural matches pass through as suggestions with NO LLM call. The neighbor-context guard is
  counterproductive for them: the two nodes are fragments of ONE entity, so their KG neighbors are
  legitimately disjoint, which the adjudicator misreads as evidence of DIFFERENT entities and
  wrongly blocks the merge (eval-confirmed). The deterministic stage guardrails (>=2 tokens,
  same-first-char typo, etc.) already keep these precise; the human still approves each.
- ``fuzzy_trgm`` - mere trigram similarity, where a similar name may genuinely be a different
  real-world entity - IS adjudicated: if the LLM says DIFFERENT, the suggestion is DROPPED; if
  SAME, it is kept and enriched with llm_* fields. The neighborhood context is the over-merge guard
  exactly where it helps.
- If the adjudicator raises or is unavailable, all suggestions are returned unchanged (graceful
  fallback - never let a model error break the human-review merge queue).
- Only the first ``limit`` suggestions are adjudicated (bounding the LLM call count).
- NO auto-merge: the human still approves every merge via the existing queue.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from doktok_contracts.ports import EntityMergeAdjudicator, KnowledgeGraphRepository
from doktok_contracts.schemas import (
    EntityProfile,
    KgAdjudicationVerdict,
    KgMergeSuggestion,
    MergeVerdict,
)

from doktok_core.knowledge_graph.entity_resolution import (
    METHOD_TOKEN_SET,
    METHOD_TOKEN_SUBSET,
    METHOD_TOKEN_TYPO,
    merge_adjudication_pair_key,
    merge_adjudication_score_bucket,
)
from doktok_core.security.egress import EgressBlockedError

logger = logging.getLogger("doktok.kg.adjudication")

# Methods that skip the LLM adjudicator and pass through as suggestions (the human still approves
# each in the queue - no auto-merge). ``token_set`` is a certain match. ``token_subset`` and
# ``token_typo`` are high-confidence STRUCTURAL matches (a name contained in another, or one OCR
# character apart) for which the neighbor-context guard is actively counterproductive: the two
# nodes are FRAGMENTS of one entity, so their KG neighbors are legitimately disjoint, and the
# adjudicator misreads "different addresses/employers" as "different people" and wrongly blocks the
# merge (eval-confirmed). The LLM guard is reserved for ``fuzzy_trgm``, where similar names may
# genuinely be different real-world entities and context is the right discriminator.
_TRUSTED_METHODS = frozenset({METHOD_TOKEN_SET, METHOD_TOKEN_SUBSET, METHOD_TOKEN_TYPO})

# Number of direct KG edges to include per entity profile (disambiguation context).
_NEIGHBOR_TOP_K = 5

# F-15 (#627): bound the adjudication cost per request. A single GET must not run an unbounded
# number of sequential LLM calls; beyond this budget the remaining uncached pairs pass through
# unchanged this call (the human still reviews every merge, and the next request picks up where
# the verdict cache left off).
_MAX_LLM_CALLS_PER_REQUEST = 20

# F-15 (#627): an adjudicator ERROR is cached briefly in-process (the verdict itself stays
# uncached in the DB, so a transient model error is retried - just not re-paid on EVERY request).
_ERROR_RETRY_SECONDS = 300.0
_recent_errors: dict[tuple[str, str, str], float] = {}
_errors_lock = threading.Lock()


def _error_fresh(key: tuple[str, str, str]) -> bool:
    with _errors_lock:
        at = _recent_errors.get(key)
        return at is not None and (time.monotonic() - at) < _ERROR_RETRY_SECONDS


def _record_error(key: tuple[str, str, str]) -> None:
    with _errors_lock:
        if len(_recent_errors) >= 1000:  # bound the map: drop expired entries first
            cutoff = time.monotonic() - _ERROR_RETRY_SECONDS
            for k, at in list(_recent_errors.items()):
                if at < cutoff:
                    del _recent_errors[k]
        _recent_errors[key] = time.monotonic()


def _clear_error(key: tuple[str, str, str]) -> None:
    with _errors_lock:
        _recent_errors.pop(key, None)


class EgressGuardedEntityMergeAdjudicator:
    """Runtime no-egress guard around a concrete merge adjudicator (#1211).

    Re-checks the caller tenant's CURRENT effective no-egress posture on every call so a stale
    or reused client can never send entity names/neighbors off-host once egress is disabled
    (including under the operator host lock). Off-host destinations raise ``EgressBlockedError``
    without calling the wrapped model; loopback destinations pass through unchanged.
    """

    def __init__(
        self,
        inner: EntityMergeAdjudicator,
        *,
        no_egress: Callable[[], bool],
        destination_requires_egress: bool,
    ) -> None:
        self._inner = inner
        self._no_egress = no_egress
        self._destination_requires_egress = destination_requires_egress

    def adjudicate(self, a: EntityProfile, b: EntityProfile) -> MergeVerdict:
        if self._destination_requires_egress and self._no_egress():
            raise EgressBlockedError(
                "entity merge adjudication destination is off-host while no-egress is on"
            )
        return self._inner.adjudicate(a, b)


def build_entity_profile(
    tenant_id: str,
    entity_id: str,
    normalized_value: str,
    entity_type: str,
    kg: KnowledgeGraphRepository,
) -> EntityProfile:
    """Assemble a compact profile card for one entity: name + type + top-K neighbor edges.

    Each neighbor appears as ``"predicate neighbor_name (TYPE)"`` so the adjudicator can use
    relationship context to distinguish same-name-different-people cases (the key over-merge
    defence).  Returns an empty neighbor list when the entity has no KG edges yet.
    """
    edges = kg.edges_for_entity(tenant_id, entity_id)
    if not edges:
        return EntityProfile(
            entity_id=entity_id,
            entity_type=entity_type,
            normalized_value=normalized_value,
        )

    # Collect unique neighbor ids (over-fetch so we get _NEIGHBOR_TOP_K distinct neighbors).
    neighbor_ids: list[str] = []
    seen: set[str] = set()
    for edge in edges:
        other_id = edge.dst_entity_id if edge.src_entity_id == entity_id else edge.src_entity_id
        if other_id not in seen:
            seen.add(other_id)
            neighbor_ids.append(other_id)

    node_map = {n.id: n for n in kg.get_entities(tenant_id, neighbor_ids)}
    neighbors: list[str] = []
    for edge in edges[:_NEIGHBOR_TOP_K]:
        nbr_id = edge.dst_entity_id if edge.src_entity_id == entity_id else edge.src_entity_id
        nbr = node_map.get(nbr_id)
        if nbr:
            neighbors.append(f"{edge.predicate} {nbr.normalized_value} ({nbr.entity_type})")

    return EntityProfile(
        entity_id=entity_id,
        entity_type=entity_type,
        normalized_value=normalized_value,
        neighbors=neighbors,
    )


def _cache_key(s: KgMergeSuggestion) -> tuple[str, str, str]:
    """The ``(pair_key, method, score_bucket)`` cache key for a suggestion (#535).

    ``pair_key`` is order-independent and normalized, so it survives a KG rebuild that re-mints the
    suggestion rows with fresh node ids (the same real-world pair keys the same cache row).
    """
    return (
        merge_adjudication_pair_key(s.canonical_value, s.alias_value),
        s.method,
        merge_adjudication_score_bucket(s.score),
    )


def _apply_verdict(
    s: KgMergeSuggestion, *, same: bool, confidence: float, reason: str, canonical: str | None
) -> KgMergeSuggestion | None:
    """Apply an adjudication verdict to a suggestion.

    Returns ``None`` when the verdict says the pair is DIFFERENT (the suggestion is dropped), or the
    enriched suggestion (``llm_*`` fields populated, canonical direction possibly flipped) when the
    verdict says SAME. Shared by the cache-hit and freshly-adjudicated paths so both apply identical
    logic.
    """
    if not same:
        logger.debug(
            "adjudicator dropped %s / %s (confidence=%.2f): %s",
            s.canonical_id,
            s.alias_id,
            confidence,
            reason,
        )
        return None

    update: dict[str, object] = {
        "llm_same": True,
        "llm_confidence": confidence,
        "llm_reason": reason,
        "llm_canonical": canonical or None,
    }
    # If the LLM prefers the alias value as the canonical name, flip the direction so the human
    # reviewer sees the LLM-preferred entity on the canonical side.
    if canonical and canonical.strip().lower() == s.alias_value.strip().lower():
        update["canonical_id"] = s.alias_id
        update["canonical_value"] = s.alias_value
        update["alias_id"] = s.canonical_id
        update["alias_value"] = s.canonical_value
    return s.model_copy(update=update)


def adjudicate_suggestions(
    suggestions: list[KgMergeSuggestion],
    kg: KnowledgeGraphRepository,
    adjudicator: EntityMergeAdjudicator,
    *,
    limit: int = 50,
) -> list[KgMergeSuggestion]:
    """Apply the LLM adjudication layer to a deterministic suggestion list, with a verdict cache.

    Returns a new list that:
    - preserves ``token_set`` suggestions unchanged (no LLM call, they are certain),
    - adjudicates every OTHER method (``fuzzy_trgm``, ``token_subset``, ``token_typo``, ...):
      drops suggestions where the LLM says the entities differ,
    - enriches surviving adjudicated suggestions with ``llm_*`` fields,
    - possibly overrides canonical direction when the LLM prefers the alias as canonical,
    - falls back to the original suggestion (unchanged) on any adjudicator error.

    Each non-``token_set`` pair is adjudicated ONCE and the verdict is CACHED (#535): a cache hit
    applies the stored verdict WITHOUT an LLM call, so a repeat call over unchanged candidates makes
    ZERO model calls. Cache misses call the adjudicator as before, then persist the verdict. The
    cache key is the normalized, order-independent entity pair (see ``merge_adjudication_pair_key``)
    plus method + rounded score, so the verdict survives a KG rebuild.

    Only the first ``limit`` suggestions are processed; the human still approves all merges.

    (#530, not built here: a future per-pair REJECTION store would be consulted before the cache
    lookup - it keys on the same normalized pair, so it composes cleanly on top of this path.)
    """
    batch = suggestions[:limit]

    # Batch-read cached verdicts for every non-token_set pair up front (one repository round-trip),
    # so a fully-cached repeat call issues no per-pair reads and no LLM calls at all.
    cache_keys = [_cache_key(s) for s in batch if s.method not in _TRUSTED_METHODS]
    try:
        cached = kg.get_cached_verdicts(batch[0].tenant_id, cache_keys) if cache_keys else {}
    except Exception:
        # A cache read failure must never break the queue: fall back to adjudicating every pair.
        logger.warning("adjudication cache read failed; adjudicating all pairs", exc_info=True)
        cached = {}

    result: list[KgMergeSuggestion] = []
    llm_calls = 0

    for s in batch:
        if s.method in _TRUSTED_METHODS:
            # Certain (token_set) or high-confidence structural (token_subset/token_typo) match:
            # skip LLM + cache, pass through unchanged for human approval (see _TRUSTED_METHODS).
            result.append(s)
            continue

        key = _cache_key(s)
        hit = cached.get(key)
        if hit is not None:
            # Cache hit: apply the stored verdict with NO LLM call (drop if different, enrich if
            # same). This is the zero-LLM path for repeat requests over unchanged candidates.
            applied = _apply_verdict(
                s,
                same=hit.same,
                confidence=hit.confidence,
                reason=hit.reason,
                canonical=hit.canonical,
            )
            if applied is not None:
                result.append(applied)
            continue

        # Cache miss. F-15: bound the per-request LLM call count - beyond the budget the pair
        # passes through unchanged THIS call (the next request picks up where the cache left off).
        if llm_calls >= _MAX_LLM_CALLS_PER_REQUEST:
            result.append(s)
            continue
        # F-15: a recent adjudicator error is cached briefly - the failing pair is NOT re-paid on
        # every request; after the cooldown it is retried (transient outages self-heal).
        if _error_fresh(key):
            result.append(s)
            continue

        # Cache miss: adjudicate via the LLM, then persist the verdict for next time.
        llm_calls += 1
        try:
            profile_a = build_entity_profile(
                s.tenant_id, s.canonical_id, s.canonical_value, s.entity_type, kg
            )
            profile_b = build_entity_profile(
                s.tenant_id, s.alias_id, s.alias_value, s.entity_type, kg
            )
            verdict: MergeVerdict = adjudicator.adjudicate(profile_a, profile_b)
        except EgressBlockedError:
            # Policy refusal, not a model outage: keep deterministic fallback without recording
            # an error cooldown (which would suppress unrelated tenants/pairs) or DB writes.
            result.append(s)
            continue
        except Exception:
            # A single pair's adjudicator error must not abort the batch: keep it unchanged and do
            # NOT cache the verdict in the DB (a transient model error is retried) - but record
            # the error briefly in-process so it is not re-paid on EVERY request (F-15).
            _record_error(key)
            logger.warning(
                "adjudicator error for %s / %s; keeping suggestion unchanged",
                s.canonical_id,
                s.alias_id,
                exc_info=True,
            )
            result.append(s)
            continue
        _clear_error(key)

        # Persist the verdict (best-effort: a cache write failure must not break the queue).
        pair_key, method, score_bucket = key
        try:
            kg.put_cached_verdict(
                s.tenant_id,
                pair_key=pair_key,
                method=method,
                score_bucket=score_bucket,
                verdict=KgAdjudicationVerdict(
                    same=verdict.same,
                    canonical=verdict.canonical or None,
                    confidence=verdict.confidence,
                    reason=verdict.reason,
                ),
            )
        except Exception:
            logger.warning(
                "adjudication cache write failed for %s / %s",
                s.canonical_id,
                s.alias_id,
                exc_info=True,
            )

        applied = _apply_verdict(
            s,
            same=verdict.same,
            confidence=verdict.confidence,
            reason=verdict.reason,
            canonical=verdict.canonical,
        )
        if applied is not None:
            result.append(applied)

    return result
