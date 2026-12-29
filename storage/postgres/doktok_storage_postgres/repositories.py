"""PostgreSQL repository adapters. All reads are scoped by tenant_id (ADR-0007)."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

from doktok_contracts.errors import DuplicateActiveDocumentError
from doktok_contracts.media import ExtractedTerm
from doktok_contracts.ports import FeatureRepository
from doktok_contracts.schemas import (
    CONFIDENCE_HIGH,
    CONFIDENCE_MEDIUM,
    AggregationBucket,
    AggregationIntent,
    AggregationResult,
    AiSettings,
    AliasFold,
    ApiToken,
    AuditEvent,
    Category,
    CategoryCoOccurrence,
    CategorySummary,
    ChatAnswerVersion,
    ChatMessage,
    ChatThread,
    Citation,
    ConfidenceBuckets,
    Document,
    DocumentChunk,
    DocumentEntity,
    DocumentEnumeration,
    DocumentFeature,
    DocumentKgLink,
    DocumentNote,
    DocumentRecordSummary,
    DocumentRelationEntity,
    DocumentRelations,
    DocumentRelationTriple,
    DocumentSort,
    DocumentStatus,
    EmbeddingProjection,
    EntitySummary,
    EntityType,
    EntityTypeCount,
    EnumerationItem,
    ExtractedRecord,
    FamilyFocusPerson,
    FeatureMetrics,
    FeatureStatus,
    IngestionJob,
    Invitation,
    JobStatus,
    KgAdjudicationVerdict,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    KgEntityMatch,
    KgEntityMention,
    KgMergeSuggestion,
    KgSurnameGroup,
    ListAnchor,
    Memory,
    MemorySource,
    MerchantRollup,
    OcrSettings,
    ProjectionPoint,
    ProjectionRequest,
    RankedChunk,
    RecordCurrencyRollup,
    RecordTypeCount,
    SimilarDocument,
    SortDir,
    StageQueue,
    StatsSummary,
    Tag,
    Tenant,
    TenantAiSettings,
    TokenMatch,
    TokenResolution,
    TokenSuggestion,
    TraceStep,
    TurnMetrics,
    User,
)
from doktok_core.caching import BoundedTtlCache
from doktok_core.knowledge_graph.manual_links import (
    MANUAL_DOC_PREDICATES,
    normalize_plate_display,
    plate_alias_keys,
    plate_alias_pairs,
    plate_compact,
)
from doktok_core.knowledge_graph.person_match import propose_all_merges
from doktok_core.knowledge_graph.person_name import choose_auto_person_display
from doktok_core.knowledge_graph.predicates import canonical_edge_id, family_pair_key
from doktok_core.knowledge_graph.resolve import canonical_entity_id, entity_resolution_key
from doktok_core.search_fold import alias_token_folds, fold_search_text
from psycopg import errors as pg_errors
from psycopg.rows import dict_row
from psycopg.types.json import Json

from doktok_storage_postgres.crypto import decrypt_secret, encrypt_secret
from doktok_storage_postgres.db import Database

logger = logging.getLogger(__name__)


def to_vector_literal(values: list[float]) -> str:
    """Format a float vector as a pgvector literal, e.g. ``[0.1,0.2,0.3]``."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def from_vector_literal(raw: str | None) -> list[float]:
    """Parse a pgvector text value (``[0.1,0.2,...]``) back into a float list; ``[]`` for NULL."""
    if not raw:
        return []
    return [float(part) for part in raw.strip().lstrip("[").rstrip("]").split(",") if part]


_DOC_COLUMNS = (
    "id, tenant_id, current_version_id, sha256, original_filename, detected_mime, "
    "title, title_source, status, storage_path, created_at, activated_at, duplicate_of, metadata, "
    "ingested_at, document_date, location, summary, unidentifiable, "
    "document_date_source, location_source, auto_document_date, auto_location"
)
_DOC_COLUMNS_D = ", ".join(f"d.{c}" for c in _DOC_COLUMNS.split(", "))
_PREPARE_REEXTRACT_SQL = (
    "UPDATE documents SET status='processing', sha256=%s, "
    "detected_mime=COALESCE(%s, detected_mime), "
    "metadata = (metadata - 'error_code' - 'error_message' - 'inplace_reextract' "
    "- 'staged_source') || %s::jsonb "
    "WHERE id=%s AND tenant_id=%s"
)


def _row_to_document(row: dict[str, Any]) -> Document:
    return Document(
        id=row["id"],
        tenant_id=row["tenant_id"],
        current_version_id=row["current_version_id"],
        sha256=row["sha256"],
        original_filename=row["original_filename"],
        detected_mime=row["detected_mime"],
        title=row["title"],
        title_source=row["title_source"],
        status=DocumentStatus(row["status"]),
        storage_path=row["storage_path"],
        created_at=row["created_at"],
        activated_at=row["activated_at"],
        duplicate_of=row["duplicate_of"],
        metadata=row["metadata"] or {},
        ingested_at=row["ingested_at"],
        document_date=row["document_date"],
        location=row["location"],
        document_date_source=row["document_date_source"],
        location_source=row["location_source"],
        auto_document_date=row["auto_document_date"],
        auto_location=row["auto_location"],
        summary=row["summary"],
        unidentifiable=row["unidentifiable"],
    )


_COLUMNS = (
    "id, tenant_id, document_id, source_path, status, detected_mime, sha256, "
    "error_code, error_message, started_at, finished_at, metadata"
)


def _row_to_job(row: dict[str, Any]) -> IngestionJob:
    return IngestionJob(
        id=row["id"],
        tenant_id=row["tenant_id"],
        document_id=row["document_id"],
        source_path=row["source_path"],
        status=JobStatus(row["status"]),
        detected_mime=row["detected_mime"],
        sha256=row["sha256"],
        error_code=row["error_code"],
        error_message=row["error_message"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        metadata=row["metadata"] or {},
    )


class PostgresIngestionJobRepository:
    """``IngestionJobRepository`` backed by PostgreSQL. Uses parameterized, tenant-scoped SQL."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, job: IngestionJob) -> None:
        with self._db.connection() as conn:
            conn.execute(
                f"INSERT INTO ingestion_jobs ({_COLUMNS}) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    job.id,
                    job.tenant_id,
                    job.document_id,
                    job.source_path,
                    job.status.value,
                    job.detected_mime,
                    job.sha256,
                    job.error_code,
                    job.error_message,
                    job.started_at,
                    job.finished_at,
                    Json(job.metadata),
                ),
            )

    def update(self, job: IngestionJob) -> None:
        # Scope the UPDATE by tenant so a job can never be moved across tenants.
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE ingestion_jobs SET document_id=%s, source_path=%s, status=%s, "
                "detected_mime=%s, sha256=%s, error_code=%s, error_message=%s, "
                "started_at=%s, finished_at=%s, metadata=%s WHERE id=%s AND tenant_id=%s",
                (
                    job.document_id,
                    job.source_path,
                    job.status.value,
                    job.detected_mime,
                    job.sha256,
                    job.error_code,
                    job.error_message,
                    job.started_at,
                    job.finished_at,
                    Json(job.metadata),
                    job.id,
                    job.tenant_id,
                ),
            )

    def get(self, tenant_id: str, job_id: str) -> IngestionJob | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                f"SELECT {_COLUMNS} FROM ingestion_jobs WHERE id=%s AND tenant_id=%s",
                (job_id, tenant_id),
            ).fetchone()
        return _row_to_job(row) if row else None

    def list_jobs(self, tenant_id: str, limit: int = 50, offset: int = 0) -> list[IngestionJob]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_COLUMNS} FROM ingestion_jobs WHERE tenant_id=%s "
                "ORDER BY created_at DESC LIMIT %s OFFSET %s",
                (tenant_id, limit, offset),
            ).fetchall()
        return [_row_to_job(row) for row in rows]

    def find_by_sha256(self, tenant_id: str, sha256: str) -> list[IngestionJob]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_COLUMNS} FROM ingestion_jobs WHERE tenant_id=%s AND sha256=%s "
                "ORDER BY created_at DESC",
                (tenant_id, sha256),
            ).fetchall()
        return [_row_to_job(row) for row in rows]

    def delete_for_document(self, tenant_id: str, document_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM ingestion_jobs WHERE tenant_id=%s AND document_id=%s",
                (tenant_id, document_id),
            )

    def list_in_flight(self, tenant_id: str, *, before: datetime) -> list[IngestionJob]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_COLUMNS} FROM ingestion_jobs WHERE tenant_id=%s "
                "AND status NOT IN ('active', 'failed', 'quarantined', 'duplicate') "
                "AND created_at < %s ORDER BY created_at",
                (tenant_id, before),
            ).fetchall()
        return [_row_to_job(row) for row in rows]

    def delete(self, tenant_id: str, job_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM ingestion_jobs WHERE tenant_id=%s AND id=%s",
                (tenant_id, job_id),
            )


# Sort key -> (SQL ORDER BY expression, is_nullable, cursor-value cast). Static allowlist: the
# request only ever supplies a DocumentSort enum, never raw SQL, so dynamic ORDER BY can't be
# injected. The cast pins the cursor parameter's type (Postgres can't infer it from `IS NOT NULL`).
# "acquired" uses created_at (set at ingest, never null) and rides the existing keyset index;
# "category" is the alphabetically-first active category name (the one ordering not index-only).
_SORT_EXPR: dict[DocumentSort, tuple[str, bool, str]] = {
    DocumentSort.ACQUIRED: ("d.created_at", False, "timestamptz"),
    DocumentSort.CREATED: ("d.document_date", True, "date"),
    DocumentSort.TITLE: ("lower(d.title)", True, "text"),
    DocumentSort.CATEGORY: (
        "(SELECT min(c.name) FROM document_category_links l "
        "JOIN categories c ON c.id = l.category_id AND c.tenant_id = l.tenant_id "
        "WHERE l.document_id = d.id AND l.tenant_id = d.tenant_id AND c.status = 'active')",
        True,
        "text",
    ),
    DocumentSort.STATUS: ("d.status", False, "text"),
    # Counts use nullable=True (three-branch keyset) to avoid row-comparison with correlated
    # subqueries, following the same pattern as CATEGORY.
    DocumentSort.ENTITIES: (
        "(SELECT count(*) FROM document_entities e "
        "WHERE e.document_id = d.id AND e.tenant_id = d.tenant_id)",
        True,
        "bigint",
    ),
    DocumentSort.CHUNKS: (
        "(SELECT count(*) FROM document_chunks ch "
        "WHERE ch.document_id = d.id AND ch.tenant_id = d.tenant_id)",
        True,
        "bigint",
    ),
}


def _like_contains(value: str) -> str:
    """A case-insensitive LIKE pattern matching ``value`` as a literal substring (wildcards in the
    user's input are escaped so '50%' or 'a_b' match literally; backslash is the ESCAPE char)."""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _doc_filter_sql(
    tenant_id: str,
    *,
    q: str | None,
    status: DocumentStatus | tuple[DocumentStatus, ...] | None,
    category: str | tuple[str, ...] | None,
    needs_attention: bool,
    unidentifiable: bool | None,
    title: str | None,
    tokens: tuple[str, ...],
    token_type: EntityType | None,
    token_match: TokenMatch,
    tag_ids: tuple[str, ...],
    tag_match: TokenMatch,
) -> tuple[str, dict[str, Any]]:
    """Build the shared document-filter WHERE clause and parameters for list and id selection."""
    distinct_tokens = tuple(dict.fromkeys(tokens))  # dedupe, keep order
    distinct_tags = tuple(dict.fromkeys(tag_ids))
    statuses = (status,) if isinstance(status, DocumentStatus) else tuple(status or ())
    categories = (category,) if isinstance(category, str) else tuple(category or ())
    query_terms = tuple(dict.fromkeys(q.split())) if q else ()
    title_clean = title.strip() if title else None
    params: dict[str, Any] = {
        "tenant": tenant_id,
        "statuses": [s.value for s in statuses],
        "status_count": len(statuses),
        "categories": list(categories),
        "category_count": len(categories),
        "needs_attention": needs_attention,
        "unidentifiable": unidentifiable,
        "title": title_clean,
        "title_like": _like_contains(title_clean) if title_clean else None,
        "tokens": list(distinct_tokens),
        "tokens_folded": list(dict.fromkeys(fold_search_text(t) for t in distinct_tokens)),
        "token_type": token_type.value if token_type else None,
        "token_count": len(distinct_tokens),
        "tags": list(distinct_tags),
        "tag_count": len(distinct_tags),
    }
    where = (
        "d.tenant_id = %(tenant)s "
        "AND (%(status_count)s = 0 OR d.status = ANY(%(statuses)s)) "
        "AND (%(title)s::text IS NULL OR d.title ILIKE %(title_like)s) "
        "AND (%(category_count)s = 0 OR EXISTS ("
        "  SELECT 1 FROM document_category_links l JOIN categories c ON c.id = l.category_id "
        "  AND c.tenant_id = l.tenant_id "
        "  WHERE l.document_id = d.id AND l.tenant_id = d.tenant_id "
        "  AND c.name = ANY(%(categories)s) AND c.status = 'active')) "
        # 'Needs attention' = a real problem: a FAILED feature (red badge). Pending/running features
        # are still processing (not a problem), and a not-yet-created feature is seeded pending then
        # finishes or fails - so 'failed' is the steady-state actionable signal.
        "AND (NOT %(needs_attention)s OR EXISTS ("
        "  SELECT 1 FROM document_features f "
        "  WHERE f.tenant_id = d.tenant_id AND f.document_id = d.id AND f.status = 'failed')) "
        # unidentifiable: True = only flagged; False = exclude flagged (NULL 'unassessed' stays).
        "AND (%(unidentifiable)s::boolean IS NULL "
        "  OR (%(unidentifiable)s::boolean IS TRUE AND d.unidentifiable IS TRUE) "
        "  OR (%(unidentifiable)s::boolean IS FALSE AND d.unidentifiable IS NOT TRUE))"
    )
    for index, term in enumerate(query_terms):
        key = f"q_{index}"
        compact_key = f"{key}_compact"
        params[key] = _like_contains(fold_search_text(term))
        compact_term = re.sub(r"[^a-z0-9]+", "", fold_search_text(term))
        params[compact_key] = (
            _like_contains(compact_term) if len(compact_term) >= 2 else params[key]
        )
        where += (
            f" AND (doktok_fold(d.title) LIKE %({key})s "
            f"OR doktok_fold(d.original_filename) LIKE %({key})s OR EXISTS ("
            "SELECT 1 FROM document_entities e "
            "WHERE e.tenant_id = d.tenant_id AND e.document_id = d.id "
            f"AND doktok_fold(e.normalized_value) LIKE %({key})s) OR EXISTS ("
            "SELECT 1 FROM document_notes n "
            "WHERE n.tenant_id = d.tenant_id AND n.document_id = d.id "
            f"AND (n.body_tsv @@ to_tsquery('simple', %({key}_tsq)s) "
            f"OR doktok_fold(n.body) LIKE %({key})s OR n.body_compact LIKE %({compact_key})s)))"
        )
        tsq_term = re.sub(r"[^a-z0-9\s]", " ", fold_search_text(term)).strip()
        params[f"{key}_tsq"] = " & ".join(t for t in re.split(r"\s+", tsq_term) if t) or "zznone"
    if distinct_tokens:
        # Tenant-scoped EXISTS over document_entities; ALL counts distinct matches == requested.
        entity_pred = (
            "SELECT 1 FROM document_entities e "
            "WHERE e.tenant_id = d.tenant_id AND e.document_id = d.id "
            "AND (%(token_type)s::text IS NULL OR e.entity_type = %(token_type)s) "
            "AND doktok_fold(e.normalized_value) = ANY(%(tokens_folded)s)"
        )
        if token_match is TokenMatch.ALL:
            where += (
                " AND (SELECT count(DISTINCT doktok_fold(e.normalized_value)) "
                "FROM document_entities e "
                "WHERE e.tenant_id = d.tenant_id AND e.document_id = d.id "
                "AND (%(token_type)s::text IS NULL OR e.entity_type = %(token_type)s) "
                "AND doktok_fold(e.normalized_value) = ANY(%(tokens_folded)s)) = %(token_count)s"
            )
        else:
            where += f" AND EXISTS ({entity_pred})"
    if distinct_tags:
        # Tag filter (#546): tenant-scoped document_tags; ALL counts distinct matches == requested.
        tag_pred = (
            "SELECT 1 FROM document_tags dt "
            "WHERE dt.tenant_id = d.tenant_id AND dt.document_id = d.id "
            "AND dt.tag_id = ANY(%(tags)s)"
        )
        if tag_match is TokenMatch.ALL:
            where += (
                " AND (SELECT count(DISTINCT dt.tag_id) FROM document_tags dt "
                "WHERE dt.tenant_id = d.tenant_id AND dt.document_id = d.id "
                "AND dt.tag_id = ANY(%(tags)s)) = %(tag_count)s"
            )
        else:
            where += f" AND EXISTS ({tag_pred})"
    return where, params


class PostgresDocumentRepository:
    """``DocumentRepository`` backed by PostgreSQL. Tenant-scoped reads."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, document: Document) -> None:
        try:
            with self._db.connection() as conn:
                placeholders = ", ".join(["%s"] * len(_DOC_COLUMNS.split(", ")))
                conn.execute(
                    f"INSERT INTO documents ({_DOC_COLUMNS}) VALUES ({placeholders})",
                    (
                        document.id,
                        document.tenant_id,
                        document.current_version_id,
                        document.sha256,
                        document.original_filename,
                        document.detected_mime,
                        document.title,
                        document.title_source,
                        document.status.value,
                        document.storage_path,
                        document.created_at,
                        document.activated_at,
                        document.duplicate_of,
                        Json(document.metadata),
                        document.ingested_at,
                        document.document_date,
                        document.location,
                        document.summary,
                        document.unidentifiable,
                        document.document_date_source,
                        document.location_source,
                        document.auto_document_date,
                        document.auto_location,
                    ),
                )
        except pg_errors.UniqueViolation as exc:
            # The active content-dedup constraint fired (a concurrent ingest of the same content
            # won the race). Translate to a domain error so the pipeline marks this copy duplicate.
            if getattr(exc.diag, "constraint_name", "") == "uq_documents_active_sha":
                raise DuplicateActiveDocumentError(str(exc)) from exc
            raise

    def find_active_by_sha256(self, tenant_id: str, sha256: str) -> str | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id FROM documents WHERE tenant_id=%s AND sha256=%s AND status='active' "
                "LIMIT 1",
                (tenant_id, sha256),
            ).fetchone()
        return str(row["id"]) if row else None

    def find_unfinished_by_sha256(self, tenant_id: str, sha256: str) -> str | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id FROM documents WHERE tenant_id=%s AND sha256=%s "
                "AND status IN ('active', 'processing') ORDER BY created_at LIMIT 1",
                (tenant_id, sha256),
            ).fetchone()
        return str(row["id"]) if row else None

    def find_processing_by_staged_source(self, tenant_id: str, staged_source: str) -> str | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id FROM documents WHERE tenant_id=%s AND status='processing' "
                "AND metadata->>'staged_source'=%s LIMIT 1",
                (tenant_id, staged_source),
            ).fetchone()
        return str(row["id"]) if row else None

    def set_metadata(
        self,
        tenant_id: str,
        document_id: str,
        *,
        title: str | None,
        document_date: date | None,
        location: str | None,
        summary: str | None,
    ) -> None:
        with self._db.connection() as conn:
            conn.execute(
                # Manual fields (#537 title, #1095 date/location) survive metadata re-runs; the
                # auto_* shadow columns always record the latest extraction for reset-to-auto.
                "UPDATE documents SET "
                "title=CASE WHEN title_source = 'manual' THEN title ELSE COALESCE(%s, title) END, "
                "document_date=CASE WHEN document_date_source = 'manual' "
                "THEN document_date ELSE %s END, "
                "location=CASE WHEN location_source = 'manual' THEN location ELSE %s END, "
                "summary=%s, auto_document_date=%s, auto_location=%s "
                "WHERE id=%s AND tenant_id=%s",
                (
                    title,
                    document_date,
                    location,
                    summary,
                    document_date,
                    location,
                    document_id,
                    tenant_id,
                ),
            )

    def set_metadata_overrides(
        self,
        tenant_id: str,
        document_id: str,
        *,
        document_date: date | None,
        location: str | None,
        document_date_source: str,
        location_source: str,
        update_date: bool = True,
        update_location: bool = True,
        reset_date: bool = False,
        reset_location: bool = False,
    ) -> Document | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "UPDATE documents SET "
                "document_date=CASE WHEN %s THEN COALESCE(auto_document_date, document_date) "
                "WHEN %s THEN %s ELSE document_date END, "
                "document_date_source=CASE WHEN %s THEN 'auto' "
                "WHEN %s THEN %s ELSE document_date_source END, "
                "location=CASE WHEN %s THEN COALESCE(auto_location, location) "
                "WHEN %s THEN %s ELSE location END, "
                "location_source=CASE WHEN %s THEN 'auto' "
                "WHEN %s THEN %s ELSE location_source END "
                f"WHERE id=%s AND tenant_id=%s RETURNING {_DOC_COLUMNS}",
                (
                    reset_date,
                    update_date,
                    document_date,
                    reset_date,
                    update_date,
                    document_date_source,
                    reset_location,
                    update_location,
                    location,
                    reset_location,
                    update_location,
                    location_source,
                    document_id,
                    tenant_id,
                ),
            ).fetchone()
        return _row_to_document(row) if row is not None else None

    def set_title(self, tenant_id: str, document_id: str, title: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE documents SET title=%s, title_source='manual' WHERE id=%s AND tenant_id=%s",
                (title, document_id, tenant_id),
            )

    def clear_manual_title(self, tenant_id: str, document_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE documents SET title_source='auto' WHERE id=%s AND tenant_id=%s",
                (document_id, tenant_id),
            )

    def set_unidentifiable(self, tenant_id: str, document_id: str, *, value: bool | None) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE documents SET unidentifiable=%s WHERE id=%s AND tenant_id=%s",
                (value, document_id, tenant_id),
            )

    def activate(
        self,
        tenant_id: str,
        document_id: str,
        *,
        storage_path: str,
        metadata: dict[str, object],
    ) -> bool:
        # Setting status='active' enforces uq_documents_active_sha (partial unique on active rows):
        # a content race surfaces as UniqueViolation, translated to DuplicateActiveDocumentError so
        # the caller records a duplicate (mirrors `add`).
        try:
            with self._db.connection() as conn:
                cur = conn.execute(
                    "UPDATE documents SET status='active', storage_path=%s, metadata=%s, "
                    "activated_at=now(), ingested_at=now() "
                    "WHERE id=%s AND tenant_id=%s AND status='processing'",
                    (storage_path, Json(metadata), document_id, tenant_id),
                )
                return cur.rowcount > 0
        except pg_errors.UniqueViolation as exc:
            raise DuplicateActiveDocumentError(str(exc)) from exc

    def prepare_reextract(
        self,
        tenant_id: str,
        document_id: str,
        *,
        sha256: str,
        detected_mime: str | None,
        staged_source: str,
        size_bytes: int,
    ) -> bool:
        payload = {
            "staged_source": staged_source,
            "size_bytes": size_bytes,
            "inplace_reextract": True,
        }
        with self._db.connection() as conn:
            cur = conn.execute(
                _PREPARE_REEXTRACT_SQL,
                (sha256, detected_mime, Json(payload), document_id, tenant_id),
            )
            return cur.rowcount > 0

    def prepare_reextract_with_features(
        self,
        tenant_id: str,
        document_id: str,
        *,
        sha256: str,
        detected_mime: str | None,
        staged_source: str,
        size_bytes: int,
        stages: Sequence[tuple[str, int]],
        feature_repo: FeatureRepository | None = None,
    ) -> bool:
        del feature_repo  # both tables are updated in one Postgres transaction below
        payload = {
            "staged_source": staged_source,
            "size_bytes": size_bytes,
            "inplace_reextract": True,
        }
        names = [name for name, _ in stages]
        versions = [version for _, version in stages]
        with self._db.connection() as conn, conn.transaction():
            cur = conn.execute(
                _PREPARE_REEXTRACT_SQL,
                (sha256, detected_mime, Json(payload), document_id, tenant_id),
            )
            if cur.rowcount == 0:
                return False
            if names:
                conn.execute(
                    "INSERT INTO document_features "
                    "(id, tenant_id, document_id, feature, feature_version, status) "
                    "SELECT gen_random_uuid()::text, %s, %s, s.name, s.version, 'pending' "
                    "FROM unnest(%s::text[], %s::int[]) AS s(name, version) "
                    "ON CONFLICT (tenant_id, document_id, feature) DO NOTHING",
                    (tenant_id, document_id, names, versions),
                )
            # One bulk statement resets every feature (including extract and any running rows)
            # before commit, so claim_next never observes pending downstream rows with extract
            # still done. Late completions from pre-reset running rows are fenced separately.
            conn.execute(
                "UPDATE document_features SET status='pending', attempts=0, last_error=NULL, "
                "next_attempt_at=NULL, last_attempt_at=NULL, completed_at=NULL, "
                "run_started_at=now(), updated_at=now() "
                "WHERE tenant_id=%s AND document_id=%s",
                (tenant_id, document_id),
            )
            return True

    def fail(
        self,
        tenant_id: str,
        document_id: str,
        *,
        error_code: str,
        error_message: str,
    ) -> bool:
        metadata = {"error_code": error_code, "error_message": error_message}
        with self._db.connection() as conn, conn.transaction():
            cur = conn.execute(
                "UPDATE documents SET status='failed', "
                "metadata = metadata || %s::jsonb "
                "WHERE id=%s AND tenant_id=%s AND status='processing'",
                (Json(metadata), document_id, tenant_id),
            )
            if cur.rowcount > 0:
                # Close unfinished feature rows with the document so the reconciler cannot claim
                # them and mark no-op runs 'done' (#911). Non-retryable.
                conn.execute(
                    "UPDATE document_features SET status='failed', attempts=max_attempts, "
                    "next_attempt_at=NULL, last_error=%s, updated_at=now() "
                    "WHERE tenant_id=%s AND document_id=%s "
                    "AND status IN ('pending', 'running', 'done')",
                    (
                        f"document failed ({error_code}): {error_message}"[:2000],
                        tenant_id,
                        document_id,
                    ),
                )
            return cur.rowcount > 0

    def list_processing(self, tenant_id: str, *, older_than: datetime) -> list[Document]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_DOC_COLUMNS} FROM documents "
                "WHERE tenant_id=%s AND status='processing' AND created_at < %s "
                "ORDER BY created_at",
                (tenant_id, older_than),
            ).fetchall()
        return [_row_to_document(r) for r in rows]

    def get(self, tenant_id: str, document_id: str) -> Document | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                f"SELECT {_DOC_COLUMNS} FROM documents WHERE id=%s AND tenant_id=%s",
                (document_id, tenant_id),
            ).fetchone()
        return _row_to_document(row) if row else None

    def get_many(self, tenant_id: str, document_ids: list[str]) -> list[Document]:
        if not document_ids:
            return []
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_DOC_COLUMNS} FROM documents WHERE tenant_id=%s AND id = ANY(%s)",
                (tenant_id, document_ids),
            ).fetchall()
        return [_row_to_document(row) for row in rows]

    def list_documents(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        cursor: ListAnchor | None = None,
        q: str | None = None,
        status: DocumentStatus | tuple[DocumentStatus, ...] | None = None,
        category: str | tuple[str, ...] | None = None,
        needs_attention: bool = False,
        unidentifiable: bool | None = None,
        sort: DocumentSort = DocumentSort.ACQUIRED,
        direction: SortDir = SortDir.DESC,
        title: str | None = None,
        tokens: tuple[str, ...] = (),
        token_type: EntityType | None = None,
        token_match: TokenMatch = TokenMatch.ALL,
        tag_ids: tuple[str, ...] = (),
        tag_match: TokenMatch = TokenMatch.ALL,
    ) -> tuple[list[Document], int, ListAnchor | None]:
        where, params = _doc_filter_sql(
            tenant_id,
            q=q,
            status=status,
            category=category,
            needs_attention=needs_attention,
            unidentifiable=unidentifiable,
            title=title,
            tokens=tokens,
            token_type=token_type,
            token_match=token_match,
            tag_ids=tag_ids,
            tag_match=tag_match,
        )
        expr, nullable, cast = _SORT_EXPR[sort]
        cv = f"%(cur_val)s::{cast}"  # typed cursor value (Postgres can't infer it from IS NOT NULL)
        # Tie-break by id in the SAME direction as the sort key so the (value, id) ordering is a
        # total order a single index can satisfy; nulls always sort last (explicit, not PG default).
        op = "<" if direction is SortDir.DESC else ">"
        dir_sql = "DESC" if direction is SortDir.DESC else "ASC"
        order_by = f"ORDER BY {expr} {dir_sql} NULLS LAST, d.id {dir_sql}"
        params["has_cursor"] = cursor is not None
        params["cur_val"] = cursor.value if cursor else None
        params["cur_id"] = cursor.doc_id if cursor else None
        if nullable:
            # Three branches because NULLS LAST breaks a plain row comparison: past-in-value, equal
            # value past-in-id, or the trailing null block.
            keyset = (
                f" AND (NOT %(has_cursor)s"
                f" OR ({cv} IS NOT NULL AND ({expr} {op} {cv}"
                f" OR ({expr} = {cv} AND d.id {op} %(cur_id)s) OR {expr} IS NULL))"
                f" OR ({cv} IS NULL AND {expr} IS NULL AND d.id {op} %(cur_id)s))"
            )
        else:
            keyset = f" AND (NOT %(has_cursor)s OR ({expr}, d.id) {op} ({cv}, %(cur_id)s))"
        params["limit_plus_1"] = limit + 1
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_DOC_COLUMNS_D}, {expr} AS sort_value FROM documents d "
                f"WHERE {where}{keyset} {order_by} LIMIT %(limit_plus_1)s",
                params,
            ).fetchall()
            total_row = cur.execute(
                f"SELECT COUNT(*) AS n FROM documents d WHERE {where}", params
            ).fetchone()
            total = total_row["n"] if total_row else 0
        has_more = len(rows) > limit
        rows = rows[:limit]
        documents = [_row_to_document(row) for row in rows]
        next_anchor = (
            ListAnchor(
                sort=sort, direction=direction, value=rows[-1]["sort_value"], doc_id=rows[-1]["id"]
            )
            if has_more and rows
            else None
        )
        return documents, int(total), next_anchor

    def list_document_ids(
        self,
        tenant_id: str,
        *,
        q: str | None = None,
        status: DocumentStatus | tuple[DocumentStatus, ...] | None = None,
        category: str | tuple[str, ...] | None = None,
        needs_attention: bool = False,
        unidentifiable: bool | None = None,
        title: str | None = None,
        tokens: tuple[str, ...] = (),
        token_type: EntityType | None = None,
        token_match: TokenMatch = TokenMatch.ALL,
        tag_ids: tuple[str, ...] = (),
        tag_match: TokenMatch = TokenMatch.ALL,
        cap: int = 10_000,
    ) -> tuple[list[str], int, bool]:
        where, params = _doc_filter_sql(
            tenant_id,
            q=q,
            status=status,
            category=category,
            needs_attention=needs_attention,
            unidentifiable=unidentifiable,
            title=title,
            tokens=tokens,
            token_type=token_type,
            token_match=token_match,
            tag_ids=tag_ids,
            tag_match=tag_match,
        )
        params["cap"] = cap
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT d.id FROM documents d WHERE {where} ORDER BY d.id LIMIT %(cap)s",
                params,
            ).fetchall()
            total_row = cur.execute(
                f"SELECT COUNT(*) AS n FROM documents d WHERE {where}", params
            ).fetchone()
            total = int(total_row["n"]) if total_row else 0
        return [r["id"] for r in rows], total, total > cap

    def enumerate_documents(
        self,
        tenant_id: str,
        *,
        title_regexes: Sequence[str],
        exclude_regexes: Sequence[str] = (),
        related_tsquery: str | None = None,
        owner_regexes: Sequence[str] = (),
        owner_doc_ids: Sequence[str] = (),
        max_items: int = 100,
    ) -> DocumentEnumeration:
        def _suffix(alias: str) -> tuple[str, list[object]]:
            params: list[object] = []
            sql = f" AND {alias}.status = 'active'"
            if title_regexes:
                sql += (
                    " AND ("
                    + " OR ".join(f"COALESCE({alias}.title, '') ~* %s" for _ in title_regexes)
                    + ")"
                )
                params.extend(title_regexes)
            if exclude_regexes:
                sql += (
                    " AND NOT ("
                    + " OR ".join(f"COALESCE({alias}.title, '') ~* %s" for _ in exclude_regexes)
                    + ")"
                )
                params.extend(exclude_regexes)
            owner_parts: list[str] = []
            for rx in owner_regexes:
                owner_parts.append(f"COALESCE({alias}.title, '') ~* %s")
                params.append(rx)
            if owner_doc_ids:
                owner_parts.append(f"{alias}.id = ANY(%s::text[])")
                params.append(list(owner_doc_ids))
            if owner_parts:
                sql += " AND (" + " OR ".join(owner_parts) + ")"
            return sql, params

        suffix, base_params = _suffix("d")
        base_where = "d.tenant_id = %s" + suffix
        inner_suffix, inner_params = _suffix("d2")
        inner_where = "d2.tenant_id = %s" + inner_suffix

        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            total_row = cur.execute(
                f"SELECT COUNT(*) AS n FROM documents d WHERE {base_where}",
                (tenant_id, *base_params),
            ).fetchone()
            strict_total = int(total_row["n"]) if total_row else 0

            rows = cur.execute(
                "SELECT d.id, d.title, d.original_filename, d.document_date, "
                "COALESCE((SELECT array_agg(DISTINCT e.normalized_value) FROM document_entities e "
                "WHERE e.document_id = d.id AND e.tenant_id = d.tenant_id "
                "AND e.entity_type = 'PERSON' AND e.normalized_value IS NOT NULL), '{}') AS owners "
                f"FROM documents d WHERE {base_where} "
                "ORDER BY d.document_date NULLS LAST, "
                "lower(COALESCE(d.title, d.original_filename)) "
                "LIMIT %s",
                (tenant_id, *base_params, max_items),
            ).fetchall()
            items = [
                EnumerationItem(
                    document_id=str(r["id"]),
                    title=r["title"],
                    original_filename=str(r["original_filename"]),
                    document_date=r["document_date"],
                    owner_names=[str(o) for o in (r["owners"] or []) if o],
                )
                for r in rows
            ]

            related_only = 0
            if related_tsquery:
                rel_row = cur.execute(
                    "SELECT COUNT(DISTINCT c.document_id) AS n FROM document_chunks c "
                    "JOIN documents d ON d.id = c.document_id AND d.tenant_id = c.tenant_id "
                    "WHERE c.tenant_id = %s AND d.status = 'active' "
                    "AND c.tsv @@ to_tsquery('simple', %s) "
                    f"AND d.id NOT IN (SELECT d2.id FROM documents d2 WHERE {inner_where})",
                    (tenant_id, related_tsquery, tenant_id, *inner_params),
                ).fetchone()
                related_only = int(rel_row["n"]) if rel_row else 0

        return DocumentEnumeration(
            strict_total=strict_total, related_only_total=related_only, items=items
        )

    def delete(self, tenant_id: str, document_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM documents WHERE id=%s AND tenant_id=%s",
                (document_id, tenant_id),
            )


_ACTIVITY_COLUMNS = (
    "id, tenant_id, document_id, job_id, doc_filename, doc_title, phase, event_type, severity, "
    "record_kind, record_id, actor, actor_kind, description, occurred_at, detail"
)


def _row_to_event(row: dict[str, Any]) -> AuditEvent:
    return AuditEvent(
        id=row["id"],
        tenant_id=row["tenant_id"],
        event_type=row["event_type"],
        actor=row["actor"],
        document_id=row["document_id"],
        job_id=row["job_id"],
        timestamp=row["occurred_at"],
        metadata=row["detail"] or {},
        severity=row["severity"],
        phase=row["phase"] or "",
        description=row["description"] or "",
        actor_kind=row["actor_kind"],
        record_kind=row["record_kind"],
        record_id=row["record_id"],
        doc_filename=row["doc_filename"],
        doc_title=row["doc_title"],
    )


class PostgresAuditLogRepository:
    """``AuditLogRepository`` backed by PostgreSQL ``document_activity``. Append-only: record +
    tenant-scoped reads. ``doc_filename``/``doc_title`` are snapshotted at write time (from the
    ``documents`` row when not supplied) so a row stays readable after the document is deleted."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record(self, event: AuditEvent) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO document_activity "
                "(id, tenant_id, document_id, job_id, doc_filename, doc_title, phase, event_type, "
                "severity, record_kind, record_id, actor, actor_kind, description, occurred_at, "
                "detail) VALUES (%s, %s, %s, %s, "
                "COALESCE(%s, (SELECT original_filename FROM documents "
                "WHERE id=%s AND tenant_id=%s)), "
                "COALESCE(%s, (SELECT title FROM documents WHERE id=%s AND tenant_id=%s)), "
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                (
                    event.id,
                    event.tenant_id,
                    event.document_id,
                    event.job_id,
                    event.doc_filename,
                    event.document_id,
                    event.tenant_id,
                    event.doc_title,
                    event.document_id,
                    event.tenant_id,
                    event.phase,
                    event.event_type,
                    event.severity,
                    event.record_kind,
                    event.record_id,
                    event.actor,
                    event.actor_kind,
                    event.description,
                    event.timestamp,
                    Json(event.metadata),
                ),
            )

    def list_events(
        self,
        tenant_id: str,
        *,
        document_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        event_type_prefixes: tuple[str, ...] | None = None,
        actor: str | None = None,
    ) -> list[AuditEvent]:
        clause = "WHERE tenant_id=%s"
        params: list[object] = [tenant_id]
        if document_id is not None:
            clause += " AND document_id=%s"
            params.append(document_id)
        if actor is not None:
            clause += " AND actor=%s"
            params.append(actor)
        if event_type_prefixes:
            alternatives = " OR ".join("event_type LIKE %s" for _ in event_type_prefixes)
            clause += f" AND ({alternatives})"
            params.extend(f"{prefix}%" for prefix in event_type_prefixes)
        params.extend([limit, offset])
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_ACTIVITY_COLUMNS} FROM document_activity {clause} "
                "ORDER BY occurred_at DESC, id DESC LIMIT %s OFFSET %s",
                tuple(params),
            ).fetchall()
        return [_row_to_event(row) for row in rows]


