"""Hybrid retriever: pgvector semantic search + Postgres full-text search (ADR-0005).

Runs vector, full-text and KG entity-mention bridge signals, fuses them with Reciprocal Rank
Fusion (RRF), and returns tenant-scoped hits joined with their document for display (#1087).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Sequence
from typing import Any

from doktok_contracts.ports import EmbeddingProvider
from doktok_contracts.schemas import QueryFilters, SearchHit
from doktok_core.chat.query_expansion import (
    build_anchor_tsquery,
    build_and_tsquery,
    build_fts_tsquery,
)
from doktok_core.knowledge_graph.entity_bridge import (
    EntityCandidate,
    bounded_mention_doc_weights,
    bridge_query_token_info,
    bridge_query_tokens,
    rank_entity_seeds,
    select_alias_feedback_surfaces,
)
from doktok_core.search_fold import fold_search_text
from doktok_core.spell_correction import select_spell_corrections
from doktok_storage_postgres import Database
from doktok_storage_postgres.repositories import to_vector_literal
from psycopg.rows import dict_row

logger = logging.getLogger(__name__)

_RRF_K = 60  # standard reciprocal-rank-fusion constant
# Relaxed anchor-OR fallback fires only when strict FTS yields < min(3, limit) rows (#1240).
_RELAXED_FALLBACK_MIN = 3
# Max chunks per document in the FTS candidate list so title/summary hits never flood top-K.
_FTS_MAX_PER_DOC = 2
_SNIPPET_CHARS = 240
_BRIDGE_TTL_SEC = 20.0
_BRIDGE_CACHE_MAX = 256

_SELECT = (
    "SELECT c.id AS chunk_id, c.document_id, c.page_start, c.page_end, c.text, "
    "d.original_filename, d.title, d.summary"
)


def _snippet(text: str) -> str:
    text = " ".join(text.split())
    return text[:_SNIPPET_CHARS] + ("..." if len(text) > _SNIPPET_CHARS else "")


def _filter_sql(filters: QueryFilters | None) -> tuple[str, tuple[object, ...]]:
    """Extra ``AND`` clauses + params scoping retrieval by the inferred filters (M6.4 Phase 2).

    Date bounds compare against ``documents.document_date``; category is an EXISTS over the
    document's category links (matched case-insensitively by name). The category clause is
    SELF-VALIDATING: if no category in the tenant matches the inferred name (e.g. the understand
    step inferred an English/hallucinated label that does not exist in a German corpus), the filter
    is a no-op rather than excluding every document. Returns ("", ()) for no filter.
    """
    if filters is None:
        return "", ()
    clauses: list[str] = []
    params: list[object] = []
    if filters.date_from is not None:
        clauses.append("AND d.document_date >= %s")
        params.append(filters.date_from)
    if filters.date_to is not None:
        clauses.append("AND d.document_date <= %s")
        params.append(filters.date_to)
    if filters.category:
        # Apply the category filter only when that category actually exists for the tenant; an
        # unknown inferred category must NOT silently exclude the whole corpus (false refusals).
        clauses.append(
            "AND (NOT EXISTS (SELECT 1 FROM categories cval "
            "WHERE cval.tenant_id = d.tenant_id AND cval.name ILIKE %s) "
            "OR EXISTS (SELECT 1 FROM document_category_links l "
            "JOIN categories cat ON cat.id = l.category_id AND cat.tenant_id = d.tenant_id "
            "WHERE l.document_id = d.id AND cat.name ILIKE %s))"
        )
        params.append(filters.category)
        params.append(filters.category)
    return (" " + " ".join(clauses) if clauses else ""), tuple(params)


def _fts_rank_select(tsq: str, and_ts: str) -> tuple[str, list[object]]:
    """Cover-density rank (flag 34) + title/summary weight + AND boosts (#1086, #1240).

    ``title_tsv`` covers title + summary + filename; a title/summary match both qualifies a row in
    ``WHERE`` and outranks body-only single-term matches via the strong title bonus.
    """
    expr = (
        "(ts_rank_cd(c.tsv, to_tsquery('simple', %s), 34) "
        "+ CASE WHEN d.title_tsv @@ to_tsquery('simple', %s) "
        "THEN 2.0 + ts_rank_cd(d.title_tsv, to_tsquery('simple', %s), 34) * 8.0 ELSE 0 END"
    )
    params: list[object] = [tsq, tsq, tsq]
    if and_ts:
        expr += (
            " + CASE WHEN c.tsv @@ to_tsquery('simple', %s) "
            "THEN ts_rank_cd(c.tsv, to_tsquery('simple', %s), 34) * 3.0 ELSE 0 END"
            " + CASE WHEN d.title_tsv @@ to_tsquery('simple', %s) "
            "THEN 3.0 + ts_rank_cd(d.title_tsv, to_tsquery('simple', %s), 34) * 8.0 ELSE 0 END"
        )
        params.extend([and_ts, and_ts, and_ts, and_ts])
    expr += ") AS rank"
    return expr, params


def _cap_per_doc(rows: Sequence[dict[str, Any]], limit: int, per_doc: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for row in rows:
        did = str(row["document_id"])
        n = counts.get(did, 0)
        if n >= per_doc:
            continue
        counts[did] = n + 1
        out.append(dict(row))
        if len(out) >= limit:
            break
    return out


def _hits_from_fts_rows(rows: Sequence[dict[str, Any]]) -> list[SearchHit]:
    return [
        SearchHit(
            document_id=row["document_id"],
            chunk_id=row["chunk_id"],
            original_filename=row["original_filename"],
            title=row["title"],
            summary=row.get("summary"),
            page_start=row["page_start"],
            page_end=row["page_end"],
            snippet=_snippet(row["text"]),
            text=row["text"],
            score=round(float(row["rank"]), 6),
            text_score=float(row["rank"]),
        )
        for row in rows
    ]


def _fuse_fts(
    text_rows: list[dict[str, Any]],
    mention_rows: list[dict[str, Any]],
    limit: int,
    *,
    mention_weight: float = 0.6,
) -> list[SearchHit]:
    """Fuse lexical FTS rows with mention-bridge rows (used only when mention rows exist).

    ``mention_weight`` must stay < 1.0 so a mention-only row can never outrank the #1 lexical
    row on its own; it lifts documents present in both channels and only fills remaining slots.
    """
    if not mention_rows:
        return _hits_from_fts_rows(text_rows)
    fused: dict[str, dict[str, Any]] = {}
    for rank, row in enumerate(text_rows, start=1):
        entry = fused.setdefault(row["chunk_id"], {"row": row, "score": 0.0})
        entry["score"] += 1.0 / (_RRF_K + rank)
        entry["text_score"] = float(row["rank"])
    for rank, row in enumerate(mention_rows, start=1):
        entry = fused.setdefault(row["chunk_id"], {"row": row, "score": 0.0})
        entry["score"] += mention_weight / (_RRF_K + rank)
    ordered = sorted(fused.values(), key=lambda e: e["score"], reverse=True)[:limit]
    hits: list[SearchHit] = []
    for entry in ordered:
        row = entry["row"]
        hits.append(
            SearchHit(
                document_id=row["document_id"],
                chunk_id=row["chunk_id"],
                original_filename=row["original_filename"],
                title=row["title"],
                summary=row.get("summary"),
                page_start=row["page_start"],
                page_end=row["page_end"],
                snippet=_snippet(row["text"]),
                text=row["text"],
                score=round(entry["score"], 6),
                text_score=entry.get("text_score"),
            )
        )
    return hits


class HybridPostgresRetriever:
    def __init__(self, db: Database, embedding_provider: EmbeddingProvider) -> None:
        self._db = db
        self._embeddings = embedding_provider
        self._bridge_lock = threading.Lock()
        self._bridge_cache: dict[tuple[str, str], tuple[float, list[str], dict[str, float]]] = {}
        self._spell_lock = threading.Lock()
        self._spell_cache: dict[tuple[str, str], tuple[float, list[str]]] = {}

    def _spell_variants(self, tenant_id: str, text: str) -> dict[str, list[str]]:
        """Corpus-learned spelling variants for rare/absent query words (#1087).

        Only words with low corpus document frequency get trigram + bounded-Levenshtein
        candidates; results are cached per word for 30s. Never drops original query words.
        """
        words = [
            t
            for t in dict.fromkeys(bridge_query_tokens(text, max_tokens=10))
            if len(t) >= 4 and t.isascii() and t.isalpha()
        ][:8]
        if not words:
            return {}
        now = time.monotonic()
        out: dict[str, list[str]] = {}
        uncached: list[str] = []
        with self._spell_lock:
            for w in words:
                hit = self._spell_cache.get((tenant_id, w))
                if hit is not None and hit[0] > now:
                    if hit[1]:
                        out[w] = list(hit[1])
                elif w not in uncached:
                    uncached.append(w)
        if not uncached:
            return out
        try:
            with self._db.connection() as conn, conn.transaction():
                cur = conn.cursor(row_factory=dict_row)
                cur.execute("SELECT set_config('pg_trgm.similarity_threshold', '0.45', true)")
                found: dict[str, list[str]] = {}
                for w in uncached[:4]:
                    rows = cur.execute(
                        "SELECT doktok_fold(normalized_value) AS fv, "
                        "COUNT(DISTINCT document_id) AS dc "
                        "FROM document_entities "
                        "WHERE tenant_id = %s "
                        "AND length(doktok_fold(normalized_value)) BETWEEN 4 AND 24 "
                        "AND (doktok_fold(normalized_value) %% %s "
                        "OR doktok_fold(normalized_value) = %s) "
                        "GROUP BY 1 ORDER BY dc DESC LIMIT 25",
                        (tenant_id, w, w),
                    ).fetchall()
                    pairs = [(str(r["fv"]), int(r["dc"])) for r in rows]
                    corr = select_spell_corrections(w, pairs)
                    found[w] = corr
                    if corr:
                        out[w] = corr
        except Exception:  # noqa: BLE001 - spell correction is additive; never break search
            logger.debug("corpus spell correction lookup failed", exc_info=True)
            return out
        with self._spell_lock:
            if len(self._spell_cache) > 1024:
                self._spell_cache = {k: v for k, v in self._spell_cache.items() if v[0] > now}
            for w in uncached[:4]:
                self._spell_cache[(tenant_id, w)] = (now + 30.0, list(found.get(w, [])))
        return out

    def _bridge_context(self, tenant_id: str, text: str) -> tuple[list[str], dict[str, float]]:
        key = (tenant_id, fold_search_text(" ".join(text.split()))[:300])
        now = time.monotonic()
        with self._bridge_lock:
            hit = self._bridge_cache.get(key)
            if hit is not None and hit[0] > now:
                return hit[1], dict(hit[2])
        try:
            result = self._bridge_context_uncached(tenant_id, text)
        except Exception:  # noqa: BLE001 - bridge is additive; never break retrieval
            logger.debug("entity bridge lookup failed", exc_info=True)
            result = ([], {})
        with self._bridge_lock:
            if len(self._bridge_cache) >= _BRIDGE_CACHE_MAX:
                expired = [k for k, v in self._bridge_cache.items() if v[0] <= now]
                for k in expired or list(self._bridge_cache)[:32]:
                    self._bridge_cache.pop(k, None)
            self._bridge_cache[key] = (now + _BRIDGE_TTL_SEC, result[0], dict(result[1]))
        return result

    def _bridge_context_uncached(
        self, tenant_id: str, text: str
    ) -> tuple[list[str], dict[str, float]]:
        info = bridge_query_token_info(text)
        tokens = [t for t, _cap in info]
        if not tokens:
            return [], {}
        capitalized = dict(info)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            like_conds = " OR ".join("doktok_fold(normalized_value) LIKE %s" for _ in tokens)
            ent_rows = cur.execute(
                "SELECT id, entity_type, normalized_value, display_name, canonical_id "
                "FROM kg_entities WHERE tenant_id = %s "
                "AND entity_type IN ('PERSON', 'ORG', 'GPE', 'LOCATION') AND ("
                + like_conds
                + ") ORDER BY CASE WHEN entity_type = 'PERSON' THEN 0 "
                "WHEN entity_type = 'ORG' THEN 1 ELSE 2 END, length(normalized_value) ASC "
                "LIMIT 180",
                (tenant_id, *[f"%{t}%" for t in tokens]),
            ).fetchall()

            prefix_tokens = tokens[:5]
            ap_conds = " OR ".join("alias_normalized LIKE %s" for _ in prefix_tokens)
            seed_alias_rows = cur.execute(
                "SELECT canonical_entity_id, alias_normalized, surface_form "
                "FROM kg_entity_aliases "
                "WHERE tenant_id = %s AND entity_type IN ('PERSON', 'ORG', 'GPE', 'LOCATION') "
                f"AND ({ap_conds}) ORDER BY length(alias_normalized) ASC LIMIT 120",
                (tenant_id, *[f"{t}%" for t in prefix_tokens]),
            ).fetchall()

            eid_counts: dict[str, int] = {}
            for r in ent_rows:
                eid = str(r["canonical_id"] or r["id"])
                eid_counts[eid] = eid_counts.get(eid, 0) + 1
            for r in seed_alias_rows:
                eid = str(r["canonical_entity_id"])
                eid_counts[eid] = eid_counts.get(eid, 0) + 1
            eids = [
                eid for eid, _c in sorted(eid_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:80]
            ]
            if not eids:
                return [], {}

            canon_rows = cur.execute(
                "SELECT id, entity_type, normalized_value, display_name FROM kg_entities "
                "WHERE tenant_id = %s AND id = ANY(%s) LIMIT 120",
                (tenant_id, eids),
            ).fetchall()
            alias_rows = cur.execute(
                "SELECT canonical_entity_id, alias_normalized, surface_form "
                "FROM kg_entity_aliases "
                "WHERE tenant_id = %s AND canonical_entity_id = ANY(%s) LIMIT 800",
                (tenant_id, eids),
            ).fetchall()

        candidates: list[EntityCandidate] = []
        canonical_surfaces: dict[str, str] = {}
        alias_surfaces: dict[str, list[str]] = {}
        etype_by_id: dict[str, str] = {}

        canon_info: dict[str, tuple[str, str]] = {}  # eid -> (norm, disp)
        for r in [*canon_rows, *ent_rows]:
            eid = str(r["id"])
            etype = str(r["entity_type"] or "")
            norm = str(r["normalized_value"] or "")
            disp = str(r["display_name"] or "").strip()
            if r.get("canonical_id") and str(r["canonical_id"]) != eid:
                continue  # ent_rows child surface; canonical handled via canon_rows
            etype_by_id[eid] = etype
            prev_norm, prev_disp = canon_info.get(eid, ("", ""))
            canon_info[eid] = (norm or prev_norm, disp or prev_disp)
            if norm:
                candidates.append(EntityCandidate(eid, etype, fold_search_text(norm)))
            if disp:
                candidates.append(EntityCandidate(eid, etype, fold_search_text(disp)))

        for r in ent_rows:
            cid = str(r["canonical_id"] or "")
            if not cid:
                continue
            etype = str(r["entity_type"] or "")
            norm = str(r["normalized_value"] or "")
            etype_by_id.setdefault(cid, etype)
            if norm:
                candidates.append(EntityCandidate(cid, etype, fold_search_text(norm)))

        for eid, (norm, disp) in canon_info.items():
            surface = norm or disp
            if surface:
                canonical_surfaces[eid] = surface

        for r in [*seed_alias_rows, *alias_rows]:
            eid = str(r["canonical_entity_id"])
            an = str(r["alias_normalized"] or "")
            sf = str(r["surface_form"] or "").strip()
            for s in (sf, an):
                if s:
                    bucket = alias_surfaces.setdefault(eid, [])
                    if s not in bucket and len(bucket) < 40:
                        bucket.append(s)
            if an and 2 <= len(an.split()) <= 4 and etype_by_id.get(eid):
                candidates.append(
                    EntityCandidate(eid, etype_by_id[eid], fold_search_text(an), True)
                )

        seeds = rank_entity_seeds(tokens, candidates, capitalized=capitalized)
        if not seeds:
            return [], {}
        seed_weights = dict(seeds)
        phrases = select_alias_feedback_surfaces(seeds, canonical_surfaces, alias_surfaces, text)
        return phrases, seed_weights

    def _mention_chunk_rows(
        self,
        tenant_id: str,
        seed_weights: dict[str, float],
        tsq: str,
        filters: QueryFilters | None,
        *,
        max_docs: int = 18,
    ) -> list[dict[str, Any]]:
        if not seed_weights or not tsq:
            return []
        try:
            seed_ids = list(seed_weights.keys())
            with self._db.connection() as conn:
                cur = conn.cursor(row_factory=dict_row)
                mrows = cur.execute(
                    "SELECT CASE WHEN e.canonical_id IS NULL OR e.canonical_id = e.id "
                    "THEN e.id ELSE e.canonical_id END AS cid, "
                    "m.document_id AS document_id, COUNT(*) AS cnt "
                    "FROM kg_entity_mentions m "
                    "JOIN kg_entities e ON e.id = m.canonical_entity_id "
                    "AND e.tenant_id = m.tenant_id "
                    "WHERE m.tenant_id = %s AND (m.canonical_entity_id = ANY(%s) "
                    "OR e.canonical_id = ANY(%s)) "
                    "GROUP BY 1, 2 LIMIT 3000",
                    (tenant_id, seed_ids, seed_ids),
                ).fetchall()
                doc_ids = bounded_mention_doc_weights(mrows, seed_weights, max_docs=max_docs)
                if not doc_ids:
                    return []
                flt, fparams = _filter_sql(filters)
                rows = cur.execute(
                    "SELECT chunk_id, document_id, page_start, page_end, text, "
                    "original_filename, title, summary FROM ("
                    "SELECT c.id AS chunk_id, c.document_id, c.page_start, c.page_end, c.text, "
                    "d.original_filename, d.title, d.summary, "
                    "ROW_NUMBER() OVER (PARTITION BY c.document_id ORDER BY "
                    "(c.tsv @@ to_tsquery('simple', %s)) DESC, "
                    "ts_rank_cd(c.tsv, to_tsquery('simple', %s), 34) DESC, "
                    "c.page_start ASC NULLS LAST, c.id ASC) AS rn "
                    "FROM document_chunks c "
                    "JOIN documents d ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                    f"WHERE c.tenant_id = %s AND c.document_id = ANY(%s){flt}"
                    ") sub WHERE rn = 1 LIMIT %s",
                    (tsq, tsq, tenant_id, doc_ids, *fparams, max_docs),
                ).fetchall()
        except Exception:  # noqa: BLE001 - bridge is additive; never break retrieval
            logger.debug("entity mention bridge chunk lookup failed", exc_info=True)
            return []
        by_doc = {str(r["document_id"]): dict(r) for r in rows}
        return [by_doc[d] for d in doc_ids if d in by_doc]

    def _fts_text_rows(
        self,
        tenant_id: str,
        anchor_terms: Sequence[str],
        tsq: str,
        and_ts: str,
        flt: str,
        fparams: tuple[object, ...],
        limit: int,
    ) -> list[dict[str, Any]]:
        """Strict title/summary/body FTS rows; on sparse results run one bounded anchor-OR fallback.

        ``title_tsv`` (title + summary + filename) is a first-class WHERE match so clean metadata
        surfaces chunks whose raw OCR body lacks the exact tokens. Strict hits stay first and
        relaxed hits are deduped by chunk id; a per-document cap keeps any one document from
        flooding the candidate list.
        """
        if limit <= 0:
            return []
        pool = min(max(limit * 4, 40), 200)
        where_ts = (
            " AND (c.tsv @@ to_tsquery('simple', %s) OR d.title_tsv @@ to_tsquery('simple', %s))"
        )
        body_col = ", (c.tsv @@ to_tsquery('simple', %s)) AS body_match"
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            select_sql, select_params = _fts_rank_select(tsq, and_ts)
            strict_rows = [
                dict(r)
                for r in cur.execute(
                    f"{_SELECT}, {select_sql}{body_col} "
                    "FROM document_chunks c "
                    "JOIN documents d ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                    f"WHERE c.tenant_id = %s{where_ts}"
                    f"{flt} ORDER BY rank DESC LIMIT %s",
                    (*select_params, tsq, tenant_id, tsq, tsq, *fparams, pool),
                ).fetchall()
            ]
            merged = list(strict_rows)
            if len(strict_rows) < min(_RELAXED_FALLBACK_MIN, limit):
                relaxed_ts = build_anchor_tsquery(anchor_terms)
                if relaxed_ts:
                    rselect_sql, rselect_params = _fts_rank_select(relaxed_ts, and_ts)
                    rrows = cur.execute(
                        f"{_SELECT}, {rselect_sql}{body_col} "
                        "FROM document_chunks c "
                        "JOIN documents d ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                        f"WHERE c.tenant_id = %s{where_ts}"
                        f"{flt} ORDER BY rank DESC LIMIT %s",
                        (
                            *rselect_params,
                            relaxed_ts,
                            tenant_id,
                            relaxed_ts,
                            relaxed_ts,
                            *fparams,
                            pool,
                        ),
                    ).fetchall()
                    seen = {r["chunk_id"] for r in merged}
                    for r in rrows:
                        if r["chunk_id"] not in seen:
                            seen.add(r["chunk_id"])
                            merged.append(dict(r))
        # Title/summary admits a document; prefer chunks that also match the body so an unrelated
        # page of a title-matching document is never pulled in alongside a body match.
        body_docs = {str(r["document_id"]) for r in merged if r.get("body_match")}
        preferred = [
            r for r in merged if r.get("body_match") or str(r["document_id"]) not in body_docs
        ]
        return _cap_per_doc(preferred, limit, _FTS_MAX_PER_DOC)

    def fts_or_search(
        self,
        tenant_id: str,
        phrases: Sequence[str],
        limit: int = 20,
        *,
        filters: QueryFilters | None = None,
    ) -> list[SearchHit]:
        """OR-of-ANDs full-text search over content tokens + title/summary + KG entity bridge.

        Uses ``to_tsquery('simple', ...)`` built by ``build_fts_tsquery`` with umlaut folding and
        prefix variants, matches title/summary via ``title_tsv`` in WHERE (#1240), plus graph->text
        alias feedback phrases and mention-linked documents.
        """
        bridge_text = " ".join(p for p in list(phrases)[:8] if p)
        alias_phrases, seed_weights = self._bridge_context(tenant_id, bridge_text)
        spell_map = self._spell_variants(tenant_id, bridge_text)
        all_phrases = [*alias_phrases, *list(phrases)] if alias_phrases else list(phrases)
        tsquery_str = build_fts_tsquery(
            all_phrases,
            max_groups=max(12, 12 + len(alias_phrases)),
            spell_variants=spell_map or None,
        )
        if not tsquery_str:
            base_hits: list[SearchHit] = []
        else:
            and_ts = build_and_tsquery(phrases, spell_variants=spell_map or None)
            flt, fparams = _filter_sql(filters)
            text_rows = self._fts_text_rows(
                tenant_id, list(phrases), tsquery_str, and_ts, flt, fparams, limit
            )
            mention_rows = self._mention_chunk_rows(tenant_id, seed_weights, tsquery_str, filters)
            base_hits = _fuse_fts(text_rows, mention_rows, limit)
        return self._merge_notes(base_hits, tenant_id, bridge_text, None, limit, filters)

    def search(
        self,
        tenant_id: str,
        query: str,
        limit: int = 10,
        *,
        filters: QueryFilters | None = None,
    ) -> list[SearchHit]:
        query = query.strip()
        if not query:
            return []
        candidates = max(limit * 4, 20)
        query_vec = to_vector_literal(self._embeddings.embed([query])[0])
        flt, fparams = _filter_sql(filters)

        alias_phrases, seed_weights = self._bridge_context(tenant_id, query)
        spell_map = self._spell_variants(tenant_id, query)
        tsq_terms = [query, *alias_phrases] if alias_phrases else [query]
        tsq = build_fts_tsquery(
            tsq_terms,
            max_groups=max(12, 12 + len(alias_phrases)),
            spell_variants=spell_map or None,
        )

        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            vector_rows = cur.execute(
                f"{_SELECT}, (c.embedding <=> %s::vector) AS distance "
                "FROM document_chunks c "
                "JOIN documents d ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                "WHERE c.tenant_id = %s AND c.embedding IS NOT NULL"
                f"{flt} ORDER BY c.embedding <=> %s::vector LIMIT %s",
                (query_vec, tenant_id, *fparams, query_vec, candidates),
            ).fetchall()
        # Folded tsv + title/summary WHERE match + prefix/umlaut variants (#1086, #1240).
        text_rows: list[dict[str, Any]] = []
        if tsq:
            and_ts = build_and_tsquery([query], spell_variants=spell_map or None)
            text_rows = self._fts_text_rows(
                tenant_id, [query], tsq, and_ts, flt, fparams, candidates
            )

        mention_rows = self._mention_chunk_rows(tenant_id, seed_weights, tsq, filters)
        base_hits = _fuse(vector_rows, text_rows, limit, mention_rows=mention_rows)
        return self._merge_notes(base_hits, tenant_id, query, query_vec, limit, filters)

    def _merge_notes(
        self,
        base_hits: list[SearchHit],
        tenant_id: str,
        query_text: str,
        query_vec: str | None,
        limit: int,
        filters: QueryFilters | None,
    ) -> list[SearchHit]:
        if limit <= 0:
            return []
        try:
            k = min(5, max(3, limit // 2))
            lex_notes = self._note_fts_hits(tenant_id, query_text, k, filters)
            vec_notes = (
                self._note_vector_hits(tenant_id, query_vec, min(3, k), filters)
                if query_vec is not None
                else []
            )
            candidates: list[SearchHit] = []
            seen_docs: set[str] = set()
            for hit in [*lex_notes, *vec_notes]:
                if hit.document_id not in seen_docs:
                    seen_docs.add(hit.document_id)
                    candidates.append(hit)
        except Exception:  # noqa: BLE001 - note lane is additive; never break base search
            logger.debug("note retrieval lane failed", exc_info=True)
            return base_hits

        base_doc_ids = {h.document_id for h in base_hits}
        note_only: list[SearchHit] = []
        added: set[str] = set()
        for hit in candidates:
            if hit.document_id in base_doc_ids or hit.document_id in added:
                continue
            added.add(hit.document_id)
            note_only.append(hit)
            if len(note_only) >= 3:
                break
        return [*note_only, *base_hits][:limit]

    @staticmethod
    def _note_hit(
        row: dict[str, Any],
        *,
        score: float,
        text_score: float | None,
        vector_score: float | None = None,
    ) -> SearchHit:
        body = str(row["body"])
        return SearchHit(
            document_id=str(row["document_id"]),
            chunk_id=f"note:{row['note_id']}",
            original_filename=row["original_filename"],
            title=row["title"],
            page_start=None,
            page_end=None,
            snippet=_snippet("Note: " + body),
            text=("User note on this document: " + body)[:1500],
            score=round(max(score, 0.0001), 6),
            text_score=text_score,
            vector_score=vector_score,
        )

    def _note_fts_hits(
        self,
        tenant_id: str,
        query_text: str,
        k: int,
        filters: QueryFilters | None,
    ) -> list[SearchHit]:
        text = query_text.strip()
        if not text:
            return []
        tsq = build_fts_tsquery([text]) or ""
        compact = re.sub(r"[^a-z0-9]+", "", fold_search_text(text))
        conds: list[str] = []
        cond_params: list[object] = []
        if tsq:
            conds.append("n.body_tsv @@ to_tsquery('simple', %s)")
            cond_params.append(tsq)
        if len(compact) >= 4:
            conds.append("n.body_compact LIKE %s")
            cond_params.append(f"%{compact}%")
        if not conds:
            return []
        rank_expr = "ts_rank_cd(n.body_tsv, to_tsquery('simple', %s), 34)" if tsq else "0::float"
        rank_params: list[object] = [tsq] if tsq else []
        flt, fparams = _filter_sql(filters)
        rows = []
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT * FROM (SELECT DISTINCT ON (n.document_id) "
                "n.id AS note_id, n.document_id, n.body, d.original_filename, d.title, "
                f"({rank_expr} + 0.05) AS score "
                "FROM document_notes n "
                "JOIN documents d ON d.id = n.document_id AND d.tenant_id = n.tenant_id "
                f"WHERE n.tenant_id = %s AND ({' OR '.join(conds)}){flt} "
                "ORDER BY n.document_id, score DESC, n.id) sub "
                "ORDER BY score DESC, note_id LIMIT %s",
                (*rank_params, tenant_id, *cond_params, *fparams, k),
            ).fetchall()
        return [
            self._note_hit(dict(r), score=float(r["score"]), text_score=float(r["score"]))
            for r in rows
        ]

    def _note_vector_hits(
        self,
        tenant_id: str,
        query_vec: str,
        k: int,
        filters: QueryFilters | None,
    ) -> list[SearchHit]:
        flt, fparams = _filter_sql(filters)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT * FROM (SELECT DISTINCT ON (n.document_id) "
                "n.id AS note_id, n.document_id, n.body, d.original_filename, d.title, "
                "(n.embedding <=> %s::vector) AS distance "
                "FROM document_notes n "
                "JOIN documents d ON d.id = n.document_id AND d.tenant_id = n.tenant_id "
                "WHERE n.tenant_id = %s AND n.embedding IS NOT NULL "
                f"AND (n.embedding <=> %s::vector) < 0.40{flt} "
                "ORDER BY n.document_id, distance ASC) sub "
                "ORDER BY distance ASC LIMIT %s",
                (query_vec, tenant_id, query_vec, *fparams, k),
            ).fetchall()
        return [
            self._note_hit(
                dict(r),
                score=1.0 - float(r["distance"]),
                text_score=None,
                vector_score=1.0 - float(r["distance"]),
            )
            for r in rows
        ]


def _fuse(
    vector_rows: list[dict[str, Any]],
    text_rows: list[dict[str, Any]],
    limit: int,
    *,
    mention_rows: Sequence[dict[str, Any]] = (),
    mention_weight: float = 0.7,
) -> list[SearchHit]:
    fused: dict[str, dict[str, Any]] = {}

    for rank, row in enumerate(vector_rows, start=1):
        entry = fused.setdefault(row["chunk_id"], {"row": row, "score": 0.0})
        entry["score"] += 1.0 / (_RRF_K + rank)
        entry["vector_score"] = 1.0 - float(row["distance"])  # cosine similarity

    for rank, row in enumerate(text_rows, start=1):
        entry = fused.setdefault(row["chunk_id"], {"row": row, "score": 0.0})
        entry["score"] += 1.0 / (_RRF_K + rank)
        entry["text_score"] = float(row["rank"])

    for rank, row in enumerate(mention_rows, start=1):
        entry = fused.setdefault(row["chunk_id"], {"row": row, "score": 0.0})
        entry["score"] += mention_weight / (_RRF_K + rank)

    ordered = sorted(fused.values(), key=lambda e: e["score"], reverse=True)[:limit]
    hits: list[SearchHit] = []
    for entry in ordered:
        row = entry["row"]
        hits.append(
            SearchHit(
                document_id=row["document_id"],
                chunk_id=row["chunk_id"],
                original_filename=row["original_filename"],
                title=row["title"],
                summary=row.get("summary"),
                page_start=row["page_start"],
                page_end=row["page_end"],
                snippet=_snippet(row["text"]),
                text=row["text"],
                score=round(entry["score"], 6),
                vector_score=entry.get("vector_score"),
                text_score=entry.get("text_score"),
            )
        )
    return hits
