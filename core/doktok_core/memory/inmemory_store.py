"""In-memory ``LongTermMemoryStore`` for unit tests and local in-memory runs."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from doktok_contracts.schemas import VectorHit


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


class InMemoryLongTermMemoryStore:
    """Pure-Python store mirroring Postgres tenant/scope isolation and history semantics."""

    def __init__(self) -> None:
        self._vectors: dict[str, tuple[str, str, list[float], dict[str, Any]]] = {}
        self._history: list[tuple[str, str, dict[str, Any]]] = []  # (tenant_id, memory_id, row)
        self._sessions: list[tuple[str, str, dict[str, Any]]] = []  # (tenant_id, scope, row)

    def vector_insert(
        self,
        tenant_id: str,
        scope_user_id: str,
        vectors: list[list[float]],
        ids: list[str],
        payloads: list[dict[str, Any]],
    ) -> None:
        for vec, vid, payload in zip(vectors, ids, payloads, strict=True):
            if vid in self._vectors:
                continue
            p = dict(payload)
            p["user_id"] = scope_user_id
            self._vectors[vid] = (tenant_id, scope_user_id, list(vec), p)

    def _matches(self, payload: dict[str, Any], filters: dict[str, Any] | None) -> bool:
        for key, val in (filters or {}).items():
            if key in ("user_id", "agent_id", "run_id") or val is None:
                continue
            if isinstance(val, dict):
                if "in" in val and payload.get(key) not in val["in"]:
                    return False
            elif payload.get(key) != val:
                return False
        return True

    def vector_search(
        self,
        tenant_id: str,
        scope_user_id: str,
        vector: list[float],
        *,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        scored: list[VectorHit] = []
        for vid, (tid, sid, vec, payload) in self._vectors.items():
            if tid != tenant_id or sid != scope_user_id or len(vec) != len(vector):
                continue
            if not self._matches(payload, filters):
                continue
            scored.append(VectorHit(id=vid, score=_cosine(vector, vec), payload=dict(payload)))
        scored.sort(key=lambda h: (h.score or 0.0, h.id), reverse=True)
        return scored[: max(1, top_k)]

    def vector_keyword_search(
        self,
        tenant_id: str,
        scope_user_id: str,
        query: str,
        *,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        words = [w.casefold() for w in query.split() if w.strip()]
        if not words:
            return []
        scored: list[VectorHit] = []
        for vid, (tid, sid, _vec, payload) in self._vectors.items():
            if tid != tenant_id or sid != scope_user_id:
                continue
            if not self._matches(payload, filters):
                continue
            text = str(payload.get("data", "")).casefold()
            hits = sum(1 for w in words if w in text)
            if hits > 0:
                scored.append(VectorHit(id=vid, score=float(hits), payload=dict(payload)))
        scored.sort(key=lambda h: (h.score or 0.0, h.id), reverse=True)
        return scored[: max(1, top_k)]

    def vector_get(self, tenant_id: str, vector_id: str) -> VectorHit | None:
        row = self._vectors.get(vector_id)
        if row is None or row[0] != tenant_id:
            return None
        return VectorHit(id=vector_id, score=None, payload=dict(row[3]))

    def vector_update(
        self,
        tenant_id: str,
        vector_id: str,
        vector: list[float] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        row = self._vectors.get(vector_id)
        if row is None or row[0] != tenant_id:
            return
        vec = list(vector) if vector is not None else row[2]
        p = dict(payload) if payload is not None else dict(row[3])
        p["user_id"] = row[1]
        self._vectors[vector_id] = (row[0], row[1], vec, p)

    def vector_delete(self, tenant_id: str, vector_id: str) -> None:
        row = self._vectors.get(vector_id)
        if row is not None and row[0] == tenant_id:
            del self._vectors[vector_id]

    def vector_list(
        self,
        tenant_id: str,
        scope_user_id: str,
        *,
        top_k: int = 200,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        items = [
            VectorHit(id=vid, score=None, payload=dict(p))
            for vid, (tid, sid, _v, p) in self._vectors.items()
            if tid == tenant_id and sid == scope_user_id and self._matches(p, filters)
        ]
        items.sort(key=lambda h: str(h.payload.get("created_at") or ""), reverse=True)
        return items[: max(1, top_k)]

    def touch_vectors(self, tenant_id: str, vector_ids: list[str]) -> None:
        now = datetime.now(UTC).isoformat()
        for vid in vector_ids:
            row = self._vectors.get(vid)
            if row and row[0] == tenant_id:
                p = dict(row[3])
                p["last_used_at"] = now
                p["use_count"] = int(p.get("use_count") or 0) + 1
                self._vectors[vid] = (row[0], row[1], row[2], p)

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
        now = datetime.now(UTC).isoformat()
        deleted = event.upper() == "DELETE"
        row = {
            "id": uuid4().hex,
            "memory_id": memory_id,
            "old_memory": None if deleted else old_memory,
            "new_memory": None if deleted else new_memory,
            "event": event,
            "created_at": created_at or now,
            "updated_at": updated_at or now,
            "is_deleted": 1 if deleted else is_deleted,
            "actor_id": actor_id,
            "role": role,
        }
        self._history.append((tenant_id, memory_id, row))

    def history_batch_add(self, tenant_id: str, records: list[dict[str, Any]]) -> None:
        for r in records:
            self.history_add(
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
        rows = [dict(r) for tid, mid, r in self._history if tid == tenant_id and mid == memory_id]
        rows.sort(key=lambda r: (str(r["created_at"]), str(r["updated_at"]), str(r["id"])))
        return rows

    def session_save(
        self, tenant_id: str, session_scope: str, messages: list[dict[str, Any]]
    ) -> None:
        for m in messages:
            if not isinstance(m, dict) or not m.get("content") or m.get("role") == "system":
                continue
            row = {
                "role": str(m.get("role")),
                "content": str(m.get("content")),
                "name": m.get("name"),
                "created_at": datetime.now(UTC).isoformat(),
            }
            self._sessions.append((tenant_id, session_scope, row))

    def session_last(
        self, tenant_id: str, session_scope: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        rows = [
            dict(r) for tid, sc, r in self._sessions if tid == tenant_id and sc == session_scope
        ]
        rows = rows[-max(1, limit) :]
        return rows

    def forget_scope(self, tenant_id: str, scope_user_id: str, session_scopes: list[str]) -> int:
        ids = [
            vid
            for vid, (tid, sid, _v, _p) in self._vectors.items()
            if tid == tenant_id and sid == scope_user_id
        ]
        for vid in ids:
            del self._vectors[vid]
        id_set = set(ids)
        self._history = [
            (t, m, r) for t, m, r in self._history if not (t == tenant_id and m in id_set)
        ]
        sc_set = set(session_scopes)
        self._sessions = [
            (t, sc, r) for t, sc, r in self._sessions if not (t == tenant_id and sc in sc_set)
        ]
        return len(ids)
