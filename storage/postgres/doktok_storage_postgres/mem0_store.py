"""PostgreSQL storage adapter for the Mem0 long-term memory engine (ADR-0027).

Implements ``LongTermMemoryStore`` on our existing ``Database`` pool. Pure SQL/psycopg — no
``mem0ai`` import here. Tenant isolation is enforced in EVERY SQL statement, and user scope is
enforced via the ``scope_user_id`` column (also mirrored inside ``payload`` for Mem0 filters).
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from typing import Any

from doktok_contracts.schemas import VectorHit
from psycopg.types.json import Json

from doktok_storage_postgres.db import Database
from doktok_storage_postgres.repositories import to_vector_literal


def _build_payload_filter(filters: dict[str, Any] | None) -> tuple[str, list[Any]]:
    """Translate simple metadata equality / ``in`` filters to jsonb conditions.

    Identity keys (``user_id`` etc.) are enforced by the ``scope_user_id`` column and skipped here.
    """
    if not filters:
        return "", []
    clauses: list[str] = []
    params: list[Any] = []
    for key, val in filters.items():
        if key in ("user_id", "agent_id", "run_id") or val is None:
            continue
        if isinstance(val, dict):
            if "in" in val and isinstance(val["in"], list) and val["in"]:
                vals = val["in"]
                placeholders = ", ".join(["%s::jsonb"] * len(vals))
                clauses.append(f"(payload->%s) IN ({placeholders})")
                params.append(key)
                for v in vals:
                    params.append(json.dumps(v))
            continue
        clauses.append("(payload->%s = %s::jsonb)")
        params.extend([key, json.dumps(val)])
    suffix = (" AND " + " AND ".join(clauses)) if clauses else ""
    return suffix, params


class PostgresLongTermMemoryStore:
    """``LongTermMemoryStore`` implementation on PostgreSQL + pgvector."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def vector_insert(
        self,
        tenant_id: str,
        scope_user_id: str,
        vectors: list[list[float]],
        ids: list[str],
        payloads: list[dict[str, Any]],
    ) -> None:
        if not ids:
            return
        with self._db.connection() as conn, conn.transaction():
            for vec, vid, payload in zip(vectors, ids, payloads, strict=True):
                p = dict(payload)
                p["user_id"] = scope_user_id
                conn.execute(
                    "INSERT INTO mem0_memories (id, tenant_id, scope_user_id, embedding, payload) "
                    "VALUES (%s, %s, %s, %s::vector, %s) ON CONFLICT (id) DO NOTHING",
                    (vid, tenant_id, scope_user_id, to_vector_literal(vec), Json(p)),
                )

    def vector_search(
        self,
        tenant_id: str,
        scope_user_id: str,
        vector: list[float],
        *,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        extra_sql, extra_params = _build_payload_filter(filters)
        vec_lit = to_vector_literal(vector)
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, payload, (1 - (embedding <=> %s::vector)) AS score "
                "FROM mem0_memories "
                "WHERE tenant_id=%s AND scope_user_id=%s AND embedding IS NOT NULL "
                "AND vector_dims(embedding) = vector_dims(%s::vector)"
                + extra_sql
                + " ORDER BY embedding <=> %s::vector ASC LIMIT %s",
                [vec_lit, tenant_id, scope_user_id, vec_lit, *extra_params, vec_lit, max(1, top_k)],
            ).fetchall()
        return [VectorHit(id=str(r[0]), score=float(r[2]), payload=dict(r[1] or {})) for r in rows]

    def vector_keyword_search(
        self,
        tenant_id: str,
        scope_user_id: str,
        query: str,
        *,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        words = re.findall(r"\w+", query, flags=re.UNICODE)
        if not words:
            return []
        # OR-joined tsquery for recall breadth; ts_rank_cd ranks documents covering more terms.
        tsq = " | ".join(w.replace("'", "") for w in words)
        like = f"%{query.strip()}%"
        extra_sql, extra_params = _build_payload_filter(filters)
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, payload, (ts_rank_cd(fts, q.tsq, 32) + "
                "  CASE WHEN unaccent(payload->>'data') ILIKE unaccent(%s) "
                "       THEN 0.25 ELSE 0 END) AS score "
                "FROM mem0_memories, to_tsquery('simple'::regconfig, %s) AS q(tsq) "
                "WHERE tenant_id=%s AND scope_user_id=%s "
                "AND (fts @@ q.tsq OR unaccent(payload->>'data') ILIKE unaccent(%s))"
                + extra_sql
                + " ORDER BY score DESC LIMIT %s",
                [like, tsq, tenant_id, scope_user_id, like, *extra_params, max(1, top_k)],
            ).fetchall()
        return [
            VectorHit(id=str(r[0]), score=float(r[2] or 0.0), payload=dict(r[1] or {}))
            for r in rows
        ]

    def vector_get(self, tenant_id: str, vector_id: str) -> VectorHit | None:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT id, payload FROM mem0_memories WHERE id=%s AND tenant_id=%s",
                (vector_id, tenant_id),
            ).fetchone()
        if row is None:
            return None
        return VectorHit(id=str(row[0]), score=None, payload=dict(row[1] or {}))

    def vector_update(
        self,
        tenant_id: str,
        vector_id: str,
        vector: list[float] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._db.connection() as conn:
            if vector is not None and payload is not None:
                conn.execute(
                    "UPDATE mem0_memories SET embedding=%s::vector, payload=%s "
                    "WHERE id=%s AND tenant_id=%s",
                    (to_vector_literal(vector), Json(payload), vector_id, tenant_id),
                )
            elif vector is not None:
                conn.execute(
                    "UPDATE mem0_memories SET embedding=%s::vector WHERE id=%s AND tenant_id=%s",
                    (to_vector_literal(vector), vector_id, tenant_id),
                )
            elif payload is not None:
                conn.execute(
                    "UPDATE mem0_memories SET payload=%s WHERE id=%s AND tenant_id=%s",
                    (Json(payload), vector_id, tenant_id),
                )

    def vector_delete(self, tenant_id: str, vector_id: str) -> None:
        with self._db.connection() as conn:
            conn.execute(
                "DELETE FROM mem0_memories WHERE id=%s AND tenant_id=%s",
                (vector_id, tenant_id),
            )

    def vector_list(
        self,
        tenant_id: str,
        scope_user_id: str,
        *,
        top_k: int = 200,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        extra_sql, extra_params = _build_payload_filter(filters)
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, payload FROM mem0_memories WHERE tenant_id=%s AND scope_user_id=%s"
                + extra_sql
                + " ORDER BY (payload->>'created_at') DESC NULLS LAST, id ASC LIMIT %s",
                [tenant_id, scope_user_id, *extra_params, max(1, top_k)],
            ).fetchall()
        return [VectorHit(id=str(r[0]), score=None, payload=dict(r[1] or {})) for r in rows]

    def touch_vectors(self, tenant_id: str, vector_ids: list[str]) -> None:
        if not vector_ids:
            return
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE mem0_memories SET payload = jsonb_set("
                "  jsonb_set(payload, '{last_used_at}', to_jsonb(now()::text)), "
                "  '{use_count}', "
                "  to_jsonb(coalesce((payload->>'use_count')::int, 0) + 1)) "
                "WHERE tenant_id=%s AND id = ANY(%s::text[])",
                (tenant_id, list(vector_ids)),
            )

    def history_add(
        self,
        tenant_id: str,
        *,
        memory_id: str,
        old_memory: str | None,
        new_memory: str | None,
        event: str,
        created_at: str | None = None,
        updated_at: str | None = None,
        is_deleted: int = 0,
        actor_id: str | None = None,
        role: str | None = None,
    ) -> None:
        # Privacy: a deleted memory's text must not linger in the revision table.
        if event.upper() == "DELETE":
            old_memory = None
            new_memory = None
            is_deleted = 1
        with self._db.connection() as conn:
            self._insert_history_row(
                conn,
                tenant_id,
                memory_id=memory_id,
                old_memory=old_memory,
                new_memory=new_memory,
                event=event,
                created_at=created_at,
                updated_at=updated_at,
                is_deleted=is_deleted,
                actor_id=actor_id,
                role=role,
            )

    def _insert_history_row(
        self,
        conn: Any,
        tenant_id: str,
        *,
        memory_id: str,
        old_memory: str | None,
        new_memory: str | None,
        event: str,
        created_at: str | None,
        updated_at: str | None,
        is_deleted: int,
        actor_id: str | None,
        role: str | None,
    ) -> None:
        if event.upper() == "DELETE":
            old_memory = None
            new_memory = None
            is_deleted = 1
        conn.execute(
            "INSERT INTO mem0_memory_history "
            "(id, tenant_id, memory_id, old_memory, new_memory, event, created_at, updated_at, "
            "is_deleted, actor_id, role) VALUES "
            "(%s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now()), "
            "COALESCE(%s::timestamptz, now()), %s, %s, %s)",
            (
                uuid.uuid4().hex,
                tenant_id,
                memory_id,
                old_memory,
                new_memory,
                event,
                created_at,
                updated_at,
                is_deleted,
                actor_id,
                role,
            ),
        )

    def history_batch_add(self, tenant_id: str, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self._db.connection() as conn, conn.transaction():
            for r in records:
                self._insert_history_row(
                    conn,
                    tenant_id,
                    memory_id=str(r["memory_id"]),
                    old_memory=r.get("old_memory"),
                    new_memory=r.get("new_memory"),
                    event=str(r["event"]),
                    created_at=r.get("created_at"),
                    updated_at=r.get("updated_at"),
                    is_deleted=int(r.get("is_deleted") or 0),
                    actor_id=r.get("actor_id"),
                    role=r.get("role"),
                )

    def history_get(self, tenant_id: str, memory_id: str) -> list[dict[str, Any]]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, memory_id, old_memory, new_memory, event, created_at, updated_at, "
                "is_deleted, actor_id, role FROM mem0_memory_history "
                "WHERE tenant_id=%s AND memory_id=%s "
                "ORDER BY created_at ASC, updated_at ASC, id ASC",
                (tenant_id, memory_id),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            created = r[5]
            updated = r[6]
            out.append(
                {
                    "id": r[0],
                    "memory_id": r[1],
                    "old_memory": r[2],
                    "new_memory": r[3],
                    "event": r[4],
                    "created_at": created.isoformat() if isinstance(created, datetime) else created,
                    "updated_at": updated.isoformat() if isinstance(updated, datetime) else updated,
                    "is_deleted": r[7],
                    "actor_id": r[8],
                    "role": r[9],
                }
            )
        return out

    def session_save(
        self, tenant_id: str, session_scope: str, messages: list[dict[str, Any]]
    ) -> None:
        rows = [
            (
                uuid.uuid4().hex,
                tenant_id,
                session_scope,
                str(m.get("role") or "user"),
                str(m.get("content") or ""),
                m.get("name"),
            )
            for m in messages
            if isinstance(m, dict) and m.get("content") and m.get("role") != "system"
        ]
        if not rows:
            return
        with self._db.connection() as conn, conn.transaction():
            for row in rows:
                conn.execute(
                    "INSERT INTO mem0_session_messages "
                    "(id, tenant_id, session_scope, role, content, name) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    row,
                )

    def session_last(
        self, tenant_id: str, session_scope: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT role, content, name, created_at FROM ("
                "  SELECT role, content, name, created_at, id FROM mem0_session_messages "
                "  WHERE tenant_id=%s AND session_scope=%s "
                "  ORDER BY created_at DESC, id DESC LIMIT %s"
                ") sub ORDER BY created_at ASC, id ASC",
                (tenant_id, session_scope, max(1, limit)),
            ).fetchall()
        return [
            {
                "role": r[0],
                "content": r[1],
                "name": r[2],
                "created_at": r[3].isoformat() if isinstance(r[3], datetime) else r[3],
            }
            for r in rows
        ]

    def forget_scope(self, tenant_id: str, scope_user_id: str, session_scopes: list[str]) -> int:
        with self._db.connection() as conn, conn.transaction():
            id_rows = conn.execute(
                "SELECT id FROM mem0_memories WHERE tenant_id=%s AND scope_user_id=%s",
                (tenant_id, scope_user_id),
            ).fetchall()
            ids = [str(r[0]) for r in id_rows]
            if ids:
                conn.execute(
                    "DELETE FROM mem0_memory_history "
                    "WHERE tenant_id=%s AND memory_id = ANY(%s::text[])",
                    (tenant_id, ids),
                )
                conn.execute(
                    "DELETE FROM mem0_memories WHERE tenant_id=%s AND scope_user_id=%s",
                    (tenant_id, scope_user_id),
                )
            if session_scopes:
                conn.execute(
                    "DELETE FROM mem0_session_messages WHERE tenant_id=%s "
                    "AND session_scope = ANY(%s::text[])",
                    (tenant_id, list(session_scopes)),
                )
            return len(ids)
