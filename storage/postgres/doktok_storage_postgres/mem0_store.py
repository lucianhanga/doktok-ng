"""PostgreSQL storage adapter for the Mem0 long-term memory engine (ADR-0027).

Implements ``LongTermMemoryStore`` on our existing ``Database`` pool. Pure SQL/psycopg — no
``mem0ai`` import here. Tenant isolation is enforced in EVERY SQL statement, and user scope is
enforced via the ``scope_user_id`` column (also mirrored inside ``payload`` for Mem0 filters).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from doktok_contracts.schemas import VectorHit
from psycopg.rows import dict_row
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


def _snapshot_from_hit(hit_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    snap = {
        k: copy.deepcopy(v) for k, v in payload.items() if k not in ("id", "vector", "embedding")
    }
    snap["id"] = hit_id
    return snap


def _journal_row_dict(row: dict[str, Any]) -> dict[str, Any]:
    restored_at = row.get("restored_at")
    created_at = row.get("created_at")
    restored_ids = row.get("restored_ids")
    return {
        "forget_token": str(row["forget_token"]),
        "tenant_id": str(row["tenant_id"]),
        "scope_user_id": str(row["scope_user_id"]),
        "message_id": str(row["message_id"]),
        "turn_key": str(row["turn_key"]),
        "reason": str(row["reason"]),
        "snapshots": [dict(s) for s in (row.get("snapshots") or [])],
        "restored_at": (
            restored_at.isoformat()
            if isinstance(restored_at, datetime)
            else (str(restored_at) if restored_at is not None else None)
        ),
        "restored_ids": [str(x) for x in restored_ids] if restored_ids is not None else None,
        "created_at": (
            created_at.isoformat()
            if isinstance(created_at, datetime)
            else (str(created_at) if created_at is not None else None)
        ),
    }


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
        # Always re-assert the row's owner scope_user_id inside the stored payload: callers often
        # pass metadata payloads without user_id (or with a stale one), and _owned_hit reads
        # payload['user_id'] (mirrors vector_insert and the InMemory store).
        with self._db.connection() as conn:
            conn.execute(
                "UPDATE mem0_memories SET "
                "embedding=COALESCE(%s::vector, embedding), "
                "payload=jsonb_set(COALESCE(%s::jsonb, payload), '{user_id}', "
                "to_jsonb(scope_user_id)) "
                "WHERE id=%s AND tenant_id=%s",
                (
                    to_vector_literal(vector) if vector is not None else None,
                    Json(payload) if payload is not None else None,
                    vector_id,
                    tenant_id,
                ),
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
                "  SELECT role, content, name, created_at, seq FROM mem0_session_messages "
                "  WHERE tenant_id=%s AND session_scope=%s "
                "  ORDER BY seq DESC LIMIT %s"
                ") sub ORDER BY seq ASC",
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
            conn.execute(
                "DELETE FROM chat_turn_feedback WHERE tenant_id=%s AND scope_user_id=%s",
                (tenant_id, scope_user_id),
            )
            conn.execute(
                "DELETE FROM chat_turn_memory_forgets WHERE tenant_id=%s AND scope_user_id=%s",
                (tenant_id, scope_user_id),
            )
            return len(ids)

    def is_message_turn_suppressed(
        self, tenant_id: str, scope_user_id: str, message_id: str
    ) -> bool:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT suppressed FROM chat_turn_feedback "
                "WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s",
                (tenant_id, scope_user_id, message_id),
            ).fetchone()
        return bool(row[0]) if row is not None else False

    def get_turn_feedback(
        self, tenant_id: str, scope_user_id: str, message_id: str
    ) -> dict[str, Any]:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT rating, suppressed FROM chat_turn_feedback "
                "WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s",
                (tenant_id, scope_user_id, message_id),
            ).fetchone()
        if row is None:
            return {"rating": None, "suppressed": False}
        return {"rating": row[0], "suppressed": bool(row[1])}

    def set_turn_rating(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        thread_id: str | None,
        rating: str | None,
    ) -> None:
        if rating not in (None, "good", "bad"):
            raise ValueError("rating must be 'good', 'bad' or None")
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO chat_turn_feedback "
                "(tenant_id, scope_user_id, message_id, thread_id, rating) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, scope_user_id, message_id) DO UPDATE SET "
                "rating=EXCLUDED.rating, "
                "thread_id=COALESCE(EXCLUDED.thread_id, chat_turn_feedback.thread_id), "
                "updated_at=now()",
                (tenant_id, scope_user_id, message_id, thread_id, rating),
            )

    def set_turn_suppression(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        suppressed: bool,
        *,
        thread_id: str | None = None,
    ) -> None:
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO chat_turn_feedback "
                "(tenant_id, scope_user_id, message_id, thread_id, suppressed) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, scope_user_id, message_id) DO UPDATE SET "
                "suppressed=EXCLUDED.suppressed, "
                "thread_id=COALESCE(EXCLUDED.thread_id, chat_turn_feedback.thread_id), "
                "updated_at=now()",
                (tenant_id, scope_user_id, message_id, thread_id, suppressed),
            )

    def link_turn_explicit_items(
        self,
        tenant_id: str,
        scope_user_id: str,
        memory_ids: list[str],
        message_id: str,
        turn_key: str,
    ) -> None:
        if not memory_ids:
            return
        with self._db.connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE mem0_memories SET payload = payload || jsonb_build_object("
                "'source_message_id', %s::text, 'turn_key', %s::text) "
                "WHERE tenant_id=%s AND scope_user_id=%s AND id = ANY(%s::text[]) "
                "AND payload->>'origin' = 'explicit'",
                (message_id, turn_key, tenant_id, scope_user_id, list(memory_ids)),
            )

    def turn_items_by_message(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        *,
        legacy_turn_key: str | None = None,
        legacy_thread_id: str | None = None,
        limit: int = 20,
    ) -> list[VectorHit]:
        with self._db.connection() as conn:
            rows = conn.execute(
                "SELECT id, payload FROM mem0_memories "
                "WHERE tenant_id=%s AND scope_user_id=%s "
                "AND COALESCE(payload->>'superseded', 'false') <> 'true' "
                "AND (payload->>'source_message_id' = %s "
                "OR (payload->>'source_message_id' IS NULL "
                "AND %s::text IS NOT NULL AND %s::text IS NOT NULL "
                "AND payload->>'turn_key' = %s AND payload->>'thread_id' = %s)) "
                "ORDER BY (payload->>'created_at') DESC NULLS LAST, id ASC LIMIT %s",
                (
                    tenant_id,
                    scope_user_id,
                    message_id,
                    legacy_turn_key,
                    legacy_thread_id,
                    legacy_turn_key,
                    legacy_thread_id,
                    max(1, limit),
                ),
            ).fetchall()
        return [VectorHit(id=str(r[0]), score=None, payload=dict(r[1] or {})) for r in rows]

    def _delete_locked_rows(self, conn: Any, tenant_id: str, rows: list[Any]) -> list[VectorHit]:
        if not rows:
            return []
        hits = [VectorHit(id=str(r[0]), score=None, payload=dict(r[1] or {})) for r in rows]
        ids = [h.id for h in hits]
        conn.execute(
            "DELETE FROM mem0_memories WHERE tenant_id=%s AND id = ANY(%s::text[])",
            (tenant_id, ids),
        )
        for hit in hits:
            self._insert_history_row(
                conn,
                tenant_id,
                memory_id=hit.id,
                old_memory=None,
                new_memory=None,
                event="DELETE",
                created_at=None,
                updated_at=None,
                is_deleted=1,
                actor_id=None,
                role=None,
            )
        return hits

    def delete_items_with_tombstones(
        self,
        tenant_id: str,
        memory_ids: list[str],
        *,
        allowed_scope: str | None = None,
    ) -> list[VectorHit]:
        if not memory_ids:
            return []
        scope_sql = " AND scope_user_id=%s" if allowed_scope is not None else ""
        params: list[Any] = [tenant_id, list(memory_ids)]
        if allowed_scope is not None:
            params.append(allowed_scope)
        with self._db.connection() as conn, conn.transaction():
            rows = conn.execute(
                "SELECT id, payload FROM mem0_memories WHERE tenant_id=%s "
                f"AND id = ANY(%s::text[]){scope_sql} ORDER BY id FOR UPDATE",
                params,
            ).fetchall()
            return self._delete_locked_rows(conn, tenant_id, rows)

    def delete_turn_auto_items_atomic(
        self,
        tenant_id: str,
        scope_user_id: str,
        *,
        message_id: str | None,
        turn_key: str,
    ) -> int:
        with self._db.connection() as conn, conn.transaction():
            rows = conn.execute(
                "SELECT id, payload FROM mem0_memories "
                "WHERE tenant_id=%s AND scope_user_id=%s AND payload->>'origin' = 'auto' "
                "AND ((%s::text IS NOT NULL AND payload->>'source_message_id' = %s) "
                "OR (%s <> '' AND payload->>'turn_key' = %s)) "
                "ORDER BY id FOR UPDATE",
                (tenant_id, scope_user_id, message_id, message_id, turn_key, turn_key),
            ).fetchall()
            deleted = self._delete_locked_rows(conn, tenant_id, rows)
            return len(deleted)

    def get_latest_forget_journal(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        *,
        forget_token: str | None = None,
    ) -> dict[str, Any] | None:
        token_sql = " AND forget_token=%s" if forget_token is not None else ""
        params: tuple[Any, ...] = (
            (tenant_id, scope_user_id, message_id, forget_token)
            if forget_token is not None
            else (tenant_id, scope_user_id, message_id)
        )
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            row = cur.execute(
                "SELECT * FROM chat_turn_memory_forgets "
                f"WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s{token_sql} "
                "ORDER BY created_at DESC, forget_token DESC LIMIT 1",
                params,
            ).fetchone()
        return _journal_row_dict(row) if row is not None else None

    def forget_turn_atomic(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        thread_id: str | None,
        turn_key: str,
        reason: str = "chat_not_good",
        explicit_memory_ids: list[str] | None = None,
    ) -> tuple[str, list[VectorHit]]:
        explicit_ids = list(dict.fromkeys(explicit_memory_ids or []))
        with self._db.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            cur.execute(
                "INSERT INTO chat_turn_feedback "
                "(tenant_id, scope_user_id, message_id, thread_id, rating, suppressed) "
                "VALUES (%s, %s, %s, %s, 'bad', true) "
                "ON CONFLICT (tenant_id, scope_user_id, message_id) DO UPDATE SET "
                "rating='bad', suppressed=true, "
                "thread_id=COALESCE(EXCLUDED.thread_id, chat_turn_feedback.thread_id), "
                "updated_at=now()",
                (tenant_id, scope_user_id, message_id, thread_id),
            )
            rows = cur.execute(
                "SELECT id, payload FROM mem0_memories "
                "WHERE tenant_id=%s AND scope_user_id=%s AND ("
                "((payload->>'origin' = 'auto' "
                "OR (payload->>'origin' IS NULL AND payload->>'turn_key' = %s)) "
                "AND (payload->>'source_message_id' = %s "
                "OR (%s::text IS NOT NULL AND payload->>'source_message_id' IS NULL "
                "AND payload->>'turn_key' = %s AND payload->>'thread_id' = %s))) "
                "OR (cardinality(%s::text[]) > 0 AND id = ANY(%s::text[]) "
                "AND payload->>'origin' = 'explicit' "
                "AND (payload->>'source_message_id' = %s "
                "OR (%s::text IS NOT NULL AND payload->>'source_message_id' IS NULL "
                "AND payload->>'thread_id' = %s)))"
                ") ORDER BY id FOR UPDATE",
                (
                    tenant_id,
                    scope_user_id,
                    turn_key,
                    message_id,
                    thread_id,
                    turn_key,
                    thread_id,
                    explicit_ids,
                    explicit_ids,
                    message_id,
                    thread_id,
                    thread_id,
                ),
            ).fetchall()
            deleted = self._delete_locked_rows(
                conn, tenant_id, [(r["id"], r["payload"]) for r in rows]
            )
            latest = cur.execute(
                "SELECT * FROM chat_turn_memory_forgets "
                "WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s "
                "ORDER BY created_at DESC, forget_token DESC LIMIT 1 FOR UPDATE",
                (tenant_id, scope_user_id, message_id),
            ).fetchone()
            if not deleted and latest is not None and latest["restored_at"] is None:
                return str(latest["forget_token"]), []

            forget_token = uuid.uuid4().hex
            snapshots = [_snapshot_from_hit(h.id, h.payload) for h in deleted]
            cur.execute(
                "INSERT INTO chat_turn_memory_forgets "
                "(forget_token, tenant_id, scope_user_id, message_id, turn_key, reason, snapshots) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    forget_token,
                    tenant_id,
                    scope_user_id,
                    message_id,
                    turn_key,
                    reason,
                    Json(snapshots),
                ),
            )
            cur.execute(
                "DELETE FROM chat_turn_memory_forgets WHERE tenant_id=%s AND scope_user_id=%s "
                "AND created_at < now() - interval '24 hours'",
                (tenant_id, scope_user_id),
            )
            return forget_token, deleted

    def _live_hits_for_ids(
        self, cur: Any, tenant_id: str, scope_user_id: str, ids: list[str]
    ) -> list[VectorHit]:
        if not ids:
            return []
        rows = cur.execute(
            "SELECT id, payload FROM mem0_memories "
            "WHERE tenant_id=%s AND scope_user_id=%s AND id = ANY(%s::text[])",
            (tenant_id, scope_user_id, list(ids)),
        ).fetchall()
        by_id = {str(r["id"]): dict(r["payload"] or {}) for r in rows}
        return [VectorHit(id=i, score=None, payload=by_id[i]) for i in ids if i in by_id]

    def restore_turn_atomic(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        vectors: list[list[float]],
        new_ids: list[str],
        previous_rating: str | None,
        forget_token: str | None = None,
    ) -> tuple[list[str], list[VectorHit], bool]:
        with self._db.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            cur.execute(
                "INSERT INTO chat_turn_feedback "
                "(tenant_id, scope_user_id, message_id) VALUES (%s, %s, %s) "
                "ON CONFLICT (tenant_id, scope_user_id, message_id) DO UPDATE SET "
                "updated_at=now()",
                (tenant_id, scope_user_id, message_id),
            )
            token_sql = " AND forget_token=%s" if forget_token is not None else ""
            params: tuple[Any, ...] = (
                (tenant_id, scope_user_id, message_id, forget_token)
                if forget_token is not None
                else (tenant_id, scope_user_id, message_id)
            )
            journal = cur.execute(
                "SELECT * FROM chat_turn_memory_forgets "
                f"WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s{token_sql} "
                "ORDER BY created_at DESC, forget_token DESC LIMIT 1 FOR UPDATE",
                params,
            ).fetchone()
            if journal is None:
                return [], [], False
            if journal["restored_at"] is not None:
                restored_ids = [str(x) for x in (journal["restored_ids"] or [])]
                hits = self._live_hits_for_ids(cur, tenant_id, scope_user_id, restored_ids)
                return restored_ids, hits, False

            snapshots = [dict(s) for s in (journal["snapshots"] or [])]
            if len(vectors) != len(snapshots) or len(new_ids) != len(snapshots):
                raise ValueError("vectors and new_ids must match journal snapshot count")
            now_iso = datetime.now(UTC).isoformat()
            for snap, vec, new_id in zip(snapshots, vectors, new_ids, strict=True):
                payload = {
                    k: copy.deepcopy(v)
                    for k, v in snap.items()
                    if k not in ("id", "vector", "embedding")
                }
                text = str(payload.get("data") or "")
                payload["hash"] = hashlib.md5(text.encode("utf-8")).hexdigest()
                payload["user_id"] = scope_user_id
                payload["superseded"] = False
                if not payload.get("created_at"):
                    payload["created_at"] = now_iso
                payload["updated_at"] = now_iso
                inserted = cur.execute(
                    "INSERT INTO mem0_memories (id, tenant_id, scope_user_id, embedding, payload) "
                    "VALUES (%s, %s, %s, %s::vector, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
                    (new_id, tenant_id, scope_user_id, to_vector_literal(vec), Json(payload)),
                ).fetchone()
                if inserted is not None:
                    self._insert_history_row(
                        conn,
                        tenant_id,
                        memory_id=new_id,
                        old_memory=None,
                        new_memory=text,
                        event="ADD",
                        created_at=None,
                        updated_at=None,
                        is_deleted=0,
                        actor_id=None,
                        role=None,
                    )

            stored_token = str(journal["forget_token"])
            hits = self._live_hits_for_ids(cur, tenant_id, scope_user_id, list(new_ids))
            final_ids = [h.id for h in hits]
            cur.execute(
                "UPDATE chat_turn_memory_forgets SET restored_at=now(), restored_ids=%s "
                "WHERE forget_token=%s",
                (Json(final_ids), stored_token),
            )
            cur.execute(
                "UPDATE chat_turn_feedback SET suppressed=false, rating=%s, updated_at=now() "
                "WHERE tenant_id=%s AND scope_user_id=%s AND message_id=%s",
                (previous_rating, tenant_id, scope_user_id, message_id),
            )
            return final_ids, hits, True

    def apply_supersessions_atomic(
        self,
        tenant_id: str,
        new_id: str,
        old_ids_with_text: dict[str, str],
        lineage_meta: dict[str, Any],
    ) -> int:
        old_order = [str(x) for x in dict.fromkeys(old_ids_with_text) if str(x) != new_id]
        lock_ids = [new_id, *old_order]
        with self._db.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(
                "SELECT id, scope_user_id, payload FROM mem0_memories "
                "WHERE tenant_id=%s AND id = ANY(%s::text[]) ORDER BY id FOR UPDATE",
                (tenant_id, lock_ids),
            ).fetchall()
            by_id = {str(r["id"]): r for r in rows}
            new_row = by_id.get(new_id)
            if new_row is None:
                return 0
            new_scope = str(new_row["scope_user_id"])
            new_payload = dict(new_row["payload"] or {})
            new_text = str(new_payload.get("data") or "")
            now_iso = datetime.now(UTC).isoformat()
            applied: list[str] = []
            for old_id in old_order:
                row = by_id.get(old_id)
                if row is None or str(row["scope_user_id"]) != new_scope:
                    continue
                payload = dict(row["payload"] or {})
                if (
                    payload.get("origin") != "auto"
                    or payload.get("category") == "explicit"
                    or bool(payload.get("edited_by_user"))
                    or payload.get("superseded") is True
                ):
                    continue
                old_raw = payload.get("data")
                old_text = (
                    str(old_raw) if old_raw is not None else str(old_ids_with_text.get(old_id, ""))
                )
                updated = dict(payload)
                updated["superseded"] = True
                updated["superseded_by"] = new_id
                updated["updated_at"] = now_iso
                cur.execute(
                    "UPDATE mem0_memories SET payload=%s WHERE id=%s AND tenant_id=%s",
                    (Json(updated), old_id, tenant_id),
                )
                self._insert_history_row(
                    conn,
                    tenant_id,
                    memory_id=old_id,
                    old_memory=old_text,
                    new_memory=new_text,
                    event="UPDATE",
                    created_at=None,
                    updated_at=None,
                    is_deleted=0,
                    actor_id=None,
                    role=None,
                )
                applied.append(old_id)

            if applied:
                raw_sup = new_payload.get("supersedes")
                existing_sup = [str(x) for x in raw_sup] if isinstance(raw_sup, list) else []
                merged_sup = list(dict.fromkeys([*existing_sup, *applied]))
                merged_new = {
                    **new_payload,
                    **dict(lineage_meta),
                    "supersedes": merged_sup,
                    "superseded": False,
                    "user_id": new_scope,
                    "updated_at": now_iso,
                }
                cur.execute(
                    "UPDATE mem0_memories SET payload=%s WHERE id=%s AND tenant_id=%s",
                    (Json(merged_new), new_id, tenant_id),
                )
            return len(applied)