class PostgresChunkRepository:
    """``ChunkRepository`` storing chunks with their embedding and a generated FTS vector."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add_chunks(self, chunks: list[DocumentChunk], embeddings: list[list[float]]) -> None:
        if not chunks:
            return
        # One transaction: a crash mid-loop must not leave a document with a partial chunk set.
        with self._db.connection() as conn, conn.transaction():
            for chunk, embedding in zip(chunks, embeddings, strict=True):
                conn.execute(
                    "INSERT INTO document_chunks "
                    "(id, tenant_id, document_id, version_id, page_start, page_end, "
                    "heading_path, text, token_count, embedding, metadata) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)",
                    (
                        chunk.id,
                        chunk.tenant_id,
                        chunk.document_id,
                        chunk.version_id,
                        chunk.page_start,
                        chunk.page_end,
                        Json(chunk.heading_path),
                        chunk.text,
                        chunk.token_count,
                        to_vector_literal(embedding),
                        Json(chunk.metadata),
                    ),
                )

    def replace_for_document(
        self,
        tenant_id: str,
        document_id: str,
        chunks: list[DocumentChunk],
        embeddings: list[list[float]],
    ) -> None:
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM document_chunks WHERE tenant_id=%s AND document_id=%s",
                (tenant_id, document_id),
            )
            for chunk, embedding in zip(chunks, embeddings, strict=True):
                conn.execute(
                    "INSERT INTO document_chunks "
                    "(id, tenant_id, document_id, version_id, page_start, page_end, "
                    "heading_path, text, token_count, embedding, metadata) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s)",
                    (
                        chunk.id,
                        tenant_id,
                        document_id,
                        chunk.version_id,
                        chunk.page_start,
                        chunk.page_end,
                        Json(chunk.heading_path),
                        chunk.text,
                        chunk.token_count,
                        to_vector_literal(embedding),
                        Json(chunk.metadata),
                    ),
                )

    def delete_for_document(self, tenant_id: str, document_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM document_chunks WHERE tenant_id=%s AND document_id=%s",
                (tenant_id, document_id),
            )

    def read_embeddings(self, tenant_id: str, limit: int) -> list[tuple[str, str, list[float]]]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, document_id, embedding::text FROM document_chunks "
                "WHERE tenant_id=%s AND embedding IS NOT NULL ORDER BY id LIMIT %s",
                (tenant_id, limit),
            ).fetchall()
        return [(r[0], r[1], from_vector_literal(r[2])) for r in rows]

    def embedding_fingerprint(self, tenant_id: str) -> str:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT count(*), coalesce(max(created_at)::text, '') FROM document_chunks "
                "WHERE tenant_id=%s AND embedding IS NOT NULL",
                (tenant_id,),
            ).fetchone()
        count, latest = (row[0], row[1]) if row else (0, "")
        return f"chunks={count};latest={latest}"

    def read_texts(self, tenant_id: str, chunk_ids: list[str]) -> dict[str, str]:
        if not chunk_ids:
            return {}
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, text FROM document_chunks WHERE tenant_id=%s AND id = ANY(%s)",
                (tenant_id, list(chunk_ids)),
            ).fetchall()
        return {r[0]: r[1] for r in rows}

    def chunk_counts_for_documents(self, tenant_id: str, document_ids: list[str]) -> dict[str, int]:
        """Chunk count per document for the list sidecar, in ONE batched GROUP BY (no N+1)."""
        if not document_ids:
            return {}
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT document_id, COUNT(*) AS n "
                "FROM document_chunks WHERE tenant_id=%s AND document_id = ANY(%s) "
                "GROUP BY document_id",
                (tenant_id, list(document_ids)),
            ).fetchall()
        return {r["document_id"]: int(r["n"]) for r in rows}

    def similar_documents(
        self, tenant_id: str, document_id: str, *, limit: int = 6
    ) -> list[SimilarDocument]:
        """Semantic neighbors (#730): per candidate chunk the best cosine similarity against any
        of the source document's chunks, averaged per candidate document; self + non-active
        documents excluded."""
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "WITH src AS ("
                "  SELECT embedding FROM document_chunks"
                "  WHERE tenant_id=%s AND document_id=%s AND embedding IS NOT NULL"
                "), best AS ("
                "  SELECT c.document_id, c.id, MAX(1 - (c.embedding <=> s.embedding)) AS sim"
                "  FROM document_chunks c CROSS JOIN src s"
                "  WHERE c.tenant_id=%s AND c.document_id <> %s AND c.embedding IS NOT NULL"
                "  GROUP BY c.document_id, c.id"
                ") "
                "SELECT b.document_id, d.title, d.original_filename, AVG(b.sim) AS score "
                "FROM best b JOIN documents d ON d.id = b.document_id AND d.tenant_id = %s "
                "WHERE d.status = 'active' "
                "GROUP BY b.document_id, d.title, d.original_filename "
                "ORDER BY score DESC LIMIT %s",
                (tenant_id, document_id, tenant_id, document_id, tenant_id, limit),
            ).fetchall()
        return [
            SimilarDocument(
                document_id=r["document_id"],
                title=r["title"],
                original_filename=r["original_filename"],
                score=float(r["score"]),
            )
            for r in rows
        ]


class PostgresEntityRepository:
    """``EntityRepository`` backed by PostgreSQL. Tenant-scoped."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._summary_cache: BoundedTtlCache[list[Any]] = BoundedTtlCache(20.0, max_entries=512)

    def add_entities(self, entities: list[DocumentEntity]) -> None:
        if not entities:
            return
        # One transaction: a crash mid-loop must not leave a document with a partial entity set.
        with self._db.connection() as conn, conn.transaction():
            for entity in entities:
                conn.execute(
                    "INSERT INTO document_entities "
                    "(id, tenant_id, document_id, version_id, chunk_id, entity_text, "
                    "entity_type, normalized_value, frequency, metadata) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        entity.id,
                        entity.tenant_id,
                        entity.document_id,
                        entity.version_id,
                        entity.chunk_id,
                        entity.entity_text,
                        entity.entity_type.value,
                        entity.normalized_value,
                        entity.frequency,
                        Json(entity.metadata),
                    ),
                )

    def delete_for_document(self, tenant_id: str, document_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM document_entities WHERE tenant_id=%s AND document_id=%s "
                "AND COALESCE(metadata->>'origin', '') <> 'manual'",
                (tenant_id, document_id),
            )

    def delete_for_document_types(
        self,
        tenant_id: str,
        document_id: str,
        entity_types: list[str],
        *,
        source: str | None = None,
        keep_source: str | None = None,
    ) -> None:
        # Source filters keep the two POSTAL_CODE producers' delete scopes disjoint (#528);
        # see the EntityRepository port docstring. Rows without a source key count as "not that
        # source", which IS DISTINCT FROM gives us for free (NULL-safe inequality).
        if not entity_types:
            return
        query = (
            "DELETE FROM document_entities WHERE tenant_id=%s AND document_id=%s "
            "AND entity_type = ANY(%s) AND COALESCE(metadata->>'origin', '') <> 'manual'"
        )
        params: list[object] = [tenant_id, document_id, entity_types]
        if source is not None:
            query += " AND metadata->>'source' = %s"
            params.append(source)
        if keep_source is not None:
            query += " AND metadata->>'source' IS DISTINCT FROM %s"
            params.append(keep_source)
        with self._db.connection() as conn:
            conn.execute(query, tuple(params))

    def list_distinct(
        self,
        tenant_id: str,
        *,
        entity_type: EntityType | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EntitySummary]:
        cache_key = (
            "distinct",
            tenant_id,
            entity_type.value if entity_type else None,
            limit,
            offset,
        )

        def load_items() -> list[EntitySummary]:
            clause = "WHERE tenant_id=%s"
            params: list[object] = [tenant_id]
            if entity_type is not None:
                clause += " AND entity_type=%s"
                params.append(entity_type.value)
            params.extend([limit, offset])
            with self._db.connection() as conn:
                cur = conn.cursor(row_factory=dict_row)
                rows = cur.execute(
                    "SELECT entity_type, normalized_value, "
                    "COUNT(DISTINCT document_id) AS document_count, "
                    "COALESCE(SUM(frequency), 0) AS occurrences "
                    f"FROM document_entities {clause} "
                    "GROUP BY entity_type, normalized_value "
                    "ORDER BY occurrences DESC, normalized_value ASC LIMIT %s OFFSET %s",
                    tuple(params),
                ).fetchall()
            return [
                EntitySummary(
                    entity_type=EntityType(row["entity_type"]),
                    normalized_value=row["normalized_value"],
                    document_count=int(row["document_count"]),
                    occurrences=int(row["occurrences"]),
                )
                for row in rows
            ]

        return list(self._summary_cache.get_or_compute(cache_key, load_items))

    def documents_for_entity(
        self,
        tenant_id: str,
        entity_type: EntityType,
        normalized_value: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Document]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT DISTINCT {_DOC_COLUMNS_D} FROM documents d "
                "JOIN document_entities e ON e.document_id = d.id AND e.tenant_id = d.tenant_id "
                "WHERE d.tenant_id=%s AND e.entity_type=%s AND e.normalized_value=%s "
                "ORDER BY d.created_at DESC LIMIT %s OFFSET %s",
                (tenant_id, entity_type.value, normalized_value, limit, offset),
            ).fetchall()
        return [_row_to_document(row) for row in rows]

    def mention_document_ids(
        self,
        tenant_id: str,
        term: str,
        *,
        entity_type: EntityType | None = None,
        cap: int = 10_000,
    ) -> tuple[list[str], int, bool]:
        like = _like_contains(term)
        params: list[Any] = [tenant_id, like]
        type_clause = ""
        if entity_type is not None:
            type_clause = "AND e.entity_type=%s "
            params.append(entity_type.value)
        base = (
            "FROM documents d "
            "JOIN document_entities e ON e.document_id=d.id AND e.tenant_id=d.tenant_id "
            "WHERE d.tenant_id=%s AND d.status='active' "
            "AND e.normalized_value ILIKE %s " + type_clause
        )
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT DISTINCT d.id {base}ORDER BY d.id LIMIT %s",
                (*params, cap),
            ).fetchall()
            total_row = cur.execute(f"SELECT COUNT(DISTINCT d.id) AS n {base}", params).fetchone()
        total = int(total_row["n"]) if total_row else 0
        return [r["id"] for r in rows], total, total > cap

    def list_for_document(self, tenant_id: str, document_id: str) -> list[DocumentEntity]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, tenant_id, document_id, version_id, chunk_id, entity_text, "
                "entity_type, normalized_value, frequency, metadata "
                "FROM document_entities WHERE tenant_id=%s AND document_id=%s "
                "ORDER BY frequency DESC, normalized_value ASC",
                (tenant_id, document_id),
            ).fetchall()
        return [
            DocumentEntity(
                id=row["id"],
                tenant_id=row["tenant_id"],
                document_id=row["document_id"],
                version_id=row["version_id"] or "",
                chunk_id=row["chunk_id"],
                entity_text=row["entity_text"],
                entity_type=EntityType(row["entity_type"]),
                normalized_value=row["normalized_value"],
                frequency=row["frequency"],
                metadata=row["metadata"] or {},
            )
            for row in rows
        ]

    def suggest_tokens(
        self,
        tenant_id: str,
        prefix: str,
        *,
        selected: list[str] | None = None,
        limit: int = 10,
    ) -> list[TokenSuggestion]:
        cache_key = (
            "suggest-v2",
            tenant_id,
            prefix,
            tuple(fold_search_text(s) for s in (selected or [])),
            limit,
        )

        def load_items() -> list[TokenSuggestion]:
            fq = fold_search_text(prefix)
            like_prefix = _like_prefix(fq)
            like_contains = _like_contains(fq)
            folded_selected = list(dict.fromkeys(fold_search_text(s) for s in (selected or [])))
            alias_folds = alias_token_folds(prefix)
            use_fuzzy = len(fq) >= 4
            # Tier 0: folded prefix; Tier 1: folded contains / cross-lingual alias / trigram fuzzy.
            vfold_expr = "doktok_fold(normalized_value)"
            match_clauses = [f"{vfold_expr} LIKE %s"]
            tier1_params: list[Any] = [like_prefix]
            if fq:
                match_clauses.append(f"{vfold_expr} LIKE %s")
                tier1_params.append(like_contains)
            if alias_folds:
                match_clauses.append(f"{vfold_expr} = ANY(%s)")
                tier1_params.append(alias_folds)
            sim_sel = "NULL::float AS sim"
            sim_params: list[Any] = []
            if use_fuzzy:
                match_clauses.append(f"{vfold_expr} %% %s")
                tier1_params.append(fq)
                sim_sel = f"similarity({vfold_expr}, %s) AS sim"
                sim_params.append(fq)

            # Exclude selected folded tokens in WHERE too
            excl_sql = ""
            excl_params: list[Any] = []
            if folded_selected:
                excl_sql = " AND NOT (doktok_fold(normalized_value) = ANY(%s))"
                excl_params.append(folded_selected)

            cte = ""
            base_params: list[Any] = []
            if folded_selected:
                cte = (
                    "WITH matching AS (SELECT document_id FROM document_entities "
                    "WHERE tenant_id=%s AND doktok_fold(normalized_value) = ANY(%s) "
                    "GROUP BY document_id "
                    "HAVING COUNT(DISTINCT doktok_fold(normalized_value)) = %s) "
                )
                base_params.extend([tenant_id, folded_selected, len(folded_selected)])
            select_list = (
                "SELECT normalized_value AS value, COUNT(DISTINCT document_id) AS dc, "
                "CASE WHEN doktok_fold(normalized_value) LIKE %s THEN 0 ELSE 1 END AS tier, "
                f"{sim_sel}"
            )
            sp: list[Any] = [like_prefix, *sim_params]
            where_sql = "tenant_id=%s"
            wp: list[Any] = [tenant_id]
            if folded_selected:
                where_sql += " AND document_id IN (SELECT document_id FROM matching)"
            where_sql += f" AND ({' OR '.join(match_clauses)})"
            wp.extend(tier1_params)
            if excl_sql:
                where_sql += excl_sql
                wp.extend(excl_params)
            sql = (
                f"{cte}SELECT * FROM ({select_list} FROM document_entities WHERE {where_sql} "
                "GROUP BY normalized_value, doktok_fold(normalized_value)) s "
                "ORDER BY tier ASC, dc DESC, sim DESC NULLS LAST, value ASC LIMIT %s"
            )
            params = [*base_params, *sp, *wp, limit]
            with self._db.connection() as conn, conn.transaction():
                if use_fuzzy:
                    conn.execute(
                        "SELECT set_config('pg_trgm.similarity_threshold', %s, true)", ("0.35",)
                    )
                cur = conn.cursor(row_factory=dict_row)
                rows = cur.execute(sql, tuple(params)).fetchall()
            return [TokenSuggestion(value=r["value"], document_count=int(r["dc"])) for r in rows]

        return list(self._summary_cache.get_or_compute(cache_key, load_items))

    def documents_for_tokens(
        self,
        tenant_id: str,
        tokens: list[str],
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Document]:
        tokens_folded = list(dict.fromkeys(fold_search_text(t) for t in tokens if t.strip()))
        if not tokens_folded:
            return []
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_DOC_COLUMNS} FROM documents WHERE tenant_id=%s AND id IN ("
                "  SELECT document_id FROM document_entities"
                "  WHERE tenant_id=%s AND doktok_fold(normalized_value) = ANY(%s)"
                "  GROUP BY document_id"
                "  HAVING COUNT(DISTINCT doktok_fold(normalized_value)) = %s) "
                "ORDER BY created_at DESC LIMIT %s OFFSET %s",
                (tenant_id, tenant_id, tokens_folded, len(tokens_folded), limit, offset),
            ).fetchall()
        return [_row_to_document(row) for row in rows]

    def entity_counts_for_documents(
        self, tenant_id: str, document_ids: list[str]
    ) -> dict[str, int]:
        """Entity count per document for the list sidecar, in ONE batched GROUP BY (no N+1)."""
        if not document_ids:
            return {}
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT document_id, COUNT(*) AS n "
                "FROM document_entities WHERE tenant_id=%s AND document_id = ANY(%s) "
                "GROUP BY document_id",
                (tenant_id, list(document_ids)),
            ).fetchall()
        return {r["document_id"]: int(r["n"]) for r in rows}


def _like_prefix(prefix: str) -> str:
    """Escape LIKE wildcards in ``prefix`` and append ``%`` for a case-insensitive prefix match."""
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}%"


