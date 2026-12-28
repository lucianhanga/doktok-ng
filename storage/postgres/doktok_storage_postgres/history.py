"""Per-user search history + activity metadata queries (#1203).

``user_search_history`` is keyed by principal (``user_id`` column holds ``tenant.user_id`` for
named users or ``token:<token_id>`` for token callers). Document views reuse ``document_activity``
(``document.viewed`` rows for ``actor``) and chat summaries read only ``chat_threads`` metadata +
message counts - never ``chat_messages.content`` or previews.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Json

from doktok_storage_postgres.db import Database

DEFAULT_HISTORY_CAP = 200


@dataclass(frozen=True)
class SearchHistoryRow:
    id: str
    query: str
    filters: dict[str, Any]
    result_count: int | None
    created_at: datetime


@dataclass(frozen=True)
class RecentDocumentRow:
    id: str
    document_id: str
    title: str
    doc_filename: str | None
    occurred_at: datetime


@dataclass(frozen=True)
class RecentThreadRow:
    id: str
    title: str
    updated_at: datetime
    message_count: int


class PostgresSearchHistoryRepository:
    """Append/list/delete search history scoped strictly to ``(tenant_id, principal)``."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record_search(
        self,
        tenant_id: str,
        user_id: str,
        query: str,
        *,
        filters: dict[str, Any] | None = None,
        result_count: int | None = None,
        cap: int = DEFAULT_HISTORY_CAP,
    ) -> str:
        """Insert one executed search and prune beyond the latest ``cap`` rows in the same
        transaction. The prune ``DELETE`` uses the ``(tenant_id, user_id, created_at, id)`` index
        and touches only rows past ``OFFSET cap`` (at most the new overflow after steady state),
        so running it on every insert is tiny and keeps the cap deterministic immediately."""
        entry_id = uuid.uuid4().hex
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO user_search_history "
                "(id, tenant_id, user_id, query, filters, result_count) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (entry_id, tenant_id, user_id, query, Json(filters or {}), result_count),
            )
            self._prune_sql(conn, tenant_id, user_id, cap)
        return entry_id

    @staticmethod
    def _prune_sql(conn: Connection, tenant_id: str, user_id: str, cap: int) -> int:
        cur = conn.execute(
            "DELETE FROM user_search_history WHERE id IN ("
            "SELECT id FROM user_search_history WHERE tenant_id=%s AND user_id=%s "
            "ORDER BY created_at DESC, id DESC OFFSET %s)",
            (tenant_id, user_id, cap),
        )
        return cur.rowcount

    def prune(self, tenant_id: str, user_id: str, *, cap: int = DEFAULT_HISTORY_CAP) -> int:
        """Delete all but newest ``cap`` entries for ``(tenant_id, principal)``; returns count."""
        with self._db.connection() as conn:
            return self._prune_sql(conn, tenant_id, user_id, cap)

    def count_searches(self, tenant_id: str, user_id: str) -> int:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT count(*) FROM user_search_history WHERE tenant_id=%s AND user_id=%s",
                (tenant_id, user_id),
            ).fetchone()
        return int(row[0]) if row else 0

    def list_searches(
        self, tenant_id: str, user_id: str, *, limit: int = 30, offset: int = 0
    ) -> list[SearchHistoryRow]:
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, query, filters, result_count, created_at FROM user_search_history "
                "WHERE tenant_id=%s AND user_id=%s "
                "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
                (tenant_id, user_id, limit, offset),
            ).fetchall()
        return [
            SearchHistoryRow(
                id=r["id"],
                query=r["query"],
                filters=r["filters"] or {},
                result_count=r["result_count"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def delete_search(self, tenant_id: str, user_id: str, search_id: str) -> bool:
        with self._db.connection() as conn:
            cur = conn.execute(
                "DELETE FROM user_search_history WHERE id=%s AND tenant_id=%s AND user_id=%s",
                (search_id, tenant_id, user_id),
            )
        return cur.rowcount > 0

    def clear_searches(self, tenant_id: str, user_id: str) -> int:
        with self._db.connection() as conn:
            cur = conn.execute(
                "DELETE FROM user_search_history WHERE tenant_id=%s AND user_id=%s",
                (tenant_id, user_id),
            )
        return cur.rowcount

    def recent_documents(
        self, tenant_id: str, actor: str, *, limit: int = 30, offset: int = 0
    ) -> list[RecentDocumentRow]:
        """Distinct most-recently-viewed documents for ``actor`` from ``document_activity``."""
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, document_id, doc_title, doc_filename, occurred_at FROM ("
                "SELECT DISTINCT ON (document_id) "
                "id, document_id, doc_title, doc_filename, occurred_at "
                "FROM document_activity "
                "WHERE tenant_id=%s AND event_type='document.viewed' AND actor=%s "
                "AND document_id IS NOT NULL "
                "ORDER BY document_id, occurred_at DESC, id DESC"
                ") v ORDER BY occurred_at DESC, id DESC LIMIT %s OFFSET %s",
                (tenant_id, actor, limit, offset),
            ).fetchall()
        return [
            RecentDocumentRow(
                id=r["id"],
                document_id=r["document_id"],
                title=r["doc_title"] or r["doc_filename"] or r["document_id"],
                doc_filename=r["doc_filename"],
                occurred_at=r["occurred_at"],
            )
            for r in rows
        ]

    def recent_threads(
        self, tenant_id: str, user_id: str, *, limit: int = 30, offset: int = 0
    ) -> list[RecentThreadRow]:
        """Chat thread metadata + counts ONLY (never message bodies or previews)."""
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT t.id, t.title, t.updated_at, "
                "(SELECT count(*) FROM chat_messages m WHERE m.thread_id = t.id) AS message_count "
                "FROM chat_threads t WHERE t.tenant_id=%s AND t.user_id=%s "
                "ORDER BY t.updated_at DESC, t.id DESC LIMIT %s OFFSET %s",
                (tenant_id, user_id, limit, offset),
            ).fetchall()
        return [
            RecentThreadRow(
                id=r["id"],
                title=r["title"],
                updated_at=r["updated_at"],
                message_count=r["message_count"],
            )
            for r in rows
        ]
