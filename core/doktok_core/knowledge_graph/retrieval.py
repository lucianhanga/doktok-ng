"""Gated, additive graph retrieval fused into hybrid RAG (KAG Phase 3).

This is the query-time half of KAG Path A. It mirrors the aggregation router's shape (a cheap
deterministic gate before any heavy work) and stays at the deterministic end of the spectrum - NO
LLM, NO agent loop (ADR-0018):

  * ``looks_relational`` - a conservative regex gate for relational / multi-hop questions ("how is X
    connected to Y", "what relates to Z"). Like ``looks_like_aggregation`` it only ever *adds* a
    path; a false positive is harmless because linking + traversal simply find nothing.
  * ``link_entities`` - deterministic dictionary linking: the question's terms are matched (token
    -boundary, longest-first) against the tenant's existing canonical nodes and folded aliases. No
    model call - the known entity surface forms ARE the vocabulary.
  * ``DefaultGraphRetriever`` - link -> traverse (A<->B path when two entities are named, else a
    bounded neighborhood of the seeds) -> chunk-grounded ``SearchHit``s + grounded relationship
    triples. The hits carry the edge's provenance chunk so they rerank + cite like any retrieval
    result, preserving the citation/refusal guarantees.

Local-mode only (entity-centric neighborhood + short paths). GraphRAG "global"/community-summary
retrieval and any bounded agentic multi-hop loop are deliberately out of scope for v1.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from doktok_contracts.ports import DocumentRepository, KnowledgeGraphRepository
from doktok_contracts.schemas import (
    GraphRetrieval,
    GraphTriple,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    SearchHit,
)

from doktok_core.knowledge_graph.person_name import clean_person_name

logger = logging.getLogger("doktok.kag.retrieval")

# Cheap gate (no model) so ordinary semantic questions never touch the graph path. Conservative:
# the real guard is entity linking, so over-matching here is safe (it just adds candidates that the
# reranker can demote). Mirrors aggregation.router.looks_like_aggregation.
_REL_HINTS = re.compile(
    r"\b("
    r"connected|connection|connect|related|relate|relates|relationship|relationships|"
    r"linked|link|links|associated|association|associate|"
    r"between|both|together|tied to|involved with|involved in|"
    r"works? with|work with|deal(s)? with|relation(s)?|"
    r"trace|chain|path from|path between|how (is|are|does)|"
    # Household relationship cues (the predicate vocabulary's real-world verbs): an explicit
    # relation word is itself the signal, e.g. "who is X insured by", "who does X bank with".
    r"insured|insurer|insure|employer|employed|employ(s|er)?|"
    r"banks? with|account with|policy holder|customer of|member of"
    r")\b",
    re.IGNORECASE,
)

_RRF_K = 60  # match the hybrid retriever so graph hit scores are comparable in the candidate pool
_SNIPPET_CHARS = 240
_MIN_LINK_CHARS = 3  # ignore trivially short surface forms (matches the alias tier's guard)

_SNIPPET_CHARS = 240


def looks_relational(question: str) -> bool:
    """True if the question even might be relational/multi-hop - the gate before graph retrieval."""
    return bool(_REL_HINTS.search(question))


def _snippet(text: str) -> str:
    text = " ".join((text or "").split())
    return text[:_SNIPPET_CHARS] + ("..." if len(text) > _SNIPPET_CHARS else "")


_LINK_PUNCT_RE = re.compile(r"[^\w\s]")
_LINK_WS_RE = re.compile(r"\s+")
_MAX_SORTED_WINDOW = 8  # surfaces up to 8 tokens matched via sorted token-window sets (O(1))
_DICT_TTL_SECONDS = 60.0
_MAX_TENANTS_PER_REPO_CACHE = 32


def normalize_link_text(text: str) -> str:
    """Normalize query/dictionary text: casefold, hyphens/punctuation -> space, collapse.

    Unlike ``normalize_ner_name`` (whitespace-only), this treats ``viviana-cornelia`` and
    ``viviana cornelia`` identically (#971).
    """
    lowered = _LINK_PUNCT_RE.sub(" ", (text or "").casefold())
    return _LINK_WS_RE.sub(" ", lowered).strip()


def _phrase_in(haystack_norm: str, needle_norm: str) -> bool:
    return f" {needle_norm} " in f" {haystack_norm} "


@dataclass(frozen=True)
class _LinkEntry:
    sorted_tokens: tuple[str, ...]
    phrase_len: int
    phrase: str
    node_id: str


class KGLinkingDictionary:
    """Precompiled, immutable entity-linking dictionary for one tenant (#971).

    Matching is order-insensitive for contiguous token windows: a surface's sorted sub-token tuple
    is looked up in the question's precomputed sorted token-window sets (which also subsumes exact
    phrase containment, since contiguous phrases produce matching windows). Surfaces longer than
    ``_MAX_SORTED_WINDOW`` tokens fall back to padded phrase containment. PERSON nodes additionally
    expose a unique ``(given, family)`` surface so 'Viviana Cotirlea' links a canonical named
    'Viviana (Cornelia) Cotirlea' (only when no other canonical person shares given+family).
    """

    def __init__(
        self,
        nodes: Sequence[KgEntity],
        aliases: Mapping[tuple[str, str], str],
        *,
        min_chars: int = _MIN_LINK_CHARS,
    ) -> None:
        self.by_id: dict[str, KgEntity] = {n.id: n for n in nodes}
        self._entries: list[_LinkEntry] = []
        seen_pairs: set[tuple[str, tuple[str, ...]]] = set()

        def add_surface(node_id: str, raw_surface: str) -> None:
            norm = normalize_link_text(raw_surface)
            if not norm or len(norm) < min_chars:
                return
            st = tuple(sorted(norm.split()))
            if not st:
                return
            key = (node_id, st)
            if key in seen_pairs:
                return
            seen_pairs.add(key)
            self._entries.append(_LinkEntry(st, len(norm), norm, node_id))

        # First pass: count PERSON (given, family) pairs to find unambiguous optional-middle pairs.
        gf_counts: dict[tuple[str, str], int] = {}
        person_pairs: dict[str, tuple[str, str] | None] = {}
        for n in nodes:
            if n.entity_type.value != "PERSON":
                person_pairs[n.id] = None
                continue
            clean = clean_person_name(n.normalized_value)
            meta_gn = n.metadata.get("given_name")
            meta_fam = n.metadata.get("family_name")
            gn = str(meta_gn or clean.given_name or "").split("-")[0].strip().casefold()
            fam_raw = str(meta_fam or clean.family_name or "")
            fam = fam_raw.casefold().split()[-1] if fam_raw.split() else ""
            if gn and fam and len(gn) >= 2 and len(fam) >= 2:
                pair = (gn, fam)
                person_pairs[n.id] = pair
                gf_counts[pair] = gf_counts.get(pair, 0) + 1
            else:
                person_pairs[n.id] = None

        for n in nodes:
            add_surface(n.id, n.normalized_value)
            if n.display_name:
                add_surface(n.id, n.display_name)
            node_pair = person_pairs.get(n.id)
            if node_pair is not None and gf_counts.get(node_pair, 0) == 1:
                add_surface(n.id, f"{node_pair[0]} {node_pair[1]}")

        for (_etype, alias_norm), canonical_id in aliases.items():
            if canonical_id in self.by_id:
                add_surface(canonical_id, alias_norm)

        self._entries.sort(key=lambda e: (-e.phrase_len, e.node_id, e.sorted_tokens))
        self._window_sizes = sorted(
            {
                len(e.sorted_tokens)
                for e in self._entries
                if len(e.sorted_tokens) <= _MAX_SORTED_WINDOW
            }
        )

    def link(self, question: str, *, min_chars: int = _MIN_LINK_CHARS) -> list[KgEntity]:
        norm_q = normalize_link_text(question)
        q_tokens = norm_q.split()
        if not q_tokens:
            return []
        windows: dict[int, set[tuple[str, ...]]] = {}
        for k in self._window_sizes:
            if k <= len(q_tokens):
                windows[k] = {
                    tuple(sorted(q_tokens[i : i + k])) for i in range(len(q_tokens) - k + 1)
                }

        seeds: dict[str, KgEntity] = {}
        for entry in self._entries:
            k = len(entry.sorted_tokens)
            if k <= _MAX_SORTED_WINDOW:
                ws = windows.get(k)
                if ws is None or entry.sorted_tokens not in ws:
                    continue
            else:
                if not _phrase_in(norm_q, entry.phrase):
                    continue
            if entry.node_id not in seeds:
                seeds[entry.node_id] = self.by_id[entry.node_id]
        return list(seeds.values())


_CACHE_LOCK = threading.Lock()
_DICT_CACHE: weakref.WeakKeyDictionary[
    object, dict[tuple[str, int, int], tuple[float, KGLinkingDictionary]]
] = weakref.WeakKeyDictionary()


def get_kg_linking_dictionary(
    kg_repo: KnowledgeGraphRepository,
    tenant_id: str,
    *,
    min_chars: int = _MIN_LINK_CHARS,
) -> KGLinkingDictionary:
    """Return cached ``KGLinkingDictionary`` for ``(kg_repo, tenant_id, epoch, min_chars)``.

    Cached per repository instance so per-request ``DefaultGraphRetriever`` constructions share
    one dictionary across HTTP requests. Invalidated immediately via ``kg_repo._kg_epoch`` bumps on
    node/alias writes, plus a 60s TTL backstop. Non-weakrefable repos simply skip caching.
    """
    epoch = int(getattr(kg_repo, "_kg_epoch", 0))
    now = time.monotonic()
    with _CACHE_LOCK:
        per_repo = None
        try:
            per_repo = _DICT_CACHE.get(kg_repo)
        except TypeError:
            per_repo = None
        if per_repo is not None:
            for k in list(per_repo.keys()):
                if len(k) == 3 and k[0] == tenant_id and k[2] != epoch:
                    per_repo.pop(k, None)
            hit = per_repo.get((tenant_id, min_chars, epoch))
            if hit is not None and now - hit[0] < _DICT_TTL_SECONDS:
                return hit[1]

    nodes = kg_repo.list_entities(tenant_id)
    aliases = kg_repo.alias_map(tenant_id)
    dictionary = KGLinkingDictionary(nodes, aliases, min_chars=min_chars)

    with _CACHE_LOCK:
        try:
            per_repo = _DICT_CACHE.get(kg_repo)
            if per_repo is None:
                per_repo = {}
                _DICT_CACHE[kg_repo] = per_repo
            if len(per_repo) >= _MAX_TENANTS_PER_REPO_CACHE * 2:
                oldest = min(per_repo.items(), key=lambda kv: kv[1][0])[0]
                per_repo.pop(oldest, None)
            per_repo[(tenant_id, min_chars, epoch)] = (now, dictionary)
        except TypeError:
            pass  # non-weakrefable custom repo: skip caching rather than fail retrieval
    return dictionary


def invalidate_kg_linking_cache(
    kg_repo: KnowledgeGraphRepository, tenant_id: str | None = None
) -> None:
    """Explicitly drop cached linking dictionaries for a repository (all tenants or one)."""
    with _CACHE_LOCK:
        try:
            if tenant_id is None:
                _DICT_CACHE.pop(kg_repo, None)
            else:
                per_repo = _DICT_CACHE.get(kg_repo)
                if per_repo:
                    for k in list(per_repo.keys()):
                        if k[0] == tenant_id:
                            per_repo.pop(k, None)
        except TypeError:
            return


def link_entities(
    question: str,
    kg_repo: KnowledgeGraphRepository,
    tenant_id: str,
    *,
    nodes: Sequence[KgEntity] | None = None,
    aliases: Mapping[tuple[str, str], str] | None = None,
    min_chars: int = _MIN_LINK_CHARS,
) -> list[KgEntity]:
    """Resolve the question's terms to canonical KG nodes (deterministic, cached dictionary)."""
    if nodes is not None or aliases is not None:
        node_list = list(nodes) if nodes is not None else kg_repo.list_entities(tenant_id)
        alias_map = dict(aliases) if aliases is not None else kg_repo.alias_map(tenant_id)
        return KGLinkingDictionary(node_list, alias_map, min_chars=min_chars).link(
            question, min_chars=min_chars
        )
    return get_kg_linking_dictionary(kg_repo, tenant_id, min_chars=min_chars).link(
        question, min_chars=min_chars
    )


class DefaultGraphRetriever:
    """``GraphRetriever`` over a ``KnowledgeGraphRepository`` (KAG Phase 3, local mode).

    Tenant-scoped, deterministic, additive. Two named entities -> a shortest A<->B path; otherwise a
    bounded neighborhood of the linked seeds. Every returned hit/triple carries the source document/
    chunk of the edge's provenance, so the answer cites real evidence exactly like a hybrid hit.
    """

    def __init__(
        self,
        kg_repo: KnowledgeGraphRepository,
        *,
        documents: DocumentRepository | None = None,
        hops: int = 1,
        max_path_hops: int = 2,
        edge_limit: int = 64,
        min_link_chars: int = _MIN_LINK_CHARS,
    ) -> None:
        self._kg = kg_repo
        self._documents = documents
        self._hops = hops
        self._max_path_hops = max_path_hops
        self._edge_limit = edge_limit
        self._min_link_chars = min_link_chars

    def retrieve(self, tenant_id: str, question: str, *, limit: int = 10) -> GraphRetrieval:
        question = (question or "").strip()
        if not question:
            return GraphRetrieval()
        dictionary = get_kg_linking_dictionary(self._kg, tenant_id, min_chars=self._min_link_chars)
        if not dictionary.by_id:
            return GraphRetrieval()
        seeds = dictionary.link(question, min_chars=self._min_link_chars)
        if not seeds:
            return GraphRetrieval()
        edges, provenance = self._traverse(tenant_id, seeds)
        if not edges:
            return GraphRetrieval()
        return self._assemble(tenant_id, edges, provenance, dictionary.by_id, limit)

    def _traverse(
        self, tenant_id: str, seeds: list[KgEntity]
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        # Two distinct entities named -> answer the "how is A connected to B" shape with a path;
        # fall back to the seed neighborhood when there is no path within the hop bound.
        if len(seeds) >= 2:
            edges, prov = self._kg.path_between(
                tenant_id,
                seeds[0].id,
                seeds[1].id,
                max_hops=self._max_path_hops,
                edge_limit=self._edge_limit,
            )
            if edges:
                return edges, prov
        return self._kg.neighborhood(
            tenant_id, [s.id for s in seeds], hops=self._hops, edge_limit=self._edge_limit
        )

    def _assemble(
        self,
        tenant_id: str,
        edges: list[KgEdge],
        provenance: list[KgEdgeProvenance],
        by_id: Mapping[str, KgEntity],
        limit: int,
    ) -> GraphRetrieval:
        prov_by_edge: dict[str, list[KgEdgeProvenance]] = {}
        for p in provenance:
            prov_by_edge.setdefault(p.edge_id, []).append(p)
        # Highest-evidence edges first: a graph-comparable RRF score by rank keeps the strongest
        # relationships near the front of the merged candidate pool.
        ordered = sorted(edges, key=lambda e: (e.evidence_count, e.id), reverse=True)

        triples: list[GraphTriple] = []
        hits: list[SearchHit] = []
        seen_chunks: set[str] = set()
        doc_cache: dict[str, tuple[str | None, str | None]] = {}
        cap_hits = max(limit, 1) * 4

        for rank, edge in enumerate(ordered, start=1):
            subject = by_id.get(edge.src_entity_id)
            obj = by_id.get(edge.dst_entity_id)
            if subject is None or obj is None:
                continue
            evidences = prov_by_edge.get(edge.id, [])
            head = evidences[0] if evidences else None
            triples.append(
                GraphTriple(
                    subject=subject.normalized_value,
                    predicate=edge.predicate,
                    object=obj.normalized_value,
                    document_id=head.document_id if head else "",
                    chunk_id=head.chunk_id if head else None,
                    evidence=head.evidence if head else "",
                )
            )
            for prov in evidences:
                if len(hits) >= cap_hits:
                    break
                key = prov.chunk_id or f"edge:{edge.id}:{prov.id}"
                if key in seen_chunks:
                    continue
                seen_chunks.add(key)
                filename, title = self._doc_display(tenant_id, prov.document_id, doc_cache)
                relation_text = (
                    f"{subject.normalized_value} {edge.predicate} {obj.normalized_value}"
                )
                hits.append(
                    SearchHit(
                        document_id=prov.document_id,
                        chunk_id=prov.chunk_id or f"edge:{edge.id}",
                        original_filename=filename,
                        title=title,
                        snippet=_snippet(prov.evidence or relation_text),
                        text=prov.evidence or relation_text,
                        score=round(1.0 / (_RRF_K + rank), 6),
                    )
                )
        return GraphRetrieval(hits=hits, triples=triples[: max(limit, 1) * 2])

    def _doc_display(
        self, tenant_id: str, document_id: str, cache: dict[str, tuple[str | None, str | None]]
    ) -> tuple[str | None, str | None]:
        if self._documents is None or not document_id:
            return None, None
        if document_id not in cache:
            doc = self._documents.get(tenant_id, document_id)
            cache[document_id] = (
                (doc.original_filename, doc.title) if doc is not None else (None, None)
            )
        return cache[document_id]
