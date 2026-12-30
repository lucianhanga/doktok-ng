"""Per-user document favorites (#1317), keyed by principal (see memory_principal in backend)."""

from __future__ import annotations

from collections.abc import Sequence

from doktok_storage_postgres.db import Database


class PostgresDocumentFavoriteRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def favorite_ids_for_documents(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str]
    ) -> set[str]:
        ids = list(dict.fromkeys(d for d in document_ids if d))
        if not ids:
            return set()
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT document_id FROM user_document_favorites "
                "WHERE tenant_id = %s AND user_id = %s AND document_id = ANY(%s)",
                (tenant_id, user_id, ids),
            ).fetchall()
        return {str(r[0]) for r in rows}

    def list_favorite_ids(self, tenant_id: str, user_id: str) -> list[str]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT document_id FROM user_document_favorites "
                "WHERE tenant_id = %s AND user_id = %s "
                "ORDER BY created_at DESC, document_id ASC",
                (tenant_id, user_id),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def set_favorites(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str], favorite: bool
    ) -> int:
        ids = list(dict.fromkeys(d for d in document_ids if d))
        if not ids:
            return 0
        with self._db.connection() as conn, conn.transaction():
            if favorite:
                cur = conn.execute(
                    "INSERT INTO user_document_favorites (tenant_id, user_id, document_id) "
                    "SELECT %s::text, %s::text, d.id FROM documents d "
                    "WHERE d.tenant_id = %s::text AND d.id = ANY(%s::text[]) "
                    "ON CONFLICT DO NOTHING",
                    (tenant_id, user_id, tenant_id, ids),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM user_document_favorites "
                    "WHERE tenant_id = %s AND user_id = %s AND document_id = ANY(%s)",
                    (tenant_id, user_id, ids),
                )
            return max(0, cur.rowcount or 0)