class PostgresKnowledgeGraphRepository:
    """``KnowledgeGraphRepository`` on PostgreSQL (KAG Phase 1). Tenant-scoped, idempotent."""

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _drop_edges_with_missing_endpoints(
        conn: Any,
        edges: list[KgEdge],
        provenance: list[KgEdgeProvenance],
        *,
        context: str,
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        """Drop edges whose endpoints are not (or no longer) in kg_entities, with their provenance.

        A stale in-flight ``relations`` run can hold node ids that a concurrent reprocess already
        pruned; inserting such an edge violates the FK and rolls back the WHOLE write, failing
        the feature (2026-10-25 relations incident). The re-run with consistent data recreates
        any edge that is still real.
        """
        ids = list({e.src_entity_id for e in edges} | {e.dst_entity_id for e in edges})
        if not ids:
            return edges, provenance
        rows = conn.execute("SELECT id FROM kg_entities WHERE id = ANY(%s)", (ids,)).fetchall()
        existing = {row[0] for row in rows}
        kept = [e for e in edges if e.src_entity_id in existing and e.dst_entity_id in existing]
        if len(kept) != len(edges):
            dropped = {e.id for e in edges} - {e.id for e in kept}
            logger.warning(
                "dropping %d edge(s) with pruned endpoints (%s): %s",
                len(dropped),
                context,
                sorted(dropped),
            )
            provenance = [p for p in provenance if p.edge_id not in dropped]
        return kept, provenance

    def relations_for_document(self, tenant_id: str, document_id: str) -> DocumentRelations:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            entity_rows = cur.execute(
                "SELECT m.normalized_value AS mention_value, m.entity_type, n.id AS node_id, "
                "n.normalized_value AS node_label "
                "FROM kg_entity_mentions m JOIN kg_entities n ON n.id = m.canonical_entity_id "
                "WHERE m.tenant_id=%s AND m.document_id=%s "
                "ORDER BY m.entity_type, m.normalized_value",
                (tenant_id, document_id),
            ).fetchall()
            node_ids = sorted({r["node_id"] for r in entity_rows})
            relation_rows: list[dict[str, Any]] = []
            if node_ids:
                relation_rows = cur.execute(
                    "SELECT s.normalized_value AS subject, e.predicate, "
                    "o.normalized_value AS object, e.evidence_count "
                    "FROM kg_edges e "
                    "JOIN kg_entities s ON s.id = e.src_entity_id "
                    "JOIN kg_entities o ON o.id = e.dst_entity_id "
                    "WHERE e.tenant_id=%s "
                    "AND (e.src_entity_id = ANY(%s) OR e.dst_entity_id = ANY(%s)) "
                    "ORDER BY e.evidence_count DESC, subject, e.predicate, object LIMIT 50",
                    (tenant_id, node_ids, node_ids),
                ).fetchall()
        return DocumentRelations(
            entities=[
                DocumentRelationEntity(
                    mention_value=r["mention_value"],
                    entity_type=r["entity_type"],
                    node_id=r["node_id"],
                    node_label=r["node_label"],
                )
                for r in entity_rows
            ],
            relations=[
                DocumentRelationTriple(
                    subject=r["subject"],
                    predicate=r["predicate"],
                    object=r["object"],
                    evidence_count=int(r["evidence_count"]),
                )
                for r in relation_rows
            ],
        )

    def upsert_entities(self, entities: list[KgEntity]) -> None:
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        if not entities:
            return
        # Identity (id) never mutates. Metadata merges (existing || new). Manual display_name
        # overrides (display_name_auto=false) are never overwritten and keep their manual flag.
        # PERSON auto display uses frequency votes + normalized_value spelling consistency (#1128)
        # so one later OCR typo mention cannot overwrite a clean established spelling.
        existing_by_id: dict[str, dict[str, Any]] = {}
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            for row in cur.execute(
                "SELECT id, display_name, metadata FROM kg_entities WHERE id = ANY(%s)",
                ([e.id for e in entities],),
            ).fetchall():
                existing_by_id[row["id"]] = row

        with self._db.connection() as conn, conn.transaction():
            for entity in entities:
                ex = existing_by_id.get(entity.id)
                ex_meta: dict[str, Any] = dict(ex["metadata"] or {}) if ex else {}
                ex_disp = ex["display_name"] if ex else None
                ex_auto = str(ex_meta.get("display_name_auto", True)).lower() != "false"
                merged_meta = {**ex_meta, **entity.metadata}
                if not ex_auto:
                    merged_meta["display_name_auto"] = False

                if entity.entity_type.value == "PERSON":
                    if ex_auto:
                        disp_to_write, votes = choose_auto_person_display(
                            ex_disp,
                            ex_meta.get("display_name_votes"),
                            entity.display_name,
                            entity.normalized_value,
                        )
                        merged_meta["display_name_votes"] = votes
                    else:
                        disp_to_write = ex_disp
                else:
                    disp_to_write = (
                        entity.display_name
                        if (entity.display_name is not None and ex_auto)
                        else ex_disp
                    )

                conn.execute(
                    "INSERT INTO kg_entities "
                    "(id, tenant_id, entity_type, normalized_value, display_name, metadata) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET "
                    "metadata = EXCLUDED.metadata, "
                    "display_name = EXCLUDED.display_name, "
                    "updated_at = now()",
                    (
                        entity.id,
                        entity.tenant_id,
                        entity.entity_type.value,
                        entity.normalized_value,
                        disp_to_write,
                        Json(merged_meta),
                    ),
                )

    def replace_mentions_for_document(
        self, tenant_id: str, document_id: str, mentions: list[KgEntityMention]
    ) -> None:
        # One transaction: delete the document's non-manual links then insert the current set, so a
        # crash never leaves a half-resolved document. Preserved manual mentions already exist in
        # kg_entity_mentions and must neither be re-inserted nor overwritten by auto data.
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM kg_entity_mentions WHERE tenant_id=%s AND document_id=%s "
                "AND mention_id NOT IN ("
                "SELECT id FROM document_entities WHERE tenant_id=%s AND document_id=%s "
                "AND metadata->>'origin'='manual')",
                (tenant_id, document_id, tenant_id, document_id),
            )
            manual_ids = {
                str(r[0])
                for r in conn.execute(
                    "SELECT id FROM document_entities WHERE tenant_id=%s AND document_id=%s "
                    "AND metadata->>'origin'='manual'",
                    (tenant_id, document_id),
                ).fetchall()
            }
            for mention in mentions:
                if mention.mention_id in manual_ids:
                    continue
                conn.execute(
                    "INSERT INTO kg_entity_mentions "
                    "(mention_id, tenant_id, canonical_entity_id, document_id, chunk_id, "
                    "entity_type, normalized_value) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        mention.mention_id,
                        mention.tenant_id,
                        mention.canonical_entity_id,
                        mention.document_id,
                        mention.chunk_id,
                        mention.entity_type.value,
                        mention.normalized_value,
                    ),
                )

    def get_entity(self, tenant_id: str, entity_id: str) -> KgEntity | None:
        # Reads resolve through canonical_id (#508): fetching a merged alias node returns its
        # canonical - the node's effective identity. Chains are flattened at merge time, so this
        # normally follows at most one hop (the loop guard is defensive).
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            seen: set[str] = set()
            current = entity_id
            row = None
            while current and current not in seen:
                seen.add(current)
                candidate = cur.execute(
                    f"SELECT {_KG_ENTITY_COLUMNS} FROM kg_entities WHERE tenant_id=%s AND id=%s",
                    (tenant_id, current),
                ).fetchone()
                if candidate is None:
                    break
                row = candidate
                current = candidate["canonical_id"] or ""
        return _row_to_kg_entity(row) if row else None

    def mentions_for_document(self, tenant_id: str, document_id: str) -> list[KgEntityMention]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_KG_MENTION_COLUMNS} FROM kg_entity_mentions "
                "WHERE tenant_id=%s AND document_id=%s ORDER BY mention_id",
                (tenant_id, document_id),
            ).fetchall()
        return [_row_to_kg_mention(row) for row in rows]

    def mentions_for_entity(
        self, tenant_id: str, entity_id: str, *, limit: int | None = None, offset: int = 0
    ) -> list[KgEntityMention]:
        sql = (
            f"SELECT {_KG_MENTION_COLUMNS} FROM kg_entity_mentions "
            "WHERE tenant_id=%s AND canonical_entity_id=%s ORDER BY mention_id"
        )
        params: list[object] = [tenant_id, entity_id]
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [limit, offset]
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(sql, params).fetchall()
        return [_row_to_kg_mention(row) for row in rows]

    def entity_count(self, tenant_id: str) -> int:
        # Canonical nodes only: a merged alias is not a distinct entity (#508).
        with self._db.connection() as conn:
            row = conn.execute(
                f"SELECT count(*) FROM kg_entities WHERE tenant_id=%s AND {_KG_CANONICAL_ONLY}",
                (tenant_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def purge_document(self, tenant_id: str, document_id: str) -> int:
        """Clean a deleted document's KG footprint and return the number of entities pruned.

        Document deletion cascades ``document_entities`` -> ``kg_entity_mentions``, but a canonical
        ``kg_entities`` node is the FK *parent* of that link, so a node whose mentions all came from
        the deleted document is left orphaned. This: (1) clears the document's edge provenance and
        prunes now-evidenceless edges (via ``replace_edges_for_document`` with no new edges), then
        (2) deletes canonical entities with no remaining mentions - their edges + edge provenance
        cascade via FK. The orphan prune is tenant-wide, so it also clears pre-existing orphans.
        Idempotent; safe to call after the document's mention rows are already gone.
        """
        for link in self.list_manual_doc_links(tenant_id, document_id):
            self.delete_manual_doc_link(tenant_id, document_id, link.id)
        self.replace_edges_for_document(tenant_id, document_id, [], [])
        return self.prune_orphan_entities(tenant_id)

    def prune_orphan_entities(self, tenant_id: str) -> int:
        """Delete canonical entities with no remaining mentions (tenant-wide); return the count."""
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        # Alias nodes (canonical_id set elsewhere) are intentional zero-mention state - their
        # mentions were re-pointed on merge - NOT orphans; keep them so the merge stays reversible.
        with self._db.connection() as conn, conn.transaction():
            cur = conn.execute(
                "DELETE FROM kg_entities e WHERE e.tenant_id=%s "
                "AND (e.canonical_id IS NULL OR e.canonical_id = e.id) AND NOT EXISTS ("
                "SELECT 1 FROM kg_entity_mentions m "
                "WHERE m.tenant_id = e.tenant_id AND m.canonical_entity_id = e.id) "
                "AND NOT EXISTS ("
                "SELECT 1 FROM kg_edges g WHERE g.tenant_id = e.tenant_id "
                "AND (g.src_entity_id = e.id OR g.dst_entity_id = e.id))",
                (tenant_id,),
            )
            return cur.rowcount or 0

    # ------------------------------------------------------------------ Phase 2: edges

    def replace_edges_for_document(
        self,
        tenant_id: str,
        document_id: str,
        edges: list[KgEdge],
        provenance: list[KgEdgeProvenance],
    ) -> None:
        """Idempotently replace all edges contributed by this document."""
        with self._db.connection() as conn, conn.transaction():
            # Edges that currently draw provenance from this document: they may lose evidence below
            # (a removed/changed document), so they MUST be recomputed + considered for pruning even
            # when they are not among the new edges/provenance - otherwise a now-orphaned edge keeps
            # its stale evidence_count and is never pruned.
            prior = conn.execute(
                "SELECT DISTINCT edge_id FROM kg_edge_provenance "
                "WHERE tenant_id=%s AND document_id=%s AND edge_id NOT IN ("
                "SELECT id FROM kg_edges WHERE tenant_id=%s AND metadata->>'source'='manual')",
                (tenant_id, document_id, tenant_id),
            ).fetchall()
            prior_edge_ids = {row[0] for row in prior}
            # Step 1: remove old provenance for this document (manual link provenance survives)
            conn.execute(
                "DELETE FROM kg_edge_provenance WHERE tenant_id=%s AND document_id=%s "
                "AND edge_id NOT IN ("
                "SELECT id FROM kg_edges WHERE tenant_id=%s AND metadata->>'source'='manual')",
                (tenant_id, document_id, tenant_id),
            )
            # Step 2: upsert edge rows (idempotent; DO UPDATE to refresh updated_at)
            edges, provenance = self._drop_edges_with_missing_endpoints(
                conn, edges, provenance, context=f"replace_edges_for_document({document_id})"
            )
            for edge in edges:
                conn.execute(
                    "INSERT INTO kg_edges "
                    "(id, tenant_id, src_entity_id, predicate, "
                    "dst_entity_id, evidence_count, metadata) "
                    "VALUES (%s,%s,%s,%s,%s,0,%s) "
                    "ON CONFLICT (id) DO UPDATE SET updated_at=now()",
                    (
                        edge.id,
                        edge.tenant_id,
                        edge.src_entity_id,
                        edge.predicate,
                        edge.dst_entity_id,
                        Json(edge.metadata),
                    ),
                )
            # Step 3: insert new provenance rows
            for prov in provenance:
                conn.execute(
                    "INSERT INTO kg_edge_provenance "
                    "(id, tenant_id, edge_id, document_id, chunk_id, evidence) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (
                        prov.id,
                        prov.tenant_id,
                        prov.edge_id,
                        prov.document_id,
                        prov.chunk_id,
                        prov.evidence,
                    ),
                )
            # Step 4: recompute evidence_count for all affected edges (new ones AND any that lost
            # this document's provenance, so an emptied edge drops to 0 and is pruned in step 5)
            edge_ids = list(
                prior_edge_ids | {e.id for e in edges} | {p.edge_id for p in provenance}
            )
            if edge_ids:
                conn.execute(
                    "UPDATE kg_edges SET evidence_count = ("
                    "  SELECT count(*) FROM kg_edge_provenance WHERE edge_id=kg_edges.id"
                    ") WHERE id = ANY(%s)",
                    (edge_ids,),
                )
            # Step 5: prune edges with zero evidence_count (manual edges never pruned here)
            conn.execute(
                "DELETE FROM kg_edges WHERE tenant_id=%s AND evidence_count=0 "
                "AND COALESCE(metadata->>'source', '') <> 'manual'",
                (tenant_id,),
            )

    def add_edges(self, edges: list[KgEdge], provenance: list[KgEdgeProvenance]) -> None:
        # Never persist self-loop edges (#1128).
        self_loop_ids = {e.id for e in edges if e.src_entity_id == e.dst_entity_id}
        if self_loop_ids:
            edges = [e for e in edges if e.id not in self_loop_ids]
            provenance = [p for p in provenance if p.edge_id not in self_loop_ids]
        if not edges and not provenance:
            return
        with self._db.connection() as conn, conn.transaction():
            edges, provenance = self._drop_edges_with_missing_endpoints(
                conn, edges, provenance, context="add_edges"
            )
            for edge in edges:
                conn.execute(
                    "INSERT INTO kg_edges "
                    "(id, tenant_id, src_entity_id, predicate, dst_entity_id, evidence_count, "
                    "metadata) VALUES (%s,%s,%s,%s,%s,0,%s) "
                    "ON CONFLICT (id) DO UPDATE SET updated_at=now()",
                    (
                        edge.id,
                        edge.tenant_id,
                        edge.src_entity_id,
                        edge.predicate,
                        edge.dst_entity_id,
                        Json(edge.metadata),
                    ),
                )
            for prov in provenance:
                conn.execute(
                    "INSERT INTO kg_edge_provenance "
                    "(id, tenant_id, edge_id, document_id, chunk_id, evidence) "
                    "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
                    (
                        prov.id,
                        prov.tenant_id,
                        prov.edge_id,
                        prov.document_id,
                        prov.chunk_id,
                        prov.evidence,
                    ),
                )
            edge_ids = list({e.id for e in edges} | {p.edge_id for p in provenance})
            if edge_ids:
                conn.execute(
                    "UPDATE kg_edges SET evidence_count = ("
                    "  SELECT count(*) FROM kg_edge_provenance WHERE edge_id=kg_edges.id"
                    ") WHERE id = ANY(%s)",
                    (edge_ids,),
                )

    @staticmethod
    def _upsert_vehicle_aliases(cur: Any, tenant_id: str, vehicle_id: str, plate: str) -> None:
        for alias_key, variant in plate_alias_pairs(plate):
            cur.execute(
                "INSERT INTO kg_entity_aliases (tenant_id, entity_type, alias_normalized, "
                "canonical_entity_id, surface_form, source, confidence) "
                "VALUES (%s, 'VEHICLE', %s, %s, %s, 'manual', 1.0) "
                "ON CONFLICT (tenant_id, entity_type, alias_normalized) DO UPDATE SET "
                "canonical_entity_id=EXCLUDED.canonical_entity_id, "
                "surface_form=EXCLUDED.surface_form, source='manual', confidence=1.0",
                (tenant_id, alias_key, vehicle_id, variant),
            )

    def create_manual_doc_link(
        self,
        tenant_id: str,
        document_id: str,
        *,
        person_id: str | None = None,
        person_label: str | None = None,
        vehicle_id: str | None = None,
        plate: str | None = None,
        vehicle_label: str | None = None,
        vin: str | None = None,
        predicate: str = "OWNS",
    ) -> DocumentKgLink:
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        pred = (predicate or "").strip().upper()
        if pred not in MANUAL_DOC_PREDICATES:
            raise ValueError(f"unsupported manual predicate: {predicate}")
        person_label_clean = (person_label or "").strip() or None
        vehicle_label_clean = (vehicle_label or "").strip() or None
        plate_raw = (plate or "").strip()
        if plate_raw and not (2 <= len(plate_raw) <= 20):
            raise ValueError("plate must be 2-20 characters")
        plate_clean = normalize_plate_display(plate_raw) if plate_raw else ""
        vin_clean = (vin or "").strip() or None
        if vin_clean is not None and len(vin_clean) > 32:
            raise ValueError("vin must be at most 32 characters")
        person_id_clean = (person_id or "").strip() or None
        vehicle_id_clean = (vehicle_id or "").strip() or None
        if person_id_clean is None and not person_label_clean:
            raise ValueError("person_id or person_label is required")
        if vehicle_id_clean is None and not plate_clean:
            raise ValueError("plate is required when vehicle_id is omitted")

        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"kg_manual_link:{tenant_id}",),
            )
            cur = conn.cursor(row_factory=dict_row)
            doc_row = cur.execute(
                "SELECT id, current_version_id, title, original_filename FROM documents "
                "WHERE tenant_id=%s AND id=%s",
                (tenant_id, document_id),
            ).fetchone()
            if doc_row is None:
                raise LookupError("document not found")

            if person_id_clean is not None:
                prow = self._node_row(cur, tenant_id, person_id_clean)
                if prow is None:
                    raise LookupError("person entity not found")
                if prow["entity_type"] != EntityType.PERSON.value:
                    raise ValueError("person_id is not a PERSON entity")
                person_row = self._canonical_root_row(cur, tenant_id, prow)
            else:
                assert person_label_clean is not None
                pid = canonical_entity_id(tenant_id, "PERSON", person_label_clean)
                pkey = fold_search_text(person_label_clean)
                cur.execute(
                    "INSERT INTO kg_entities "
                    "(id, tenant_id, entity_type, normalized_value, display_name, metadata) "
                    "VALUES (%s, %s, 'PERSON', %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                    (
                        pid,
                        tenant_id,
                        pkey,
                        person_label_clean,
                        Json({"origin": "manual", "display_name_auto": False}),
                    ),
                )
                created_prow = self._node_row(cur, tenant_id, pid)
                assert created_prow is not None
                person_row = self._canonical_root_row(cur, tenant_id, created_prow)

            person_node_id = str(person_row["id"])
            person_surface = (
                str(person_row["display_name"] or "").strip()
                or person_label_clean
                or str(person_row["normalized_value"])
            )

            if vehicle_id_clean is not None:
                vrow = self._node_row(cur, tenant_id, vehicle_id_clean)
                if vrow is None:
                    raise LookupError("vehicle entity not found")
                if vrow["entity_type"] != EntityType.VEHICLE.value:
                    raise ValueError("vehicle_id is not a VEHICLE entity")
                vehicle_row = self._canonical_root_row(cur, tenant_id, vrow)
                if plate_clean:
                    vmeta_update: dict[str, Any] = {
                        "license_plate": plate_clean,
                        "plate_compact": plate_compact(plate_clean),
                        "origin": "manual",
                    }
                    if vin_clean is not None:
                        vmeta_update["vin"] = vin_clean
                    disp_update = None
                    if vehicle_label_clean is not None:
                        disp_update = f"{vehicle_label_clean} · {plate_clean}"
                    cur.execute(
                        "UPDATE kg_entities SET metadata = metadata || %s::jsonb, "
                        "display_name = COALESCE(%s, display_name), updated_at=now() "
                        "WHERE tenant_id=%s AND id=%s",
                        (Json(vmeta_update), disp_update, tenant_id, vehicle_row["id"]),
                    )
                    self._upsert_vehicle_aliases(
                        cur, tenant_id, str(vehicle_row["id"]), plate_clean
                    )
                    refreshed_v = self._node_row(cur, tenant_id, str(vehicle_row["id"]))
                    assert refreshed_v is not None
                    vehicle_row = refreshed_v
            else:
                compact = plate_compact(plate_clean)
                found = cur.execute(
                    "SELECT e.id FROM kg_entities e WHERE e.tenant_id=%s "
                    "AND e.entity_type='VEHICLE' "
                    "AND (e.canonical_id IS NULL OR e.canonical_id = e.id) AND ("
                    "e.metadata->>'plate_compact' = %s OR EXISTS ("
                    "SELECT 1 FROM kg_entity_aliases a WHERE a.tenant_id=e.tenant_id "
                    "AND a.entity_type='VEHICLE' AND a.canonical_entity_id=e.id "
                    "AND a.alias_normalized = ANY(%s))) "
                    "ORDER BY e.created_at, e.id LIMIT 1",
                    (tenant_id, compact, plate_alias_keys(plate_clean)),
                ).fetchone()
                if found is not None:
                    vrow = self._node_row(cur, tenant_id, str(found["id"]))
                    assert vrow is not None
                    vehicle_row = self._canonical_root_row(cur, tenant_id, vrow)
                    if vin_clean is not None and not (vehicle_row["metadata"] or {}).get("vin"):
                        cur.execute(
                            "UPDATE kg_entities SET metadata = metadata || %s::jsonb, "
                            "updated_at=now() WHERE tenant_id=%s AND id=%s",
                            (Json({"vin": vin_clean}), tenant_id, vehicle_row["id"]),
                        )
                else:
                    vid = canonical_entity_id(tenant_id, "VEHICLE", plate_clean)
                    vnorm = fold_search_text(plate_clean)
                    vdisp = (
                        f"{vehicle_label_clean} · {plate_clean}"
                        if vehicle_label_clean is not None
                        else plate_clean
                    )
                    vmeta: dict[str, Any] = {
                        "license_plate": plate_clean,
                        "plate_compact": compact,
                        "origin": "manual",
                        "display_name_auto": False,
                    }
                    if vin_clean is not None:
                        vmeta["vin"] = vin_clean
                    cur.execute(
                        "INSERT INTO kg_entities "
                        "(id, tenant_id, entity_type, normalized_value, display_name, metadata) "
                        "VALUES (%s, %s, 'VEHICLE', %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                        (vid, tenant_id, vnorm, vdisp, Json(vmeta)),
                    )
                    created_vrow = self._node_row(cur, tenant_id, vid)
                    assert created_vrow is not None
                    vehicle_row = self._canonical_root_row(cur, tenant_id, created_vrow)
                self._upsert_vehicle_aliases(cur, tenant_id, str(vehicle_row["id"]), plate_clean)
                refreshed_v = self._node_row(cur, tenant_id, str(vehicle_row["id"]))
                assert refreshed_v is not None
                vehicle_row = refreshed_v

            vehicle_node_id = str(vehicle_row["id"])
            edge_id = canonical_edge_id(tenant_id, person_node_id, pred, vehicle_node_id)
            edge_meta = {
                "source": "manual",
                "manual_origin": "doc_link",
                "linked_document_id": document_id,
            }
            cur.execute(
                "INSERT INTO kg_edges (id, tenant_id, src_entity_id, predicate, dst_entity_id, "
                "evidence_count, metadata) VALUES (%s, %s, %s, %s, %s, 0, %s) "
                "ON CONFLICT (id) DO UPDATE SET "
                "metadata = kg_edges.metadata || EXCLUDED.metadata, updated_at=now()",
                (edge_id, tenant_id, person_node_id, pred, vehicle_node_id, Json(edge_meta)),
            )

            vehicle_meta = vehicle_row["metadata"] or {}
            vehicle_plate_label = str(vehicle_meta.get("license_plate") or plate_clean or "")
            vehicle_surface = (
                vehicle_plate_label
                or str(vehicle_row["display_name"] or "").strip()
                or str(vehicle_row["normalized_value"])
            )
            prov_id = uuid.uuid5(uuid.NAMESPACE_URL, f"manual-prov:{edge_id}:{document_id}").hex
            evidence = (
                f"manual link: {person_surface} {pred.lower()} "
                f"{vehicle_row['display_name'] or vehicle_surface} (plate {vehicle_surface})"
            )
            cur.execute(
                "INSERT INTO kg_edge_provenance "
                "(id, tenant_id, edge_id, document_id, chunk_id, evidence) "
                "VALUES (%s, %s, %s, %s, NULL, %s) ON CONFLICT (id) DO NOTHING",
                (prov_id, tenant_id, edge_id, document_id, evidence),
            )

            for node, surface in ((person_row, person_surface), (vehicle_row, vehicle_surface)):
                node_id = str(node["id"])
                mention_id = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"manual-de:{edge_id}:{document_id}:{node_id}",
                ).hex
                cur.execute(
                    "INSERT INTO document_entities "
                    "(id, tenant_id, document_id, version_id, chunk_id, entity_text, "
                    "entity_type, normalized_value, frequency, metadata) "
                    "VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, 1, %s) "
                    "ON CONFLICT (id) DO NOTHING",
                    (
                        mention_id,
                        tenant_id,
                        document_id,
                        doc_row["current_version_id"] or "",
                        surface,
                        node["entity_type"],
                        node["normalized_value"],
                        Json({"origin": "manual", "manual_link_id": edge_id}),
                    ),
                )
                cur.execute(
                    "INSERT INTO kg_entity_mentions "
                    "(mention_id, tenant_id, canonical_entity_id, document_id, chunk_id, "
                    "entity_type, normalized_value) "
                    "VALUES (%s, %s, %s, %s, NULL, %s, %s) "
                    "ON CONFLICT (mention_id) DO NOTHING",
                    (
                        mention_id,
                        tenant_id,
                        node_id,
                        document_id,
                        node["entity_type"],
                        node["normalized_value"],
                    ),
                )

            cur.execute(
                "UPDATE kg_edges SET evidence_count = ("
                "SELECT count(*) FROM kg_edge_provenance WHERE edge_id=%s) WHERE id=%s",
                (edge_id, edge_id),
            )

        return self._manual_doc_link_by_id(tenant_id, document_id, edge_id)

    def _manual_doc_link_by_id(
        self, tenant_id: str, document_id: str, edge_id: str
    ) -> DocumentKgLink:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                _MANUAL_LINK_SELECT
                + "WHERE e.tenant_id=%s AND e.id=%s ORDER BY e.created_at, e.id",
                (tenant_id, edge_id),
            ).fetchone()
        if row is None:
            raise LookupError("manual link not found after upsert")
        return _row_to_manual_doc_link(row, document_id)

    def list_manual_doc_links(self, tenant_id: str, document_id: str) -> list[DocumentKgLink]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                _MANUAL_LINK_SELECT + "WHERE e.tenant_id=%s AND e.metadata->>'source'='manual' "
                "AND e.metadata->>'manual_origin'='doc_link' AND (EXISTS ("
                "SELECT 1 FROM document_entities de WHERE de.tenant_id=e.tenant_id "
                "AND de.document_id=%s AND de.metadata->>'manual_link_id'=e.id) OR EXISTS ("
                "SELECT 1 FROM kg_edge_provenance mp WHERE mp.tenant_id=e.tenant_id "
                "AND mp.edge_id=e.id AND mp.document_id=%s AND mp.evidence LIKE 'manual link:%%')) "
                "ORDER BY e.created_at, e.id",
                (tenant_id, document_id, document_id),
            ).fetchall()
        return [_row_to_manual_doc_link(r, document_id) for r in rows]

    def delete_manual_doc_link(self, tenant_id: str, document_id: str, link_id: str) -> bool:
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        prov_id = uuid.uuid5(uuid.NAMESPACE_URL, f"manual-prov:{link_id}:{document_id}").hex
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"kg_manual_link:{tenant_id}",),
            )
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id, metadata FROM kg_edges WHERE tenant_id=%s AND id=%s FOR UPDATE",
                (tenant_id, link_id),
            ).fetchone()
            if row is None or (row["metadata"] or {}).get("source") != "manual":
                return False
            meta = row["metadata"] or {}
            if meta.get("manual_origin") != "doc_link":
                return False
            owns_doc = meta.get("linked_document_id") == document_id
            if not owns_doc:
                de = cur.execute(
                    "SELECT 1 FROM document_entities WHERE tenant_id=%s AND document_id=%s "
                    "AND metadata->>'manual_link_id'=%s LIMIT 1",
                    (tenant_id, document_id, link_id),
                ).fetchone()
                prov = cur.execute(
                    "SELECT 1 FROM kg_edge_provenance WHERE id=%s LIMIT 1", (prov_id,)
                ).fetchone()
                if de is None and prov is None:
                    return False

            cur.execute("DELETE FROM kg_edge_provenance WHERE id=%s", (prov_id,))
            cur.execute(
                "DELETE FROM document_entities WHERE tenant_id=%s AND document_id=%s "
                "AND metadata->>'manual_link_id'=%s AND metadata->>'origin'='manual'",
                (tenant_id, document_id, link_id),
            )
            cur.execute(
                "UPDATE kg_edges SET evidence_count = ("
                "SELECT count(*) FROM kg_edge_provenance WHERE edge_id=%s), "
                "metadata = metadata - 'linked_document_id', updated_at=now() "
                "WHERE id=%s",
                (link_id, link_id),
            )
            cur.execute(
                "DELETE FROM kg_edges WHERE id=%s AND tenant_id=%s "
                "AND NOT EXISTS (SELECT 1 FROM kg_edge_provenance p WHERE p.edge_id=%s)",
                (link_id, tenant_id, link_id),
            )
            return True

    def edges_for_entity(self, tenant_id: str, entity_id: str) -> list[KgEdge]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, tenant_id, src_entity_id, predicate, dst_entity_id, "
                "evidence_count, metadata "
                "FROM kg_edges "
                "WHERE tenant_id=%s AND (src_entity_id=%s OR dst_entity_id=%s) "
                "ORDER BY id",
                (tenant_id, entity_id, entity_id),
            ).fetchall()
        return [_row_to_kg_edge(row) for row in rows]

    def edge_count(self, tenant_id: str) -> int:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT count(*) FROM kg_edges WHERE tenant_id=%s",
                (tenant_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    # ------------------------------------------------------------------ Phase 3: traversal

    def neighborhood(
        self,
        tenant_id: str,
        entity_ids: Sequence[str],
        *,
        hops: int = 1,
        edge_limit: int = 250,
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        seeds = list(entity_ids)
        if not seeds:
            return [], []
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            # Reachable nodes within `hops` of any seed. UNION (not UNION ALL) dedups (id, depth)
            # rows; the depth guard bounds the recursion so it always terminates (cycle-safe).
            reached_rows = cur.execute(
                "WITH RECURSIVE reach(id, depth) AS ("
                "  SELECT unnest(%s::text[]), 0"
                "  UNION"
                "  SELECT CASE WHEN e.src_entity_id = r.id THEN e.dst_entity_id "
                "              ELSE e.src_entity_id END, r.depth + 1"
                "  FROM reach r JOIN kg_edges e "
                "    ON e.tenant_id = %s AND (e.src_entity_id = r.id OR e.dst_entity_id = r.id)"
                "  WHERE r.depth < %s"
                ") SELECT DISTINCT id FROM reach",
                (seeds, tenant_id, max(0, hops)),
            ).fetchall()
            reached = [row["id"] for row in reached_rows]
            if not reached:
                return [], []
            # Edges of the connected subgraph (both endpoints reached). Direct seed-star edges
            # come BEFORE neighbor-to-neighbor cross edges (#989) so high-evidence cross links
            # never crowd out the selected entity's own direct relationships.
            edge_rows = cur.execute(
                "SELECT id, tenant_id, src_entity_id, predicate, dst_entity_id, "
                "evidence_count, metadata FROM kg_edges "
                "WHERE tenant_id = %s AND src_entity_id = ANY(%s) AND dst_entity_id = ANY(%s) "
                "ORDER BY (src_entity_id = ANY(%s) OR dst_entity_id = ANY(%s)) DESC, "
                "evidence_count DESC, id LIMIT %s",
                (tenant_id, reached, reached, seeds, seeds, edge_limit),
            ).fetchall()
            edges = [_row_to_kg_edge(row) for row in edge_rows]
            prov = self._provenance_for_edges(conn, tenant_id, [e.id for e in edges])
        return edges, prov

    def path_between(
        self,
        tenant_id: str,
        src_entity_id: str,
        dst_entity_id: str,
        *,
        max_hops: int = 2,
        edge_limit: int = 64,
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        if src_entity_id == dst_entity_id:
            return [], []
        hops = max(1, max_hops)
        # Level-by-level BFS: a recursive CTE enumerates ALL simple paths up to max_hops before
        # ORDER BY depth LIMIT 1, which explodes combinatorially around hubs (degree 50+ at hop 6).
        # Expanding one hop per indexed query with a global visited set is exact shortest-path and
        # bounded in memory.
        frontier: list[str] = [src_entity_id]
        visited: set[str] = {src_entity_id}
        came_from: dict[str, tuple[str, KgEdge]] = {}
        found = False
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            for _depth in range(hops):
                if not frontier or found:
                    break
                frontier_set = set(frontier)
                rows = cur.execute(
                    "SELECT id, tenant_id, src_entity_id, predicate, dst_entity_id, "
                    "evidence_count, metadata FROM kg_edges "
                    "WHERE tenant_id = %s AND (src_entity_id = ANY(%s) OR dst_entity_id = ANY(%s)) "
                    "ORDER BY id LIMIT 20000",
                    (tenant_id, frontier, frontier),
                ).fetchall()
                next_frontier: list[str] = []
                for row in rows:
                    s_id = str(row["src_entity_id"])
                    d_id = str(row["dst_entity_id"])
                    for prev_node, nxt in ((s_id, d_id), (d_id, s_id)):
                        if prev_node not in frontier_set or nxt in visited:
                            continue
                        visited.add(nxt)
                        came_from[nxt] = (prev_node, _row_to_kg_edge(row))
                        if nxt == dst_entity_id:
                            found = True
                            break
                        next_frontier.append(nxt)
                    if found:
                        break
                frontier = next_frontier
            if not found:
                return [], []
            edges: list[KgEdge] = []
            node = dst_entity_id
            while node != src_entity_id and node in came_from:
                prev_node, edge = came_from[node]
                edges.append(edge)
                node = prev_node
            edges.reverse()
            edges = edges[: max(0, edge_limit)]
            prov = self._provenance_for_edges(conn, tenant_id, [e.id for e in edges])
        return edges, prov

    def _provenance_for_edges(
        self, conn: Any, tenant_id: str, edge_ids: Sequence[str]
    ) -> list[KgEdgeProvenance]:
        ids = list(edge_ids)
        if not ids:
            return []
        cur = conn.cursor(row_factory=dict_row)
        rows = cur.execute(
            "SELECT id, tenant_id, edge_id, document_id, chunk_id, evidence "
            "FROM kg_edge_provenance WHERE tenant_id = %s AND edge_id = ANY(%s)",
            (tenant_id, ids),
        ).fetchall()
        return [_row_to_kg_provenance(row) for row in rows]

    # ------------------------------------------------------------------ alias-folding tier

    def list_entities(self, tenant_id: str) -> list[KgEntity]:
        # Canonical nodes only (#508): alias nodes are folded identities, not list entries.
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_KG_ENTITY_COLUMNS} FROM kg_entities "
                f"WHERE tenant_id=%s AND {_KG_CANONICAL_ONLY} ORDER BY id",
                (tenant_id,),
            ).fetchall()
        return [_row_to_kg_entity(row) for row in rows]

    def list_entities_page(
        self,
        tenant_id: str,
        *,
        entity_type: EntityType | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
        connected_only: bool = False,
    ) -> list[KgEntity]:
        """Paginated canonical nodes; connected_only filters degree>0 by degree desc (#1128)."""
        params: list[Any] = [tenant_id]
        where = ["tenant_id=%s", _KG_CANONICAL_ONLY]
        if entity_type is not None:
            where.append("entity_type=%s")
            params.append(entity_type.value)
        if query is not None:
            # Folded diacritic-insensitive match on both normalized value and display override,
            # plus pg_trgm fuzzy similarity for OCR-typo variants on non-trivial queries (#1086).
            fq = fold_search_text(query)
            conds = [
                "doktok_fold(normalized_value) LIKE %s",
                "doktok_fold(coalesce(display_name, '')) LIKE %s",
            ]
            like = _like_contains(fq)
            params.extend([like, like])
            if len(fq) >= 4:
                conds.append("doktok_fold(normalized_value) %% %s")
                params.append(fq)
            where.append(f"({' OR '.join(conds)})")
        order_by = "normalized_value ASC"
        if connected_only:
            deg_expr = (
                "(SELECT count(*) FROM kg_edges e "
                "WHERE e.src_entity_id = kg_entities.id OR e.dst_entity_id = kg_entities.id)"
            )
            where.append(f"{deg_expr} > 0")
            order_by = f"{deg_expr} DESC, normalized_value ASC"
        params.extend([limit, offset])
        sql = (
            f"SELECT {_KG_ENTITY_COLUMNS} "
            f"FROM kg_entities WHERE {' AND '.join(where)} "
            f"ORDER BY {order_by} LIMIT %s OFFSET %s"
        )
        with self._db.connection() as conn, conn.transaction():
            conn.execute("SELECT set_config('pg_trgm.similarity_threshold', %s, true)", ("0.35",))
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(sql, tuple(params)).fetchall()
        return [_row_to_kg_entity(row) for row in rows]

    def get_entities(self, tenant_id: str, entity_ids: Sequence[str]) -> list[KgEntity]:
        """Batch-fetch canonical nodes by id; returns an empty list for empty input."""
        ids = list(entity_ids)
        if not ids:
            return []
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_KG_ENTITY_COLUMNS} FROM kg_entities WHERE tenant_id=%s AND id = ANY(%s)",
                (tenant_id, ids),
            ).fetchall()
        return [_row_to_kg_entity(row) for row in rows]

    def entity_type_counts(self, tenant_id: str) -> list[EntityTypeCount]:
        """Count of canonical nodes per entity type for a tenant."""
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT entity_type, count(*) AS count "
                f"FROM kg_entities WHERE tenant_id=%s AND {_KG_CANONICAL_ONLY} "
                "GROUP BY entity_type",
                (tenant_id,),
            ).fetchall()
        return [EntityTypeCount(entity_type=row["entity_type"], count=row["count"]) for row in rows]

    def list_shared_surname_groups(
        self, tenant_id: str, *, limit: int = 100
    ) -> list[KgSurnameGroup]:
        # Canonical PERSON nodes whose parsed family_name is shared by >=2 nodes (#532). The inner
        # query finds the surnames worth showing (case-insensitive count > 1); the outer pulls
        # their members, surname-ordered so buckets are contiguous. A weak hint - never a MERGE key.
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_KG_ENTITY_COLUMNS}, lower(metadata->>'family_name') AS _fam "
                "FROM kg_entities "
                f"WHERE tenant_id=%(t)s AND entity_type='PERSON' AND {_KG_CANONICAL_ONLY} "
                "AND coalesce(metadata->>'family_name', '') <> '' "
                "AND lower(metadata->>'family_name') IN ("
                "    SELECT lower(metadata->>'family_name') FROM kg_entities "
                f"    WHERE tenant_id=%(t)s AND entity_type='PERSON' AND {_KG_CANONICAL_ONLY} "
                "    AND coalesce(metadata->>'family_name', '') <> '' "
                "    GROUP BY lower(metadata->>'family_name') HAVING count(*) > 1) "
                "ORDER BY _fam, normalized_value",
                {"t": tenant_id},
            ).fetchall()
        buckets: dict[str, list[KgEntity]] = {}
        order: list[str] = []
        for row in rows:
            key = row.pop("_fam")
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(_row_to_kg_entity(row))
        # A pair is hidden only when linked by a MANUAL family edge (#1128) or explicitly
        # dismissed (#609); auto co-occurrence RELATED_TO never counts. Two bulk lookups, not
        # per-pair. A group with every pair resolved is dropped so the panel converges to empty.
        member_ids = [m.id for members in buckets.values() for m in members]
        resolved = self._related_person_pairs(tenant_id, member_ids) | self.dismissed_family_pairs(
            tenant_id
        )
        groups: list[KgSurnameGroup] = []
        for key in order:
            members = buckets[key]
            pairs = [
                family_pair_key(members[i].id, members[j].id)
                for i in range(len(members))
                for j in range(i + 1, len(members))
            ]
            hidden = [pk for pk in pairs if pk in resolved]
            if len(hidden) == len(pairs):
                continue  # nothing left to review in this surname
            groups.append(
                KgSurnameGroup(
                    family_name=members[0].metadata.get("family_name") or key,
                    members=members,
                    hidden_pairs=[pk.split("|") for pk in hidden],
                )
            )
            if len(groups) >= limit:
                break
        return groups

    def _related_person_pairs(self, tenant_id: str, ids: list[str]) -> set[str]:
        """Order-independent keys of MANUAL family links only (auto RELATED_TO never counts)."""
        if not ids:
            return set()
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT src_entity_id, dst_entity_id FROM kg_edges "
                "WHERE tenant_id=%s AND predicate='RELATED_TO' "
                "AND COALESCE(metadata->>'source', '') = 'manual_family' "
                "AND src_entity_id = ANY(%s) AND dst_entity_id = ANY(%s)",
                (tenant_id, ids, ids),
            ).fetchall()
        return {family_pair_key(row[0], row[1]) for row in rows}

    def dismiss_family_pair(self, tenant_id: str, pair_key: str, *, actor: str = "user") -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO kg_family_dismissal (tenant_id, pair_key, actor) VALUES (%s, %s, %s) "
                "ON CONFLICT (tenant_id, pair_key) DO NOTHING",
                (tenant_id, pair_key, actor),
            )

    def dismissed_family_pairs(self, tenant_id: str) -> set[str]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT pair_key FROM kg_family_dismissal WHERE tenant_id=%s", (tenant_id,)
            ).fetchall()
        return {row[0] for row in rows}

    def list_family_focus(self, tenant_id: str) -> list[FamilyFocusPerson]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, label, entity_id FROM kg_family_focus "
                "WHERE tenant_id=%s ORDER BY lower(label)",
                (tenant_id,),
            ).fetchall()
        return [FamilyFocusPerson(id=r[0], label=r[1], entity_id=r[2]) for r in rows]

    def add_family_focus(
        self,
        tenant_id: str,
        label: str,
        *,
        entity_id: str | None = None,
        actor: str = "user",
    ) -> FamilyFocusPerson:
        clean = label.strip()
        focus_id = uuid.uuid5(uuid.NAMESPACE_URL, f"family-focus:{tenant_id}:{clean.lower()}").hex
        with self._db.connection() as conn, conn.transaction():
            target_row = None
            if entity_id is not None:
                target_row = conn.execute(
                    "SELECT id, label, entity_id FROM kg_family_focus "
                    "WHERE tenant_id=%s AND entity_id=%s ORDER BY created_at, id LIMIT 1",
                    (tenant_id, entity_id),
                ).fetchone()
            label_owner = conn.execute(
                "SELECT id, label, entity_id FROM kg_family_focus "
                "WHERE tenant_id=%s AND lower(label)=lower(%s) LIMIT 1",
                (tenant_id, clean),
            ).fetchone()
            if target_row is not None and (label_owner is None or label_owner[0] == target_row[0]):
                r = conn.execute(
                    "UPDATE kg_family_focus SET label=%s, "
                    "entity_id=COALESCE(%s, entity_id) "
                    "WHERE tenant_id=%s AND id=%s RETURNING id, label, entity_id",
                    (clean, entity_id, tenant_id, target_row[0]),
                ).fetchone()
            else:
                r = conn.execute(
                    "INSERT INTO kg_family_focus (tenant_id, id, label, entity_id, actor) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (tenant_id, id) DO UPDATE SET label=EXCLUDED.label, "
                    "entity_id=COALESCE(EXCLUDED.entity_id, kg_family_focus.entity_id) "
                    "RETURNING id, label, entity_id",
                    (tenant_id, focus_id, clean, entity_id, actor),
                ).fetchone()
        if r is None:
            raise RuntimeError("family focus row missing immediately after insert/upsert")
        return FamilyFocusPerson(id=r[0], label=r[1], entity_id=r[2])

    def remove_family_focus(self, tenant_id: str, focus_id: str) -> bool:
        with self._db.connection() as conn:
            cur = conn.execute(
                "DELETE FROM kg_family_focus WHERE tenant_id=%s AND id=%s",
                (tenant_id, focus_id),
            )
        return cur.rowcount > 0

    def alias_map(self, tenant_id: str) -> dict[tuple[str, str], str]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT entity_type, alias_normalized, canonical_entity_id "
                "FROM kg_entity_aliases WHERE tenant_id=%s",
                (tenant_id,),
            ).fetchall()
        return {(row[0], row[1]): row[2] for row in rows}

    def resolve_aliases(self, tenant_id: str, folds: list[AliasFold]) -> int:
        # Reversible folds only (#1206): never DELETE kg_entities without lineage. Each fold
        # goes through the lineage-backed merge path (keeps node, undoable via split_entity).
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        if not folds:
            return 0
        merged = 0
        with self._db.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"kg_alias:{tenant_id}",))
            for fold in folds:
                if self._merge_entities_in_tx(
                    conn,
                    tenant_id,
                    fold.canonical_id,
                    fold.alias_id,
                    method="alias_containment",
                    score=None,
                    actor="system",
                ):
                    merged += 1
        return merged

    def _repoint_edges(self, conn: Any, tenant_id: str, alias_id: str, canonical_id: str) -> None:
        affected = conn.execute(
            "SELECT id, src_entity_id, predicate, dst_entity_id, metadata FROM kg_edges "
            "WHERE tenant_id=%s AND (src_entity_id=%s OR dst_entity_id=%s)",
            (tenant_id, alias_id, alias_id),
        ).fetchall()
        touched: set[str] = set()
        for edge_id, src, predicate, dst, edge_meta in affected:
            new_src = canonical_id if src == alias_id else src
            new_dst = canonical_id if dst == alias_id else dst
            if new_src == new_dst:
                # Edge between merged pair collapses to nothing — no self-loop (#1128).
                conn.execute("DELETE FROM kg_edge_provenance WHERE edge_id=%s", (edge_id,))
                conn.execute("DELETE FROM kg_edges WHERE id=%s", (edge_id,))
                continue
            new_id = canonical_edge_id(tenant_id, new_src, predicate, new_dst)
            if new_id == edge_id:
                continue
            # Carry source metadata; on conflict existing survivor keys win (manual flags like
            # source='manual_family'/'manual' never clobbered) while new source keys are added.
            conn.execute(
                "INSERT INTO kg_edges (id, tenant_id, src_entity_id, predicate, "
                "dst_entity_id, evidence_count, metadata) "
                "VALUES (%s, %s, %s, %s, %s, 0, %s::jsonb) ON CONFLICT (id) DO UPDATE SET "
                "metadata = EXCLUDED.metadata || kg_edges.metadata, updated_at=now()",
                (new_id, tenant_id, new_src, predicate, new_dst, Json(edge_meta or {})),
            )
            # Move the old edge's provenance onto the survivor, then drop the old edge.
            conn.execute(
                "UPDATE kg_edge_provenance SET edge_id=%s WHERE edge_id=%s",
                (new_id, edge_id),
            )
            conn.execute("DELETE FROM kg_edges WHERE id=%s", (edge_id,))
            touched.add(new_id)
        if touched:
            ids = list(touched)
            conn.execute(
                "UPDATE kg_edges SET evidence_count = ("
                "  SELECT count(*) FROM kg_edge_provenance WHERE edge_id=kg_edges.id"
                ") WHERE id = ANY(%s)",
                (ids,),
            )
            # Safety: prune any survivor that somehow ended with no provenance.
            conn.execute(
                "DELETE FROM kg_edges WHERE id = ANY(%s) AND evidence_count=0",
                (ids,),
            )

    # ------------------------------------------------------------------ entity resolution (#508)

    def find_similar_entities(
        self,
        tenant_id: str,
        entity_type: EntityType,
        normalized_value: str,
        *,
        threshold: float = 0.7,
        limit: int = 10,
    ) -> list[KgEntityMatch]:
        # The `%%` (pg_trgm `%`) predicate is what engages the GIN gin_trgm_ops index; the
        # session-local similarity_threshold makes it agree with the explicit similarity() filter.
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "SELECT set_config('pg_trgm.similarity_threshold', %s, true)",
                (str(threshold),),
            )
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_KG_ENTITY_COLUMNS}, similarity(normalized_value, %s) AS score "
                "FROM kg_entities "
                f"WHERE tenant_id=%s AND entity_type=%s AND {_KG_CANONICAL_ONLY} "
                "AND normalized_value %% %s "
                "AND similarity(normalized_value, %s) >= %s "
                "ORDER BY score DESC, id LIMIT %s",
                (
                    normalized_value,
                    tenant_id,
                    entity_type.value,
                    normalized_value,
                    normalized_value,
                    threshold,
                    limit,
                ),
            ).fetchall()
        return [
            KgEntityMatch(entity=_row_to_kg_entity(row), score=float(row["score"])) for row in rows
        ]

    def merge_entities(
        self,
        tenant_id: str,
        canonical_id: str,
        alias_id: str,
        *,
        method: str,
        score: float | None = None,
        actor: str = "system",
    ) -> bool:
        # Same per-tenant advisory lock as resolve_aliases: merge passes serialize per tenant.
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        with self._db.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"kg_alias:{tenant_id}",))
            return self._merge_entities_in_tx(
                conn,
                tenant_id,
                canonical_id,
                alias_id,
                method=method,
                score=score,
                actor=actor,
            )

    def unite_entities(
        self,
        tenant_id: str,
        canonical_id: str,
        alias_ids: Sequence[str],
        *,
        display_name: str | None = None,
        actor: str = "user",
        method: str = "manual_unite",
    ) -> int:
        """Unite multiple alias roots into one surviving canonical in ONE transaction (#973)."""
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        clean_display = (display_name or "").strip() or None
        merged = 0
        with self._db.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"kg_alias:{tenant_id}",))
            cur = conn.cursor(row_factory=dict_row)
            can_row = self._node_row(cur, tenant_id, canonical_id)
            if can_row is None:
                return 0
            can_root = self._canonical_root_row(cur, tenant_id, can_row)
            etype = can_root["entity_type"]
            seen: set[str] = {can_root["id"]}
            targets: list[str] = []
            for aid in alias_ids:
                row = self._node_row(cur, tenant_id, aid)
                if row is None or row["entity_type"] != etype:
                    continue
                root = self._canonical_root_row(cur, tenant_id, row)
                if root["id"] not in seen:
                    seen.add(root["id"])
                    targets.append(root["id"])
            for aid in targets:
                if self._merge_entities_in_tx(
                    conn,
                    tenant_id,
                    can_root["id"],
                    aid,
                    method=method,
                    score=None,
                    actor=actor,
                ):
                    merged += 1
            if clean_display is not None:
                # Machine-chosen auto-unite labels stay auto-managed (never manual-locked).
                cur.execute(
                    "UPDATE kg_entities SET display_name=%s, "
                    "metadata = metadata || %s::jsonb, "
                    "updated_at=now() WHERE tenant_id=%s AND id=%s",
                    (
                        clean_display,
                        Json({"display_name_auto": method == "auto_unite"}),
                        tenant_id,
                        can_root["id"],
                    ),
                )
        return merged

    def _merge_entities_in_tx(
        self,
        conn: Any,
        tenant_id: str,
        canonical_id: str,
        alias_id: str,
        *,
        method: str,
        score: float | None,
        actor: str,
    ) -> bool:
        # Caller holds the per-tenant transaction and advisory lock.
        cur = conn.cursor(row_factory=dict_row)
        canonical_row = self._node_row(cur, tenant_id, canonical_id)
        alias_row = self._node_row(cur, tenant_id, alias_id)
        if (
            canonical_row is None
            or alias_row is None
            or canonical_row["entity_type"] != alias_row["entity_type"]
        ):
            return False
        # Resolve BOTH endpoints to canonical roots (#1206): merging an already-merged node B
        # merges its current root X cleanly instead of stranding X's mentions/edges on X.
        canonical = self._canonical_root_row(cur, tenant_id, canonical_row)
        alias = self._canonical_root_row(cur, tenant_id, alias_row)
        if canonical["id"] == alias["id"] or canonical["entity_type"] != alias["entity_type"]:
            return False  # self-merge (directly or via chain) or cross-type root is a no-op
        lineage = self._capture_merge_lineage(cur, tenant_id, alias["id"], canonical)
        # 1. Alias map: BOTH canonical resolution key (#968) and raw normalized_value key.
        res_key = entity_resolution_key(alias["entity_type"], alias["normalized_value"])
        own_keys = list(dict.fromkeys((res_key, alias["normalized_value"])))
        lineage["own_alias_keys"] = own_keys
        for alias_key in own_keys:
            conn.execute(
                "INSERT INTO kg_entity_aliases (tenant_id, entity_type, alias_normalized, "
                "canonical_entity_id, surface_form, source, confidence) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, entity_type, alias_normalized) DO UPDATE SET "
                "canonical_entity_id=EXCLUDED.canonical_entity_id, "
                "surface_form=EXCLUDED.surface_form, source=EXCLUDED.source, "
                "confidence=EXCLUDED.confidence",
                (
                    tenant_id,
                    alias["entity_type"],
                    alias_key,
                    canonical["id"],
                    alias["normalized_value"],
                    method,
                    score,
                ),
            )
        # 2. Flatten chains: anything pointing at the alias now points at the canonical.
        conn.execute(
            "UPDATE kg_entity_aliases SET canonical_entity_id=%s "
            "WHERE tenant_id=%s AND canonical_entity_id=%s",
            (canonical["id"], tenant_id, alias["id"]),
        )
        conn.execute(
            "UPDATE kg_entities SET canonical_id=%s WHERE tenant_id=%s AND canonical_id=%s",
            (canonical["id"], tenant_id, alias["id"]),
        )
        # Re-key active children's lineage rows so each child's lineage follows its current root.
        # This runs BEFORE inserting this merge's own lineage row below.
        conn.execute(
            "UPDATE kg_merge_lineage SET canonical_id=%s "
            "WHERE tenant_id=%s AND canonical_id=%s AND alias_id <> %s",
            (canonical["id"], tenant_id, alias["id"], canonical["id"]),
        )
        # 3. Re-point mentions and edges onto canonical (duplicates merge provenance).
        conn.execute(
            "UPDATE kg_entity_mentions SET canonical_entity_id=%s "
            "WHERE tenant_id=%s AND canonical_entity_id=%s",
            (canonical["id"], tenant_id, alias["id"]),
        )
        self._repoint_edges(conn, tenant_id, alias["id"], canonical["id"])
        # 4. Keep the alias node (reversibility) - points at its canonical now.
        conn.execute(
            "UPDATE kg_entities SET canonical_id=%s, updated_at=now() WHERE tenant_id=%s AND id=%s",
            (canonical["id"], tenant_id, alias["id"]),
        )
        merge_log_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO kg_entity_merge_log "
            "(id, tenant_id, action, canonical_id, alias_id, method, score, actor) "
            "VALUES (%s, %s, 'merge', %s, %s, %s, %s, %s)",
            (merge_log_id, tenant_id, canonical["id"], alias["id"], method, score, actor),
        )
        conn.execute(
            "INSERT INTO kg_merge_lineage "
            "(merge_log_id, tenant_id, canonical_id, alias_id, lineage) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (merge_log_id) DO NOTHING",
            (
                merge_log_id,
                tenant_id,
                canonical["id"],
                alias["id"],
                Json(lineage),
            ),
        )
        return True

    def _capture_merge_lineage(
        self,
        cur: Any,
        tenant_id: str,
        alias_id: str,
        canonical: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        mention_ids = [
            r["mention_id"]
            for r in cur.execute(
                "SELECT mention_id FROM kg_entity_mentions "
                "WHERE tenant_id=%s AND canonical_entity_id=%s",
                (tenant_id, alias_id),
            ).fetchall()
        ]
        prior_alias_keys = [
            r["alias_normalized"]
            for r in cur.execute(
                "SELECT alias_normalized FROM kg_entity_aliases "
                "WHERE tenant_id=%s AND canonical_entity_id=%s",
                (tenant_id, alias_id),
            ).fetchall()
        ]
        edges: list[dict[str, Any]] = []
        edge_rows = cur.execute(
            "SELECT id, src_entity_id, predicate, dst_entity_id, metadata FROM kg_edges "
            "WHERE tenant_id=%s AND (src_entity_id=%s OR dst_entity_id=%s)",
            (tenant_id, alias_id, alias_id),
        ).fetchall()
        for erow in edge_rows:
            eid = erow["id"]
            prov_ids = [
                r["id"]
                for r in cur.execute(
                    "SELECT id FROM kg_edge_provenance WHERE edge_id=%s", (eid,)
                ).fetchall()
            ]
            edges.append(
                {
                    "id": eid,
                    "src": erow["src_entity_id"],
                    "predicate": erow["predicate"],
                    "dst": erow["dst_entity_id"],
                    "metadata": erow["metadata"] or {},
                    "prov_ids": prov_ids,
                }
            )
        child_node_ids = [
            r["id"]
            for r in cur.execute(
                "SELECT id FROM kg_entities WHERE tenant_id=%s AND canonical_id=%s",
                (tenant_id, alias_id),
            ).fetchall()
        ]
        can_meta = (canonical or {}).get("metadata") or {}
        return {
            "mention_ids": mention_ids,
            "prior_alias_keys": prior_alias_keys,
            "own_alias_keys": [],
            "child_node_ids": child_node_ids,
            "edges": edges,
            "canonical_display_name": (canonical or {}).get("display_name"),
            "canonical_display_name_auto": can_meta.get("display_name_auto"),
        }

    def split_entity(self, tenant_id: str, alias_id: str, *, actor: str = "system") -> bool:
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        with self._db.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"kg_alias:{tenant_id}",))
            cur = conn.cursor(row_factory=dict_row)
            node = self._node_row(cur, tenant_id, alias_id)
            if node is None or not node["canonical_id"] or node["canonical_id"] == node["id"]:
                return False
            root_id = node["canonical_id"]
            lin_row = cur.execute(
                "SELECT merge_log_id, lineage FROM kg_merge_lineage "
                "WHERE tenant_id=%s AND alias_id=%s AND canonical_id=%s "
                "ORDER BY created_at DESC, merge_log_id DESC LIMIT 1",
                (tenant_id, alias_id, root_id),
            ).fetchone()
            if lin_row is None:
                # Fallback for pre-hotfix chains whose lineage row still names an older root.
                lin_row = cur.execute(
                    "SELECT merge_log_id, lineage FROM kg_merge_lineage "
                    "WHERE tenant_id=%s AND alias_id=%s "
                    "ORDER BY created_at DESC, merge_log_id DESC LIMIT 1",
                    (tenant_id, alias_id),
                ).fetchone()
            if lin_row is None or lin_row["lineage"] is None:
                # NEVER silently detach with 0 items / false success when lineage is missing.
                return False
            lineage: dict[str, Any] = lin_row["lineage"]

            mention_ids = lineage.get("mention_ids") or []
            if mention_ids:
                cur.execute(
                    "UPDATE kg_entity_mentions SET canonical_entity_id=%s "
                    "WHERE tenant_id=%s AND canonical_entity_id=%s AND mention_id = ANY(%s)",
                    (alias_id, tenant_id, root_id, mention_ids),
                )

            edges = lineage.get("edges") or []
            if edges:
                old_edge_ids = [e["id"] for e in edges]
                root_edge_rows = cur.execute(
                    "SELECT id FROM kg_edges WHERE tenant_id=%s "
                    "AND (src_entity_id=%s OR dst_entity_id=%s)",
                    (tenant_id, root_id, root_id),
                ).fetchall()
                root_edge_ids = {r["id"] for r in root_edge_rows}
                prov_allowed_edges = list(root_edge_ids | set(old_edge_ids))
                survivor_ids: set[str] = set()
                all_prov_ids = [pid for e in edges for pid in e.get("prov_ids", [])]
                if all_prov_ids:
                    rows = cur.execute(
                        "SELECT id, edge_id FROM kg_edge_provenance WHERE id = ANY(%s)",
                        (all_prov_ids,),
                    ).fetchall()
                    # Only provenance still attached to root (or original edge) can move back;
                    # provenance already restored to an earlier split child is left untouched.
                    survivor_ids = {
                        r["edge_id"] for r in rows if r["edge_id"] in root_edge_ids
                    } - set(old_edge_ids)
                for oe in edges:
                    cur.execute(
                        "INSERT INTO kg_edges (id, tenant_id, src_entity_id, predicate, "
                        "dst_entity_id, evidence_count, metadata) "
                        "VALUES (%s, %s, %s, %s, %s, 0, %s::jsonb) ON CONFLICT (id) DO UPDATE SET "
                        "metadata = kg_edges.metadata || EXCLUDED.metadata, updated_at=now()",
                        (
                            oe["id"],
                            tenant_id,
                            oe["src"],
                            oe["predicate"],
                            oe["dst"],
                            Json(oe.get("metadata") or {}),
                        ),
                    )
                    provs = oe.get("prov_ids") or []
                    if provs:
                        cur.execute(
                            "UPDATE kg_edge_provenance SET edge_id=%s WHERE id = ANY(%s) "
                            "AND edge_id = ANY(%s)",
                            (oe["id"], provs, prov_allowed_edges),
                        )
                affected = list(set(old_edge_ids) | survivor_ids)
                cur.execute(
                    "UPDATE kg_edges SET evidence_count = ("
                    "  SELECT count(*) FROM kg_edge_provenance WHERE edge_id=kg_edges.id"
                    ") WHERE id = ANY(%s)",
                    (affected,),
                )
                extra_survivors = list(survivor_ids)
                if extra_survivors:
                    cur.execute(
                        "DELETE FROM kg_edges WHERE id = ANY(%s) AND evidence_count = 0",
                        (extra_survivors,),
                    )

            child_node_ids = lineage.get("child_node_ids") or []
            if child_node_ids:
                cur.execute(
                    "UPDATE kg_entities SET canonical_id=%s, updated_at=now() "
                    "WHERE tenant_id=%s AND id = ANY(%s) AND canonical_id=%s",
                    (alias_id, tenant_id, child_node_ids, root_id),
                )
                # Keep children's lineage keyed to their new parent root after this split.
                cur.execute(
                    "UPDATE kg_merge_lineage SET canonical_id=%s "
                    "WHERE tenant_id=%s AND canonical_id=%s AND alias_id = ANY(%s)",
                    (alias_id, tenant_id, root_id, child_node_ids),
                )
            # Restore chain alias rows.
            prior_alias_keys = lineage.get("prior_alias_keys") or []
            if prior_alias_keys:
                cur.execute(
                    "UPDATE kg_entity_aliases SET canonical_entity_id=%s "
                    "WHERE tenant_id=%s AND canonical_entity_id=%s "
                    "AND alias_normalized = ANY(%s)",
                    (alias_id, tenant_id, root_id, prior_alias_keys),
                )

            own_keys = lineage.get("own_alias_keys")
            if own_keys is None:
                res_key = entity_resolution_key(node["entity_type"], node["normalized_value"])
                own_keys = list({res_key, node["normalized_value"]})
            if own_keys:
                cur.execute(
                    "DELETE FROM kg_entity_aliases "
                    "WHERE tenant_id=%s AND entity_type=%s AND alias_normalized = ANY(%s) "
                    "AND canonical_entity_id=%s",
                    (tenant_id, node["entity_type"], list(own_keys), root_id),
                )
            cur.execute(
                "DELETE FROM kg_merge_lineage WHERE merge_log_id=%s",
                (lin_row["merge_log_id"],),
            )
            cur.execute(
                "UPDATE kg_entities SET canonical_id=NULL, updated_at=now() "
                "WHERE tenant_id=%s AND id=%s",
                (tenant_id, alias_id),
            )
            # Restore pre-unite canonical display label on full unmerge (no remaining lineage).
            remaining = cur.execute(
                "SELECT 1 FROM kg_merge_lineage WHERE tenant_id=%s AND canonical_id=%s LIMIT 1",
                (tenant_id, root_id),
            ).fetchone()
            if remaining is None and "canonical_display_name" in lineage:
                prev_auto = lineage.get("canonical_display_name_auto")
                if prev_auto is None:
                    cur.execute(
                        "UPDATE kg_entities SET display_name=%s, "
                        "metadata = metadata - 'display_name_auto', updated_at=now() "
                        "WHERE tenant_id=%s AND id=%s",
                        (lineage.get("canonical_display_name"), tenant_id, root_id),
                    )
                else:
                    cur.execute(
                        "UPDATE kg_entities SET display_name=%s, "
                        "metadata = metadata || %s::jsonb, updated_at=now() "
                        "WHERE tenant_id=%s AND id=%s",
                        (
                            lineage.get("canonical_display_name"),
                            Json({"display_name_auto": bool(prev_auto)}),
                            tenant_id,
                            root_id,
                        ),
                    )
            cur.execute(
                "INSERT INTO kg_entity_merge_log "
                "(id, tenant_id, action, canonical_id, alias_id, method, score, actor) "
                "VALUES (%s, %s, 'split', %s, %s, 'manual', NULL, %s)",
                (uuid.uuid4().hex, tenant_id, root_id, alias_id, actor),
            )
        return True

    def node_support_counts(self, tenant_id: str) -> dict[str, tuple[int, int]]:
        """``node_id -> (distinct document support, incident edge count)`` for survivorship."""
        with self._db.connection() as conn:
            docs = conn.execute(
                "SELECT canonical_entity_id, count(DISTINCT document_id) "
                "FROM kg_entity_mentions WHERE tenant_id=%s GROUP BY canonical_entity_id",
                (tenant_id,),
            ).fetchall()
            edges = conn.execute(
                "SELECT node_id, count(*) FROM ("
                "  SELECT src_entity_id AS node_id FROM kg_edges WHERE tenant_id=%s "
                "  UNION ALL "
                "  SELECT dst_entity_id AS node_id FROM kg_edges WHERE tenant_id=%s"
                ") u GROUP BY node_id",
                (tenant_id, tenant_id),
            ).fetchall()
        out: dict[str, tuple[int, int]] = {}
        for nid, cnt in docs:
            out[nid] = (int(cnt), 0)
        for nid, cnt in edges:
            prev = out.get(nid, (0, 0))
            out[nid] = (prev[0], int(cnt))
        return out

    def list_merge_suggestions(
        self,
        tenant_id: str,
        *,
        threshold: float = 0.6,
        limit: int = 50,
    ) -> list[KgMergeSuggestion]:
        # Unified cascade (#969): pure-Python PERSON OCR cascade + legacy non-PERSON cascade over
        # canonical nodes, so structural/OCR candidates below trigram 0.6 are never hidden by a
        # SQL-only prefilter. Same deterministic output as the in-memory repository.
        return propose_all_merges(self.list_entities(tenant_id), threshold=threshold, limit=limit)

    # ------------------------------------------------------------------ adjudication cache (#535)

    def get_cached_verdicts(
        self, tenant_id: str, keys: Sequence[tuple[str, str, str]]
    ) -> dict[tuple[str, str, str], KgAdjudicationVerdict]:
        if not keys:
            return {}
        # Batch lookup: one query with the requested (pair_key, method, score_bucket) tuples,
        # tenant-scoped. WHERE (pair_key, method, score_bucket) IN ((%s,%s,%s), ...).
        placeholders = ", ".join(["(%s, %s, %s)"] * len(keys))
        params: list[Any] = [tenant_id]
        for pair_key, method, score_bucket in keys:
            params.extend((pair_key, method, score_bucket))
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT pair_key, method, score_bucket, same, confidence, reason, canonical "
                "FROM kg_merge_adjudication WHERE tenant_id=%s "
                f"AND (pair_key, method, score_bucket) IN ({placeholders})",
                params,
            ).fetchall()
        return {
            (row["pair_key"], row["method"], row["score_bucket"]): KgAdjudicationVerdict(
                same=row["same"],
                canonical=row["canonical"],
                confidence=row["confidence"],
                reason=row["reason"],
            )
            for row in rows
        }

    def put_cached_verdict(
        self,
        tenant_id: str,
        *,
        pair_key: str,
        method: str,
        score_bucket: str,
        verdict: KgAdjudicationVerdict,
    ) -> None:
        # Idempotent upsert: a re-adjudication of the same bucket overwrites the stored verdict.
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO kg_merge_adjudication "
                "(tenant_id, pair_key, method, score_bucket, same, confidence, reason, canonical) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, pair_key, method, score_bucket) DO UPDATE SET "
                "same=EXCLUDED.same, confidence=EXCLUDED.confidence, reason=EXCLUDED.reason, "
                "canonical=EXCLUDED.canonical, created_at=now()",
                (
                    tenant_id,
                    pair_key,
                    method,
                    score_bucket,
                    verdict.same,
                    verdict.confidence,
                    verdict.reason,
                    verdict.canonical,
                ),
            )

    def reject_merge(self, tenant_id: str, pair_key: str, *, actor: str = "user") -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO kg_merge_rejection (tenant_id, pair_key, actor) VALUES (%s, %s, %s) "
                "ON CONFLICT (tenant_id, pair_key) DO NOTHING",
                (tenant_id, pair_key, actor),
            )

    def rejected_pair_keys(self, tenant_id: str) -> set[str]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT pair_key FROM kg_merge_rejection WHERE tenant_id=%s", (tenant_id,)
            ).fetchall()
        return {row[0] for row in rows}

    def rename_entity(self, tenant_id: str, entity_id: str, display_name: str | None) -> bool:
        self._kg_epoch = getattr(self, "_kg_epoch", 0) + 1
        clean = (display_name or "").strip() or None  # empty/blank clears the override
        with self._db.connection() as conn:
            cur = conn.execute(
                "UPDATE kg_entities SET display_name=%s, "
                "metadata = metadata || '{\"display_name_auto\": false}'::jsonb, "
                "updated_at=now() WHERE tenant_id=%s AND id=%s",
                (clean, tenant_id, entity_id),
            )
            return (cur.rowcount or 0) > 0

    def _node_row(self, cur: Any, tenant_id: str, entity_id: str) -> dict[str, Any] | None:
        row = cur.execute(
            f"SELECT {_KG_ENTITY_COLUMNS} FROM kg_entities WHERE tenant_id=%s AND id=%s",
            (tenant_id, entity_id),
        ).fetchone()
        return dict(row) if row else None

    def _canonical_root_row(self, cur: Any, tenant_id: str, node: dict[str, Any]) -> dict[str, Any]:
        """Follow the canonical chain to its root (cycle-guarded) so merges never build chains."""
        seen = {node["id"]}
        while node["canonical_id"] and node["canonical_id"] not in seen:
            target = self._node_row(cur, tenant_id, node["canonical_id"])
            if target is None:
                break
            seen.add(target["id"])
            node = target
        return node


