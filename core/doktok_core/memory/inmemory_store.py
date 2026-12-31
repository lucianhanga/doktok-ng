"""In-memory ``LongTermMemoryStore`` for unit tests and local in-memory runs."""

from __future__ import annotations

import copy
import hashlib
import math
import threading
from datetime import UTC, datetime, timedelta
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
        self._lock = threading.RLock()
        self._vectors: dict[str, tuple[str, str, list[float], dict[str, Any]]] = {}
        self._history: list[tuple[str, str, dict[str, Any]]] = []  # (tenant_id, memory_id, row)
        self._sessions: list[tuple[str, str, dict[str, Any]]] = []  # (tenant_id, scope, row)
        self._feedback: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._journals: list[dict[str, Any]] = []
        self._journal_seq = 0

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
        with self._lock:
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
            self._feedback = {
                k: v
                for k, v in self._feedback.items()
                if not (k[0] == tenant_id and k[1] == scope_user_id)
            }
            self._journals = [
                j
                for j in self._journals
                if not (j["tenant_id"] == tenant_id and j["scope_user_id"] == scope_user_id)
            ]
            return len(ids)

    def is_message_turn_suppressed(
        self, tenant_id: str, scope_user_id: str, message_id: str
    ) -> bool:
        with self._lock:
            row = self._feedback.get((tenant_id, scope_user_id, message_id))
            return bool(row["suppressed"]) if row is not None else False

    def get_turn_feedback(
        self, tenant_id: str, scope_user_id: str, message_id: str
    ) -> dict[str, Any]:
        with self._lock:
            row = self._feedback.get((tenant_id, scope_user_id, message_id))
            if row is None:
                return {"rating": None, "suppressed": False}
            return {"rating": row["rating"], "suppressed": bool(row["suppressed"])}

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
        with self._lock:
            key = (tenant_id, scope_user_id, message_id)
            row = self._feedback.get(key)
            old_thread = row.get("thread_id") if row else None
            suppressed = bool(row["suppressed"]) if row else False
            self._feedback[key] = {
                "rating": rating,
                "suppressed": suppressed,
                "thread_id": thread_id if thread_id is not None else old_thread,
                "updated_at": datetime.now(UTC).isoformat(),
            }

    def set_turn_suppression(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        suppressed: bool,
        *,
        thread_id: str | None = None,
    ) -> None:
        with self._lock:
            key = (tenant_id, scope_user_id, message_id)
            row = self._feedback.get(key)
            old_thread = row.get("thread_id") if row else None
            rating = row["rating"] if row else None
            self._feedback[key] = {
                "rating": rating,
                "suppressed": bool(suppressed),
                "thread_id": thread_id if thread_id is not None else old_thread,
                "updated_at": datetime.now(UTC).isoformat(),
            }

    def link_turn_explicit_items(
        self,
        tenant_id: str,
        scope_user_id: str,
        memory_ids: list[str],
        message_id: str,
        turn_key: str,
    ) -> None:
        wanted = set(memory_ids)
        with self._lock:
            for vid, (tid, sid, vec, payload) in list(self._vectors.items()):
                if (
                    tid == tenant_id
                    and sid == scope_user_id
                    and vid in wanted
                    and payload.get("origin") == "explicit"
                ):
                    updated = dict(payload)
                    updated["source_message_id"] = message_id
                    updated["turn_key"] = turn_key
                    self._vectors[vid] = (tid, sid, vec, updated)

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
        with self._lock:
            out: list[tuple[str, VectorHit]] = []
            for vid, (tid, sid, _vec, p) in self._vectors.items():
                if tid != tenant_id or sid != scope_user_id:
                    continue
                if p.get("superseded") is True:
                    continue
                direct = p.get("source_message_id") == message_id
                legacy = (
                    p.get("source_message_id") is None
                    and legacy_turn_key is not None
                    and legacy_thread_id is not None
                    and p.get("turn_key") == legacy_turn_key
                    and p.get("thread_id") == legacy_thread_id
                )
                if direct or legacy:
                    out.append((vid, VectorHit(id=vid, score=None, payload=dict(p))))
            out.sort(
                key=lambda pair: (str(pair[1].payload.get("created_at") or ""), pair[0]),
                reverse=True,
            )
            return [h for _vid, h in out[: max(1, limit)]]

    def _delete_locked_ids(self, tenant_id: str, ids: list[str]) -> list[VectorHit]:
        hits: list[VectorHit] = []
        for vid in sorted(set(ids)):
            row = self._vectors.get(vid)
            if row is None or row[0] != tenant_id:
                continue
            del self._vectors[vid]
            hits.append(VectorHit(id=vid, score=None, payload=dict(row[3])))
            self.history_add(
                tenant_id,
                memory_id=vid,
                old_memory=None,
                new_memory=None,
                event="DELETE",
                is_deleted=1,
            )
        return hits

    def delete_items_with_tombstones(
        self,
        tenant_id: str,
        memory_ids: list[str],
        *,
        allowed_scope: str | None = None,
    ) -> list[VectorHit]:
        with self._lock:
            wanted = [
                vid
                for vid, (tid, sid, _v, _p) in self._vectors.items()
                if tid == tenant_id
                and vid in set(memory_ids)
                and (allowed_scope is None or sid == allowed_scope)
            ]
            return self._delete_locked_ids(tenant_id, wanted)

    def delete_turn_auto_items_atomic(
        self,
        tenant_id: str,
        scope_user_id: str,
        *,
        message_id: str | None,
        turn_key: str,
    ) -> int:
        with self._lock:
            wanted = [
                vid
                for vid, (tid, sid, _v, p) in self._vectors.items()
                if tid == tenant_id
                and sid == scope_user_id
                and p.get("origin") == "auto"
                and (
                    (message_id is not None and p.get("source_message_id") == message_id)
                    or (bool(turn_key) and p.get("turn_key") == turn_key)
                )
            ]
            return len(self._delete_locked_ids(tenant_id, wanted))

    @staticmethod
    def _public_journal(row: dict[str, Any]) -> dict[str, Any]:
        return {k: copy.deepcopy(v) for k, v in row.items() if k != "_seq"}

    def _find_journal_locked(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        forget_token: str | None,
    ) -> dict[str, Any] | None:
        matches = [
            j
            for j in self._journals
            if j["tenant_id"] == tenant_id
            and j["scope_user_id"] == scope_user_id
            and j["message_id"] == message_id
            and (forget_token is None or j["forget_token"] == forget_token)
        ]
        if not matches:
            return None
        return max(matches, key=lambda j: int(j["_seq"]))

    def get_latest_forget_journal(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        *,
        forget_token: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._find_journal_locked(tenant_id, scope_user_id, message_id, forget_token)
            return self._public_journal(row) if row is not None else None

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
        explicit_ids = set(explicit_memory_ids or [])
        with self._lock:
            fkey = (tenant_id, scope_user_id, message_id)
            prior = self._feedback.get(fkey)
            self._feedback[fkey] = {
                "rating": "bad",
                "suppressed": True,
                "thread_id": thread_id
                if thread_id is not None
                else (prior.get("thread_id") if prior else None),
                "updated_at": datetime.now(UTC).isoformat(),
            }
            selected: list[str] = []
            for vid, (tid, sid, _v, p) in self._vectors.items():
                if tid != tenant_id or sid != scope_user_id:
                    continue
                origin = p.get("origin")
                is_auto = (
                    origin == "auto" or (origin is None and p.get("turn_key") == turn_key)
                ) and (
                    p.get("source_message_id") == message_id
                    or (
                        thread_id is not None
                        and p.get("source_message_id") is None
                        and p.get("turn_key") == turn_key
                        and p.get("thread_id") == thread_id
                    )
                )
                is_explicit = (
                    vid in explicit_ids
                    and origin == "explicit"
                    and (
                        p.get("source_message_id") == message_id
                        or (
                            thread_id is not None
                            and p.get("source_message_id") is None
                            and p.get("thread_id") == thread_id
                        )
                    )
                )
                if is_auto or is_explicit:
                    selected.append(vid)
            deleted = self._delete_locked_ids(tenant_id, selected)
            latest = self._find_journal_locked(tenant_id, scope_user_id, message_id, None)
            if not deleted and latest is not None and latest["restored_at"] is None:
                return str(latest["forget_token"]), []

            snapshots = []
            for h in deleted:
                snap = {
                    k: copy.deepcopy(v)
                    for k, v in h.payload.items()
                    if k not in ("id", "vector", "embedding")
                }
                snap["id"] = h.id
                snapshots.append(snap)
            now = datetime.now(UTC)
            self._journal_seq += 1
            forget_token = uuid4().hex
            self._journals.append(
                {
                    "_seq": self._journal_seq,
                    "forget_token": forget_token,
                    "tenant_id": tenant_id,
                    "scope_user_id": scope_user_id,
                    "message_id": message_id,
                    "turn_key": turn_key,
                    "reason": reason,
                    "snapshots": snapshots,
                    "restored_at": None,
                    "restored_ids": None,
                    "created_at": now.isoformat(),
                }
            )
            cutoff = (now - timedelta(hours=24)).timestamp()
            self._journals = [
                j
                for j in self._journals
                if j["tenant_id"] != tenant_id
                or j["scope_user_id"] != scope_user_id
                or datetime.fromisoformat(str(j["created_at"])).timestamp() >= cutoff
            ]
            return forget_token, deleted

    def _live_hits_locked(
        self, tenant_id: str, scope_user_id: str, ids: list[str]
    ) -> list[VectorHit]:
        hits: list[VectorHit] = []
        for i in ids:
            row = self._vectors.get(i)
            if row is not None and row[0] == tenant_id and row[1] == scope_user_id:
                hits.append(VectorHit(id=i, score=None, payload=dict(row[3])))
        return hits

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
        with self._lock:
            fkey = (tenant_id, scope_user_id, message_id)
            prior = self._feedback.get(fkey)
            self._feedback[fkey] = {
                "rating": prior["rating"] if prior else None,
                "suppressed": bool(prior["suppressed"]) if prior else False,
                "thread_id": prior.get("thread_id") if prior else None,
                "updated_at": datetime.now(UTC).isoformat(),
            }
            journal = self._find_journal_locked(tenant_id, scope_user_id, message_id, forget_token)
            if journal is None:
                return [], [], False
            if journal["restored_at"] is not None:
                restored_ids = [str(x) for x in (journal["restored_ids"] or [])]
                return (
                    restored_ids,
                    self._live_hits_locked(tenant_id, scope_user_id, restored_ids),
                    False,
                )

            snapshots = list(journal["snapshots"])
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
                if new_id not in self._vectors:
                    self._vectors[new_id] = (tenant_id, scope_user_id, list(vec), payload)
                    self.history_add(
                        tenant_id,
                        memory_id=new_id,
                        old_memory=None,
                        new_memory=text,
                        event="ADD",
                        is_deleted=0,
                    )
            hits = self._live_hits_locked(tenant_id, scope_user_id, list(new_ids))
            final_ids = [h.id for h in hits]
            journal["restored_at"] = now_iso
            journal["restored_ids"] = list(final_ids)
            self._feedback[fkey]["suppressed"] = False
            self._feedback[fkey]["rating"] = previous_rating
            self._feedback[fkey]["updated_at"] = now_iso
            return final_ids, hits, True

    def apply_supersessions_atomic(
        self,
        tenant_id: str,
        new_id: str,
        old_ids_with_text: dict[str, str],
        lineage_meta: dict[str, Any],
    ) -> int:
        with self._lock:
            new_row = self._vectors.get(new_id)
            if new_row is None or new_row[0] != tenant_id:
                return 0
            new_scope = new_row[1]
            new_payload = dict(new_row[3])
            new_text = str(new_payload.get("data") or "")
            now_iso = datetime.now(UTC).isoformat()
            applied: list[str] = []
            for old_id in dict.fromkeys(str(x) for x in old_ids_with_text):
                if old_id == new_id:
                    continue
                row = self._vectors.get(old_id)
                if row is None or row[0] != tenant_id or row[1] != new_scope:
                    continue
                p = dict(row[3])
                if (
                    p.get("origin") != "auto"
                    or p.get("category") == "explicit"
                    or bool(p.get("edited_by_user"))
                    or p.get("superseded") is True
                ):
                    continue
                old_raw = p.get("data")
                old_text = (
                    str(old_raw) if old_raw is not None else str(old_ids_with_text.get(old_id, ""))
                )
                updated = dict(p)
                updated["superseded"] = True
                updated["superseded_by"] = new_id
                updated["updated_at"] = now_iso
                self._vectors[old_id] = (row[0], row[1], row[2], updated)
                self.history_add(
                    tenant_id,
                    memory_id=old_id,
                    old_memory=old_text,
                    new_memory=new_text,
                    event="UPDATE",
                    is_deleted=0,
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
                self._vectors[new_id] = (tenant_id, new_scope, new_row[2], merged_new)
            return len(applied)
