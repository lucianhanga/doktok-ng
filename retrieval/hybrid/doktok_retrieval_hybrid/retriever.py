"""Hybrid retriever: pgvector semantic search + Postgres full-text search (ADR-0005).

Runs both signals, fuses them with Reciprocal Rank Fusion (RRF), and returns tenant-scoped hits
joined with their document for display. Never vector-only.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from doktok_contracts.ports import EmbeddingProvider
from doktok_contracts.schemas import QueryFilters, SearchHit
from doktok_storage_postgres import Database
from doktok_storage_postgres.repositories import to_vector_literal
from psycopg.rows import dict_row

_RRF_K = 60  # standard reciprocal-rank-fusion constant
_SNIPPET_CHARS = 240

_SELECT = (
    "SELECT c.id AS chunk_id, c.document_id, c.page_start, c.page_end, c.text, "
    "d.original_filename, d.title"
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


class HybridPostgresRetriever:
    def __init__(self, db: Database, embedding_provider: EmbeddingProvider) -> None:
        self._db = db
        self._embeddings = embedding_provider

    def fts_or_search(
        self,
        tenant_id: str,
        phrases: Sequence[str],
        limit: int = 20,
        *,
        filters: QueryFilters | None = None,
    ) -> list[SearchHit]:
        """OR-matched full-text search over cleaned phrases (multilingual expansion queries).

        Unlike ``plainto_tsquery`` (which ANDs every token in a long string and misses translated
        terms), each cleaned phrase is quoted and combined with OR via ``websearch_to_tsquery``
        on the language-agnostic ``simple`` config used by chunk ``tsv``.
        """
        cleaned: list[str] = []
        for phrase in phrases:
            words = re.findall(r"\w+", phrase, flags=re.UNICODE)[:8]
            if words:
                p = " ".join(words)
                if p not in cleaned:
                    cleaned.append(p)
        cleaned = cleaned[:12]
        if not cleaned:
            return []
        tsquery_str = " OR ".join(f'"{p}"' for p in cleaned)
        flt, fparams = _filter_sql(filters)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"{_SELECT}, ts_rank(c.tsv, websearch_to_tsquery('simple', %s)) AS rank "
                "FROM document_chunks c "
                "JOIN documents d ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                "WHERE c.tenant_id = %s AND c.tsv @@ websearch_to_tsquery('simple', %s)"
                f"{flt} ORDER BY rank DESC LIMIT %s",
                (tsquery_str, tenant_id, tsquery_str, *fparams, limit),
            ).fetchall()
        return [
            SearchHit(
                document_id=row["document_id"],
                chunk_id=row["chunk_id"],
                original_filename=row["original_filename"],
                title=row["title"],
                page_start=row["page_start"],
                page_end=row["page_end"],
                snippet=_snippet(row["text"]),
                text=row["text"],
                score=round(float(row["rank"]), 6),
                text_score=float(row["rank"]),
            )
            for row in rows
        ]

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
            # 'simple' matches the chunk tsv config (migration 0014): language-agnostic, so German
            # query terms recall German chunks (English stemming did not). Keep both sides aligned.
            text_rows = cur.execute(
                f"{_SELECT}, ts_rank(c.tsv, plainto_tsquery('simple', %s)) AS rank "
                "FROM document_chunks c "
                "JOIN documents d ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                "WHERE c.tenant_id = %s AND c.tsv @@ plainto_tsquery('simple', %s)"
                f"{flt} ORDER BY rank DESC LIMIT %s",
                (query, tenant_id, query, *fparams, candidates),
            ).fetchall()

        return _fuse(vector_rows, text_rows, limit)


def _fuse(
    vector_rows: list[dict[str, Any]], text_rows: list[dict[str, Any]], limit: int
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