_KG_MENTION_COLUMNS = (
    "mention_id, tenant_id, canonical_entity_id, document_id, chunk_id, "
    "entity_type, normalized_value"
)

_KG_ENTITY_COLUMNS = (
    "id, tenant_id, entity_type, normalized_value, display_name, metadata, canonical_id"
)

# A node is canonical when its canonical_id is unset or points at itself (#508).
_KG_CANONICAL_ONLY = "(canonical_id IS NULL OR canonical_id = id)"


def _row_to_kg_entity(row: dict[str, Any]) -> KgEntity:
    return KgEntity(
        id=row["id"],
        tenant_id=row["tenant_id"],
        entity_type=EntityType(row["entity_type"]),
        normalized_value=row["normalized_value"],
        display_name=row.get("display_name"),
        metadata=row["metadata"] or {},
        canonical_id=row.get("canonical_id"),
    )


def _row_to_kg_mention(row: dict[str, Any]) -> KgEntityMention:
    return KgEntityMention(
        mention_id=row["mention_id"],
        tenant_id=row["tenant_id"],
        canonical_entity_id=row["canonical_entity_id"],
        document_id=row["document_id"],
        chunk_id=row["chunk_id"],
        entity_type=EntityType(row["entity_type"]),
        normalized_value=row["normalized_value"],
    )


def _row_to_kg_edge(row: dict[str, Any]) -> KgEdge:
    return KgEdge(
        id=row["id"],
        tenant_id=row["tenant_id"],
        src_entity_id=row["src_entity_id"],
        predicate=row["predicate"],
        dst_entity_id=row["dst_entity_id"],
        evidence_count=row["evidence_count"],
        metadata=row["metadata"] or {},
    )


def _row_to_kg_provenance(row: dict[str, Any]) -> KgEdgeProvenance:
    return KgEdgeProvenance(
        id=row["id"],
        tenant_id=row["tenant_id"],
        edge_id=row["edge_id"],
        document_id=row["document_id"],
        chunk_id=row["chunk_id"],
        evidence=row["evidence"],
    )


class PostgresStatsRepository:
    """``StatsRepository`` computing at-a-glance tenant counts."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _scalar(self, cur: Any, sql: str, tenant_id: str) -> int:
        row = cur.execute(sql, (tenant_id,)).fetchone()
        return int(row["n"]) if row else 0

    def summary(
        self, tenant_id: str, *, dependencies: Sequence[tuple[str, str]] = ()
    ) -> StatsSummary:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            documents = self._scalar(
                cur, "SELECT COUNT(*) AS n FROM documents WHERE tenant_id=%s", tenant_id
            )
            job_rows = cur.execute(
                # Crash-recovery tombstones (FAILED rows with the worker_crash_recovered error
                # code) are bookkeeping, not actionable failures - keep them out of the Overview
                # "Failed" stat. They still appear in the /jobs list.
                "SELECT status, COUNT(*) AS n FROM ingestion_jobs WHERE tenant_id=%s "
                "AND (error_code IS NULL OR error_code != 'worker_crash_recovered') "
                "GROUP BY status",
                (tenant_id,),
            ).fetchall()
            entities = self._scalar(
                cur,
                "SELECT COUNT(*) AS n FROM (SELECT 1 FROM document_entities WHERE tenant_id=%s "
                "GROUP BY entity_type, normalized_value) AS d",
                tenant_id,
            )
            # Documents needing attention = those with a FAILED feature (not merely in-progress).
            pending_feature_docs = self._scalar(
                cur,
                "SELECT COUNT(DISTINCT document_id) AS n FROM document_features "
                "WHERE tenant_id=%s AND status = 'failed'",
                tenant_id,
            )
            # Documents with work in flight = a feature queued or running (e.g. a re-extraction the
            # reconciler hasn't finished). These never show as a non-terminal ingestion job, so the
            # overview's "Processing" count was blind to them.
            processing_feature_docs = self._scalar(
                cur,
                "SELECT COUNT(DISTINCT document_id) AS n FROM document_features "
                "WHERE tenant_id=%s AND status IN ('pending', 'running')",
                tenant_id,
            )
            # Per-stage queue depths (#848): "queued" = claimable NOW (all prerequisites done);
            # pending rows waiting on an upstream stage are "blocked" - they are not in this
            # queue yet (a document queues for OCR first, downstream stages only after).
            stage_rows = cur.execute(
                "WITH deps(feature, prereq) AS ("
                "  SELECT * FROM unnest(%(dep_features)s::text[], %(dep_prereqs)s::text[])"
                "    AS t(feature, prereq)"
                ") "
                "SELECT f.feature, "
                "COUNT(*) FILTER (WHERE f.status='running') AS running, "
                "COUNT(*) FILTER (WHERE f.status='failed') AS failed, "
                "COUNT(*) FILTER (WHERE f.status='pending' AND NOT EXISTS ("
                "  SELECT 1 FROM deps d WHERE d.feature = f.feature AND NOT EXISTS ("
                "    SELECT 1 FROM document_features p WHERE p.tenant_id = f.tenant_id"
                "      AND p.document_id = f.document_id AND p.feature = d.prereq"
                "      AND p.status = 'done'))) AS queued, "
                "COUNT(*) FILTER (WHERE f.status='pending' AND EXISTS ("
                "  SELECT 1 FROM deps d WHERE d.feature = f.feature AND NOT EXISTS ("
                "    SELECT 1 FROM document_features p WHERE p.tenant_id = f.tenant_id"
                "      AND p.document_id = f.document_id AND p.feature = d.prereq"
                "      AND p.status = 'done'))) AS blocked "
                "FROM document_features f WHERE f.tenant_id=%(tenant)s "
                "GROUP BY f.feature ORDER BY f.feature",
                {
                    "tenant": tenant_id,
                    "dep_features": [d[0] for d in dependencies],
                    "dep_prereqs": [d[1] for d in dependencies],
                },
            ).fetchall()
            documents_failed = self._scalar(
                cur,
                "SELECT COUNT(*) AS n FROM documents WHERE tenant_id=%s AND status = 'failed'",
                tenant_id,
            )
            documents_duplicate = self._scalar(
                cur,
                "SELECT COUNT(*) AS n FROM documents WHERE tenant_id=%s AND status = 'duplicate'",
                tenant_id,
            )
        return StatsSummary(
            documents=documents,
            jobs={row["status"]: int(row["n"]) for row in job_rows},
            entities=entities,
            documents_pending_features=pending_feature_docs,
            documents_processing_features=processing_feature_docs,
            documents_failed=documents_failed,
            documents_duplicate=documents_duplicate,
            stage_queues=[
                StageQueue(
                    feature=row["feature"],
                    queued=int(row["queued"]),
                    running=int(row["running"]),
                    failed=int(row["failed"]),
                    blocked=int(row["blocked"]),
                )
                for row in stage_rows
            ],
        )


# Encoding/markup leftovers that survive tokenization as bare words even after HTML tags are
# stripped (e.g. raw "http://..." URLs, the "aHR" base64 prefix of "http", HTML entities). None are
# meaningful keywords, so they are dropped outright. HTML *tag* names (td/tr/table/...) are removed
# upstream by stripping whole "<...>" spans, which also keeps real prose words like "table".
_MARKUP_NOISE_TERMS: frozenset[str] = frozenset(
    {"http", "https", "www", "ahr", "href", "nbsp", "amp", "quot", "apos", "rsquo", "lsquo"}
)


class PostgresLexicalTermExtractor:
    """``LexicalTermExtractor`` using PostgreSQL full-text lexemes (stopwords removed, stemmed).

    ``to_tsvector(config, text)`` normalizes the document into significant lexemes for the given
    language config; ``unnest`` exposes each lexeme with its positions so we can rank by frequency.

    Noise is filtered out: HTML markup (``<td>``/``<tr>``/``<img src=data:...>`` emitted by some OCR
    engines) is stripped before tokenizing so tag names and embedded blobs never become terms;
    lexemes shorter than 3 chars, those containing digits (codes, postal codes, base64 fragments),
    and a small set of encoding leftovers are dropped.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def extract_terms(
        self, text: str, *, config: str = "simple", limit: int = 200
    ) -> list[ExtractedTerm]:
        if not text.strip():
            return []
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT lexeme, COALESCE(array_length(positions, 1), 1) AS freq "
                "FROM unnest(to_tsvector(%s::regconfig, regexp_replace(%s, '<[^>]+>', ' ', 'g'))) "
                "WHERE length(lexeme) >= 3 AND lexeme !~ '[0-9]' AND lexeme <> ALL(%s) "
                "ORDER BY freq DESC, lexeme ASC LIMIT %s",
                (config, text, list(_MARKUP_NOISE_TERMS), limit),
            ).fetchall()
        return [ExtractedTerm(term=row["lexeme"], frequency=int(row["freq"])) for row in rows]


_FEATURE_COLUMNS = (
    "id, tenant_id, document_id, feature, feature_version, status, attempts, max_attempts, "
    "last_error, last_attempt_at, run_started_at, completed_at, next_attempt_at, "
    "created_at, updated_at, metrics"
)
_FEATURE_COLUMNS_F = ", ".join(f"f.{c}" for c in _FEATURE_COLUMNS.split(", "))


def _row_to_feature(row: dict[str, Any]) -> DocumentFeature:
    # ``metrics`` is jsonb (psycopg returns a dict); old rows / the column default are '{}', which
    # FeatureMetrics validates to all-zeros (backward compatible).
    return DocumentFeature(
        id=row["id"],
        tenant_id=row["tenant_id"],
        document_id=row["document_id"],
        feature=row["feature"],
        feature_version=row["feature_version"],
        status=FeatureStatus(row["status"]),
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        last_error=row["last_error"],
        last_attempt_at=row["last_attempt_at"],
        run_started_at=row["run_started_at"],
        completed_at=row["completed_at"],
        next_attempt_at=row["next_attempt_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        metrics=FeatureMetrics.model_validate(row.get("metrics") or {}),
    )


def _mark_dependents_upstream_failed(
    conn: Any,
    tenant_id: str,
    document_id: str,
    root_feature: str,
    dependencies: Sequence[tuple[str, str]],
) -> None:
    """Fail still-open transitive dependents of a terminally failed feature (#1220).

    Keeps feature badges honest (``failed`` with ``upstream_failed:<feature>`` instead of an
    eternal ``pending``); an explicit retry/group reprocess resets ``attempts`` and status."""
    if not dependencies:
        return
    dep_features = [d[0] for d in dependencies]
    dep_prereqs = [d[1] for d in dependencies]
    reason = f"upstream_failed:{root_feature}: prerequisite {root_feature} failed terminally"
    conn.execute(
        "WITH RECURSIVE deps(feature, prereq) AS ("
        "  SELECT * FROM unnest(%s::text[], %s::text[]) AS t(feature, prereq)"
        "), descendants(feature) AS ("
        "  SELECT d.feature FROM deps d WHERE d.prereq = %s "
        "  UNION "
        "  SELECT d.feature FROM deps d JOIN descendants c ON d.prereq = c.feature"
        ") "
        "UPDATE document_features f SET status='failed', attempts=f.max_attempts, "
        "next_attempt_at=NULL, last_error=%s, updated_at=now() "
        "WHERE f.tenant_id=%s AND f.document_id=%s "
        "AND f.feature IN (SELECT feature FROM descendants) "
        "AND f.status IN ('pending', 'running')",
        (dep_features, dep_prereqs, root_feature, reason[:2000], tenant_id, document_id),
    )


class PostgresFeatureRepository:
    """The document_features ledger (ADR-0009). Claiming is multi-worker safe via SKIP LOCKED."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record_done(
        self, tenant_id: str, document_id: str, feature: str, feature_version: int
    ) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO document_features "
                "(id, tenant_id, document_id, feature, feature_version, status, completed_at) "
                "VALUES (%s, %s, %s, %s, %s, 'done', now()) "
                "ON CONFLICT (tenant_id, document_id, feature) DO UPDATE SET "
                "status='done', feature_version=EXCLUDED.feature_version, completed_at=now(), "
                "last_error=NULL, attempts=0, next_attempt_at=NULL, updated_at=now()",
                (uuid.uuid4().hex, tenant_id, document_id, feature, feature_version),
            )

    def ensure_for_active(self, tenant_id: str, features: list[tuple[str, int]]) -> int:
        affected = 0
        # One transaction so the backfill INSERT + version-bump UPDATE for all features apply
        # together (a crash can't leave the ledger half-reconciled).
        with self._db.connection() as conn, conn.transaction():
            for name, version in features:
                cur = conn.execute(
                    "INSERT INTO document_features "
                    "(id, tenant_id, document_id, feature, feature_version, status) "
                    "SELECT gen_random_uuid()::text, d.tenant_id, d.id, %s, %s, 'pending' "
                    "FROM documents d WHERE d.tenant_id=%s AND d.status='active' "
                    "AND NOT EXISTS (SELECT 1 FROM document_features f "
                    "WHERE f.tenant_id=d.tenant_id AND f.document_id=d.id AND f.feature=%s) "
                    # NOT EXISTS narrows the work, but the ingestion pipeline can insert the same
                    # (doc, feature) inline between the check and this INSERT (separate thread), so
                    # guard the race instead of aborting the whole reconcile pass.
                    "ON CONFLICT (tenant_id, document_id, feature) DO NOTHING",
                    (name, version, tenant_id, name),
                )
                affected += cur.rowcount
                # Version bump: reprocess documents whose completed feature is now stale.
                cur = conn.execute(
                    "UPDATE document_features SET status='pending', feature_version=%s, "
                    "attempts=0, last_error=NULL, next_attempt_at=NULL, last_attempt_at=NULL, "
                    "completed_at=NULL, run_started_at=now(), updated_at=now() "
                    "WHERE tenant_id=%s AND feature=%s AND status='done' AND feature_version < %s",
                    (version, tenant_id, name, version),
                )
                affected += cur.rowcount
            # 'extract' is an inline activation marker (the 'text' badge), not a reconciler
            # processor, so the loop above never seeds it - a document activated by a path that
            # skipped the inline write would silently lack the badge forever. An active document IS
            # extracted by definition, so record extract done for any active doc missing it; the
            # missing badge self-heals on the next reconcile pass. (In staged mode the registered
            # ExtractStage already seeds it, so NOT EXISTS makes this a no-op.)
            cur = conn.execute(
                "INSERT INTO document_features "
                "(id, tenant_id, document_id, feature, feature_version, status, completed_at) "
                "SELECT gen_random_uuid()::text, d.tenant_id, d.id, 'extract', 1, 'done', now() "
                "FROM documents d WHERE d.tenant_id=%s AND d.status='active' "
                "AND NOT EXISTS (SELECT 1 FROM document_features f "
                "WHERE f.tenant_id=d.tenant_id AND f.document_id=d.id AND f.feature='extract') "
                # Guard the same intake-vs-reconciler insert race as above (the pipeline writes the
                # inline 'extract' marker at activation on another thread).
                "ON CONFLICT (tenant_id, document_id, feature) DO NOTHING",
                (tenant_id,),
            )
            affected += cur.rowcount
        return affected

    def seed_for_document(
        self, tenant_id: str, document_id: str, stages: list[tuple[str, int]]
    ) -> int:
        affected = 0
        with self._db.connection() as conn, conn.transaction():
            for name, version in stages:
                cur = conn.execute(
                    "INSERT INTO document_features "
                    "(id, tenant_id, document_id, feature, feature_version, status) "
                    "VALUES (gen_random_uuid()::text, %s, %s, %s, %s, 'pending') "
                    "ON CONFLICT (tenant_id, document_id, feature) DO NOTHING",
                    (tenant_id, document_id, name, version),
                )
                affected += cur.rowcount
        return affected

    def claim_next(
        self,
        tenant_id: str,
        *,
        now: datetime,
        reclaim_before: datetime,
        dependencies: Sequence[tuple[str, str]] = (),
        lane_limits: Mapping[str, int] | None = None,
        lane_groups: Mapping[str, str] | None = None,
        lane_group_limits: Mapping[str, int] | None = None,
        only_features: Sequence[str] | None = None,
    ) -> DocumentFeature | None:
        lane_limits = lane_limits or {}
        lane_groups = lane_groups or {}
        lane_group_limits = lane_group_limits or {}
        params = {
            "tenant": tenant_id,
            "now": now,
            "reclaim_before": reclaim_before,
            "dep_features": [d[0] for d in dependencies],
            "dep_prereqs": [d[1] for d in dependencies],
            "lane_features": list(lane_limits),
            "lane_maxes": list(lane_limits.values()),
            "group_features": list(lane_groups),
            "group_names": list(lane_groups.values()),
            "gcap_names": list(lane_group_limits),
            "gcap_maxes": list(lane_group_limits.values()),
            "only_features": list(only_features) if only_features else [],
        }
        with self._db.connection() as conn:
            # Serialize claims per tenant on a session advisory lock: autocommit gives every
            # statement its own snapshot, so without it near-simultaneous claims all count
            # 'running' rows before anyone's mark commits and the lane caps leak (prod 2026-10-25:
            # five extract claims in 9ms with a lane of 2). Claims are millisecond-cheap, so
            # serialization costs nothing. Session (not xact) lock because connections are
            # autocommit; unlocked in finally before the connection returns to the pool.
            conn.execute("SELECT pg_advisory_lock(hashtext(%s))", (f"feature-claim:{tenant_id}",))
            try:
                # Crash-bound the reclaim loop first: a 'running' row that was never marked
                # done/failed means the worker process died mid-attempt (SIGKILL/OOM - no handler
                # runs). Reclaiming such rows unconditionally retries them forever (2026-10-25:
                # 585 attempts on gliner-relex relations). Once attempts hit max_attempts, fail
                # the row so it surfaces as 'Needs attention' instead of spinning invisibly.
                cur = conn.cursor(row_factory=dict_row)
                crashed = cur.execute(
                    "WITH crashed AS ("
                    "  UPDATE document_features SET status='failed', "
                    "  last_error='attempts exhausted: never ran to completion "
                    "(likely crashed/OOM)'"
                    ", next_attempt_at=NULL, updated_at=now() "
                    "  WHERE tenant_id=%(tenant)s AND status='running' "
                    "  AND attempts >= max_attempts AND last_attempt_at < %(reclaim_before)s"
                    "  RETURNING tenant_id, document_id, feature"
                    ") SELECT tenant_id, document_id, feature FROM crashed",
                    params,
                ).fetchall()
                for dead in crashed:
                    _mark_dependents_upstream_failed(
                        conn,
                        dead["tenant_id"],
                        dead["document_id"],
                        dead["feature"],
                        dependencies,
                    )
                row = cur.execute(
                    # ``deps`` is the (feature, prerequisite) edge set. A row is only claimable
                    # when none of its prerequisites is still missing a 'done' row on the same
                    # document - so a stage waits for its inputs. Empty deps means no gating
                    # (backward compatible).
                    "WITH deps(feature, prereq) AS ("
                    "  SELECT * FROM unnest(%(dep_features)s::text[], %(dep_prereqs)s::text[])"
                    "    AS t(feature, prereq)"
                    "), lanes(feature, lim) AS ("
                    "  SELECT * FROM unnest(%(lane_features)s::text[], %(lane_maxes)s::int[])"
                    "), groups(feature, grp) AS ("
                    "  SELECT * FROM unnest(%(group_features)s::text[], %(group_names)s::text[])"
                    "), gcaps(grp, lim) AS ("
                    "  SELECT * FROM unnest(%(gcap_names)s::text[], %(gcap_maxes)s::int[])"
                    "), due AS ("
                    "  SELECT f.id FROM document_features f WHERE f.tenant_id=%(tenant)s AND "
                    # Never claim features for documents already failed/closed: their processors
                    # no-op and the reconciler would mark no-op runs 'done' (#911).
                    "EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id=f.tenant_id "
                    "AND d.id=f.document_id AND d.status IN ('processing', 'active')) AND ("
                    "    (f.status='pending' AND f.attempts < f.max_attempts)"
                    "    OR (f.status='failed' AND f.attempts < f.max_attempts "
                    "        AND (f.next_attempt_at IS NULL OR f.next_attempt_at <= %(now)s))"
                    "    OR (f.status='running' AND f.attempts < f.max_attempts "
                    "        AND f.last_attempt_at < %(reclaim_before)s))"
                    "  AND (cardinality(%(only_features)s::text[]) = 0 "
                    "       OR f.feature = ANY(%(only_features)s::text[]))"
                    # Lane gating (#848): each stage is its own queue with its own WIP limit; a full
                    # lane blocks only that feature, never the others.
                    "  AND (SELECT count(*) FROM document_features r WHERE r.tenant_id=f.tenant_id "
                    "       AND r.feature=f.feature AND r.status='running')"
                    "       < COALESCE((SELECT lim FROM lanes WHERE lanes.feature=f.feature),"
                    "                  2147483647)"
                    # Shared group budget (e.g. all LLM-backed features share one 'llm' cap bounding
                    # external API concurrency); rows without a group are uncapped here.
                    "  AND COALESCE((SELECT count(*) FROM document_features r JOIN groups g0"
                    "       ON g0.feature=r.feature"
                    "       WHERE r.tenant_id=f.tenant_id AND r.status='running'"
                    "       AND g0.grp = (SELECT grp FROM groups WHERE "
                    "       groups.feature=f.feature)), 0)"
                    "       < COALESCE((SELECT lim FROM gcaps WHERE gcaps.grp ="
                    "           (SELECT grp FROM groups WHERE "
                    "           groups.feature=f.feature)), 2147483647)"
                    "  AND NOT EXISTS ("
                    "    SELECT 1 FROM deps d WHERE d.feature = f.feature AND NOT EXISTS ("
                    "      SELECT 1 FROM document_features p WHERE p.tenant_id = f.tenant_id"
                    "        AND p.document_id = f.document_id AND p.feature = d.prereq"
                    "        AND p.status = 'done'))"
                    # Prerequisite stages first: a row whose feature other rows depend on
                    # (extract for every enrichment stage) unblocks the most downstream work.
                    # Strict FIFO parked a fresh document's extract behind the whole older backlog,
                    # idling OCR (2026-10-25).
                    "  ORDER BY (EXISTS (SELECT 1 FROM deps dp WHERE dp.prereq = f.feature)) DESC, "
                    "  f.created_at FOR UPDATE SKIP LOCKED LIMIT 1) "
                    "UPDATE document_features f SET status='running', attempts=f.attempts+1, "
                    "last_attempt_at=%(now)s, updated_at=now() FROM due WHERE f.id=due.id "
                    f"RETURNING {_FEATURE_COLUMNS_F}",
                    params,
                ).fetchone()
            finally:
                conn.execute(
                    "SELECT pg_advisory_unlock(hashtext(%s))", (f"feature-claim:{tenant_id}",)
                )
        return _row_to_feature(row) if row else None

    def mark_done(
        self,
        feature_id: str,
        *,
        feature_version: int,
        metrics: FeatureMetrics | None = None,
        expected_attempts: int | None = None,
    ) -> bool:
        # When metrics are supplied, persist them onto the row (jsonb); otherwise leave the column
        # as-is so a re-run without measurement doesn't clobber a prior measurement.
        fence = " AND f.status='running' AND f.attempts=%s" if expected_attempts is not None else ""
        extra: tuple[Any, ...] = () if expected_attempts is None else (expected_attempts,)
        with self._db.connection() as conn:
            if metrics is None:
                cur = conn.execute(
                    "UPDATE document_features f SET status='done', feature_version=%s, "
                    "completed_at=now(), last_error=NULL, updated_at=now() WHERE f.id=%s"
                    " AND EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id=f.tenant_id "
                    "AND d.id=f.document_id AND d.status IN ('processing', 'active'))" + fence,
                    (feature_version, feature_id) + extra,
                )
            else:
                cur = conn.execute(
                    "UPDATE document_features f SET status='done', feature_version=%s, "
                    "completed_at=now(), last_error=NULL, metrics=%s, "
                    "updated_at=now() WHERE f.id=%s"
                    " AND EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id=f.tenant_id "
                    "AND d.id=f.document_id AND d.status IN ('processing', 'active'))" + fence,
                    (feature_version, Json(metrics.model_dump()), feature_id) + extra,
                )
            return cur.rowcount > 0

    def feature_counts_for_documents(
        self, tenant_id: str, document_ids: list[str]
    ) -> dict[str, tuple[int, int]]:
        """(done, failed) feature counts per document for the list tooltip, in ONE batched GROUP BY
        over the page's ids (never per-row). Documents with no rows are absent from the map."""
        if not document_ids:
            return {}
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT document_id, "
                "COUNT(*) FILTER (WHERE status='done') AS done, "
                "COUNT(*) FILTER (WHERE status='failed') AS failed "
                "FROM document_features WHERE tenant_id=%s AND document_id = ANY(%s) "
                "GROUP BY document_id",
                (tenant_id, list(document_ids)),
            ).fetchall()
        return {r["document_id"]: (int(r["done"]), int(r["failed"])) for r in rows}

    def mark_failed(
        self,
        feature_id: str,
        *,
        error: str,
        next_attempt_at: datetime,
        terminal: bool = False,
        expected_attempts: int | None = None,
        dependencies: Sequence[tuple[str, str]] = (),
    ) -> bool:
        fence = " AND f.status='running' AND f.attempts=%s" if expected_attempts is not None else ""
        extra: tuple[Any, ...] = () if expected_attempts is None else (expected_attempts,)
        with self._db.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "UPDATE document_features f SET status='failed', last_error=%s, "
                "attempts=CASE WHEN %s THEN max_attempts ELSE f.attempts END, "
                "next_attempt_at=CASE WHEN %s OR f.attempts >= f.max_attempts THEN NULL "
                "ELSE %s END, updated_at=now() WHERE f.id=%s"
                " AND EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id=f.tenant_id "
                "AND d.id=f.document_id AND d.status IN ('processing', 'active'))"
                + fence
                + " RETURNING f.tenant_id, f.document_id, f.feature, f.attempts, f.max_attempts",
                (error[:2000], terminal, terminal, next_attempt_at, feature_id) + extra,
            ).fetchone()
            if row is None:
                return False
            if row["attempts"] >= row["max_attempts"] and dependencies:
                _mark_dependents_upstream_failed(
                    conn,
                    row["tenant_id"],
                    row["document_id"],
                    row["feature"],
                    dependencies,
                )
            return True

    def heartbeat(
        self, feature_id: str, *, expected_attempts: int, at: datetime | None = None
    ) -> bool:
        with self._db.connection() as conn:
            cur = conn.execute(
                "UPDATE document_features SET last_attempt_at=COALESCE(%s, now()), "
                "updated_at=now() WHERE id=%s AND status='running' AND attempts=%s",
                (at, feature_id, expected_attempts),
            )
            return cur.rowcount > 0

    def list_for_document(self, tenant_id: str, document_id: str) -> list[DocumentFeature]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_FEATURE_COLUMNS} FROM document_features "
                "WHERE tenant_id=%s AND document_id=%s ORDER BY feature",
                (tenant_id, document_id),
            ).fetchall()
        return [_row_to_feature(row) for row in rows]

    def list_for_tenant(self, tenant_id: str, *, limit: int = 2000) -> list[DocumentFeature]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_FEATURE_COLUMNS} FROM document_features WHERE tenant_id=%s "
                "ORDER BY document_id, feature LIMIT %s",
                (tenant_id, limit),
            ).fetchall()
        return [_row_to_feature(row) for row in rows]

    def documents_with_open_features(self, tenant_id: str) -> set[str]:
        with self._db.connection() as conn:
            cur = conn.cursor()
            rows = cur.execute(
                "SELECT DISTINCT document_id FROM document_features "
                "WHERE tenant_id=%s AND status IN ('pending', 'running')",
                (tenant_id,),
            ).fetchall()
        return {str(r[0]) for r in rows}

    def list_for_documents(self, tenant_id: str, document_ids: list[str]) -> list[DocumentFeature]:
        if not document_ids:
            return []
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_FEATURE_COLUMNS} FROM document_features "
                "WHERE tenant_id=%s AND document_id = ANY(%s) ORDER BY document_id, feature",
                (tenant_id, list(document_ids)),
            ).fetchall()
        return [_row_to_feature(row) for row in rows]

    def reset(self, tenant_id: str, document_id: str, feature: str) -> bool:
        with self._db.connection() as conn:
            cur = conn.execute(
                "UPDATE document_features f SET status='pending', attempts=0, last_error=NULL, "
                "next_attempt_at=NULL, last_attempt_at=NULL, completed_at=NULL, "
                "run_started_at=now(), updated_at=now() "
                "WHERE f.tenant_id=%s AND f.document_id=%s AND f.feature=%s "
                "AND f.status <> 'running' AND "  # running attempts finish (or reclaim) first
                "EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id=f.tenant_id "
                "AND d.id=f.document_id AND d.status IN ('processing', 'active'))",
                (tenant_id, document_id, feature),
            )
            return cur.rowcount > 0

    def requeue_running(self, tenant_id: str, *, reclaim_before: datetime) -> int:
        # Only lease-expired rows with remaining attempts: a fresh lease may belong to a live
        # worker from an overlapping rolling restart (#1220). Attempts are kept (the attempt
        # counted); clearing last_attempt_at + status lets claim_next pick it up immediately.
        with self._db.connection() as conn:
            cur = conn.execute(
                "UPDATE document_features SET status='pending', last_attempt_at=NULL, "
                "updated_at=now() WHERE tenant_id=%s AND status='running' "
                "AND attempts < max_attempts AND (last_attempt_at < %s OR last_attempt_at IS NULL)",
                (tenant_id, reclaim_before),
            )
            return cur.rowcount


_CAT_COLUMNS = "id, tenant_id, name, normalized, status, created_at"


def _row_to_category(row: dict[str, Any]) -> Category:
    return Category(
        id=row["id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        normalized=row["normalized"],
        status=row["status"],
        created_at=row["created_at"],
    )


class PostgresDocumentNoteRepository:
    """``DocumentNoteRepository`` on PostgreSQL (#736): immutable, timestamped notes."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add_note(self, note: DocumentNote, *, embedding: Sequence[float] | None = None) -> None:
        vec_literal = to_vector_literal(list(embedding)) if embedding is not None else None
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO document_notes (id, tenant_id, document_id, author_id, author_email, "
                "body, created_at, embedding) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector)",
                (
                    note.id,
                    note.tenant_id,
                    note.document_id,
                    note.author_id,
                    note.author_email,
                    note.body,
                    note.created_at,
                    vec_literal,
                ),
            )

    def list_for_document(
        self, tenant_id: str, document_id: str, *, limit: int = 100
    ) -> list[DocumentNote]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, tenant_id, document_id, author_id, author_email, body, created_at "
                "FROM document_notes WHERE tenant_id=%s AND document_id=%s "
                "ORDER BY created_at DESC, id DESC LIMIT %s",
                (tenant_id, document_id, limit),
            ).fetchall()
        return [_row_to_note(r) for r in rows]

    def get_note(self, tenant_id: str, note_id: str) -> DocumentNote | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id, tenant_id, document_id, author_id, author_email, body, created_at "
                "FROM document_notes WHERE tenant_id=%s AND id=%s",
                (tenant_id, note_id),
            ).fetchone()
        return _row_to_note(row) if row else None

    def delete_note(self, tenant_id: str, note_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM document_notes WHERE tenant_id=%s AND id=%s", (tenant_id, note_id)
            )


_MANUAL_LINK_SELECT = (
    "SELECT e.id, e.predicate, e.src_entity_id AS person_id, e.dst_entity_id AS vehicle_id, "
    "COALESCE(NULLIF(p.display_name, ''), p.normalized_value) AS person_label, "
    "COALESCE(NULLIF(v.display_name, ''), v.normalized_value) AS vehicle_label, "
    "v.metadata->>'license_plate' AS plate, v.metadata->>'vin' AS vin "
    "FROM kg_edges e "
    "JOIN kg_entities p ON p.id = e.src_entity_id AND p.tenant_id = e.tenant_id "
    "JOIN kg_entities v ON v.id = e.dst_entity_id AND v.tenant_id = e.tenant_id "
)


def _row_to_manual_doc_link(row: dict[str, Any], document_id: str) -> DocumentKgLink:
    pred = str(row["predicate"])
    return DocumentKgLink(
        id=str(row["id"]),
        document_id=document_id,
        person_id=str(row["person_id"]),
        person_label=str(row["person_label"]),
        vehicle_id=str(row["vehicle_id"]),
        vehicle_label=str(row["vehicle_label"]),
        plate=str(row["plate"] or ""),
        vin=str(row["vin"]) if row["vin"] else None,
        predicate=pred,
        predicate_label=MANUAL_DOC_PREDICATES.get(pred, pred.lower()),
    )


def _row_to_note(row: dict[str, Any]) -> DocumentNote:
    return DocumentNote(
        id=row["id"],
        tenant_id=row["tenant_id"],
        document_id=row["document_id"],
        author_id=row["author_id"],
        author_email=row["author_email"],
        body=row["body"],
        created_at=row["created_at"],
    )


def _row_to_tag(row: dict[str, Any]) -> Tag:
    return Tag(
        id=row["id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        normalized=row["normalized"],
        description=row["description"],
        color=row["color"],
        status=row["status"],
        merged_into=row["merged_into"],
        scope=row["scope"],
        owner_user_id=row["owner_user_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


_TAG_COLUMNS = (
    "id, tenant_id, name, normalized, description, color, status, merged_into, scope, "
    "owner_user_id, created_at, updated_at"
)


def _token_jaccard(a: str, b: str) -> float:
    """Token-set Jaccard similarity over normalized keys: 'rome trip' == 'trip rome' (1.0)."""
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


class PostgresTagRepository:
    """``TagRepository`` on PostgreSQL (epic #543, #544): manual, tenant-level tags."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create_tag(self, tag: Tag) -> None:
        with self._db.connection() as conn:
            conn.execute(
                f"INSERT INTO tags ({_TAG_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, "
                "%s, %s, %s)",
                (
                    tag.id,
                    tag.tenant_id,
                    tag.name,
                    tag.normalized,
                    tag.description,
                    tag.color,
                    tag.status,
                    tag.merged_into,
                    tag.scope,
                    tag.owner_user_id,
                    tag.created_at,
                    tag.updated_at or tag.created_at,
                ),
            )

    def get_tag(self, tenant_id: str, tag_id: str) -> Tag | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                f"SELECT {_TAG_COLUMNS} FROM tags WHERE tenant_id=%s AND id=%s",
                (tenant_id, tag_id),
            ).fetchone()
        return _row_to_tag(row) if row else None

    def find_by_normalized(self, tenant_id: str, normalized: str) -> Tag | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                f"SELECT {_TAG_COLUMNS} FROM tags WHERE tenant_id=%s AND normalized=%s "
                "AND status='active'",
                (tenant_id, normalized),
            ).fetchone()
        return _row_to_tag(row) if row else None

    def list_tags(self, tenant_id: str, *, status: str = "active") -> list[Tag]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_TAG_COLUMNS} FROM tags WHERE tenant_id=%s AND status=%s ORDER BY name",
                (tenant_id, status),
            ).fetchall()
        return [_row_to_tag(r) for r in rows]

    def update_tag(
        self,
        tenant_id: str,
        tag_id: str,
        *,
        name: str | None = None,
        normalized: str | None = None,
        description: str | None = None,
        color: str | None = None,
    ) -> Tag | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                f"UPDATE tags SET name=COALESCE(%s, name), "
                "normalized=COALESCE(%s, normalized), "
                "description=COALESCE(%s, description), color=COALESCE(%s, color), "
                f"updated_at=now() WHERE tenant_id=%s AND id=%s RETURNING {_TAG_COLUMNS}",
                (name, normalized, description, color, tenant_id, tag_id),
            ).fetchone()
        return _row_to_tag(row) if row else None

    def set_tag_status(
        self, tenant_id: str, tag_id: str, status: str, *, merged_into: str | None = None
    ) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE tags SET status=%s, merged_into=%s, updated_at=now() "
                "WHERE tenant_id=%s AND id=%s",
                (status, merged_into, tenant_id, tag_id),
            )

    def delete_tag(self, tenant_id: str, tag_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM document_tags WHERE tenant_id=%s AND tag_id=%s", (tenant_id, tag_id)
            )
            conn.execute("DELETE FROM tags WHERE tenant_id=%s AND id=%s", (tenant_id, tag_id))

    def find_similar(self, tenant_id: str, normalized: str, *, limit: int = 3) -> list[Tag]:
        # ~100 active tags max: scoring in Python keeps the InMemory parity exact.
        candidates = self.list_tags(tenant_id)
        scored = sorted(
            ((t, _token_jaccard(normalized, t.normalized)) for t in candidates),
            key=lambda kv: kv[1],
            reverse=True,
        )
        return [t for t, score in scored[:limit] if score >= 0.6]

    def merge_into(self, tenant_id: str, loser_id: str, survivor_id: str) -> int:
        with self._db.connection() as conn, conn.transaction():
            count_row = conn.execute(
                "SELECT COUNT(DISTINCT document_id) FROM document_tags "
                "WHERE tenant_id=%s AND tag_id=%s",
                (tenant_id, loser_id),
            ).fetchone()
            moved = int(count_row[0]) if count_row else 0
            # Repoint the loser's links to the survivor; the PK de-dupes docs carrying both.
            conn.execute(
                "INSERT INTO document_tags (tenant_id, document_id, tag_id) "
                "SELECT tenant_id, document_id, %s FROM document_tags "
                "WHERE tenant_id=%s AND tag_id=%s ON CONFLICT DO NOTHING",
                (survivor_id, tenant_id, loser_id),
            )
            conn.execute(
                "DELETE FROM document_tags WHERE tenant_id=%s AND tag_id=%s",
                (tenant_id, loser_id),
            )
            conn.execute(
                "UPDATE tags SET status='merged', merged_into=%s, updated_at=now() "
                "WHERE tenant_id=%s AND id=%s",
                (survivor_id, tenant_id, loser_id),
            )
        return moved

    def link(self, tenant_id: str, document_id: str, tag_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO document_tags (tenant_id, document_id, tag_id) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING",
                (tenant_id, document_id, tag_id),
            )

    def unlink(self, tenant_id: str, document_id: str, tag_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM document_tags WHERE tenant_id=%s AND document_id=%s AND tag_id=%s",
                (tenant_id, document_id, tag_id),
            )

    def list_for_document(self, tenant_id: str, document_id: str) -> list[Tag]:
        cols = ", ".join(f"t.{c}" for c in _TAG_COLUMNS.split(", "))
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {cols} FROM tags t JOIN document_tags dt ON dt.tag_id = t.id "
                "WHERE dt.tenant_id=%s AND dt.document_id=%s ORDER BY t.name",
                (tenant_id, document_id),
            ).fetchall()
        return [_row_to_tag(r) for r in rows]

    def count_for_documents(self, tenant_id: str, document_ids: list[str]) -> dict[str, int]:
        if not document_ids:
            return {}
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT document_id, COUNT(*) AS n FROM document_tags "
                "WHERE tenant_id=%s AND document_id = ANY(%s) GROUP BY document_id",
                (tenant_id, list(document_ids)),
            ).fetchall()
        return {r["document_id"]: int(r["n"]) for r in rows}

    def tags_for_documents(self, tenant_id: str, document_ids: list[str]) -> dict[str, list[Tag]]:
        if not document_ids:
            return {}
        cols = ", ".join(f"t.{c}" for c in _TAG_COLUMNS.split(", "))
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT dt.document_id, {cols} FROM document_tags dt "
                "JOIN tags t ON t.id = dt.tag_id "
                "WHERE dt.tenant_id=%s AND dt.document_id = ANY(%s) ORDER BY t.name",
                (tenant_id, list(document_ids)),
            ).fetchall()
        result: dict[str, list[Tag]] = {}
        for r in rows:
            result.setdefault(r["document_id"], []).append(_row_to_tag(r))
        return result

    def document_count(self, tenant_id: str, tag_id: str) -> int:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM document_tags WHERE tenant_id=%s AND tag_id=%s",
                (tenant_id, tag_id),
            ).fetchone()
        return int(row[0]) if row else 0

    def tag_counts(self, tenant_id: str) -> dict[str, int]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT tag_id, COUNT(*) AS n FROM document_tags WHERE tenant_id=%s "
                "GROUP BY tag_id",
                (tenant_id,),
            ).fetchall()
        return {r["tag_id"]: int(r["n"]) for r in rows}


class PostgresCategoryRepository:
    """``CategoryRepository`` backed by PostgreSQL. Tenant-scoped; caps enforced by DB triggers."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _one(self, sql: str, params: tuple[Any, ...]) -> Category | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(sql, params).fetchone()
        return _row_to_category(row) if row else None

    def list_active(self, tenant_id: str) -> list[Category]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_CAT_COLUMNS} FROM categories "
                "WHERE tenant_id=%s AND status='active' ORDER BY name",
                (tenant_id,),
            ).fetchall()
        return [_row_to_category(r) for r in rows]

    def find_by_normalized(self, tenant_id: str, normalized: str) -> Category | None:
        return self._one(
            f"SELECT {_CAT_COLUMNS} FROM categories "
            "WHERE tenant_id=%s AND normalized=%s AND status='active'",
            (tenant_id, normalized),
        )

    def find_similar(
        self, tenant_id: str, normalized: str, *, threshold: float = 0.70
    ) -> Category | None:
        return self._one(
            f"SELECT {_CAT_COLUMNS} FROM categories "
            "WHERE tenant_id=%s AND status='active' AND similarity(normalized, %s) >= %s "
            "ORDER BY similarity(normalized, %s) DESC LIMIT 1",
            (tenant_id, normalized, threshold, normalized),
        )

    def find_nearest(self, tenant_id: str, normalized: str) -> Category | None:
        return self._one(
            f"SELECT {_CAT_COLUMNS} FROM categories WHERE tenant_id=%s AND status='active' "
            "ORDER BY similarity(normalized, %s) DESC LIMIT 1",
            (tenant_id, normalized),
        )

    def active_count(self, tenant_id: str) -> int:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT count(*) AS n FROM categories WHERE tenant_id=%s AND status='active'",
                (tenant_id,),
            ).fetchone()
        return int(row["n"]) if row else 0

    def create(self, tenant_id: str, name: str, normalized: str) -> Category | None:
        category_id = uuid.uuid4().hex
        try:
            with self._db.connection() as conn:
                cur = conn.cursor(row_factory=dict_row)
                row = cur.execute(
                    f"INSERT INTO categories (id, tenant_id, name, normalized, status) "
                    f"VALUES (%s, %s, %s, %s, 'active') "
                    f"ON CONFLICT (tenant_id, normalized) DO NOTHING RETURNING {_CAT_COLUMNS}",
                    (category_id, tenant_id, name, normalized),
                ).fetchone()
        except pg_errors.CheckViolation:
            return None  # tenant hit the 50-category cap (rare race)
        if row:
            return _row_to_category(row)
        return self.find_by_normalized(tenant_id, normalized)  # lost the create race -> existing

    def set_document_categories(
        self, tenant_id: str, document_id: str, category_ids: list[str]
    ) -> None:
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM document_category_links WHERE tenant_id=%s AND document_id=%s",
                (tenant_id, document_id),
            )
            for rank, category_id in enumerate(category_ids):
                conn.execute(
                    "INSERT INTO document_category_links "
                    "(tenant_id, document_id, category_id, rank) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (tenant_id, document_id, category_id, rank),
                )

    def list_for_document(self, tenant_id: str, document_id: str) -> list[Category]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {', '.join('c.' + c for c in _CAT_COLUMNS.split(', '))} FROM categories c "
                "JOIN document_category_links l ON l.category_id = c.id "
                "WHERE l.tenant_id=%s AND l.document_id=%s ORDER BY l.rank, c.name",
                (tenant_id, document_id),
            ).fetchall()
        return [_row_to_category(r) for r in rows]

    def list_summary(self, tenant_id: str) -> list[CategorySummary]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT c.name AS name, count(l.document_id) AS dc FROM categories c "
                "LEFT JOIN document_category_links l "
                "ON l.category_id = c.id AND l.tenant_id = c.tenant_id "
                "WHERE c.tenant_id=%s AND c.status='active' "
                "GROUP BY c.name ORDER BY dc DESC, c.name",
                (tenant_id,),
            ).fetchall()
        return [CategorySummary(name=r["name"], document_count=int(r["dc"])) for r in rows]

    def documents_for_category(
        self, tenant_id: str, name: str, *, limit: int = 50, offset: int = 0
    ) -> list[Document]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_DOC_COLUMNS_D} FROM documents d "
                "JOIN document_category_links l "
                "ON l.document_id = d.id AND l.tenant_id = d.tenant_id "
                "JOIN categories c ON c.id = l.category_id "
                "WHERE d.tenant_id=%s AND c.name=%s AND c.status='active' "
                "ORDER BY d.created_at DESC LIMIT %s OFFSET %s",
                (tenant_id, name, limit, offset),
            ).fetchall()
        return [_row_to_document(row) for row in rows]

    def primary_categories(self, tenant_id: str, document_ids: list[str]) -> dict[str, str]:
        if not document_ids:
            return {}
        # Pick each document's lowest-rank category (rank 0 = classifier's primary intent).
        # Name is the tiebreak for backfilled rows that share rank 0.
        with self._db.connection() as conn:
            rows = conn.execute(
                "WITH ranked AS ("
                "  SELECT l.document_id, c.name, row_number() OVER ("
                "    PARTITION BY l.document_id ORDER BY l.rank ASC, c.name ASC) AS rn "
                "  FROM document_category_links l "
                "  JOIN categories c ON c.id = l.category_id AND c.status='active' "
                "  WHERE l.tenant_id=%s AND l.document_id = ANY(%s)"
                ") SELECT document_id, name FROM ranked WHERE rn = 1",
                (tenant_id, list(document_ids)),
            ).fetchall()
        return {r[0]: r[1] for r in rows}

    def category_co_occurrence(self, tenant_id: str) -> list[CategoryCoOccurrence]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT a.category_id AS a_id, ca.name AS a_name, "
                "b.category_id AS b_id, cb.name AS b_name, "
                "count(DISTINCT a.document_id) AS shared "
                "FROM document_category_links a "
                "JOIN document_category_links b "
                "ON a.tenant_id = b.tenant_id "
                "AND a.document_id = b.document_id "
                "AND a.category_id < b.category_id "
                "JOIN categories ca ON ca.id = a.category_id AND ca.status = 'active' "
                "JOIN categories cb ON cb.id = b.category_id AND cb.status = 'active' "
                "WHERE a.tenant_id = %s "
                "GROUP BY a.category_id, ca.name, b.category_id, cb.name "
                "HAVING count(DISTINCT a.document_id) > 0 "
                "ORDER BY count(DISTINCT a.document_id) DESC, ca.name, cb.name",
                (tenant_id,),
            ).fetchall()
        return [
            CategoryCoOccurrence(
                a_id=r["a_id"],
                a_name=r["a_name"],
                b_id=r["b_id"],
                b_name=r["b_name"],
                count=int(r["shared"]),
            )
            for r in rows
        ]


_REC_COLUMNS = (
    "id, tenant_id, document_id, record_type, source_page, raw_text, occurred_on, amount_minor, "
    "currency, direction, merchant_raw, merchant_normalized, description, account_label, confidence"
)


def _row_to_record(row: dict[str, Any]) -> ExtractedRecord:
    return ExtractedRecord(
        id=row["id"],
        tenant_id=row["tenant_id"],
        document_id=row["document_id"],
        record_type=row["record_type"],
        source_page=row["source_page"],
        raw_text=row["raw_text"],
        occurred_on=row["occurred_on"],
        amount_minor=row["amount_minor"],
        currency=row["currency"].strip() if row["currency"] else None,
        direction=row["direction"],
        merchant_raw=row["merchant_raw"],
        merchant_normalized=row["merchant_normalized"],
        description=row["description"],
        account_label=row["account_label"],
        confidence=row["confidence"],
    )


class PostgresRecordRepository:
    """``RecordRepository`` backed by PostgreSQL. Tenant-scoped; idempotent per-document replace."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def replace_for_document(
        self, tenant_id: str, document_id: str, records: list[ExtractedRecord]
    ) -> None:
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "DELETE FROM extracted_records WHERE tenant_id=%s AND document_id=%s",
                (tenant_id, document_id),
            )
            for r in records:
                conn.execute(
                    f"INSERT INTO extracted_records ({_REC_COLUMNS}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        r.id,
                        r.tenant_id,
                        r.document_id,
                        r.record_type,
                        r.source_page,
                        r.raw_text,
                        r.occurred_on,
                        r.amount_minor,
                        r.currency,
                        r.direction,
                        r.merchant_raw,
                        r.merchant_normalized,
                        r.description,
                        r.account_label,
                        r.confidence,
                    ),
                )

    def list_for_document(self, tenant_id: str, document_id: str) -> list[ExtractedRecord]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {_REC_COLUMNS} FROM extracted_records "
                "WHERE tenant_id=%s AND document_id=%s ORDER BY occurred_on NULLS LAST, id",
                (tenant_id, document_id),
            ).fetchall()
        return [_row_to_record(r) for r in rows]

    def list_for_document_page(
        self, tenant_id: str, document_id: str, *, limit: int, offset: int
    ) -> tuple[list[ExtractedRecord], int]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            total = cur.execute(
                "SELECT COUNT(*) AS n FROM extracted_records WHERE tenant_id=%s AND document_id=%s",
                (tenant_id, document_id),
            ).fetchone()
            rows = cur.execute(
                f"SELECT {_REC_COLUMNS} FROM extracted_records "
                "WHERE tenant_id=%s AND document_id=%s "
                "ORDER BY occurred_on ASC NULLS LAST, id LIMIT %s OFFSET %s",
                (tenant_id, document_id, limit, offset),
            ).fetchall()
        return [_row_to_record(r) for r in rows], (total["n"] if total else 0)

    def record_summary(self, tenant_id: str, document_id: str) -> DocumentRecordSummary:
        # All queries are scoped to one document and served by idx_records_tenant_doc; the per-doc
        # slice is small, so these GROUP BYs are cheap enough to run eagerly on the detail card.
        scope = "WHERE tenant_id=%s AND document_id=%s"
        args = (tenant_id, document_id)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            # Totals, date range, and confidence buckets in one pass. NULL confidence = unscored.
            agg = cur.execute(
                "SELECT COUNT(*) AS total, MIN(occurred_on) AS dmin, MAX(occurred_on) AS dmax, "
                "COUNT(*) FILTER (WHERE confidence >= %s) AS c_high, "
                "COUNT(*) FILTER (WHERE confidence >= %s AND confidence < %s) AS c_med, "
                "COUNT(*) FILTER (WHERE confidence < %s) AS c_low, "
                "COUNT(*) FILTER (WHERE confidence IS NULL) AS c_unscored "
                f"FROM extracted_records {scope}",
                (CONFIDENCE_HIGH, CONFIDENCE_MEDIUM, CONFIDENCE_HIGH, CONFIDENCE_MEDIUM, *args),
            ).fetchone()
            cur_rows = cur.execute(
                "SELECT currency, "
                "COALESCE(SUM(amount_minor) FILTER (WHERE direction='debit'), 0) AS debit_minor, "
                "COALESCE(SUM(amount_minor) FILTER (WHERE direction='credit'), 0) AS credit_minor, "
                f"COUNT(*) AS cnt FROM extracted_records {scope} "
                "GROUP BY currency ORDER BY cnt DESC, currency",
                args,
            ).fetchall()
            type_rows = cur.execute(
                f"SELECT record_type, COUNT(*) AS cnt FROM extracted_records {scope} "
                "GROUP BY record_type ORDER BY cnt DESC, record_type",
                args,
            ).fetchall()
            merch_rows = cur.execute(
                "SELECT merchant_normalized, currency, COUNT(*) AS cnt, "
                f"COALESCE(SUM(amount_minor), 0) AS total_minor FROM extracted_records {scope} "
                "AND merchant_normalized IS NOT NULL "
                "GROUP BY merchant_normalized, currency "
                "ORDER BY cnt DESC, merchant_normalized LIMIT 5",
                args,
            ).fetchall()

        if not agg or agg["total"] == 0:
            return DocumentRecordSummary()
        buckets = ConfidenceBuckets(
            high=agg["c_high"], medium=agg["c_med"], low=agg["c_low"], unscored=agg["c_unscored"]
        )
        return DocumentRecordSummary(
            total=agg["total"],
            by_currency=[
                RecordCurrencyRollup(
                    currency=(r["currency"].strip() if r["currency"] else None),
                    debit_minor=int(r["debit_minor"]),
                    credit_minor=int(r["credit_minor"]),
                    count=r["cnt"],
                )
                for r in cur_rows
            ],
            by_type=[
                RecordTypeCount(record_type=r["record_type"], count=r["cnt"]) for r in type_rows
            ],
            date_from=agg["dmin"],
            date_to=agg["dmax"],
            top_merchants=[
                MerchantRollup(
                    merchant=r["merchant_normalized"],
                    currency=(r["currency"].strip() if r["currency"] else None),
                    count=r["cnt"],
                    total_minor=int(r["total_minor"]),
                )
                for r in merch_rows
            ],
            confidence=buckets,
            low_confidence_count=buckets.low,
        )

    def aggregate(self, tenant_id: str, intent: AggregationIntent) -> AggregationResult:
        # Build a parameterized WHERE from the typed intent (never string-interpolated user input).
        where = ["tenant_id = %s"]
        params: list[Any] = [tenant_id]
        if intent.record_type:
            where.append("record_type = %s")
            params.append(intent.record_type)
        if intent.direction:
            where.append("direction = %s")
            params.append(intent.direction)
        if intent.currency:
            where.append("currency = %s")
            params.append(intent.currency)
        if intent.date_from:
            where.append("occurred_on >= %s")
            params.append(intent.date_from)
        if intent.date_to:
            where.append("occurred_on <= %s")
            params.append(intent.date_to)
        if intent.merchant:
            # Space-insensitive substring on the normalized merchant, so "block house" matches
            # "BLOCKHOUSE #42 HAMBURG" as well as "block house restaurant". _like_contains: user
            # wildcards match literally, not as LIKE metacharacters (F-38, #650).
            where.append("replace(merchant_normalized, ' ', '') ILIKE %s")
            params.append(_like_contains(intent.merchant.strip().lower().replace(" ", "")))
        clause = " AND ".join(where)

        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT currency, COALESCE(SUM(amount_minor), 0) AS total_minor, "
                f"COUNT(*) AS cnt FROM extracted_records WHERE {clause} "
                "GROUP BY currency ORDER BY cnt DESC",
                tuple(params),
            ).fetchall()
            samples: list[ExtractedRecord] = []
            if intent.sample_limit > 0:
                srows = cur.execute(
                    f"SELECT {_REC_COLUMNS} FROM extracted_records WHERE {clause} "
                    "ORDER BY occurred_on DESC NULLS LAST, id LIMIT %s",
                    (*params, intent.sample_limit),
                ).fetchall()
                samples = [_row_to_record(r) for r in srows]

        buckets = [
            AggregationBucket(
                currency=r["currency"], total_minor=int(r["total_minor"]), count=r["cnt"]
            )
            for r in rows
        ]
        return AggregationResult(
            operation=intent.operation,
            count=sum(b.count for b in buckets),
            by_currency=buckets,
            samples=samples,
        )


def _tenant_key(tenant_id: str) -> str:
    """The app_settings KV name for a tenant's own OpenAI API key (#719)."""
    return f"tenant:{tenant_id}:openai_api_key"


class PostgresAppSettingsRepository:
    """Global app settings backed by the ``app_settings`` key -> JSON table (not tenant-scoped)."""

    def __init__(self, db: Database, *, secrets_key: str = "", backup_status_dir: str = "") -> None:
        self._db = db
        self._secrets_key = secrets_key  # master key for at-rest secret encryption (APP-8)
        self._backup_status_dir = backup_status_dir  # per-leg backup sentinels dir (DRP, #368)

    def _get(self, key: str) -> Any:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute("SELECT value FROM app_settings WHERE key=%s", (key,)).fetchone()
        return row["value"] if row else None

    def _set(self, key: str, value: Any) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()",
                (key, Json(value)),
            )

    def get_ai_settings(self) -> AiSettings:
        raw = self._get("ai_settings")
        return AiSettings.model_validate(raw) if raw else AiSettings()

    def set_ai_settings(self, settings: AiSettings) -> None:
        self._set("ai_settings", settings.model_dump())

    def has_ai_settings(self) -> bool:
        return self._get("ai_settings") is not None

    def get_no_egress(self) -> bool | None:
        raw = self._get("no_egress")
        return bool(raw) if raw is not None else None

    def set_no_egress(self, value: bool) -> None:
        self._set("no_egress", value)

    def get_openai_api_key(self) -> str:
        raw = self._get("openai_api_key")
        return decrypt_secret(str(raw), self._secrets_key) if raw else ""

    def set_openai_api_key(self, key: str) -> None:
        # Encrypt at rest when a master key is configured (APP-8); otherwise stored plaintext.
        self._set("openai_api_key", encrypt_secret(key, self._secrets_key))

    def has_ocr_settings(self) -> bool:
        return self._get("ocr_settings") is not None

    def get_ocr_settings(self) -> OcrSettings:
        raw = self._get("ocr_settings")
        return OcrSettings.model_validate(raw) if raw else OcrSettings()

    def set_ocr_settings(self, settings: OcrSettings) -> None:
        self._set("ocr_settings", settings.model_dump())

    def get_tenant_ai_settings(self, tenant_id: str) -> TenantAiSettings | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT value FROM tenant_ai_settings WHERE tenant_id=%s", (tenant_id,)
            ).fetchone()
        return TenantAiSettings.model_validate(row["value"]) if row else None

    def set_tenant_ai_settings(self, tenant_id: str, settings: TenantAiSettings) -> None:
        # Static env tokens (DOKTOK_TENANT_TOKENS) have no tenants registry row (#554), yet
        # tenant_ai_settings FK-references tenants(id). Provision the minimal parent row first
        # in the same transaction so overrides save cleanly for static-token tenants too.
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO tenants (id, name) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                (tenant_id, tenant_id),
            )
            conn.execute(
                "INSERT INTO tenant_ai_settings (tenant_id, value) VALUES (%s, %s) "
                "ON CONFLICT (tenant_id) DO UPDATE SET value=EXCLUDED.value, updated_at=now()",
                (tenant_id, Json(settings.model_dump(mode="json"))),
            )

    def delete_tenant_ai_settings(self, tenant_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute("DELETE FROM tenant_ai_settings WHERE tenant_id=%s", (tenant_id,))
            # A full reset drops the tenant's own OpenAI key too (#719).
            conn.execute("DELETE FROM app_settings WHERE key=%s", (_tenant_key(tenant_id),))

    def get_tenant_openai_api_key(self, tenant_id: str) -> str:
        raw = self._get(_tenant_key(tenant_id))
        return decrypt_secret(str(raw), self._secrets_key) if raw else ""

    def set_tenant_openai_api_key(self, tenant_id: str, key: str) -> None:
        # Same at-rest encryption as the console-global key (APP-8), tenant-scoped KV name.
        self._set(_tenant_key(tenant_id), encrypt_secret(key, self._secrets_key))

    def set_worker_heartbeat(self) -> None:
        self._set("worker_heartbeat", datetime.now(UTC).isoformat())

    def get_worker_heartbeat(self) -> datetime | None:
        raw = self._get("worker_heartbeat")
        if not raw:
            return None
        try:
            return datetime.fromisoformat(str(raw))
        except ValueError:
            return None

    def set_maintenance_mode(self, *, enabled: bool) -> None:
        self._set("maintenance_mode", bool(enabled))

    def get_maintenance_mode(self) -> bool:
        return bool(self._get("maintenance_mode"))

    def get_backup_status(self) -> dict[str, dict[str, object]] | None:
        # Read per-leg sentinel JSON files from the shared backup volume (NOT the DB, so a restore
        # can't roll status back). Missing dir / unreadable leg -> omit that leg; None if no dir.
        import json
        from pathlib import Path

        base = Path(self._backup_status_dir) if self._backup_status_dir else None
        if base is None or not base.is_dir():
            return None
        out: dict[str, dict[str, object]] = {}
        for leg in ("files", "pg", "offsite", "drill"):
            f = base / f"{leg}.json"
            if not f.is_file():
                continue
            try:
                out[leg] = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
        return out

    def get_backup_history(
        self, limit: int = 100, leg: str | None = None
    ) -> tuple[list[dict[str, object]], bool, bool, bool]:
        # Tail-read the host-written append-only history.jsonl (outside the DB, like the sentinels).
        # Bounded read (cap the bytes we touch, NOT just the lines, so a corrupt/huge file can't OOM
        # or stall the request), JSONL-parse skipping malformed lines, filter by leg, newest-first.
        # Never raises: a missing/corrupt/empty file degrades to ([], False, False, True).
        import hashlib
        import json
        from pathlib import Path

        read_cap = 256 * 1024  # bytes; an upper bound on how much of the tail we parse
        base = Path(self._backup_status_dir) if self._backup_status_dir else None
        if base is None:
            return ([], False, False, True)
        path = base / "history.jsonl"
        try:
            if not path.is_file():
                return ([], False, False, True)
            size = path.stat().st_size
            truncated = size > read_cap
            with path.open("rb") as fh:
                if truncated:
                    fh.seek(size - read_cap)
                    fh.readline()  # drop the partial first line after seeking mid-file
                raw = fh.read().decode("utf-8", errors="replace")
        except OSError:
            return ([], False, False, True)

        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if not lines:
            # An empty file means the source exists but has no events yet.
            return ([], False, truncated, True)

        # Verify the prev_sha256 chain across the window (best-effort). Each line's prev_sha256 must
        # equal the sha256 of the preceding line; a mismatch -> the history was tampered/truncated.
        integrity_ok = True
        for i in range(1, len(lines)):
            try:
                claimed = json.loads(lines[i]).get("prev_sha256", "")
            except json.JSONDecodeError:
                integrity_ok = False
                continue
            actual = hashlib.sha256(lines[i - 1].encode("utf-8")).hexdigest()
            if claimed != actual:
                integrity_ok = False
                break

        # F-41 (#653): DB-anchored head check when a database is wired (the file-only test harness
        # passes db=None and keeps sha-chain-only semantics). The sha chain covers only the read
        # window; the anchor catches a fully rewritten file (the head inevitably changes) and a
        # silently deleted tail (the head seq regresses). Advances only on an intact window, and
        # the whole phase degrades silently - the history read must never break on the anchor.
        if lines and self._db is not None:
            try:
                from doktok_core.backup.history_anchor import anchor_check

                anchor_raw = self._get("drp_history_anchor")
                anchor_ok, new_anchor = anchor_check(
                    lines, anchor_raw if isinstance(anchor_raw, dict) else None
                )
                if anchor_ok and integrity_ok and new_anchor != anchor_raw:
                    self._set("drp_history_anchor", new_anchor)
                integrity_ok = integrity_ok and anchor_ok
            except Exception:  # noqa: BLE001 - never break the read on the anchor phase
                pass

        events: list[dict[str, object]] = []
        for ln in lines:
            try:
                rec = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            if leg is not None and rec.get("leg") != leg:
                continue
            events.append(rec)
        events.reverse()  # newest-first
        return (events[: max(0, limit)], True, truncated, integrity_ok)


_PROJECTION_HEADER_COLS = "algorithm, version, input_fingerprint, n_points, truncated, computed_at"


class PostgresEmbeddingProjectionRepository:
    """Caches one 2D/3D embedding-space projection per (tenant, dim) (ADR-0016)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def upsert(self, projection: EmbeddingProjection) -> None:
        projection_id = uuid.uuid4().hex
        with self._db.connection() as conn, conn.transaction():
            # Replace any existing projection for this (tenant, dim); cascade drops its points.
            conn.execute(
                "DELETE FROM embedding_projections WHERE tenant_id=%s AND dim=%s",
                (projection.tenant_id, projection.dim),
            )
            conn.execute(
                "INSERT INTO embedding_projections "
                "(id, tenant_id, dim, algorithm, version, input_fingerprint, n_points, "
                "truncated, computed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    projection_id,
                    projection.tenant_id,
                    projection.dim,
                    projection.algorithm,
                    projection.version,
                    projection.input_fingerprint,
                    projection.n_points,
                    projection.truncated,
                    projection.computed_at,
                ),
            )
            # COPY the points in one stream - projections can hold tens of thousands of rows.
            with (
                conn.cursor() as cur,
                cur.copy(
                    "COPY embedding_projection_points "
                    "(projection_id, tenant_id, chunk_id, document_id, x, y, z, cluster) FROM STDIN"
                ) as copy,
            ):
                for p in projection.points:
                    copy.write_row(
                        (
                            projection_id,
                            projection.tenant_id,
                            p.chunk_id,
                            p.document_id,
                            p.x,
                            p.y,
                            p.z,
                            p.cluster,
                        )
                    )

    def get(self, tenant_id: str, dim: int) -> EmbeddingProjection | None:
        with self._db.connection() as conn:
            header = conn.execute(
                f"SELECT id, {_PROJECTION_HEADER_COLS} FROM embedding_projections "
                "WHERE tenant_id=%s AND dim=%s",
                (tenant_id, dim),
            ).fetchone()
            if header is None:
                return None
            rows = conn.execute(
                "SELECT chunk_id, document_id, x, y, z, cluster FROM embedding_projection_points "
                "WHERE projection_id=%s",
                (header[0],),
            ).fetchall()
        points = [
            ProjectionPoint(chunk_id=r[0], document_id=r[1], x=r[2], y=r[3], z=r[4], cluster=r[5])
            for r in rows
        ]
        return self._row_to_projection(tenant_id, dim, header, points)

    def get_header(self, tenant_id: str, dim: int) -> EmbeddingProjection | None:
        with self._db.connection() as conn:
            header = conn.execute(
                f"SELECT id, {_PROJECTION_HEADER_COLS} FROM embedding_projections "
                "WHERE tenant_id=%s AND dim=%s",
                (tenant_id, dim),
            ).fetchone()
        if header is None:
            return None
        return self._row_to_projection(tenant_id, dim, header, [])

    @staticmethod
    def _row_to_projection(
        tenant_id: str, dim: int, header: tuple[Any, ...], points: list[ProjectionPoint]
    ) -> EmbeddingProjection:
        _id, algorithm, version, fingerprint, n_points, truncated, computed_at = header
        return EmbeddingProjection(
            tenant_id=tenant_id,
            dim=dim,
            algorithm=algorithm,
            version=version,
            input_fingerprint=fingerprint,
            n_points=n_points,
            truncated=truncated,
            computed_at=computed_at,
            points=points,
        )


class PostgresProjectionRequestRepository:
    """DB-backed recompute queue for embedding projections (ADR-0016, M7.1)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def request(self, tenant_id: str) -> None:
        # One live request per tenant: a repeat press while one is pending/running is a no-op.
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO projection_requests (id, tenant_id, status) "
                "VALUES (%s, %s, 'pending') "
                "ON CONFLICT (tenant_id) DO NOTHING",
                (uuid.uuid4().hex, tenant_id),
            )

    def has_pending(self, tenant_id: str) -> bool:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT 1 FROM projection_requests WHERE tenant_id=%s", (tenant_id,)
            ).fetchone()
        return row is not None

    def claim_next(self, *, stale_after_seconds: float = 900.0) -> ProjectionRequest | None:
        # Atomically claim the oldest pending request, or a running one whose lease is stale
        # (worker SIGKILL/OOM left status='running' behind, #1208). SKIP LOCKED keeps two workers
        # from grabbing the same row.
        with self._db.connection() as conn, conn.transaction():
            row = conn.execute(
                "UPDATE projection_requests SET status='running', claimed_at=now() "
                "WHERE id = ("
                "  SELECT id FROM projection_requests "
                "  WHERE status='pending' OR ("
                "    status='running' AND claimed_at IS NOT NULL "
                "    AND claimed_at < now() - (%s * interval '1 second')"
                "  ) "
                "  ORDER BY requested_at FOR UPDATE SKIP LOCKED LIMIT 1"
                ") "
                "RETURNING id, tenant_id, requested_at",
                (max(0.0, stale_after_seconds),),
            ).fetchone()
        if row is None:
            return None
        return ProjectionRequest(id=row[0], tenant_id=row[1], requested_at=row[2], status="running")

    def complete(self, request_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute("DELETE FROM projection_requests WHERE id=%s", (request_id,))


class PostgresChatThreadRepository:
    """``ChatThreadRepository`` over PostgreSQL. Tenant- and user-scoped (#1139)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _access_sql(
        user_id: str | None, is_admin: bool, col: str = "user_id"
    ) -> tuple[str, list[Any]]:
        if user_id is None:
            return "", []
        if is_admin:
            return f" AND ({col} = %s OR {col} IS NULL)", [user_id]
        return f" AND {col} = %s", [user_id]

    def create_thread(
        self, tenant_id: str, title: str = "", *, user_id: str | None = None
    ) -> ChatThread:
        thread_id = uuid.uuid4().hex
        owner = user_id or None
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "INSERT INTO chat_threads (id, tenant_id, title, user_id) "
                "VALUES (%s, %s, %s, %s) "
                "RETURNING id, title, title_source, created_at, updated_at, user_id",
                (thread_id, tenant_id, title, owner),
            ).fetchone()
        assert row is not None
        return ChatThread(
            id=row["id"],
            title=row["title"],
            title_source=row["title_source"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            user_id=row["user_id"],
            message_count=0,
        )

    # Per-thread token total summed from each assistant message's metrics jsonb (M8 #11).
    _TOKENS_SUM = (
        "COALESCE(SUM("
        "COALESCE((m.metrics->>'prompt_tokens')::int,0)"
        "+COALESCE((m.metrics->>'answer_tokens')::int,0)"
        "+COALESCE((m.metrics->>'reasoning_tokens')::int,0)"
        "+COALESCE((m.metrics->>'overhead_tokens')::int,0)),0)"
    )
    _MS_SUM = "COALESCE(SUM(COALESCE((m.metrics->>'total_ms')::int,0)),0)"

    def list_threads(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> list[ChatThread]:
        scope_sql, scope_params = self._access_sql(user_id, is_admin, "t.user_id")
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT t.id, t.title, t.title_source, t.created_at, t.updated_at, t.user_id, "
                "(SELECT count(*) FROM chat_messages m WHERE m.thread_id = t.id) AS message_count, "
                f"(SELECT {self._TOKENS_SUM} FROM chat_messages m WHERE m.thread_id = t.id) "
                "AS total_tokens, "
                f"(SELECT {self._MS_SUM} FROM chat_messages m WHERE m.thread_id = t.id) "
                "AS total_inference_ms, "
                "(SELECT m.content FROM chat_messages m WHERE m.thread_id = t.id "
                "AND m.role = 'user' ORDER BY m.created_at ASC, m.id ASC LIMIT 1) AS preview "
                f"FROM chat_threads t WHERE t.tenant_id=%s{scope_sql} "
                "ORDER BY t.updated_at DESC LIMIT %s",
                (tenant_id, *scope_params, limit),
            ).fetchall()
        return [
            ChatThread(
                id=r["id"],
                title=r["title"],
                title_source=r["title_source"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
                user_id=r["user_id"],
                message_count=r["message_count"],
                total_tokens=r["total_tokens"],
                total_inference_ms=r["total_inference_ms"],
                preview=(r["preview"] or "")[:500] or None,
            )
            for r in rows
        ]

    _MESSAGE_COLS = (
        "id, role, content, created_at, reasoning, citations, ranking, metrics, "
        "steps, memories, agent_mode, previous_answers"
    )

    @staticmethod
    def _to_message(r: dict[str, Any]) -> ChatMessage:
        metrics = r.get("metrics") or None
        return ChatMessage(
            id=r["id"],
            role=r["role"],
            content=r["content"],
            created_at=r["created_at"],
            reasoning=r["reasoning"] or "",
            citations=[Citation(**c) for c in (r["citations"] or [])],
            ranking=[RankedChunk(**rc) for rc in (r.get("ranking") or [])],
            metrics=TurnMetrics(**metrics) if metrics else None,
            steps=list(r.get("steps") or []),
            memories=[MemorySource(**m) for m in (r.get("memories") or []) if isinstance(m, dict)],
            agent_mode=r.get("agent_mode"),
            previous_answers=[
                ChatAnswerVersion(**v)
                for v in (r.get("previous_answers") or [])
                if isinstance(v, dict)
            ],
        )

    def get_messages(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> list[ChatMessage]:
        scope_sql, scope_params = self._access_sql(user_id, is_admin, "t.user_id")
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                f"SELECT {self._MESSAGE_COLS} FROM chat_messages "
                "WHERE tenant_id=%s AND thread_id=%s AND EXISTS ("
                "SELECT 1 FROM chat_threads t WHERE t.id = chat_messages.thread_id "
                f"AND t.tenant_id = chat_messages.tenant_id{scope_sql}) "
                "ORDER BY created_at, id",
                (tenant_id, thread_id, *scope_params),
            ).fetchall()
        return [self._to_message(r) for r in rows]

    def append_message(
        self,
        tenant_id: str,
        thread_id: str,
        role: str,
        content: str,
        *,
        reasoning: str = "",
        citations: list[Citation] | None = None,
        ranking: list[RankedChunk] | None = None,
        metrics: TurnMetrics | None = None,
        steps: list[TraceStep] | None = None,
        memories: list[MemorySource] | None = None,
        agent_mode: str | None = None,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatMessage:
        message_id = uuid.uuid4().hex
        citation_json = Json([c.model_dump() for c in (citations or [])])
        ranking_json = Json([rc.model_dump() for rc in (ranking or [])])
        metrics_json = Json(metrics.model_dump() if metrics is not None else {})
        steps_json = Json([s.model_dump() for s in (steps or [])])
        memories_json = Json([m.model_dump() for m in (memories or [])])
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            thread_row = cur.execute(
                f"SELECT 1 FROM chat_threads WHERE id=%s AND tenant_id=%s{scope_sql} FOR UPDATE",
                (thread_id, tenant_id, *scope_params),
            ).fetchone()
            if thread_row is None:
                raise KeyError("thread not found")
            row = cur.execute(
                "INSERT INTO chat_messages "
                "(id, thread_id, tenant_id, role, content, reasoning, citations, ranking, metrics, "
                "steps, memories, agent_mode) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                f"RETURNING {self._MESSAGE_COLS}",
                (
                    message_id,
                    thread_id,
                    tenant_id,
                    role,
                    content,
                    reasoning,
                    citation_json,
                    ranking_json,
                    metrics_json,
                    steps_json,
                    memories_json,
                    agent_mode,
                ),
            ).fetchone()
            # Bump the thread's activity time; seed the title from this message only while it is
            # still auto (a manual rename sets title_source='manual' and is never overwritten).
            conn.execute(
                "UPDATE chat_threads SET updated_at = now(), "
                "title = CASE WHEN title_source = 'auto' AND title = '' "
                "THEN left(%s, 80) ELSE title END "
                "WHERE id=%s AND tenant_id=%s",
                (content, thread_id, tenant_id),
            )
        assert row is not None
        return self._to_message(row)

    def replace_message_with_version(
        self,
        tenant_id: str,
        thread_id: str,
        message_id: str,
        *,
        content: str,
        reasoning: str = "",
        citations: list[Citation] | None = None,
        ranking: list[RankedChunk] | None = None,
        metrics: TurnMetrics | None = None,
        steps: list[TraceStep] | None = None,
        memories: list[MemorySource] | None = None,
        agent_mode: str | None = None,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatMessage | None:
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            thread_row = cur.execute(
                f"SELECT 1 FROM chat_threads WHERE id=%s AND tenant_id=%s{scope_sql} FOR UPDATE",
                (thread_id, tenant_id, *scope_params),
            ).fetchone()
            if thread_row is None:
                return None
            row = cur.execute(
                f"SELECT {self._MESSAGE_COLS} FROM chat_messages "
                "WHERE id=%s AND thread_id=%s AND tenant_id=%s FOR UPDATE",
                (message_id, thread_id, tenant_id),
            ).fetchone()
            if row is None or row["role"] != "assistant":
                return None
            current = self._to_message(row)
            snapshot = ChatAnswerVersion(
                content=current.content,
                reasoning=current.reasoning,
                citations=current.citations,
                ranking=current.ranking,
                metrics=current.metrics,
                steps=current.steps,
                memories=current.memories,
                agent_mode=current.agent_mode,
                created_at=current.created_at,
            )
            previous = [*current.previous_answers, snapshot][-9:]
            previous_json = Json([v.model_dump(mode="json") for v in previous])
            updated_row = cur.execute(
                "UPDATE chat_messages SET content=%s, reasoning=%s, citations=%s, ranking=%s, "
                "metrics=%s, steps=%s, memories=%s, agent_mode=%s, previous_answers=%s "
                f"WHERE id=%s AND thread_id=%s AND tenant_id=%s RETURNING {self._MESSAGE_COLS}",
                (
                    content,
                    reasoning,
                    Json([c.model_dump() for c in (citations or [])]),
                    Json([rc.model_dump() for rc in (ranking or [])]),
                    Json(metrics.model_dump() if metrics is not None else {}),
                    Json([s.model_dump() for s in (steps or [])]),
                    Json([m.model_dump() for m in (memories or [])]),
                    agent_mode,
                    previous_json,
                    message_id,
                    thread_id,
                    tenant_id,
                ),
            ).fetchone()
            conn.execute(
                "UPDATE chat_threads SET updated_at = now() WHERE id=%s AND tenant_id=%s",
                (thread_id, tenant_id),
            )
        assert updated_row is not None
        return self._to_message(updated_row)

    def thread_exists(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> bool:
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn:
            row = conn.execute(
                f"SELECT 1 FROM chat_threads WHERE id=%s AND tenant_id=%s{scope_sql}",
                (thread_id, tenant_id, *scope_params),
            ).fetchone()
        return row is not None

    def delete_thread(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> None:
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn:
            conn.execute(
                f"DELETE FROM chat_threads WHERE id=%s AND tenant_id=%s{scope_sql}",
                (thread_id, tenant_id, *scope_params),
            )

    def update_title(
        self,
        tenant_id: str,
        thread_id: str,
        title: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatThread | None:
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "UPDATE chat_threads SET title=%s, title_source='manual' "
                f"WHERE id=%s AND tenant_id=%s{scope_sql} "
                "RETURNING id, title, title_source, created_at, updated_at, user_id, "
                "(SELECT count(*) FROM chat_messages m WHERE m.thread_id = chat_threads.id) "
                "AS message_count",
                (title, thread_id, tenant_id, *scope_params),
            ).fetchone()
        if row is None:
            return None
        return ChatThread(
            id=row["id"],
            title=row["title"],
            title_source=row["title_source"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            user_id=row["user_id"],
            message_count=row["message_count"],
        )

    def set_auto_title(
        self,
        tenant_id: str,
        thread_id: str,
        title: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> None:
        clean = title.strip()
        if not clean:
            return
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn:
            # Only while still auto: a manual rename (title_source='manual') is never overwritten.
            conn.execute(
                "UPDATE chat_threads SET title=%s "
                f"WHERE id=%s AND tenant_id=%s AND title_source='auto'{scope_sql}",
                (clean, thread_id, tenant_id, *scope_params),
            )

    def get_summary(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> tuple[str, int]:
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT summary, summary_through FROM chat_threads "
                f"WHERE id=%s AND tenant_id=%s{scope_sql}",
                (thread_id, tenant_id, *scope_params),
            ).fetchone()
        if row is None:
            return "", 0
        return row["summary"] or "", int(row["summary_through"] or 0)

    def update_summary(
        self,
        tenant_id: str,
        thread_id: str,
        summary: str,
        summary_through: int,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> None:
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE chat_threads SET summary=%s, summary_through=%s "
                f"WHERE id=%s AND tenant_id=%s{scope_sql}",
                (summary, summary_through, thread_id, tenant_id, *scope_params),
            )

    def delete_messages_from(
        self,
        tenant_id: str,
        thread_id: str,
        message_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> int:
        scope_sql, scope_params = self._access_sql(user_id, is_admin)
        with self._db.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            thread_row = cur.execute(
                f"SELECT 1 FROM chat_threads WHERE id=%s AND tenant_id=%s{scope_sql}",
                (thread_id, tenant_id, *scope_params),
            ).fetchone()
            if thread_row is None:
                return 0
            target = cur.execute(
                "SELECT created_at FROM chat_messages "
                "WHERE id=%s AND thread_id=%s AND tenant_id=%s",
                (message_id, thread_id, tenant_id),
            ).fetchone()
            if target is None:
                return 0
            # Delete the target + everything at/after it chronologically (id breaks ties).
            cur.execute(
                "DELETE FROM chat_messages WHERE thread_id=%s AND tenant_id=%s "
                "AND (created_at, id) >= (%s, %s)",
                (thread_id, tenant_id, target["created_at"], message_id),
            )
            removed = cur.rowcount
            conn.execute(
                "UPDATE chat_threads SET summary = '', summary_through = 0, updated_at = now() "
                "WHERE id=%s AND tenant_id=%s",
                (thread_id, tenant_id),
            )
        return removed


class PostgresMemoryRepository:
    """``MemoryRepository`` on PostgreSQL: long-term memory with cosine recall (ADR-0022)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def remember(self, tenant_id: str, memory: Memory, embedding: list[float]) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO chat_memories (id, tenant_id, kind, text, embedding, confidence, "
                "superseded, source) VALUES (%s, %s, %s, %s, %s::vector, %s, %s, %s) "
                "ON CONFLICT (id) DO NOTHING",
                (
                    memory.id,
                    tenant_id,
                    memory.kind,
                    memory.text,
                    to_vector_literal(embedding),
                    memory.confidence,
                    memory.superseded,
                    Json(memory.source),
                ),
            )

    def recall(
        self,
        tenant_id: str,
        embedding: list[float],
        *,
        limit: int = 5,
        min_similarity: float = 0.0,
    ) -> list[Memory]:
        vec = to_vector_literal(embedding)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, kind, text, confidence, superseded, source, created_at "
                "FROM chat_memories WHERE tenant_id=%(tenant_id)s AND superseded=false "
                "AND embedding IS NOT NULL "
                "AND (1 - (embedding <=> %(vec)s::vector)) >= %(min_sim)s "
                "ORDER BY embedding <=> %(vec)s::vector LIMIT %(lim)s",
                {"vec": vec, "tenant_id": tenant_id, "min_sim": min_similarity, "lim": limit},
            ).fetchall()
        return [self._to_memory(r) for r in rows]

    def supersede(self, tenant_id: str, memory_ids: Sequence[str]) -> int:
        ids = list(memory_ids)
        if not ids:
            return 0
        with self._db.connection() as conn:
            cur = conn.execute(
                "UPDATE chat_memories SET superseded=true "
                "WHERE tenant_id=%(t)s AND id = ANY(%(ids)s::text[]) AND superseded=false",
                {"t": tenant_id, "ids": ids},
            )
            return max(0, cur.rowcount)

    @staticmethod
    def _to_memory(r: dict[str, Any]) -> Memory:
        return Memory(
            id=r["id"],
            kind=r["kind"],
            text=r["text"],
            confidence=r["confidence"],
            superseded=r["superseded"],
            source=r["source"] or {},
            created_at=r["created_at"],
        )

    def list_memories(self, tenant_id: str, *, limit: int = 200) -> list[Memory]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, kind, text, confidence, superseded, source, created_at "
                "FROM chat_memories WHERE tenant_id=%s AND superseded=false "
                "ORDER BY created_at DESC LIMIT %s",
                (tenant_id, limit),
            ).fetchall()
        return [self._to_memory(r) for r in rows]

    def delete_memory(self, tenant_id: str, memory_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM chat_memories WHERE id=%s AND tenant_id=%s", (memory_id, tenant_id)
            )

    def forget_all(self, tenant_id: str) -> int:
        with self._db.connection() as conn:
            cur = conn.execute("DELETE FROM chat_memories WHERE tenant_id=%s", (tenant_id,))
            return cur.rowcount


class _InvitationClaimLost(Exception):
    """Internal rollback trigger when an invite accept precondition fails mid-transaction."""


class PostgresTenantRegistry:
    """DB-backed tenant/user/api-token registry (#554, ADR-0008).

    ``resolve_token`` is the request hot path: an indexed lookup on ``token_sha256`` filtered to
    live (non-revoked) tokens, touching ``last_used_at`` as a side effect. Provisioning methods are
    the minimal seams the resolver and future auth/admin flows (#555/#559) need.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    def resolve_token(self, token_sha256: str) -> TokenResolution | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "UPDATE api_tokens SET last_used_at=now() "
                "WHERE token_sha256=%s AND revoked_at IS NULL "
                "RETURNING id, tenant_id, user_id, role",
                (token_sha256,),
            ).fetchone()
        if row is None:
            return None
        return TokenResolution(
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            role=row["role"],
            token_id=row["id"],
        )

    def create_tenant(self, tenant: Tenant) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO tenants (id, name, status) VALUES (%s, %s, %s) "
                "ON CONFLICT (id) DO NOTHING",
                (tenant.id, tenant.name, tenant.status),
            )

    def get_tenant(self, tenant_id: str) -> Tenant | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id, name, status, created_at FROM tenants WHERE id=%s",
                (tenant_id,),
            ).fetchone()
        return Tenant(**row) if row else None

    def list_tenants(self) -> list[Tenant]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, name, status, created_at FROM tenants ORDER BY id"
            ).fetchall()
        return [Tenant(**row) for row in rows]

    def create_user(self, user: User) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO users "
                "(id, tenant_id, email, display_name, status, role, password_hash) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                (
                    user.id,
                    user.tenant_id,
                    user.email,
                    user.display_name,
                    user.status,
                    user.role,
                    user.password_hash,
                ),
            )

    def get_user(self, tenant_id: str, user_id: str) -> User | None:
        # Deliberately omits password_hash: the plain read path must not surface the credential.
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id, tenant_id, email, display_name, status, role, created_at "
                "FROM users WHERE tenant_id=%s AND id=%s",
                (tenant_id, user_id),
            ).fetchone()
        return User(**row) if row else None

    def get_user_by_email(self, tenant_id: str, email: str) -> User | None:
        # The ONE method that returns password_hash - login only. Case-insensitive on email.
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id, tenant_id, email, display_name, status, role, password_hash, "
                "created_at FROM users WHERE tenant_id=%s AND lower(email)=lower(%s)",
                (tenant_id, email.strip()),
            ).fetchone()
        return User(**row) if row else None

    def list_users(self, tenant_id: str) -> list[User]:
        # Omits password_hash: listing must not surface credentials.
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, tenant_id, email, display_name, status, role, created_at "
                "FROM users WHERE tenant_id=%s ORDER BY lower(email)",
                (tenant_id,),
            ).fetchall()
        return [User(**row) for row in rows]

    # Reserved user_preferences subject for per-user session token versions (#1137): never a
    # real user id, so preferences listings for users never surface this internal row and no
    # schema migration is required.
    _SESSION_TOKEN_KEY = "token_version"

    @staticmethod
    def _session_token_subject(user_id: str) -> str:
        return f"__auth_session__:{user_id}"

    def _bump_token_version(self, conn: Any, tenant_id: str, user_id: str) -> None:
        conn.execute(
            "INSERT INTO user_preferences (tenant_id, subject, key, value, updated_at) "
            "VALUES (%s, %s, %s, jsonb_build_object('version', 1), now()) "
            "ON CONFLICT (tenant_id, subject, key) DO UPDATE "
            "SET value = jsonb_build_object("
            "'version', COALESCE((user_preferences.value->>'version')::int, 0) + 1"
            "), updated_at = now()",
            (tenant_id, self._session_token_subject(user_id), self._SESSION_TOKEN_KEY),
        )

    def bump_token_version(self, tenant_id: str, user_id: str) -> int:
        """Increment the user's session token_version without changing their password (#1204)."""
        with self._db.connection() as conn:
            row = conn.execute(
                "INSERT INTO user_preferences (tenant_id, subject, key, value, updated_at) "
                "VALUES (%s, %s, %s, jsonb_build_object('version', 1), now()) "
                "ON CONFLICT (tenant_id, subject, key) DO UPDATE "
                "SET value = jsonb_build_object("
                "'version', COALESCE((user_preferences.value->>'version')::int, 0) + 1"
                "), updated_at = now() "
                "RETURNING (value->>'version')::int AS version",
                (tenant_id, self._session_token_subject(user_id), self._SESSION_TOKEN_KEY),
            ).fetchone()
        return int(row[0]) if row else 0

    def last_active_by_user(self, tenant_id: str) -> dict[str, datetime]:
        """One GROUP BY query over document_activity: actor (user id) -> latest occurred_at."""
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT actor, MAX(occurred_at) FROM document_activity "
                "WHERE tenant_id=%s GROUP BY actor",
                (tenant_id,),
            ).fetchall()
        return {str(r[0]): r[1] for r in rows}

    def get_token_version(self, tenant_id: str, user_id: str) -> int:
        """Current session token version for JWT revocation on password change (#1137)."""
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT value FROM user_preferences WHERE tenant_id=%s AND subject=%s AND key=%s",
                (tenant_id, self._session_token_subject(user_id), self._SESSION_TOKEN_KEY),
            ).fetchone()
        if row is None:
            return 0
        value = row["value"]
        if isinstance(value, dict):
            return int(value.get("version", 0))
        return int(value)

    def set_user_password(self, tenant_id: str, user_id: str, password_hash: str) -> None:
        # Bump token_version atomically with the password change so all previously issued session
        # JWTs for this user stop resolving (#1137).
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE users SET password_hash=%s WHERE tenant_id=%s AND id=%s",
                (password_hash, tenant_id, user_id),
            )
            self._bump_token_version(conn, tenant_id, user_id)

    def set_user_role(self, tenant_id: str, user_id: str, role: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE users SET role=%s WHERE tenant_id=%s AND id=%s",
                (role, tenant_id, user_id),
            )

    def set_user_status(self, tenant_id: str, user_id: str, status: str) -> None:
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE users SET status=%s WHERE tenant_id=%s AND id=%s",
                (status, tenant_id, user_id),
            )
            if status != "active":
                # Deactivating (or un-activating) a member revokes their unaccepted invitations
                # so an outstanding invite link cannot re-activate the account (#1137).
                conn.execute(
                    "DELETE FROM invitations "
                    "WHERE tenant_id=%s AND user_id=%s AND accepted_at IS NULL",
                    (tenant_id, user_id),
                )

    def create_invitation(self, invitation: Invitation) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO invitations "
                "(id, tenant_id, user_id, email, role, token_sha256, expires_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                (
                    invitation.id,
                    invitation.tenant_id,
                    invitation.user_id,
                    invitation.email,
                    invitation.role,
                    invitation.token_sha256,
                    invitation.expires_at,
                ),
            )

    def get_invitation_by_token(self, token_sha256: str) -> Invitation | None:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT id, tenant_id, user_id, email, role, token_sha256, expires_at, "
                "created_at, accepted_at FROM invitations WHERE token_sha256=%s",
                (token_sha256,),
            ).fetchone()
        return Invitation(**row) if row else None

    def mark_invitation_accepted(self, invitation_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE invitations SET accepted_at=now() WHERE id=%s AND accepted_at IS NULL",
                (invitation_id,),
            )

    def accept_invitation(
        self, tenant_id: str, user_id: str, invitation_id: str, password_hash: str
    ) -> bool:
        # F-36 (#648) + #1137: one transaction; the conditional claim re-checks tenant/user scope
        # and expiry, and activation is conditional on the user STILL being status='invited'.
        # Any failed condition raises to roll the transaction back, so a partial claim can never
        # commit without activation (or vice versa).
        try:
            with self._db.connection() as conn, conn.transaction():
                cur = conn.cursor()
                claimed = cur.execute(
                    "UPDATE invitations SET accepted_at=now() "
                    "WHERE id=%s AND tenant_id=%s AND user_id=%s "
                    "AND accepted_at IS NULL AND expires_at > now() RETURNING id",
                    (invitation_id, tenant_id, user_id),
                ).fetchone()
                if claimed is None:
                    raise _InvitationClaimLost
                cur.execute(
                    "UPDATE users SET password_hash=%s, status='active' "
                    "WHERE tenant_id=%s AND id=%s AND status='invited'",
                    (password_hash, tenant_id, user_id),
                )
                if cur.rowcount != 1:
                    raise _InvitationClaimLost
                self._bump_token_version(conn, tenant_id, user_id)
        except _InvitationClaimLost:
            return False
        return True

    def create_api_token(self, token: ApiToken) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "INSERT INTO api_tokens "
                "(id, tenant_id, user_id, token_sha256, token_prefix, name, role) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                (
                    token.id,
                    token.tenant_id,
                    token.user_id,
                    token.token_sha256,
                    token.token_prefix,
                    token.name,
                    token.role,
                ),
            )

    def revoke_api_token(self, tenant_id: str, token_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE api_tokens SET revoked_at=now() "
                "WHERE tenant_id=%s AND id=%s AND revoked_at IS NULL",
                (tenant_id, token_id),
            )

    def list_api_tokens(self, tenant_id: str) -> list[ApiToken]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, tenant_id, user_id, token_sha256, token_prefix, name, role, "
                "created_at, last_used_at, revoked_at FROM api_tokens WHERE tenant_id=%s "
                "ORDER BY created_at DESC",
                (tenant_id,),
            ).fetchall()
        return [ApiToken(**row) for row in rows]


class PostgresUserPreferenceRepository:
    """DB-backed per-user UI preference store (#558), keyed by ``(tenant_id, subject, key)``."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get_all(self, tenant_id: str, subject: str) -> dict[str, Any]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT key, value FROM user_preferences WHERE tenant_id=%s AND subject=%s",
                (tenant_id, subject),
            ).fetchall()
        return {row["key"]: row["value"] for row in rows}

    def set_many(self, tenant_id: str, subject: str, values: dict[str, Any]) -> None:
        if not values:
            return
        with self._db.connection() as conn, conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO user_preferences (tenant_id, subject, key, value, updated_at) "
                "VALUES (%s, %s, %s, %s, now()) "
                "ON CONFLICT (tenant_id, subject, key) "
                "DO UPDATE SET value=EXCLUDED.value, updated_at=now()",
                [(tenant_id, subject, key, Json(value)) for key, value in values.items()],
            )

    def delete(self, tenant_id: str, subject: str, key: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM user_preferences WHERE tenant_id=%s AND subject=%s AND key=%s",
                (tenant_id, subject, key),
            )
